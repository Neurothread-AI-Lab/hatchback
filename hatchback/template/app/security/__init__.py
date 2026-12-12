"""Security primitives for Hatchback authentication.

Uses lazy attribute resolution (PEP 562) so running
``python -m app.security.keys generate`` does not trigger a runpy
``RuntimeWarning`` from pre-importing ``app.security.keys``.
"""

from __future__ import annotations

import importlib
from typing import Any

_KEYS_EXPORTS = frozenset(
    {
        "ALG_HS256",
        "ALG_HYBRID_ED25519_MLDSA65",
        "ALG_MLDSA65",
        "DEFAULT_ALGORITHM",
        "PQ_ALGORITHMS",
        "SUPPORTED_ALGORITHMS",
        "KeyConfigurationError",
        "PQKeyPair",
        "PQPublicKey",
        "generate_keypair",
        "is_dev_or_test_env",
        "load_pq_keys_from_env",
        "load_pq_verify_keys_from_env",
    }
)

_TOKENS_EXPORTS = frozenset(
    {
        "TOKEN_TYPE_ACCESS",
        "TOKEN_TYPE_RESET_PASSWORD",
        "TokenConfigurationError",
        "TokenError",
        "TokenExpiredError",
        "TokenInvalidError",
        "TokenManager",
        "get_token_manager",
        "reset_token_manager_cache",
    }
)

__all__ = sorted(_KEYS_EXPORTS | _TOKENS_EXPORTS)


def __getattr__(name: str) -> Any:
    if name in _KEYS_EXPORTS:
        module = importlib.import_module("app.security.keys")
        return getattr(module, name)
    if name in _TOKENS_EXPORTS:
        module = importlib.import_module("app.security.tokens")
        return getattr(module, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
