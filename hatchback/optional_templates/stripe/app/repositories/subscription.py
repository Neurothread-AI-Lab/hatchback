from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.subscription import Subscription
from app.repositories.base import BaseRepository


class SubscriptionRepository(BaseRepository):
    def __init__(self, db: AsyncSession):
        super().__init__(db, Subscription)

    async def get_by_stripe_subscription_id(self, stripe_subscription_id: str):
        if not stripe_subscription_id:
            return None
        result = await self.db.execute(
            select(self.model).where(
                self.model.stripe_subscription_id == stripe_subscription_id
            )
        )
        return result.scalars().first()

    async def get_by_tenant(
        self, tenant_id: UUID, order_by=None, descending: bool = True
    ):
        stmt = select(self.model).where(self.model.tenant_id == tenant_id)
        stmt = self._apply_ordering(stmt, order_by=order_by, descending=descending)
        result = await self.db.execute(stmt)
        return list(result.scalars().all())

    async def get_active_for_tenant(self, tenant_id: UUID):
        result = await self.db.execute(
            select(self.model).where(
                self.model.tenant_id == tenant_id,
                self.model.status.in_(["active", "trialing"]),
            )
        )
        return result.scalars().first()
