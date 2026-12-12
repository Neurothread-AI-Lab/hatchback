"""Post-quantum (FIPS 204 ML-DSA-65 + Ed25519 hybrid) key management and CLI.

This module manages asymmetric signing/verifying keys for Hatchback's native
post-quantum authentication tokens using PyCA ``cryptography`` (OpenSSL 3.5+ /
FIPS 204 ML-DSA-65 and RFC 8032 Ed25519).

Run as a CLI to generate production keypairs::

    python -m app.security.keys generate --out-dir ./keys
    python -m app.security.keys generate --format env
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import logging
import os
import stat
import sys
import warnings
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping, Optional, Tuple, Union

from cryptography.hazmat.primitives.asymmetric import ed25519, mldsa

logger = logging.getLogger(__name__)

ALG_HYBRID_ED25519_MLDSA65 = "EdDSA+ML-DSA-65"
ALG_MLDSA65 = "ML-DSA-65"
ALG_HS256 = "HS256"

DEFAULT_ALGORITHM = ALG_HYBRID_ED25519_MLDSA65
PQ_ALGORITHMS = (ALG_HYBRID_ED25519_MLDSA65, ALG_MLDSA65)
SUPPORTED_ALGORITHMS = (ALG_HYBRID_ED25519_MLDSA65, ALG_MLDSA65, ALG_HS256)

KEY_BUNDLE_VERSION = 1
ED25519_KEY_LEN = 32
MLDSA65_SEED_LEN = 32
MLDSA65_PUBLIC_KEY_LEN = 1952


class KeyConfigurationError(ValueError):
    """Raised when post-quantum signing or verification keys are misconfigured."""


def b64url_encode(data: bytes) -> str:
    """Encode bytes as unpadded URL-safe base64 (RFC 4648 Section 5)."""
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def b64url_decode(data: str) -> bytes:
    """Decode unpadded (or padded) URL-safe base64 strictly."""
    if not isinstance(data, str) or not data:
        raise KeyConfigurationError("Base64 value must be a non-empty string.")
    try:
        raw = data.encode("ascii")
    except UnicodeEncodeError as exc:
        raise KeyConfigurationError("Base64 value must be ASCII.") from exc

    padded = raw + b"=" * (-len(raw) % 4)
    try:
        return base64.urlsafe_b64decode(padded)
    except Exception as exc:
        raise KeyConfigurationError(f"Invalid base64url encoding: {exc}") from exc


def compute_key_id(
    alg: str,
    mldsa65_pub_bytes: bytes,
    ed25519_pub_bytes: Optional[bytes] = None,
) -> str:
    """Derive a deterministic, human-readable key ID from public key bytes."""
    hasher = hashlib.sha256()
    hasher.update(alg.encode("ascii"))
    hasher.update(b":")
    if ed25519_pub_bytes is not None:
        hasher.update(ed25519_pub_bytes)
        hasher.update(b":")
    hasher.update(mldsa65_pub_bytes)
    prefix = "pq-hyb" if alg == ALG_HYBRID_ED25519_MLDSA65 else "pq-mldsa65"
    return f"{prefix}-{hasher.hexdigest()[:16]}"


@dataclass(frozen=True)
class PQPublicKey:
    """Public verification key bundle for ML-DSA-65 or hybrid Ed25519+ML-DSA-65."""

    alg: str
    kid: str
    mldsa65_public_key: mldsa.MLDSA65PublicKey
    ed25519_public_key: Optional[ed25519.Ed25519PublicKey] = None

    def __post_init__(self) -> None:
        if self.alg not in PQ_ALGORITHMS:
            raise KeyConfigurationError(f"Unsupported PQ algorithm: {self.alg!r}")
        if not isinstance(self.kid, str) or not self.kid.strip():
            raise KeyConfigurationError("Key ID (kid) must be a non-empty string.")
        if self.alg == ALG_HYBRID_ED25519_MLDSA65 and self.ed25519_public_key is None:
            raise KeyConfigurationError(
                "Hybrid EdDSA+ML-DSA-65 public key requires an Ed25519 public key."
            )

    def mldsa65_raw_bytes(self) -> bytes:
        return self.mldsa65_public_key.public_bytes_raw()

    def ed25519_raw_bytes(self) -> Optional[bytes]:
        if self.ed25519_public_key is None:
            return None
        return self.ed25519_public_key.public_bytes_raw()

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "version": KEY_BUNDLE_VERSION,
            "alg": self.alg,
            "kid": self.kid,
            "mldsa65_public_key_b64": b64url_encode(self.mldsa65_raw_bytes()),
        }
        if self.ed25519_public_key is not None:
            payload["ed25519_public_key_b64"] = b64url_encode(
                self.ed25519_public_key.public_bytes_raw()
            )
        return payload

    def to_json(self, *, indent: Optional[int] = 2) -> str:
        return json.dumps(self.to_dict(), indent=indent, sort_keys=True)

    def to_b64(self) -> str:
        compact = json.dumps(
            self.to_dict(), separators=(",", ":"), sort_keys=True
        ).encode("utf-8")
        return base64.b64encode(compact).decode("ascii")

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "PQPublicKey":
        if not isinstance(data, Mapping):
            raise KeyConfigurationError("Public key bundle must be a JSON object.")
        version = data.get("version")
        if version != KEY_BUNDLE_VERSION:
            raise KeyConfigurationError(
                f"Unsupported public key bundle version: {version!r}"
            )
        alg = data.get("alg")
        if alg not in PQ_ALGORITHMS:
            raise KeyConfigurationError(f"Unsupported public key algorithm: {alg!r}")

        mldsa_b64 = data.get("mldsa65_public_key_b64")
        if not isinstance(mldsa_b64, str):
            raise KeyConfigurationError("Missing 'mldsa65_public_key_b64' field.")
        mldsa_raw = b64url_decode(mldsa_b64)
        if len(mldsa_raw) != MLDSA65_PUBLIC_KEY_LEN:
            raise KeyConfigurationError(
                f"Invalid ML-DSA-65 public key length: expected "
                f"{MLDSA65_PUBLIC_KEY_LEN} bytes, got {len(mldsa_raw)}."
            )
        try:
            mldsa_pub = mldsa.MLDSA65PublicKey.from_public_bytes(mldsa_raw)
        except Exception as exc:
            raise KeyConfigurationError(
                f"Failed to load ML-DSA-65 public key: {exc}"
            ) from exc

        ed_pub: Optional[ed25519.Ed25519PublicKey] = None
        ed_raw: Optional[bytes] = None
        if alg == ALG_HYBRID_ED25519_MLDSA65:
            ed_b64 = data.get("ed25519_public_key_b64")
            if not isinstance(ed_b64, str):
                raise KeyConfigurationError("Missing 'ed25519_public_key_b64' field.")
            ed_raw = b64url_decode(ed_b64)
            if len(ed_raw) != ED25519_KEY_LEN:
                raise KeyConfigurationError(
                    f"Invalid Ed25519 public key length: expected "
                    f"{ED25519_KEY_LEN} bytes, got {len(ed_raw)}."
                )
            try:
                ed_pub = ed25519.Ed25519PublicKey.from_public_bytes(ed_raw)
            except Exception as exc:
                raise KeyConfigurationError(
                    f"Failed to load Ed25519 public key: {exc}"
                ) from exc

        kid = data.get("kid") or compute_key_id(alg, mldsa_raw, ed_raw)
        return cls(
            alg=alg,
            kid=kid,
            mldsa65_public_key=mldsa_pub,
            ed25519_public_key=ed_pub,
        )

    @classmethod
    def from_json(cls, raw_json: str) -> "PQPublicKey":
        try:
            parsed = json.loads(raw_json)
        except json.JSONDecodeError as exc:
            raise KeyConfigurationError(
                f"Invalid JSON in public key bundle: {exc}"
            ) from exc
        return cls.from_dict(parsed)

    @classmethod
    def from_b64(cls, b64_str: str) -> "PQPublicKey":
        try:
            decoded = base64.b64decode(b64_str.strip(), validate=True).decode("utf-8")
        except Exception as exc:
            raise KeyConfigurationError(
                f"Invalid base64 in PQ_PUBLIC_KEY_B64: {exc}"
            ) from exc
        return cls.from_json(decoded)

    @classmethod
    def from_file(cls, path: Union[str, Path]) -> "PQPublicKey":
        key_path = Path(path)
        if not key_path.is_file():
            raise KeyConfigurationError(f"Public key file not found: {key_path}")
        return cls.from_json(key_path.read_text(encoding="utf-8"))


@dataclass(frozen=True)
class PQKeyPair:
    """Private signing keypair for ML-DSA-65 or hybrid Ed25519+ML-DSA-65."""

    alg: str
    kid: str
    mldsa65_private_key: mldsa.MLDSA65PrivateKey
    ed25519_private_key: Optional[ed25519.Ed25519PrivateKey] = None

    def __post_init__(self) -> None:
        if self.alg not in PQ_ALGORITHMS:
            raise KeyConfigurationError(f"Unsupported PQ algorithm: {self.alg!r}")
        if not isinstance(self.kid, str) or not self.kid.strip():
            raise KeyConfigurationError("Key ID (kid) must be a non-empty string.")
        if (
            self.alg == ALG_HYBRID_ED25519_MLDSA65
            and self.ed25519_private_key is None
        ):
            raise KeyConfigurationError(
                "Hybrid EdDSA+ML-DSA-65 keypair requires an Ed25519 private key."
            )

    @property
    def public_key(self) -> PQPublicKey:
        return PQPublicKey(
            alg=self.alg,
            kid=self.kid,
            mldsa65_public_key=self.mldsa65_private_key.public_key(),
            ed25519_public_key=(
                self.ed25519_private_key.public_key()
                if self.ed25519_private_key is not None
                else None
            ),
        )

    def to_private_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "version": KEY_BUNDLE_VERSION,
            "alg": self.alg,
            "kid": self.kid,
            "mldsa65_private_seed_b64": b64url_encode(
                self.mldsa65_private_key.private_bytes_raw()
            ),
        }
        if self.ed25519_private_key is not None:
            payload["ed25519_private_key_b64"] = b64url_encode(
                self.ed25519_private_key.private_bytes_raw()
            )
        return payload

    def to_private_json(self, *, indent: Optional[int] = 2) -> str:
        return json.dumps(self.to_private_dict(), indent=indent, sort_keys=True)

    def to_private_b64(self) -> str:
        compact = json.dumps(
            self.to_private_dict(), separators=(",", ":"), sort_keys=True
        ).encode("utf-8")
        return base64.b64encode(compact).decode("ascii")

    @classmethod
    def from_private_dict(cls, data: Mapping[str, Any]) -> "PQKeyPair":
        if not isinstance(data, Mapping):
            raise KeyConfigurationError("Private key bundle must be a JSON object.")
        version = data.get("version")
        if version != KEY_BUNDLE_VERSION:
            raise KeyConfigurationError(
                f"Unsupported private key bundle version: {version!r}"
            )
        alg = data.get("alg")
        if alg not in PQ_ALGORITHMS:
            raise KeyConfigurationError(f"Unsupported private key algorithm: {alg!r}")

        seed_b64 = data.get("mldsa65_private_seed_b64")
        if not isinstance(seed_b64, str):
            raise KeyConfigurationError("Missing 'mldsa65_private_seed_b64' field.")
        seed_raw = b64url_decode(seed_b64)
        if len(seed_raw) != MLDSA65_SEED_LEN:
            raise KeyConfigurationError(
                f"Invalid ML-DSA-65 seed length: expected "
                f"{MLDSA65_SEED_LEN} bytes, got {len(seed_raw)}."
            )
        try:
            mldsa_priv = mldsa.MLDSA65PrivateKey.from_seed_bytes(seed_raw)
        except Exception as exc:
            raise KeyConfigurationError(
                f"Failed to load ML-DSA-65 private key: {exc}"
            ) from exc

        ed_priv: Optional[ed25519.Ed25519PrivateKey] = None
        ed_pub_raw: Optional[bytes] = None
        if alg == ALG_HYBRID_ED25519_MLDSA65:
            ed_b64 = data.get("ed25519_private_key_b64")
            if not isinstance(ed_b64, str):
                raise KeyConfigurationError("Missing 'ed25519_private_key_b64' field.")
            ed_raw = b64url_decode(ed_b64)
            if len(ed_raw) != ED25519_KEY_LEN:
                raise KeyConfigurationError(
                    f"Invalid Ed25519 private key length: expected "
                    f"{ED25519_KEY_LEN} bytes, got {len(ed_raw)}."
                )
            try:
                ed_priv = ed25519.Ed25519PrivateKey.from_private_bytes(ed_raw)
            except Exception as exc:
                raise KeyConfigurationError(
                    f"Failed to load Ed25519 private key: {exc}"
                ) from exc
            ed_pub_raw = ed_priv.public_key().public_bytes_raw()

        mldsa_pub_raw = mldsa_priv.public_key().public_bytes_raw()
        kid = data.get("kid") or compute_key_id(alg, mldsa_pub_raw, ed_pub_raw)
        return cls(
            alg=alg,
            kid=kid,
            mldsa65_private_key=mldsa_priv,
            ed25519_private_key=ed_priv,
        )

    @classmethod
    def from_private_json(cls, raw_json: str) -> "PQKeyPair":
        try:
            parsed = json.loads(raw_json)
        except json.JSONDecodeError as exc:
            raise KeyConfigurationError(
                f"Invalid JSON in private key bundle: {exc}"
            ) from exc
        return cls.from_private_dict(parsed)

    @classmethod
    def from_private_b64(cls, b64_str: str) -> "PQKeyPair":
        try:
            decoded = base64.b64decode(b64_str.strip(), validate=True).decode("utf-8")
        except Exception as exc:
            raise KeyConfigurationError(
                f"Invalid base64 in PQ_SIGNING_KEY_B64: {exc}"
            ) from exc
        return cls.from_private_json(decoded)

    @classmethod
    def from_private_file(cls, path: Union[str, Path]) -> "PQKeyPair":
        key_path = Path(path)
        if not key_path.is_file():
            raise KeyConfigurationError(f"Signing key file not found: {key_path}")
        return cls.from_private_json(key_path.read_text(encoding="utf-8"))

    def save(
        self,
        private_path: Union[str, Path],
        public_path: Union[str, Path],
        *,
        overwrite: bool = False,
    ) -> Tuple[Path, Path]:
        """Persist private key (mode 0600) and public key (mode 0644) to disk."""
        priv_p = Path(private_path)
        pub_p = Path(public_path)

        if not overwrite:
            for p in (priv_p, pub_p):
                if p.exists():
                    raise FileExistsError(
                        f"Key file already exists: {p} (pass --force to overwrite)."
                    )

        priv_p.parent.mkdir(parents=True, exist_ok=True)
        pub_p.parent.mkdir(parents=True, exist_ok=True)

        priv_bytes = (self.to_private_json() + "\n").encode("utf-8")
        flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC
        fd = os.open(str(priv_p), flags, stat.S_IRUSR | stat.S_IWUSR)
        try:
            os.write(fd, priv_bytes)
        finally:
            os.close(fd)
        try:
            os.chmod(priv_p, 0o600)
        except OSError:
            pass

        pub_p.write_text(self.public_key.to_json() + "\n", encoding="utf-8")
        try:
            os.chmod(pub_p, 0o644)
        except OSError:
            pass

        return priv_p, pub_p


def generate_keypair(
    alg: str = DEFAULT_ALGORITHM,
    kid: Optional[str] = None,
) -> PQKeyPair:
    """Generate a fresh CSPRNG post-quantum signing keypair."""
    if alg not in PQ_ALGORITHMS:
        raise KeyConfigurationError(
            f"Unsupported PQ algorithm {alg!r}. Expected one of {PQ_ALGORITHMS}."
        )

    mldsa_priv = mldsa.MLDSA65PrivateKey.generate()
    ed_priv = (
        ed25519.Ed25519PrivateKey.generate()
        if alg == ALG_HYBRID_ED25519_MLDSA65
        else None
    )

    mldsa_pub_raw = mldsa_priv.public_key().public_bytes_raw()
    ed_pub_raw = (
        ed_priv.public_key().public_bytes_raw() if ed_priv is not None else None
    )
    resolved_kid = (
        kid.strip() if kid else compute_key_id(alg, mldsa_pub_raw, ed_pub_raw)
    )
    return PQKeyPair(
        alg=alg,
        kid=resolved_kid,
        mldsa65_private_key=mldsa_priv,
        ed25519_private_key=ed_priv,
    )


def _is_production_env(environ: Mapping[str, str]) -> bool:
    app_env = (
        environ.get("APP_ENV")
        or environ.get("ENVIRONMENT")
        or environ.get("FASTAPI_ENV")
        or "development"
    )
    return app_env.strip().lower() in {"production", "prod"}


def _verify_keypair_matches_public(
    keypair: PQKeyPair, public_key: PQPublicKey
) -> None:
    derived = keypair.public_key
    if derived.alg != public_key.alg:
        raise KeyConfigurationError(
            f"Signing key algorithm ({derived.alg}) does not match "
            f"public key algorithm ({public_key.alg})."
        )
    if derived.mldsa65_raw_bytes() != public_key.mldsa65_raw_bytes():
        raise KeyConfigurationError(
            "Configured PQ public key (ML-DSA-65) does not match the signing key."
        )
    if derived.ed25519_raw_bytes() != public_key.ed25519_raw_bytes():
        raise KeyConfigurationError(
            "Configured PQ public key (Ed25519) does not match the signing key."
        )


def _with_kid_override(
    keypair: Optional[PQKeyPair],
    public_key: PQPublicKey,
    kid_override: Optional[str],
) -> Tuple[Optional[PQKeyPair], PQPublicKey]:
    if not kid_override:
        return keypair, public_key
    resolved_kid = kid_override.strip()
    new_pub = PQPublicKey(
        alg=public_key.alg,
        kid=resolved_kid,
        mldsa65_public_key=public_key.mldsa65_public_key,
        ed25519_public_key=public_key.ed25519_public_key,
    )
    new_kp = (
        PQKeyPair(
            alg=keypair.alg,
            kid=resolved_kid,
            mldsa65_private_key=keypair.mldsa65_private_key,
            ed25519_private_key=keypair.ed25519_private_key,
        )
        if keypair is not None
        else None
    )
    return new_kp, new_pub


def load_pq_keys_from_env(
    alg: str,
    environ: Optional[Mapping[str, str]] = None,
) -> Tuple[Optional[PQKeyPair], PQPublicKey]:
    """Load PQ signing and verification keys from environment variables.

    Supports either file paths (``PQ_SIGNING_KEY_PATH`` / ``PQ_PUBLIC_KEY_PATH``)
    or base64-encoded JSON bundles (``PQ_SIGNING_KEY_B64`` / ``PQ_PUBLIC_KEY_B64``).

    If neither is configured:
    - In production (``APP_ENV=production`` / ``ENVIRONMENT=production``), raises
      :class:`KeyConfigurationError`.
    - In development/test, generates an ephemeral keypair with a loud warning.
    """
    env = os.environ if environ is None else environ
    if alg not in PQ_ALGORITHMS:
        raise KeyConfigurationError(f"Unsupported PQ algorithm: {alg!r}")

    signing_b64 = (env.get("PQ_SIGNING_KEY_B64") or "").strip()
    signing_path = (env.get("PQ_SIGNING_KEY_PATH") or "").strip()
    public_b64 = (env.get("PQ_PUBLIC_KEY_B64") or "").strip()
    public_path = (env.get("PQ_PUBLIC_KEY_PATH") or "").strip()
    kid_override = (env.get("PQ_KEY_ID") or "").strip() or None

    keypair: Optional[PQKeyPair] = None
    public_key: Optional[PQPublicKey] = None

    if signing_b64:
        keypair = PQKeyPair.from_private_b64(signing_b64)
    elif signing_path:
        keypair = PQKeyPair.from_private_file(signing_path)

    if public_b64:
        public_key = PQPublicKey.from_b64(public_b64)
    elif public_path:
        public_key = PQPublicKey.from_file(public_path)

    if keypair is not None and keypair.alg != alg:
        raise KeyConfigurationError(
            f"Loaded signing key uses algorithm {keypair.alg!r}, "
            f"but AUTH_TOKEN_ALGORITHM is {alg!r}."
        )
    if public_key is not None and public_key.alg != alg:
        raise KeyConfigurationError(
            f"Loaded public key uses algorithm {public_key.alg!r}, "
            f"but AUTH_TOKEN_ALGORITHM is {alg!r}."
        )

    if keypair is not None and public_key is not None:
        _verify_keypair_matches_public(keypair, public_key)
        return _with_kid_override(keypair, public_key, kid_override)

    if keypair is not None:
        return _with_kid_override(keypair, keypair.public_key, kid_override)

    if public_key is not None:
        return _with_kid_override(None, public_key, kid_override)

    # No keys configured
    if _is_production_env(env):
        raise KeyConfigurationError(
            "Post-quantum signing keys are not configured for production. "
            "Generate a keypair with 'python -m app.security.keys generate' "
            "and set PQ_SIGNING_KEY_PATH or PQ_SIGNING_KEY_B64."
        )

    ephemeral = generate_keypair(alg=alg, kid=kid_override)
    msg = (
        f"No post-quantum signing key configured (PQ_SIGNING_KEY_PATH / "
        f"PQ_SIGNING_KEY_B64 unset). Generated an EPHEMERAL {alg} keypair "
        f"(kid={ephemeral.kid}) for development. All tokens will become invalid "
        f"when the process restarts. Generate persistent keys with: "
        f"python -m app.security.keys generate"
    )
    logger.warning(msg)
    warnings.warn(msg, UserWarning, stacklevel=2)
    return ephemeral, ephemeral.public_key


def _build_cli_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m app.security.keys",
        description=(
            "Generate post-quantum (EdDSA+ML-DSA-65 or ML-DSA-65) signing "
            "keypairs for Hatchback authentication."
        ),
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    gen = subparsers.add_parser(
        "generate", help="Generate a new post-quantum signing keypair."
    )
    gen.add_argument(
        "--alg",
        choices=list(PQ_ALGORITHMS),
        default=DEFAULT_ALGORITHM,
        help=f"Signature algorithm (default: {DEFAULT_ALGORITHM}).",
    )
    gen.add_argument(
        "--kid",
        default=None,
        help="Optional custom Key ID (default: deterministic SHA-256 fingerprint).",
    )
    gen.add_argument(
        "--format",
        choices=["files", "env"],
        default="files",
        help="Output as key files (default) or base64 .env variables.",
    )
    gen.add_argument(
        "--out-dir",
        default="keys",
        help="Output directory when --format=files (default: ./keys).",
    )
    gen.add_argument(
        "--private-file",
        default="pq_private.json",
        help="Private key filename (default: pq_private.json).",
    )
    gen.add_argument(
        "--public-file",
        default="pq_public.json",
        help="Public key filename (default: pq_public.json).",
    )
    gen.add_argument(
        "--force",
        action="store_true",
        help="Overwrite existing key files if they already exist.",
    )
    return parser


def main(argv: Optional[list[str]] = None) -> int:
    parser = _build_cli_parser()
    args = parser.parse_args(argv)

    if args.command == "generate":
        keypair = generate_keypair(alg=args.alg, kid=args.kid)
        if args.format == "env":
            print(f"AUTH_TOKEN_ALGORITHM={keypair.alg}")
            print(f"PQ_KEY_ID={keypair.kid}")
            print(f"PQ_SIGNING_KEY_B64={keypair.to_private_b64()}")
            print(f"PQ_PUBLIC_KEY_B64={keypair.public_key.to_b64()}")
            return 0

        out_dir = Path(args.out_dir)
        priv_path = out_dir / args.private_file
        pub_path = out_dir / args.public_file
        try:
            keypair.save(priv_path, pub_path, overwrite=args.force)
        except FileExistsError as exc:
            print(f"Error: {exc}", file=sys.stderr)
            return 1

        print(f"Generated {keypair.alg} keypair (kid={keypair.kid})")
        print(f"  Private key (mode 0600): {priv_path}")
        print(f"  Public key  (mode 0644): {pub_path}")
        print("\nAdd to your .env:")
        print(f"  AUTH_TOKEN_ALGORITHM={keypair.alg}")
        print(f"  PQ_SIGNING_KEY_PATH={priv_path}")
        print(f"  PQ_PUBLIC_KEY_PATH={pub_path}")
        print("\nIMPORTANT: Never commit the private key file to version control.")
        return 0

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
