import logging
from typing import Optional

import stripe
from fastapi import APIRouter, Depends, Header, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.config.database import get_db
from app.dependencies import get_current_active_user
from app.models.user import User
from app.repositories.payment import PaymentRepository
from app.repositories.plan import PlanRepository
from app.repositories.subscription import SubscriptionRepository
from app.services.payment import PaymentService

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/payments", tags=["Payments"])


def get_payment_service(db: AsyncSession = Depends(get_db)) -> PaymentService:
    return PaymentService(db)


class CheckoutSessionRequest(BaseModel):
    price_id: str
    success_url: str
    cancel_url: str
    quantity: int = Field(default=1, ge=1)
    mode: Optional[str] = None


@router.get("/plans")
async def list_plans(db: AsyncSession = Depends(get_db)):
    return await PlanRepository(db).get_active()


@router.get("/subscriptions/me")
async def my_subscriptions(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    return await SubscriptionRepository(db).get_by_tenant(current_user.tenant_id)


@router.get("/me")
async def my_payments(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    return await PaymentRepository(db).get_by_tenant(current_user.tenant_id)


@router.post("/checkout-session")
async def create_checkout_session(
    payload: CheckoutSessionRequest,
    payment_service: PaymentService = Depends(get_payment_service),
    current_user: User = Depends(get_current_active_user),
):
    try:
        session = await payment_service.create_checkout_session(
            price_id=payload.price_id,
            success_url=payload.success_url,
            cancel_url=payload.cancel_url,
            quantity=payload.quantity,
            mode=payload.mode,
            customer_email=current_user.email,
            # IMPORTANT: tenant_id/user_id are propagated so the webhook can
            # link the resulting Stripe objects back to the right rows.
            metadata={
                "tenant_id": str(current_user.tenant_id),
                "user_id": str(current_user.id),
            },
        )
        return {"id": session.id, "url": session.url}
    except ValueError:
        logger.warning("Invalid checkout session request", exc_info=True)
        raise HTTPException(status_code=400, detail="Invalid checkout session request")
    except RuntimeError:
        logger.exception("Stripe checkout session handler is misconfigured")
        raise HTTPException(status_code=500, detail="Payment service misconfigured")
    except Exception:
        logger.exception("Failed to create Stripe checkout session")
        raise HTTPException(status_code=502, detail="Failed to create checkout session")


@router.post("/webhook")
async def stripe_webhook(
    request: Request,
    stripe_signature: Optional[str] = Header(None, alias="stripe-signature"),
    payment_service: PaymentService = Depends(get_payment_service),
):
    if not stripe_signature or not stripe_signature.strip():
        raise HTTPException(status_code=400, detail="Missing Stripe signature")

    payload = await request.body()
    try:
        event = payment_service.construct_webhook_event(payload, stripe_signature)
    except stripe.SignatureVerificationError:
        logger.warning("Invalid Stripe webhook signature")
        raise HTTPException(status_code=400, detail="Invalid signature")
    except ValueError:
        logger.warning("Invalid Stripe webhook payload")
        raise HTTPException(status_code=400, detail="Invalid payload")
    except RuntimeError:
        logger.exception("Stripe webhook handler is not configured")
        raise HTTPException(status_code=500, detail="Webhook handler misconfigured")
    except Exception:
        logger.exception("Unexpected error verifying Stripe webhook")
        raise HTTPException(status_code=500, detail="Internal webhook processing error")

    logger.info("Received Stripe event: %s", event["type"])
    try:
        await payment_service.handle_webhook_event(event)
    except Exception:
        await payment_service.db.rollback()
        logger.exception("Failed to persist Stripe event %s", event["type"])
        raise HTTPException(status_code=500, detail="Failed to process webhook event")

    return {"received": True}
