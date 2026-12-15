"""Authentication service: password verification and post-quantum token flows.

Password hashing intentionally remains **bcrypt** (Blowfish-based Eksblowfish,
a symmetric/hash-based key-stretching primitive). Shor's quantum algorithm
breaks asymmetric factoring and discrete-logarithm schemes (RSA, ECDSA,
Ed25519 alone) but does NOT break symmetric password hashing; Grover's
algorithm provides at most a quadratic speedup on offline brute force, which
is mitigated by bcrypt's work factor and strong password entropy.

Access and password-reset tokens are signed using post-quantum hybrid
``EdDSA+ML-DSA-65`` signatures by default (see ``app/security/tokens.py``).
"""

import asyncio
from datetime import timedelta
from os import environ as env
from typing import Any, Dict, Optional
from uuid import UUID

import bcrypt
from fastapi import HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from app.security.tokens import (
    DEFAULT_ACCESS_TOKEN_EXPIRE_MINUTES,
    DEFAULT_RESET_TOKEN_EXPIRE_MINUTES,
    TOKEN_TYPE_ACCESS,
    TOKEN_TYPE_RESET_PASSWORD,
    TokenInvalidError,
    TokenManager,
    get_token_manager,
)
from app.services.notification import NotificationService
from app.services.user import UserService

# Valid 60-character $2b$12$ bcrypt hash (matching bcrypt.gensalt() cost 12)
# used to equalize timing when authenticating a non-existent username/email.
DUMMY_BCRYPT_HASH = (
    "$2b$12$QGhhNaiOPwEnDLQruNQ3SOHe65K19u/33P82bnqR0zvPZ04IAgDZe"
)


def _access_token_expire_minutes() -> int:
    return int(
        env.get("ACCESS_TOKEN_EXPIRE_MINUTES", DEFAULT_ACCESS_TOKEN_EXPIRE_MINUTES)
    )


def _reset_token_expire_minutes() -> int:
    return int(
        env.get("RESET_TOKEN_EXPIRE_MINUTES", DEFAULT_RESET_TOKEN_EXPIRE_MINUTES)
    )


class AuthService:
    def __init__(self, db: AsyncSession, token_manager: Optional[TokenManager] = None):
        self.user_service = UserService(db)
        self.notification_service = NotificationService()
        self._injected_token_manager = token_manager

    @property
    def token_manager(self) -> TokenManager:
        if self._injected_token_manager is not None:
            return self._injected_token_manager
        return get_token_manager()

    def verify_password(self, plain_password: str, hashed_password: str) -> bool:
        try:
            return bcrypt.checkpw(
                plain_password.encode("utf-8"), hashed_password.encode("utf-8")
            )
        except ValueError:
            return False

    async def authenticate_user(
        self, username: str, password: str, tenant_id: UUID
    ) -> Optional[Dict[str, Any]]:
        # Look for user within the specific tenant
        user = await self.user_service.get_user_by_username_and_tenant(
            username, tenant_id
        )
        if not user:
            # Check if username is email
            user = await self.user_service.get_user_by_email_and_tenant(
                username, tenant_id
            )

        # Timing attack mitigation: always run bcrypt verification even when
        # the user does not exist, using a valid 60-char cost-12 bcrypt hash.
        if not user:
            await asyncio.to_thread(self.verify_password, password, DUMMY_BCRYPT_HASH)
            return None

        if not await asyncio.to_thread(
            self.verify_password, password, user.hashed_password
        ):
            return None

        return {
            "id": str(user.id),
            "tenant_id": str(user.tenant_id),
            "username": user.username,
            "email": user.email,
            "name": user.name,
            "surname": user.surname,
            "role": user.role,
        }

    def create_access_token(
        self, data: dict, expires_delta: Optional[timedelta] = None
    ) -> str:
        delta = (
            expires_delta
            if expires_delta is not None
            else timedelta(minutes=_access_token_expire_minutes())
        )
        return self.token_manager.create_token(
            data,
            token_type=TOKEN_TYPE_ACCESS,
            expires_delta=delta,
        )

    def create_password_reset_token(
        self, user_id: UUID, expires_delta: Optional[timedelta] = None
    ) -> str:
        delta = (
            expires_delta
            if expires_delta is not None
            else timedelta(minutes=_reset_token_expire_minutes())
        )
        return self.token_manager.create_token(
            {"sub": str(user_id)},
            token_type=TOKEN_TYPE_RESET_PASSWORD,
            expires_delta=delta,
        )

    def decode_access_token(self, token: str) -> Optional[dict]:
        token_manager = self.token_manager
        try:
            return token_manager.verify_token(
                token, expected_type=TOKEN_TYPE_ACCESS
            )
        except TokenInvalidError:
            return None

    def decode_password_reset_token(self, token: str) -> Optional[dict]:
        token_manager = self.token_manager
        try:
            return token_manager.verify_token(
                token, expected_type=TOKEN_TYPE_RESET_PASSWORD
            )
        except TokenInvalidError:
            return None

    async def forgot_password(self, email: str, tenant_id: UUID):
        user = await self.user_service.get_user_by_email_and_tenant(email, tenant_id)
        if not user:
            # Return silently to avoid email enumeration
            return

        reset_token = self.create_password_reset_token(user.id)
        await asyncio.to_thread(
            self.notification_service.send_password_recovery_email,
            user.email,
            reset_token,
        )

    async def reset_password(self, token: str, new_password: str):
        payload = self.decode_password_reset_token(token)
        if not payload:
            raise HTTPException(
                status_code=400, detail="error.invalid_or_expired_token"
            )

        user_id = payload.get("sub")
        if not user_id:
            raise HTTPException(
                status_code=400, detail="error.invalid_or_expired_token"
            )
        try:
            parsed_user_id = UUID(str(user_id))
        except ValueError as exc:
            raise HTTPException(
                status_code=400, detail="error.invalid_or_expired_token"
            ) from exc

        user = await self.user_service.get_user_by_id(parsed_user_id)
        if not user:
            raise HTTPException(status_code=400, detail="error.user_not_found")

        await self.user_service.update_user(user, {"password": new_password})

    async def change_password(
        self, user_id: UUID, current_password: str, new_password: str
    ):
        user = await self.user_service.get_user_by_id(user_id)
        if not user:
            raise HTTPException(status_code=404, detail="error.user_not_found")

        if not await asyncio.to_thread(
            self.verify_password, current_password, user.hashed_password
        ):
            raise HTTPException(
                status_code=400, detail="error.invalid_current_password"
            )

        await self.user_service.update_user(user, {"password": new_password})
