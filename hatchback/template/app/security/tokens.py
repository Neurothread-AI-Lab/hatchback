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
import math
import os
import re
import threading
import warnings
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Mapping, Optional, Sequence, Tuple

from cryptography.exceptions import InvalidSignature

from app.security.keys import (
    ALG_HS256,
    ALG_HYBRID_ED25519_MLDSA65,
    ALG_MLDSA65,
    DEFAULT_ALGORITHM,
    MAX_KID_LENGTH,
    PQ_ALGORITHMS,
    SUPPORTED_ALGORITHMS,
    KeyConfigurationError,
    PQKeyPair,
    PQPublicKey,
    b64url_encode,
    is_dev_or_test_env,
    load_pq_keys_from_env,
    load_pq_verify_keys_from_env,
)

logger = logging.getLogger(__name__)

TOKEN_TYPE_ACCESS = "access"
TOKEN_TYPE_RESET_PASSWORD = "reset_password"

ED25519_SIG_LEN = 64
MLDSA65_SIG_LEN = 3309
HYBRID_SIG_LEN = ED25519_SIG_LEN + MLDSA65_SIG_LEN

MAX_HEADER_LENGTH = 4096
MAX_TOKEN_LENGTH = 16384

MLDSA_CTX_HYBRID = b"hatchback-jwt-v1:EdDSA+ML-DSA-65"
MLDSA_CTX_PURE = b"hatchback-jwt-v1:ML-DSA-65"

DEFAULT_ISSUER = "hatchback"
DEFAULT_AUDIENCE = "hatchback-api"
DEFAULT_ACCESS_TOKEN_EXPIRE_MINUTES = 30
DEFAULT_RESET_TOKEN_EXPIRE_MINUTES = 15
DEFAULT_TOKEN_LEEWAY_SECONDS = 30

_B64URL_RE = re.compile(r"\A[A-Za-z0-9_-]+\Z")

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
    """Base exception for authentication token verification/validation errors."""


class TokenConfigurationError(RuntimeError):
    """Raised when token signing/verification configuration is invalid."""


class TokenInvalidError(TokenError):
    """Raised when a token is malformed, tampered, or fails verification."""


class TokenExpiredError(TokenInvalidError):
    """Raised when a token's ``exp`` timestamp has passed."""


def _canonical_json_bytes(obj: Mapping[str, Any]) -> bytes:
    return json.dumps(
        obj, separators=(",", ":"), sort_keys=True, allow_nan=False
    ).encode("utf-8")


def _strict_json_loads(raw_bytes: bytes, *, label: str) -> Dict[str, Any]:
    """Parse UTF-8 JSON object rejecting duplicate keys and non-finite constants."""
    try:
        text = raw_bytes.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise TokenInvalidError(f"Malformed token {label} UTF-8.") from exc

    def _no_duplicate_keys(pairs: list[Tuple[str, Any]]) -> Dict[str, Any]:
        result: Dict[str, Any] = {}
        for key, value in pairs:
            if key in result:
                raise TokenInvalidError(
                    f"Duplicate JSON key {key!r} in token {label}."
                )
            result[key] = value
        return result

    def _reject_constant(constant: str) -> Any:
        raise TokenInvalidError(
            f"Non-standard JSON constant {constant!r} in token {label}."
        )

    try:
        parsed = json.loads(
            text,
            object_pairs_hook=_no_duplicate_keys,
            parse_constant=_reject_constant,
        )
    except TokenInvalidError:
        raise
    except (json.JSONDecodeError, ValueError, RecursionError) as exc:
        raise TokenInvalidError(f"Malformed token {label} JSON.") from exc

    if not isinstance(parsed, dict):
        raise TokenInvalidError(f"Token {label} must be a JSON object.")
    return parsed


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


