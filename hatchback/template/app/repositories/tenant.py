from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.tenant import Tenant
from app.repositories.base import BaseRepository


class TenantRepository(BaseRepository):
    def __init__(self, db: AsyncSession):
        super().__init__(db, Tenant)

    async def get_all(
        self,
        skip: int = 0,
        limit: int = 100,
        order_by=None,
        descending: bool = True,
    ):
        stmt = select(self.model)
        if order_by is not None:
            col = self._resolve_order_by_column(order_by)
            stmt = stmt.order_by(
                col.desc() if descending else col.asc(),
                self.model.id.asc(),
            )
        else:
            stmt = stmt.order_by(self.model.created_at.asc(), self.model.id.asc())
        result = await self.db.execute(stmt.offset(skip).limit(limit))
        return list(result.scalars().all())

    async def get_by_subdomain(self, subdomain: str):
        result = await self.db.execute(
            select(self.model).where(self.model.subdomain == subdomain)
        )
        return result.scalars().first()

    async def get_by_name(self, name: str):
        result = await self.db.execute(
            select(self.model).where(self.model.name == name)
        )
        return result.scalars().first()
