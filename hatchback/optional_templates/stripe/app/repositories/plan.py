from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.plan import Plan
from app.repositories.base import BaseRepository


class PlanRepository(BaseRepository):
    def __init__(self, db: AsyncSession):
        super().__init__(db, Plan)

    async def get_by_stripe_price_id(self, stripe_price_id: str):
        result = await self.db.execute(
            select(self.model).where(self.model.stripe_price_id == stripe_price_id)
        )
        return result.scalars().first()

    async def get_active(self, order_by=None, descending: bool = True):
        stmt = select(self.model).where(self.model.is_active.is_(True))
        stmt = self._apply_ordering(stmt, order_by=order_by, descending=descending)
        result = await self.db.execute(stmt)
        return list(result.scalars().all())
