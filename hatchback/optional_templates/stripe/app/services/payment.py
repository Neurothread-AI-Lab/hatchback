import asyncio
import logging
import os
from datetime import datetime, timezone
from urllib.parse import urlparse
from uuid import UUID

import stripe
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.payment import Payment
from app.models.subscription import Subscription
from app.repositories.payment import PaymentRepository
from app.repositories.plan import PlanRepository
from app.repositories.subscription import SubscriptionRepository

logger = logging.getLogger(__name__)

ALLOWED_CHECKOUT_MODES = {"payment", "subscription"}
DEFAULT_ALLOWED_REDIRECT_ORIGINS = (
    "http://localhost:3000",
    "http://localhost:5173",
    "http://localhost:8000",
)
INSECURE_WEBHOOK_SECRET_PLACEHOLDERS = {
    "whsec_your_webhook_secret",
    "whsec_placeholder",
    "whsec_changeme",
    "whsec_...",
    "your_webhook_secret",
    "changeme",
    "placeholder",
    "secret",
}


def _has_forbidden_url_chars(value: str) -> bool:
    return any(c.isspace() or ord(c) < 0x20 or ord(c) == 0x7F for c in value)


def _normalize_origin(raw: str) -> str | None:
    if not raw or not isinstance(raw, str):
        return None
    if raw != raw.strip() or _has_forbidden_url_chars(raw):
        return None
    if "*" in raw or "\\" in raw:
        return None
    parsed = urlparse(raw)
    if parsed.scheme.lower() not in ("http", "https") or not parsed.netloc:
        return None
    if "@" in parsed.netloc or parsed.username is not None or parsed.password is not None:
        return None
    return f"{parsed.scheme.lower()}://{parsed.netloc.lower()}"


def _get_allowed_redirect_origins() -> set[str]:
    configured_raw = os.getenv("STRIPE_ALLOWED_REDIRECT_ORIGINS")
    frontend_url = os.getenv("FRONTEND_URL")

    if configured_raw is not None and configured_raw.strip():
        origins: set[str] = set()
        for item in configured_raw.split(","):
            token = item.strip()
            if not token:
                continue
            if "*" in token:
                raise RuntimeError(
                    "Invalid Stripe redirect origin configuration: wildcard '*' is not permitted."
                )
            normalized = _normalize_origin(token)
            if normalized:
                origins.add(normalized)
        if not origins:
            raise RuntimeError(
                "Invalid Stripe redirect origin configuration: no valid origins configured."
            )
        return origins

    if frontend_url is not None and frontend_url.strip():
        token = frontend_url.strip()
        if "*" in token:
            raise RuntimeError(
                "Invalid Stripe redirect origin configuration: wildcard '*' is not permitted."
            )
        normalized = _normalize_origin(token)
        if not normalized:
            raise RuntimeError(
                "Invalid Stripe redirect origin configuration: invalid frontend URL."
            )
        return {normalized}

    return set(DEFAULT_ALLOWED_REDIRECT_ORIGINS)


def _validate_redirect_url(url: str, field_name: str, allowed_origins: set[str]) -> str:
    if not url or not isinstance(url, str):
        raise ValueError(f"{field_name} is required.")
    if url != url.strip() or _has_forbidden_url_chars(url):
        raise ValueError(
            f"Invalid {field_name}: leading/trailing whitespace and control characters are not permitted."
        )
    if "\\" in url:
        raise ValueError(f"Invalid {field_name}: backslashes are not permitted.")
    parsed = urlparse(url)
    if parsed.scheme.lower() not in ("http", "https") or not parsed.netloc:
        raise ValueError(f"Invalid {field_name}: must be an absolute http(s) URL.")
    if "@" in parsed.netloc or parsed.username is not None or parsed.password is not None:
        raise ValueError(f"Invalid {field_name}: embedded credentials are not permitted.")
    origin = f"{parsed.scheme.lower()}://{parsed.netloc.lower()}"
    if origin not in allowed_origins:
        raise ValueError(
            f"Invalid {field_name}: origin '{origin}' is not in the allowed redirect origins."
        )
    return url


