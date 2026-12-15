import asyncio
from typing import Optional
from uuid import UUID

import bcrypt
from fastapi import HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.user import User
from app.repositories.user import UserRepository


def _hash_password_sync(password: str) -> str:
    return bcrypt.hashpw(password.encode("utf-8"), bcrypt.gensalt()).decode("utf-8")


class UserService:
    def __init__(self, db: AsyncSession):
        self.db = db
        self.repo = UserRepository(db)

    async def get_user_by_id(self, user_id: UUID):
        return await self.repo.get_by_id(user_id)

    async def get_user_by_id_and_tenant(self, user_id: UUID, tenant_id: UUID):
        return await self.repo.get_by_id_and_tenant(user_id, tenant_id)

    async def get_user_by_username_and_tenant(self, username: str, tenant_id: UUID):
        return await self.repo.get_by_username_and_tenant(username, tenant_id)

    async def get_user_by_email_and_tenant(self, email: str, tenant_id: UUID):
        return await self.repo.get_by_email_and_tenant(email, tenant_id)

    async def get_users_by_tenant(
        self, tenant_id: UUID, skip: int = 0, limit: int = 100
    ):
        return await self.repo.get_all_by_tenant(tenant_id, skip, limit)

    async def create_user(
        self,
        username: str,
        email: str,
        password: str,
        tenant,
        name: Optional[str] = None,
        surname: Optional[str] = None,
        role: str = "client",
    ):
        # Check if username/email exists within this tenant
        existing_user = await self.repo.get_by_username_or_email_and_tenant(
            username, email, tenant.id
        )
        if existing_user:
            raise HTTPException(
                status_code=400, detail="error.username_or_email_already_in_use"
            )

        hashed = await asyncio.to_thread(_hash_password_sync, password)
        new_user = User(
            username=username,
            email=email,
            hashed_password=hashed,
            tenant_id=tenant.id,
            name=name,
            surname=surname,
            role=role,
        )
        return await self.repo.create(new_user)

    async def update_user(self, user: User, update_data: dict):
        if "password" in update_data and update_data["password"]:
            hashed = await asyncio.to_thread(
                _hash_password_sync, update_data["password"]
            )
            update_data["hashed_password"] = hashed
            del update_data["password"]

        # Prevent changing critical fields if passed by accident, though schema should handle it
        if "tenant_id" in update_data:
            del update_data["tenant_id"]

        return await self.repo.update(user.id, update_data)
