from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.payment import Payment
from app.repositories.base import BaseRepository


class PaymentRepository(BaseRepository):
    def __init__(self, db: AsyncSession):
        super().__init__(db, Payment)

    async def get_by_stripe_payment_intent_id(self, stripe_payment_intent_id: str):
        if not stripe_payment_intent_id:
            return None
        result = await self.db.execute(
            select(self.model).where(
                self.model.stripe_payment_intent_id == stripe_payment_intent_id
            )
        )
        return result.scalars().first()

    async def get_by_stripe_checkout_session_id(
        self, stripe_checkout_session_id: str
    ):
        if not stripe_checkout_session_id:
            return None
        result = await self.db.execute(
            select(self.model).where(
                self.model.stripe_checkout_session_id == stripe_checkout_session_id
            )
        )
        return result.scalars().first()

    async def get_by_tenant(
        self, tenant_id: UUID, order_by=None, descending: bool = True
    ):
        stmt = select(self.model).where(self.model.tenant_id == tenant_id)
        stmt = self._apply_ordering(
            stmt,
            order_by=order_by,
            descending=descending,
            default_order=(self.model.created_at.desc(),),
        )
        result = await self.db.execute(stmt)
        return list(result.scalars().all())