def _validate_webhook_secret(secret: str | None) -> str:
    cleaned = (secret or "").strip()
    if not cleaned or cleaned.lower() in INSECURE_WEBHOOK_SECRET_PLACEHOLDERS:
        raise RuntimeError("Stripe webhook secret is not configured.")
    return cleaned


def _to_datetime(ts):
    if ts is None:
        return None
    try:
        return datetime.fromtimestamp(int(ts), tz=timezone.utc)
    except (TypeError, ValueError):
        return None


class PaymentService:
    """Stripe integration + persistence of plans, subscriptions and payments."""

    def __init__(self, db: AsyncSession):
        self.db = db
        self.api_key = (os.getenv("STRIPE_API_KEY") or "").strip() or None
        self.webhook_secret = (os.getenv("STRIPE_WEBHOOK_SECRET") or "").strip()

        if not self.api_key:
            logger.warning(
                "STRIPE_API_KEY not set. Stripe payment endpoints will fail until it is configured."
            )
        if not self.webhook_secret or self.webhook_secret.lower() in INSECURE_WEBHOOK_SECRET_PLACEHOLDERS:
            logger.warning(
                "STRIPE_WEBHOOK_SECRET not set or uses a placeholder. Webhook requests will fail until configured."
            )
        stripe.api_key = self.api_key

        self.plan_repo = PlanRepository(db)
        self.subscription_repo = SubscriptionRepository(db)
        self.payment_repo = PaymentRepository(db)

    # --------------------------------------------------------------- Read Queries

    async def list_active_plans(self):
        return await self.plan_repo.get_active()

    async def get_tenant_subscriptions(self, tenant_id: UUID):
        return await self.subscription_repo.get_by_tenant(tenant_id)

    async def get_tenant_payments(self, tenant_id: UUID):
        return await self.payment_repo.get_by_tenant(tenant_id)

    # ---------------------------------------------------------------- Stripe API

    async def create_checkout_session(
        self,
        price_id: str,
        success_url: str,
        cancel_url: str,
        quantity: int = 1,
        mode: str | None = None,
        customer_email: str | None = None,
        metadata: dict | None = None,
    ):
        if quantity < 1:
            raise ValueError("quantity must be at least 1.")

        plan = await self.plan_repo.get_by_stripe_price_id(price_id)
        if not plan or not plan.is_active:
            raise ValueError(f"Unknown or inactive price_id: '{price_id}'.")

        expected_mode = "subscription" if plan.interval else "payment"
        if mode is not None:
            if mode not in ALLOWED_CHECKOUT_MODES:
                raise ValueError(
                    f"Disallowed checkout mode: '{mode}'. Allowed modes: {sorted(ALLOWED_CHECKOUT_MODES)}."
                )
            if mode != expected_mode:
                raise ValueError(
                    f"Checkout mode '{mode}' does not match plan mode '{expected_mode}'."
                )

        allowed_origins = _get_allowed_redirect_origins()
        validated_success_url = _validate_redirect_url(
            success_url, "success_url", allowed_origins
        )
        validated_cancel_url = _validate_redirect_url(
            cancel_url, "cancel_url", allowed_origins
        )

        session_metadata = dict(metadata) if metadata else {}
        create_kwargs = {
            "mode": expected_mode,
            "line_items": [{"price": plan.stripe_price_id, "quantity": quantity}],
            "success_url": validated_success_url,
            "cancel_url": validated_cancel_url,
            "customer_email": customer_email,
            "metadata": session_metadata,
        }
        if expected_mode == "subscription":
            create_kwargs["subscription_data"] = {"metadata": dict(session_metadata)}
        elif expected_mode == "payment":
            create_kwargs["payment_intent_data"] = {"metadata": dict(session_metadata)}

        return await asyncio.to_thread(stripe.checkout.Session.create, **create_kwargs)

    async def create_customer(
        self, email: str, name: str | None = None, metadata: dict | None = None
    ):
        return await asyncio.to_thread(
            stripe.Customer.create, email=email, name=name, metadata=metadata or {}
        )

    async def construct_webhook_event(self, payload: bytes, signature: str):
        secret = _validate_webhook_secret(self.webhook_secret)
        return await asyncio.to_thread(
            stripe.Webhook.construct_event,
            payload=payload,
            sig_header=signature,
            secret=secret,
        )

    # --------------------------------------------------------------- Persistence

    async def handle_webhook_event(self, event) -> None:
        """Persist relevant state from a verified Stripe webhook event."""
        event_type = event["type"]
        data = event["data"]["object"]
        if not isinstance(data, dict) and callable(getattr(data, "to_dict", None)):
            data = data.to_dict()

        if event_type == "checkout.session.completed":
            await self._record_checkout_session(data)
        elif event_type in (
            "payment_intent.succeeded",
            "payment_intent.payment_failed",
            "payment_intent.canceled",
        ):
            await self._record_payment_intent(data)
        elif event_type in (
            "customer.subscription.created",
            "customer.subscription.updated",
            "customer.subscription.deleted",
        ):
            await self._record_subscription(data)
        else:
            logger.debug("Stripe event %s ignored (no persistence handler).", event_type)

    # -- internal helpers -----------------------------------------------------

    def _resolve_tenant_id(self, metadata: dict | None) -> UUID | None:
        if not metadata:
            return None
        tid = metadata.get("tenant_id")
        if not tid:
            return None
        try:
            return UUID(str(tid))
        except (ValueError, AttributeError):
            return None

    async def _apply_checkout_session_update(
        self,
        existing: Payment,
        session_id: str | None,
        payment_intent_id: str | None,
        session_obj: dict,
        normalized_status: str,
    ) -> None:
        existing.status = normalized_status
        if session_id and not existing.stripe_checkout_session_id:
            existing.stripe_checkout_session_id = session_id
        if payment_intent_id and not existing.stripe_payment_intent_id:
            existing.stripe_payment_intent_id = payment_intent_id
        if session_obj.get("customer") and not existing.stripe_customer_id:
            existing.stripe_customer_id = session_obj.get("customer")
        if session_obj.get("amount_total") and not existing.amount:
            existing.amount = session_obj.get("amount_total")
        try:
            await self.db.commit()
        except IntegrityError:
            await self.db.rollback()
            logger.warning(
                "IntegrityError updating payment for checkout session %s; treating as idempotent.",
                session_id,
            )

    async def _apply_payment_intent_update(self, existing: Payment, pi: dict) -> None:
        existing.status = pi.get("status", existing.status)
        existing.amount = pi.get("amount") or existing.amount
        existing.currency = (pi.get("currency") or existing.currency).lower()
        try:
            await self.db.commit()
        except IntegrityError:
            await self.db.rollback()
            logger.warning(
                "IntegrityError updating payment for payment_intent %s; treating as idempotent.",
                pi.get("id"),
            )

    async def _apply_subscription_update(
        self, existing: Subscription, sub: dict, plan
    ) -> None:
        existing.status = sub.get("status", existing.status)
        existing.current_period_start = _to_datetime(sub.get("current_period_start")) or existing.current_period_start
        existing.current_period_end = _to_datetime(sub.get("current_period_end")) or existing.current_period_end
        existing.canceled_at = _to_datetime(sub.get("canceled_at")) or existing.canceled_at
        if plan and not existing.plan_id:
            existing.plan_id = plan.id
        try:
            await self.db.commit()
        except IntegrityError:
            await self.db.rollback()
            logger.warning(
                "IntegrityError updating subscription %s; treating as idempotent.",
                sub.get("id"),
            )

    async def _record_checkout_session(self, session_obj):
        session_id = session_obj.get("id")
        payment_intent_id = session_obj.get("payment_intent")
        metadata = session_obj.get("metadata") or {}
        tenant_id = self._resolve_tenant_id(metadata)

        payment_status = session_obj.get("payment_status")
        normalized_status = "succeeded" if payment_status == "paid" else (payment_status or "pending")

        existing = (
            await self.payment_repo.get_by_stripe_checkout_session_id(session_id)
            if session_id
            else None
        )
        if existing is None and payment_intent_id:
            existing = await self.payment_repo.get_by_stripe_payment_intent_id(
                payment_intent_id
            )

        if existing:
            await self._apply_checkout_session_update(
                existing, session_id, payment_intent_id, session_obj, normalized_status
            )
            return

        if tenant_id is None:
            logger.warning(
                "checkout.session.completed received without tenant_id metadata (session=%s); skipping persist.",
                session_id,
            )
            return

        payment = Payment(
            tenant_id=tenant_id,
            stripe_checkout_session_id=session_id,
            stripe_payment_intent_id=payment_intent_id,
            stripe_customer_id=session_obj.get("customer"),
            amount=session_obj.get("amount_total") or 0,
            currency=(session_obj.get("currency") or "usd").lower(),
            status=normalized_status,
            description="Stripe Checkout Session",
        )
        try:
            await self.payment_repo.create(payment)
        except IntegrityError:
            await self.db.rollback()
            existing = (
                await self.payment_repo.get_by_stripe_checkout_session_id(session_id)
                if session_id
                else None
            )
            if existing is None and payment_intent_id:
                existing = await self.payment_repo.get_by_stripe_payment_intent_id(
                    payment_intent_id
                )
            if existing:
                await self._apply_checkout_session_update(
                    existing, session_id, payment_intent_id, session_obj, normalized_status
                )
            else:
                logger.warning(
                    "IntegrityError inserting checkout session %s with no existing row found; treating as idempotent.",
                    session_id,
                )

    async def _record_payment_intent(self, pi):
        pi_id = pi.get("id")
        metadata = pi.get("metadata") or {}
        tenant_id = self._resolve_tenant_id(metadata)

        existing = (
            await self.payment_repo.get_by_stripe_payment_intent_id(pi_id)
            if pi_id
            else None
        )
        if existing:
            await self._apply_payment_intent_update(existing, pi)
            return

        if tenant_id is None:
            logger.warning(
                "payment_intent %s received without tenant_id metadata; skipping persist.", pi_id
            )
            return

        payment = Payment(
            tenant_id=tenant_id,
            stripe_payment_intent_id=pi_id,
            stripe_customer_id=pi.get("customer"),
            amount=pi.get("amount") or 0,
            currency=(pi.get("currency") or "usd").lower(),
            status=pi.get("status", "pending"),
            description=pi.get("description"),
        )
        try:
            await self.payment_repo.create(payment)
        except IntegrityError:
            await self.db.rollback()
            existing = (
                await self.payment_repo.get_by_stripe_payment_intent_id(pi_id)
                if pi_id
                else None
            )
            if existing:
                await self._apply_payment_intent_update(existing, pi)
            else:
                logger.warning(
                    "IntegrityError inserting payment_intent %s with no existing row found; treating as idempotent.",
                    pi_id,
                )

    async def _record_subscription(self, sub):
        sub_id = sub.get("id")
        metadata = sub.get("metadata") or {}
        tenant_id = self._resolve_tenant_id(metadata)

        # Resolve plan via the price id of the first item.
        plan = None
        items = (sub.get("items") or {}).get("data") or []
        if items:
            price_id = (items[0].get("price") or {}).get("id")
            if price_id:
                plan = await self.plan_repo.get_by_stripe_price_id(price_id)

        existing = (
            await self.subscription_repo.get_by_stripe_subscription_id(sub_id)
            if sub_id
            else None
        )
        if existing:
            await self._apply_subscription_update(existing, sub, plan)
            return

        if tenant_id is None:
            logger.warning(
                "subscription %s received without tenant_id metadata; skipping persist.", sub_id
            )
            return

        subscription = Subscription(
            tenant_id=tenant_id,
            plan_id=plan.id if plan else None,
            stripe_subscription_id=sub_id,
            stripe_customer_id=sub.get("customer"),
            status=sub.get("status", "incomplete"),
            current_period_start=_to_datetime(sub.get("current_period_start")),
            current_period_end=_to_datetime(sub.get("current_period_end")),
            canceled_at=_to_datetime(sub.get("canceled_at")),
        )
        try:
            await self.subscription_repo.create(subscription)
        except IntegrityError:
            await self.db.rollback()
            existing = (
                await self.subscription_repo.get_by_stripe_subscription_id(sub_id)
                if sub_id
                else None
            )
            if existing:
                await self._apply_subscription_update(existing, sub, plan)
            else:
                logger.warning(
                    "IntegrityError inserting subscription %s with no existing row found; treating as idempotent.",
                    sub_id,
                )
