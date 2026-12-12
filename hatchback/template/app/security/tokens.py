"""Post-quantum hybrid and legacy JWT-like token signing & verification.

Supported algorithms (configured via ``AUTH_TOKEN_ALGORITHM``):
- ``EdDSA+ML-DSA-65`` (default): Hybrid composite signature combining classical
  Ed25519 (RFC 8032) and NIST FIPS 204 ML-DSA-65. Both signatures must verify
  over the exact ``base64url(header).base64url(payload)`` signing input, with
  FIPS 204 domain-separation context binding.
- ``ML-DSA-65``: Pure post-quantum NIST FIPS 204 ML-DSA-65 signatures.
- ``HS256``: Explicit opt-in legacy HMAC-SHA256 JWT mode (requires a strong
  ``SECRET_KEY``; no insecure default fallback).
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import os
import re
import threading
import warnings
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Mapping, Optional, Tuple

from cryptography.exceptions import InvalidSignature

from app.security.keys import (
    ALG_HS256,
    ALG_HYBRID_ED25519_MLDSA65,
    ALG_MLDSA65,
    DEFAULT_ALGORITHM,
    PQ_ALGORITHMS,
    SUPPORTED_ALGORITHMS,
    KeyConfigurationError,
    PQKeyPair,
    PQPublicKey,
    b64url_encode,
    load_pq_keys_from_env,
)

logger = logging.getLogger(__name__)

TOKEN_TYPE_ACCESS = "access"
TOKEN_TYPE_RESET_PASSWORD = "reset_password"

ED25519_SIG_LEN = 64
MLDSA65_SIG_LEN = 3309
HYBRID_SIG_LEN = ED25519_SIG_LEN + MLDSA65_SIG_LEN

MAX_TOKEN_LENGTH = 16384

MLDSA_CTX_HYBRID = b"hatchback-jwt-v1:EdDSA+ML-DSA-65"
MLDSA_CTX_PURE = b"hatchback-jwt-v1:ML-DSA-65"

DEFAULT_ISSUER = "hatchback"
DEFAULT_AUDIENCE = "hatchback-api"
DEFAULT_ACCESS_TOKEN_EXPIRE_MINUTES = 30
DEFAULT_RESET_TOKEN_EXPIRE_MINUTES = 15

_B64URL_RE = re.compile(r"^[A-Za-z0-9_-]+$")

_INSECURE_SECRET_PLACEHOLDERS = frozenset(
    {
        "your_secret_key",
        "change_me",
        "changeme",
        "secret",
        "secret_key",
        "change_this_to_a_strong_secret_key_in_production",
    }
)


class TokenError(Exception):
    """Base exception for authentication token operations."""


class TokenConfigurationError(TokenError):
    """Raised when token signing/verification configuration is invalid."""


class TokenInvalidError(TokenError):
    """Raised when a token is malformed, tampered, or fails verification."""


class TokenExpiredError(TokenInvalidError):
    """Raised when a token's ``exp`` timestamp has passed."""


def _canonical_json_bytes(obj: Mapping[str, Any]) -> bytes:
    return json.dumps(obj, separators=(",", ":"), sort_keys=True).encode("utf-8")


def _strict_b64url_decode(segment: str) -> bytes:
    if not segment or not _B64URL_RE.match(segment):
        raise TokenInvalidError("Invalid base64url segment.")
    raw = segment.encode("ascii")
    padded = raw + b"=" * (-len(raw) % 4)
    try:
        decoded = base64.urlsafe_b64decode(padded)
    except Exception as exc:
        raise TokenInvalidError("Failed to decode base64url segment.") from exc
    # Enforce canonical unpadded base64url encoding (prevents non-canonical bits)
    if b64url_encode(decoded) != segment:
        raise TokenInvalidError("Non-canonical base64url segment.")
    return decoded


