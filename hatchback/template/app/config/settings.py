import os
from typing import List

from dotenv import load_dotenv

load_dotenv()

DEFAULT_CORS_ORIGINS = [
    "http://localhost:3000",
    "http://localhost:5173",
    "http://localhost:8000",
]


def get_secret_key() -> str:
    """Return SECRET_KEY from environment or fail fast with a clear error."""
    secret_key = (os.getenv("SECRET_KEY") or "").strip()
    if not secret_key:
        raise RuntimeError(
            "SECRET_KEY environment variable is required and must not be empty. "
            "Set SECRET_KEY in your environment or .env file "
            "(e.g. python -c \"import secrets; print(secrets.token_urlsafe(32))\")."
        )
    return secret_key


def get_cors_origins() -> List[str]:
    """Return allowed CORS origins from CORS_ORIGINS (comma-separated).

    Falls back to safe local development defaults. Never allows wildcard '*'
    because allow_credentials=True is enabled.
    """
    raw = os.getenv("CORS_ORIGINS")
    if raw is None or not raw.strip():
        return list(DEFAULT_CORS_ORIGINS)

    origins = [origin.strip() for origin in raw.split(",") if origin.strip()]
    if "*" in origins:
        raise ValueError(
            "CORS_ORIGINS must not contain '*' when allow_credentials=True. "
            "Specify explicit origins separated by commas."
        )
    if not origins:
        return list(DEFAULT_CORS_ORIGINS)
    return origins
