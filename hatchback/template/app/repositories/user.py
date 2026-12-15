from uuid import UUID

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.models.user import User
from app.repositories.base import BaseRepository


class UserRepository(BaseRepository):
    def __init__(self, db: AsyncSession):
        super().__init__(db, User)

    async def get_by_username(self, username: str):
        result = await self.db.execute(
            select(self.model).where(self.model.username == username)
        )
        return result.scalars().first()

    async def get_by_username_and_tenant(self, username: str, tenant_id: UUID):
        result = await self.db.execute(
            select(self.model).where(
                self.model.username == username,
                self.model.tenant_id == tenant_id,
            )
        )
        return result.scalars().first()

    async def get_by_email(self, email: str):
        result = await self.db.execute(
            select(self.model).where(self.model.email == email)
        )
        return result.scalars().first()

    async def get_by_email_and_tenant(self, email: str, tenant_id: UUID):
        result = await self.db.execute(
            select(self.model).where(
                self.model.email == email,
                self.model.tenant_id == tenant_id,
            )
        )
        return result.scalars().first()

    async def get_by_username_or_email_and_tenant(
        self, username: str, email: str, tenant_id: UUID
    ):
        result = await self.db.execute(
            select(self.model).where(
                or_(self.model.username == username, self.model.email == email),
                self.model.tenant_id == tenant_id,
            )
        )
        return result.scalars().first()

    async def get_by_id_and_tenant(self, user_id: UUID, tenant_id: UUID):
        result = await self.db.execute(
            select(self.model)
            .options(selectinload(self.model.tenant))
            .where(
                self.model.id == user_id,
                self.model.tenant_id == tenant_id,
            )
        )
        return result.scalars().first()

    async def get_all_by_tenant(
        self,
        tenant_id: UUID,
        skip: int = 0,
        limit: int = 100,
        order_by=None,
        descending: bool = True,
    ):
        stmt = select(self.model).where(self.model.tenant_id == tenant_id)
        stmt = self._apply_ordering(stmt, order_by=order_by, descending=descending)
        result = await self.db.execute(stmt.offset(skip).limit(limit))
        return list(result.scalars().all())