def _is_numeric_timestamp(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _normalize_utc(dt: Optional[datetime]) -> datetime:
    if dt is None:
        return datetime.now(timezone.utc)
    if dt.tzinfo is None:
        raise ValueError("Datetime must be timezone-aware (UTC).")
    return dt.astimezone(timezone.utc)


def _validate_hs256_secret(secret_key: Optional[str]) -> bytes:
    if not isinstance(secret_key, str) or not secret_key.strip():
        raise TokenConfigurationError(
            "SECRET_KEY must be set when AUTH_TOKEN_ALGORITHM=HS256. "
            "No insecure default secret is allowed."
        )
    stripped = secret_key.strip()
    if stripped.lower() in _INSECURE_SECRET_PLACEHOLDERS:
        raise TokenConfigurationError(
            "SECRET_KEY is set to a known insecure placeholder value. "
            "Generate a strong random secret (e.g. `python -c "
            "'import secrets; print(secrets.token_urlsafe(48))'`)."
        )
    if len(stripped) < 32:
        msg = (
            "SECRET_KEY is shorter than 32 characters; use at least 256 bits "
            "of randomness for HS256."
        )
        logger.warning(msg)
        warnings.warn(msg, UserWarning, stacklevel=3)
    return stripped.encode("utf-8")


class TokenManager:
    """Signs and strictly verifies post-quantum hybrid or legacy HS256 tokens."""

    def __init__(
        self,
        algorithm: str = DEFAULT_ALGORITHM,
        *,
        keypair: Optional[PQKeyPair] = None,
        public_key: Optional[PQPublicKey] = None,
        secret_key: Optional[str] = None,
        issuer: Optional[str] = DEFAULT_ISSUER,
        audience: Optional[str] = DEFAULT_AUDIENCE,
        leeway_seconds: int = 0,
    ) -> None:
        if algorithm not in SUPPORTED_ALGORITHMS:
            raise TokenConfigurationError(
                f"Unsupported AUTH_TOKEN_ALGORITHM {algorithm!r}. "
                f"Supported: {', '.join(SUPPORTED_ALGORITHMS)}."
            )
        if leeway_seconds < 0:
            raise TokenConfigurationError("leeway_seconds must be >= 0.")

        self.algorithm = algorithm
        self.issuer = (
            issuer.strip() if isinstance(issuer, str) and issuer.strip() else None
        )
        self.audience = (
            audience.strip() if isinstance(audience, str) and audience.strip() else None
        )
        self.leeway_seconds = leeway_seconds
        self.keypair: Optional[PQKeyPair] = None
        self.public_key: Optional[PQPublicKey] = None
        self._secret_bytes: Optional[bytes] = None

        if algorithm in PQ_ALGORITHMS:
            if keypair is None and public_key is None:
                raise TokenConfigurationError(
                    f"Algorithm {algorithm} requires a PQKeyPair or PQPublicKey."
                )
            if keypair is not None and keypair.alg != algorithm:
                raise TokenConfigurationError(
                    f"Keypair algorithm ({keypair.alg}) does not match {algorithm}."
                )
            resolved_pub = public_key if public_key is not None else keypair.public_key
            if resolved_pub.alg != algorithm:
                raise TokenConfigurationError(
                    f"Public key algorithm ({resolved_pub.alg}) does not match "
                    f"{algorithm}."
                )
            if keypair is not None and public_key is not None:
                derived = keypair.public_key
                if (
                    derived.mldsa65_raw_bytes() != public_key.mldsa65_raw_bytes()
                    or derived.ed25519_raw_bytes() != public_key.ed25519_raw_bytes()
                ):
                    raise TokenConfigurationError(
                        "Provided keypair and public_key do not match."
                    )
            self.keypair = keypair
            self.public_key = resolved_pub
        else:
            self._secret_bytes = _validate_hs256_secret(secret_key)

    @classmethod
    def from_env(
        cls, environ: Optional[Mapping[str, str]] = None
    ) -> "TokenManager":
        """Construct a TokenManager from environment variables."""
        env = os.environ if environ is None else environ

        raw_alg = (env.get("AUTH_TOKEN_ALGORITHM") or "").strip()
        if not raw_alg:
            legacy_alg = (env.get("ALGORITHM") or "").strip()
            if legacy_alg:
                msg = (
                    "Environment variable ALGORITHM is deprecated; "
                    "use AUTH_TOKEN_ALGORITHM instead."
                )
                logger.warning(msg)
                warnings.warn(msg, DeprecationWarning, stacklevel=2)
                raw_alg = legacy_alg
            else:
                raw_alg = DEFAULT_ALGORITHM

        if raw_alg not in SUPPORTED_ALGORITHMS:
            raise TokenConfigurationError(
                f"Unsupported AUTH_TOKEN_ALGORITHM {raw_alg!r}. "
                f"Supported: {', '.join(SUPPORTED_ALGORITHMS)}."
            )

        issuer = env.get("AUTH_TOKEN_ISSUER", DEFAULT_ISSUER)
        audience = env.get("AUTH_TOKEN_AUDIENCE", DEFAULT_AUDIENCE)
        try:
            leeway = int(env.get("AUTH_TOKEN_LEEWAY_SECONDS", "0"))
        except ValueError as exc:
            raise TokenConfigurationError(
                "AUTH_TOKEN_LEEWAY_SECONDS must be an integer."
            ) from exc

        if raw_alg in PQ_ALGORITHMS:
            try:
                keypair, public_key = load_pq_keys_from_env(raw_alg, environ=env)
            except KeyConfigurationError as exc:
                raise TokenConfigurationError(str(exc)) from exc
            return cls(
                algorithm=raw_alg,
                keypair=keypair,
                public_key=public_key,
                issuer=issuer,
                audience=audience,
                leeway_seconds=leeway,
            )

        return cls(
            algorithm=ALG_HS256,
            secret_key=env.get("SECRET_KEY"),
            issuer=issuer,
            audience=audience,
            leeway_seconds=leeway,
        )

    def create_token(
        self,
        data: Mapping[str, Any],
        *,
        token_type: str = TOKEN_TYPE_ACCESS,
        expires_delta: Optional[timedelta] = None,
        now: Optional[datetime] = None,
    ) -> str:
        """Create and sign a compact JWT-like token."""
        if not isinstance(token_type, str) or not token_type.strip():
            raise ValueError("token_type must be a non-empty string.")

        issued_at = _normalize_utc(now)
        delta = (
            expires_delta
            if expires_delta is not None
            else timedelta(minutes=DEFAULT_ACCESS_TOKEN_EXPIRE_MINUTES)
        )
        expire_at = issued_at + delta

        payload: Dict[str, Any] = dict(data)
        payload["type"] = token_type
        payload["iat"] = int(issued_at.timestamp())
        payload["nbf"] = int(issued_at.timestamp())
        payload["exp"] = int(expire_at.timestamp())
        if self.issuer is not None:
            payload["iss"] = self.issuer
        if self.audience is not None:
            payload["aud"] = self.audience

        header: Dict[str, Any] = {"alg": self.algorithm, "typ": "JWT"}
        if self.algorithm in PQ_ALGORITHMS:
            assert self.public_key is not None
            header["kid"] = self.public_key.kid

        header_b64 = b64url_encode(_canonical_json_bytes(header))
        payload_b64 = b64url_encode(_canonical_json_bytes(payload))
        signing_input = f"{header_b64}.{payload_b64}".encode("ascii")

        signature = self._sign(signing_input)
        sig_b64 = b64url_encode(signature)
        return f"{header_b64}.{payload_b64}.{sig_b64}"

    def _sign(self, signing_input: bytes) -> bytes:
        if self.algorithm == ALG_HYBRID_ED25519_MLDSA65:
            if self.keypair is None or self.keypair.ed25519_private_key is None:
                raise TokenConfigurationError(
                    "Cannot sign token: TokenManager is in verify-only mode."
                )
            ed_sig = self.keypair.ed25519_private_key.sign(signing_input)
            pq_sig = self.keypair.mldsa65_private_key.sign(
                signing_input, context=MLDSA_CTX_HYBRID
            )
            return ed_sig + pq_sig

        if self.algorithm == ALG_MLDSA65:
            if self.keypair is None:
                raise TokenConfigurationError(
                    "Cannot sign token: TokenManager is in verify-only mode."
                )
            return self.keypair.mldsa65_private_key.sign(
                signing_input, context=MLDSA_CTX_PURE
            )

        assert self._secret_bytes is not None
        return hmac.new(self._secret_bytes, signing_input, hashlib.sha256).digest()

    def verify_token(
        self,
        token: str,
        *,
        expected_type: Optional[str] = TOKEN_TYPE_ACCESS,
        now: Optional[datetime] = None,
    ) -> Dict[str, Any]:
        """Strictly verify token structure, algorithm, signature, and claims."""
        if not isinstance(token, str) or not token or len(token) > MAX_TOKEN_LENGTH:
            raise TokenInvalidError("Malformed token.")

        parts = token.split(".")
        if len(parts) != 3:
            raise TokenInvalidError(
                "Token must have exactly three dot-separated segments."
            )
        header_b64, payload_b64, sig_b64 = parts

        header_bytes = _strict_b64url_decode(header_b64)
        payload_bytes = _strict_b64url_decode(payload_b64)
        sig_bytes = _strict_b64url_decode(sig_b64)

        try:
            header = json.loads(header_bytes.decode("utf-8"))
        except Exception as exc:
            raise TokenInvalidError("Malformed token header JSON.") from exc
        if not isinstance(header, dict):
            raise TokenInvalidError("Token header must be a JSON object.")

        if header.get("typ") != "JWT":
            raise TokenInvalidError("Invalid or missing token 'typ' header.")

        alg = header.get("alg")
        if (
            not isinstance(alg, str)
            or alg.lower() == "none"
            or alg != self.algorithm
        ):
            raise TokenInvalidError(
                f"Algorithm mismatch: expected {self.algorithm!r}."
            )

        if self.algorithm in PQ_ALGORITHMS:
            assert self.public_key is not None
            kid = header.get("kid")
            if not isinstance(kid, str) or not hmac.compare_digest(
                kid, self.public_key.kid
            ):
                raise TokenInvalidError("Unknown or mismatched key ID (kid).")

        signing_input = f"{header_b64}.{payload_b64}".encode("ascii")
        self._verify_signature(signing_input, sig_bytes)

        try:
            payload = json.loads(payload_bytes.decode("utf-8"))
        except Exception as exc:
            raise TokenInvalidError("Malformed token payload JSON.") from exc
        if not isinstance(payload, dict):
            raise TokenInvalidError("Token payload must be a JSON object.")

        current_ts = _normalize_utc(now).timestamp()

        exp = payload.get("exp")
        if not _is_numeric_timestamp(exp):
            raise TokenInvalidError("Missing or invalid 'exp' claim.")
        if current_ts >= float(exp) + self.leeway_seconds:
            raise TokenExpiredError("Token has expired.")

        iat = payload.get("iat")
        if not _is_numeric_timestamp(iat):
            raise TokenInvalidError("Missing or invalid 'iat' claim.")
        if float(iat) > current_ts + self.leeway_seconds:
            raise TokenInvalidError("Token 'iat' is in the future.")

        if "nbf" in payload:
            nbf = payload["nbf"]
            if not _is_numeric_timestamp(nbf):
                raise TokenInvalidError("Invalid 'nbf' claim.")
            if current_ts + self.leeway_seconds < float(nbf):
                raise TokenInvalidError("Token is not yet valid ('nbf').")

        if self.issuer is not None and payload.get("iss") != self.issuer:
            raise TokenInvalidError("Invalid token issuer ('iss').")

        if self.audience is not None and payload.get("aud") != self.audience:
            raise TokenInvalidError("Invalid token audience ('aud').")

        if expected_type is not None:
            token_type = payload.get("type")
            if not isinstance(token_type, str) or not hmac.compare_digest(
                token_type, expected_type
            ):
                raise TokenInvalidError(
                    f"Invalid token type: expected {expected_type!r}."
                )

        return payload

    def _verify_signature(self, signing_input: bytes, sig_bytes: bytes) -> None:
        if self.algorithm == ALG_HYBRID_ED25519_MLDSA65:
            assert self.public_key is not None
            assert self.public_key.ed25519_public_key is not None
            if len(sig_bytes) != HYBRID_SIG_LEN:
                raise TokenInvalidError("Invalid hybrid signature length.")

            ed_sig = sig_bytes[:ED25519_SIG_LEN]
            pq_sig = sig_bytes[ED25519_SIG_LEN:]

            ed_ok = False
            pq_ok = False
            try:
                self.public_key.ed25519_public_key.verify(ed_sig, signing_input)
                ed_ok = True
            except (InvalidSignature, ValueError):
                ed_ok = False

            try:
                self.public_key.mldsa65_public_key.verify(
                    pq_sig, signing_input, context=MLDSA_CTX_HYBRID
                )
                pq_ok = True
            except (InvalidSignature, ValueError):
                pq_ok = False

            if not (ed_ok and pq_ok):
                raise TokenInvalidError(
                    "Hybrid signature verification failed "
                    "(both Ed25519 and ML-DSA-65 must verify)."
                )
            return

        if self.algorithm == ALG_MLDSA65:
            assert self.public_key is not None
            if len(sig_bytes) != MLDSA65_SIG_LEN:
                raise TokenInvalidError("Invalid ML-DSA-65 signature length.")
            try:
                self.public_key.mldsa65_public_key.verify(
                    sig_bytes, signing_input, context=MLDSA_CTX_PURE
                )
            except (InvalidSignature, ValueError) as exc:
                raise TokenInvalidError(
                    "ML-DSA-65 signature verification failed."
                ) from exc
            return

        assert self._secret_bytes is not None
        if len(sig_bytes) != 32:
            raise TokenInvalidError("Invalid HS256 signature length.")
        expected = hmac.new(self._secret_bytes, signing_input, hashlib.sha256).digest()
        if not hmac.compare_digest(expected, sig_bytes):
            raise TokenInvalidError("HS256 signature verification failed.")


# Process-level TokenManager cache, keyed by auth-related env vars so tests or
# runtime configuration overrides never observe stale keys/algorithms.
_CACHE_LOCK = threading.Lock()
_CACHED_ENV_KEY: Optional[Tuple[Optional[str], ...]] = None
_CACHED_MANAGER: Optional[TokenManager] = None

_ENV_KEYS = (
    "AUTH_TOKEN_ALGORITHM",
    "ALGORITHM",
    "AUTH_TOKEN_ISSUER",
    "AUTH_TOKEN_AUDIENCE",
    "AUTH_TOKEN_LEEWAY_SECONDS",
    "PQ_SIGNING_KEY_PATH",
    "PQ_PUBLIC_KEY_PATH",
    "PQ_SIGNING_KEY_B64",
    "PQ_PUBLIC_KEY_B64",
    "PQ_KEY_ID",
    "SECRET_KEY",
    "APP_ENV",
    "ENVIRONMENT",
    "FASTAPI_ENV",
)


def _env_snapshot(environ: Mapping[str, str]) -> Tuple[Optional[str], ...]:
    return tuple(environ.get(k) for k in _ENV_KEYS)


def get_token_manager() -> TokenManager:
    """Return the process-cached TokenManager for the current environment."""
    global _CACHED_ENV_KEY, _CACHED_MANAGER
    snapshot = _env_snapshot(os.environ)
    with _CACHE_LOCK:
        if _CACHED_MANAGER is not None and _CACHED_ENV_KEY == snapshot:
            return _CACHED_MANAGER
        manager = TokenManager.from_env(os.environ)
        _CACHED_ENV_KEY = snapshot
        _CACHED_MANAGER = manager
        return manager


def reset_token_manager_cache() -> None:
    """Clear the cached TokenManager (useful in tests or key rotation hooks)."""
    global _CACHED_ENV_KEY, _CACHED_MANAGER
    with _CACHE_LOCK:
        _CACHED_ENV_KEY = None
        _CACHED_MANAGER = None