def _parse_numeric_timestamp(value: Any, claim: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TokenInvalidError(f"Missing or invalid {claim!r} claim.")
    try:
        ts = float(value)
    except (OverflowError, ValueError) as exc:
        raise TokenInvalidError(f"Out-of-range {claim!r} timestamp.") from exc
    if not math.isfinite(ts):
        raise TokenInvalidError(f"Non-finite {claim!r} timestamp.")
    return ts


def _is_numeric_timestamp(value: Any) -> bool:
    try:
        _parse_numeric_timestamp(value, "timestamp")
        return True
    except TokenInvalidError:
        return False


def _parse_bool_env(raw: Optional[str], *, default: bool, name: str) -> bool:
    if raw is None or not raw.strip():
        return default
    normalized = raw.strip().lower()
    if normalized in {"1", "true", "yes", "on"}:
        return True
    if normalized in {"0", "false", "no", "off"}:
        return False
    raise TokenConfigurationError(f"{name} must be a boolean (true/false/1/0).")


def _normalize_utc(dt: Optional[datetime]) -> datetime:
    if dt is None:
        return datetime.now(timezone.utc)
    if dt.tzinfo is None:
        raise ValueError("Datetime must be timezone-aware (UTC).")
    return dt.astimezone(timezone.utc)


def _validate_hs256_secret(
    secret_key: Optional[str], *, allow_weak_secret: bool = False
) -> bytes:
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
            "SECRET_KEY must be at least 32 characters (256 bits) when "
            "AUTH_TOKEN_ALGORITHM=HS256."
        )
        if not allow_weak_secret:
            raise TokenConfigurationError(msg)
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
        verify_keys: Optional[Sequence[PQPublicKey]] = None,
        secret_key: Optional[str] = None,
        issuer: Optional[str] = DEFAULT_ISSUER,
        audience: Optional[str] = DEFAULT_AUDIENCE,
        leeway_seconds: int = DEFAULT_TOKEN_LEEWAY_SECONDS,
        accept_legacy_hs256_tokens: Optional[bool] = None,
        allow_weak_secret: bool = False,
    ) -> None:
        if algorithm not in SUPPORTED_ALGORITHMS:
            raise TokenConfigurationError(
                f"Unsupported AUTH_TOKEN_ALGORITHM {algorithm!r}. "
                f"Supported: {', '.join(SUPPORTED_ALGORITHMS)}."
            )
        if isinstance(leeway_seconds, bool) or not isinstance(leeway_seconds, int):
            raise TokenConfigurationError("leeway_seconds must be an integer.")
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
        if accept_legacy_hs256_tokens is None:
            self.accept_legacy_hs256_tokens = algorithm == ALG_HS256
        else:
            self.accept_legacy_hs256_tokens = (
                bool(accept_legacy_hs256_tokens) and algorithm == ALG_HS256
            )
        self.keypair: Optional[PQKeyPair] = None
        self.public_key: Optional[PQPublicKey] = None
        self.verify_keys: Dict[str, PQPublicKey] = {}
        self._secret_bytes: Optional[bytes] = None

        if algorithm in PQ_ALGORITHMS:
            extra_keys = list(verify_keys) if verify_keys is not None else []
            if keypair is None and public_key is None and not extra_keys:
                raise TokenConfigurationError(
                    f"Algorithm {algorithm} requires a PQKeyPair, PQPublicKey, "
                    "or verify_keys."
                )
            if keypair is not None and keypair.alg != algorithm:
                raise TokenConfigurationError(
                    f"Keypair algorithm ({keypair.alg}) does not match {algorithm}."
                )
            resolved_pub = (
                public_key
                if public_key is not None
                else (keypair.public_key if keypair is not None else None)
            )
            if resolved_pub is not None and resolved_pub.alg != algorithm:
                raise TokenConfigurationError(
                    f"Public key algorithm ({resolved_pub.alg}) does not match "
                    f"{algorithm}."
                )
            if keypair is not None and public_key is not None:
                derived = keypair.public_key
                if (
                    derived.kid != public_key.kid
                    or derived.mldsa65_raw_bytes() != public_key.mldsa65_raw_bytes()
                    or derived.ed25519_raw_bytes() != public_key.ed25519_raw_bytes()
                ):
                    raise TokenConfigurationError(
                        "Provided keypair and public_key do not match."
                    )

            candidates: list[PQPublicKey] = []
            if resolved_pub is not None:
                candidates.append(resolved_pub)
            candidates.extend(extra_keys)
            for vk in candidates:
                if vk.alg != algorithm:
                    raise TokenConfigurationError(
                        f"Verification key {vk.kid!r} algorithm ({vk.alg}) "
                        f"does not match {algorithm}."
                    )
                existing = self.verify_keys.get(vk.kid)
                if existing is not None:
                    if (
                        existing.mldsa65_raw_bytes() != vk.mldsa65_raw_bytes()
                        or existing.ed25519_raw_bytes() != vk.ed25519_raw_bytes()
                    ):
                        raise TokenConfigurationError(
                            f"Conflicting public keys configured for kid {vk.kid!r}."
                        )
                    continue
                self.verify_keys[vk.kid] = vk

            self.keypair = keypair
            self.public_key = resolved_pub
        else:
            self._secret_bytes = _validate_hs256_secret(
                secret_key, allow_weak_secret=allow_weak_secret
            )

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
        raw_leeway = (env.get("AUTH_TOKEN_LEEWAY_SECONDS") or "").strip()
        if not raw_leeway:
            leeway = DEFAULT_TOKEN_LEEWAY_SECONDS
        else:
            try:
                leeway = int(raw_leeway)
            except ValueError as exc:
                raise TokenConfigurationError(
                    "AUTH_TOKEN_LEEWAY_SECONDS must be an integer."
                ) from exc

        accept_legacy_hs256 = _parse_bool_env(
            env.get("AUTH_ACCEPT_LEGACY_HS256_TOKENS"),
            default=(raw_alg == ALG_HS256),
            name="AUTH_ACCEPT_LEGACY_HS256_TOKENS",
        )

        if raw_alg in PQ_ALGORITHMS:
            try:
                verify_keys = load_pq_verify_keys_from_env(raw_alg, environ=env)
                has_primary_key_cfg = any(
                    (env.get(k) or "").strip()
                    for k in (
                        "PQ_SIGNING_KEY_B64",
                        "PQ_SIGNING_KEY_PATH",
                        "PQ_PUBLIC_KEY_B64",
                        "PQ_PUBLIC_KEY_PATH",
                    )
                )
                if has_primary_key_cfg or not verify_keys:
                    keypair, public_key = load_pq_keys_from_env(raw_alg, environ=env)
                else:
                    keypair, public_key = None, None
            except KeyConfigurationError as exc:
                raise TokenConfigurationError(str(exc)) from exc
            return cls(
                algorithm=raw_alg,
                keypair=keypair,
                public_key=public_key,
                verify_keys=verify_keys,
                issuer=issuer,
                audience=audience,
                leeway_seconds=leeway,
                accept_legacy_hs256_tokens=False,
            )

        return cls(
            algorithm=ALG_HS256,
            secret_key=env.get("SECRET_KEY"),
            issuer=issuer,
            audience=audience,
            leeway_seconds=leeway,
            accept_legacy_hs256_tokens=accept_legacy_hs256,
            allow_weak_secret=is_dev_or_test_env(env),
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
            if self.keypair is None:
                raise TokenConfigurationError(
                    "Cannot sign token: TokenManager is in verify-only mode."
                )
            header["kid"] = self.keypair.kid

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
        if len(header_b64) > MAX_HEADER_LENGTH:
            raise TokenInvalidError("Malformed token header.")

        header_bytes = _strict_b64url_decode(header_b64)
        payload_bytes = _strict_b64url_decode(payload_b64)
        sig_bytes = _strict_b64url_decode(sig_b64)

        header = _strict_json_loads(header_bytes, label="header")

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

        verify_key: Optional[PQPublicKey] = None
        if self.algorithm in PQ_ALGORITHMS:
            kid = header.get("kid")
            if (
                not isinstance(kid, str)
                or not (1 <= len(kid) <= MAX_KID_LENGTH)
                or not all(0x20 <= ord(ch) <= 0x7E for ch in kid)
            ):
                raise TokenInvalidError("Unknown or mismatched key ID (kid).")
            kid_bytes = kid.encode("utf-8")
            for candidate_kid, candidate_key in self.verify_keys.items():
                if hmac.compare_digest(kid_bytes, candidate_kid.encode("utf-8")):
                    verify_key = candidate_key
            if verify_key is None:
                raise TokenInvalidError("Unknown or mismatched key ID (kid).")

        signing_input = f"{header_b64}.{payload_b64}".encode("ascii")
        self._verify_signature(signing_input, sig_bytes, public_key=verify_key)

        payload = _strict_json_loads(payload_bytes, label="payload")

        current_ts = _normalize_utc(now).timestamp()

        exp_ts = _parse_numeric_timestamp(payload.get("exp"), "exp")
        if current_ts >= exp_ts + self.leeway_seconds:
            raise TokenExpiredError("Token has expired.")

        if "iat" in payload:
            iat_ts = _parse_numeric_timestamp(payload["iat"], "iat")
            if iat_ts > current_ts + self.leeway_seconds:
                raise TokenInvalidError("Token 'iat' is in the future.")
        elif not self.accept_legacy_hs256_tokens:
            raise TokenInvalidError("Missing or invalid 'iat' claim.")

        if "nbf" in payload:
            nbf_ts = _parse_numeric_timestamp(payload["nbf"], "nbf")
            if current_ts + self.leeway_seconds < nbf_ts:
                raise TokenInvalidError("Token is not yet valid ('nbf').")

        if self.issuer is not None:
            if "iss" in payload:
                if payload["iss"] != self.issuer:
                    raise TokenInvalidError("Invalid token issuer ('iss').")
            elif not self.accept_legacy_hs256_tokens:
                raise TokenInvalidError("Invalid token issuer ('iss').")

        if self.audience is not None:
            if "aud" in payload:
                if payload["aud"] != self.audience:
                    raise TokenInvalidError("Invalid token audience ('aud').")
            elif not self.accept_legacy_hs256_tokens:
                raise TokenInvalidError("Invalid token audience ('aud').")

        if expected_type is not None:
            if "type" not in payload:
                if not (
                    self.accept_legacy_hs256_tokens
                    and expected_type == TOKEN_TYPE_ACCESS
                ):
                    raise TokenInvalidError(
                        f"Invalid token type: expected {expected_type!r}."
                    )
            else:
                token_type = payload["type"]
                if not isinstance(token_type, str) or not hmac.compare_digest(
                    token_type.encode("utf-8"), expected_type.encode("utf-8")
                ):
                    raise TokenInvalidError(
                        f"Invalid token type: expected {expected_type!r}."
                    )

        return payload

    def _verify_signature(
        self,
        signing_input: bytes,
        sig_bytes: bytes,
        *,
        public_key: Optional[PQPublicKey] = None,
    ) -> None:
        if self.algorithm == ALG_HYBRID_ED25519_MLDSA65:
            target_pub = public_key or self.public_key
            assert target_pub is not None
            assert target_pub.ed25519_public_key is not None
            if len(sig_bytes) != HYBRID_SIG_LEN:
                raise TokenInvalidError("Invalid hybrid signature length.")

            ed_sig = sig_bytes[:ED25519_SIG_LEN]
            pq_sig = sig_bytes[ED25519_SIG_LEN:]

            ed_ok = False
            pq_ok = False
            try:
                target_pub.ed25519_public_key.verify(ed_sig, signing_input)
                ed_ok = True
            except (InvalidSignature, ValueError):
                ed_ok = False

            try:
                target_pub.mldsa65_public_key.verify(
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
            target_pub = public_key or self.public_key
            assert target_pub is not None
            if len(sig_bytes) != MLDSA65_SIG_LEN:
                raise TokenInvalidError("Invalid ML-DSA-65 signature length.")
            try:
                target_pub.mldsa65_public_key.verify(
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


# Process-level TokenManager cache, keyed by a cryptographic digest of auth env
# vars and key-file stat fingerprints so tests, runtime overrides, and in-place
# rotated key files never observe stale state, and plaintext secrets are not kept
# in module globals.
_CACHE_LOCK = threading.Lock()
_CACHED_ENV_DIGEST: Optional[bytes] = None
_CACHED_MANAGER: Optional[TokenManager] = None

_ENV_KEYS = (
    "AUTH_TOKEN_ALGORITHM",
    "ALGORITHM",
    "AUTH_TOKEN_ISSUER",
    "AUTH_TOKEN_AUDIENCE",
    "AUTH_TOKEN_LEEWAY_SECONDS",
    "AUTH_ACCEPT_LEGACY_HS256_TOKENS",
    "PQ_SIGNING_KEY_PATH",
    "PQ_PUBLIC_KEY_PATH",
    "PQ_VERIFY_KEYS_PATH",
    "PQ_SIGNING_KEY_B64",
    "PQ_PUBLIC_KEY_B64",
    "PQ_VERIFY_KEYS_B64",
    "PQ_KEY_ID",
    "ALLOW_EPHEMERAL_PQ_KEYS",
    "SECRET_KEY",
    "APP_ENV",
    "ENVIRONMENT",
    "FASTAPI_ENV",
)

_PATH_ENV_KEYS = (
    "PQ_SIGNING_KEY_PATH",
    "PQ_PUBLIC_KEY_PATH",
    "PQ_VERIFY_KEYS_PATH",
)


def _file_fingerprint(path_str: Optional[str]) -> str:
    if not path_str or not path_str.strip():
        return ""
    try:
        st = os.stat(path_str.strip())
    except OSError:
        return "missing"
    return f"{st.st_mtime_ns}:{st.st_size}:{st.st_ino}"


def _env_snapshot_digest(environ: Mapping[str, str]) -> bytes:
    hasher = hashlib.sha256()
    for key in _ENV_KEYS:
        val = environ.get(key)
        hasher.update(key.encode("utf-8"))
        hasher.update(b"\x00")
        if val is not None:
            hasher.update(b"\x01")
            hasher.update(val.encode("utf-8"))
        else:
            hasher.update(b"\x00")
        hasher.update(b"\x00")
    for path_key in _PATH_ENV_KEYS:
        fp = _file_fingerprint(environ.get(path_key))
        hasher.update(path_key.encode("utf-8"))
        hasher.update(b"\x00")
        hasher.update(fp.encode("utf-8"))
        hasher.update(b"\x00")
    return hasher.digest()


def get_token_manager() -> TokenManager:
    """Return the process-cached TokenManager for the current environment."""
    global _CACHED_ENV_DIGEST, _CACHED_MANAGER
    digest = _env_snapshot_digest(os.environ)
    with _CACHE_LOCK:
        if _CACHED_MANAGER is not None and _CACHED_ENV_DIGEST == digest:
            return _CACHED_MANAGER
        manager = TokenManager.from_env(os.environ)
        _CACHED_ENV_DIGEST = digest
        _CACHED_MANAGER = manager
        return manager


def reset_token_manager_cache() -> None:
    """Clear the cached TokenManager (useful in tests or key rotation hooks)."""
    global _CACHED_ENV_DIGEST, _CACHED_MANAGER
    with _CACHE_LOCK:
        _CACHED_ENV_DIGEST = None
        _CACHED_MANAGER = None
