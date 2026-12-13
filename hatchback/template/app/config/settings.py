import os
from typing import List, Mapping, Optional
from urllib.parse import urlparse

from dotenv import load_dotenv

load_dotenv()

DEFAULT_CORS_ORIGINS = [
    "http://localhost:3000",
    "http://localhost:5173",
    "http://localhost:8000",
]

MIN_SECRET_KEY_LENGTH = 32
ALLOWED_JWT_ALGORITHMS = {"HS256", "HS384", "HS512"}
INSECURE_SECRET_KEY_PLACEHOLDERS = {
    "<generate-with-secrets-token-urlsafe>",
    "your_secret_key",
    "your-secret-key",
    "your_secret_key_here",
    "your-secret-key-here",
    "changeme",
    "change_me",
    "change-me",
    "changeme_in_production",
    "change_me_in_production",
    "change-me-in-production",
    "secret",
    "secret_key",
    "secret-key",
    "supersecret",
    "super-secret-key",
    "super_secret_key",
    "default",
    "placeholder",
    "replace_me",
    "replace-me",
    "replace_with_a_real_secret_key_here",
    "change_this_to_a_strong_secret_key_in_production",
}


def validate_secret_key(secret_key: Optional[str]) -> str:
    """Validate SECRET_KEY strength and reject empty or placeholder values."""
    if not isinstance(secret_key, str) or not secret_key.strip():
        raise RuntimeError(
            "SECRET_KEY environment variable is required and must not be empty. "
            "Set SECRET_KEY in your environment or .env file "
            "(e.g. python -c \"import secrets; print(secrets.token_urlsafe(32))\")."
        )
    cleaned = secret_key.strip()
    if cleaned.lower() in INSECURE_SECRET_KEY_PLACEHOLDERS or (
        cleaned.startswith("<") and cleaned.endswith(">")
    ):
        raise RuntimeError(
            "SECRET_KEY must not be a placeholder value. "
            "Generate a strong random secret "
            "(e.g. python -c \"import secrets; print(secrets.token_urlsafe(32))\")."
        )
    if len(cleaned) < MIN_SECRET_KEY_LENGTH:
        raise RuntimeError(
            f"SECRET_KEY must be at least {MIN_SECRET_KEY_LENGTH} characters long. "
            "Generate a strong random secret "
            "(e.g. python -c \"import secrets; print(secrets.token_urlsafe(32))\")."
        )
    return cleaned


def get_secret_key(environ: Optional[Mapping[str, str]] = None) -> str:
    """Return SECRET_KEY from environment or fail fast with a clear error."""
    env = os.environ if environ is None else environ
    return validate_secret_key(env.get("SECRET_KEY"))


def get_jwt_algorithm() -> str:
    """Return the validated JWT signing algorithm."""
    raw = os.getenv("ALGORITHM")
    if raw is None:
        return "HS256"
    algorithm = raw.strip()
    if algorithm not in ALLOWED_JWT_ALGORITHMS:
        raise RuntimeError(
            f"Unsupported ALGORITHM '{algorithm}'. "
            f"Allowed algorithms: {sorted(ALLOWED_JWT_ALGORITHMS)}."
        )
    return algorithm


def get_cors_origins() -> List[str]:
    """Return allowed CORS origins from CORS_ORIGINS (comma-separated).

    Unset CORS_ORIGINS (None) falls back to local development defaults.
    Explicit empty CORS_ORIGINS="" disables cross-origin access (returns []).
    Never allows wildcard '*', 'null', invalid schemes, or embedded credentials.
    """
    raw = os.getenv("CORS_ORIGINS")
    if raw is None:
        return list(DEFAULT_CORS_ORIGINS)
    if not raw.strip():
        return []

    origins: List[str] = []
    for item in raw.split(","):
        candidate = item.strip()
        if not candidate:
            continue
        if "*" in candidate:
            raise ValueError(
                "CORS_ORIGINS must not contain '*' when allow_credentials=True. "
                "Specify explicit origins separated by commas."
            )
        normalized = candidate.rstrip("/")
        if not normalized or normalized.lower() == "null" or "*" in normalized:
            raise ValueError(
                "CORS_ORIGINS contains a disallowed origin. "
                "Specify explicit http(s) origins separated by commas."
            )
        if "\\" in normalized or any(
            c.isspace() or ord(c) < 0x20 or ord(c) == 0x7F for c in normalized
        ):
            raise ValueError(
                f"Invalid origin in CORS_ORIGINS: '{candidate}'."
            )
        parsed = urlparse(normalized)
        if (
            parsed.scheme.lower() not in ("http", "https")
            or not parsed.netloc
            or "@" in parsed.netloc
            or parsed.path
            or parsed.params
            or parsed.query
            or parsed.fragment
        ):
            raise ValueError(
                f"Invalid origin in CORS_ORIGINS: '{candidate}'. "
                "Each origin must be an explicit http(s) scheme and host."
            )
        origins.append(f"{parsed.scheme.lower()}://{parsed.netloc.lower()}")
    return origins
