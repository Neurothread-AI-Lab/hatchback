import logging
import os
from datetime import datetime, timezone
from urllib.parse import urlparse
from uuid import UUID

import stripe
from sqlalchemy.orm import Session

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


def _normalize_origin(raw: str) -> str | None:
    value = raw.strip()
    if not value or value == "*" or "\\" in value:
        return None
    parsed = urlparse(value)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        return None
    if parsed.username or parsed.password:
        return None
    return f"{parsed.scheme.lower()}://{parsed.netloc.lower()}"


def _get_allowed_redirect_origins() -> set[str]:
    origins: set[str] = set()
    configured_raw = os.getenv("STRIPE_ALLOWED_REDIRECT_ORIGINS", "")
    frontend_url = os.getenv("FRONTEND_URL", "")

    if configured_raw.strip():
        for item in configured_raw.split(","):
            if item.strip() == "*":
                raise ValueError(
                    "STRIPE_ALLOWED_REDIRECT_ORIGINS must not contain '*'."
                )
            normalized = _normalize_origin(item)
            if normalized:
                origins.add(normalized)

    if frontend_url.strip():
        normalized = _normalize_origin(frontend_url)
        if normalized:
            origins.add(normalized)

    if not origins:
        origins.update(DEFAULT_ALLOWED_REDIRECT_ORIGINS)

    return origins


def _validate_redirect_url(url: str, field_name: str, allowed_origins: set[str]) -> str:
    if not url or not isinstance(url, str):
        raise ValueError(f"{field_name} is required.")
    if "\\" in url:
        raise ValueError(f"Invalid {field_name}: backslashes are not permitted.")
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise ValueError(f"Invalid {field_name}: must be an absolute http(s) URL.")
    if parsed.username or parsed.password:
        raise ValueError(f"Invalid {field_name}: embedded credentials are not permitted.")
    origin = f"{parsed.scheme.lower()}://{parsed.netloc.lower()}"
    if origin not in allowed_origins:
        raise ValueError(
            f"Invalid {field_name}: origin '{origin}' is not in the allowed redirect origins."
        )
    return url


def _to_datetime(ts):
    if ts is None:
        return None
    try:
        return datetime.fromtimestamp(int(ts), tz=timezone.utc)
    except (TypeError, ValueError):
        return None


class PaymentService:
    """Stripe integration + persistence of plans, subscriptions and payments."""

    def __init__(self, db: Session):
        self.db = db
        self.api_key = os.getenv("STRIPE_API_KEY")
        self.webhook_secret = os.getenv("STRIPE_WEBHOOK_SECRET")

        if not self.api_key:
            logger.warning(
                "STRIPE_API_KEY not set. Stripe payment endpoints will fail until it is configured."
            )
        stripe.api_key = self.api_key

        self.plan_repo = PlanRepository(db)
        self.subscription_repo = SubscriptionRepository(db)
        self.payment_repo = PaymentRepository(db)

    # ---------------------------------------------------------------- Stripe API

    def create_checkout_session(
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

        plan = self.plan_repo.get_by_stripe_price_id(price_id)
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

        return stripe.checkout.Session.create(
            mode=expected_mode,
            line_items=[{"price": plan.stripe_price_id, "quantity": quantity}],
            success_url=validated_success_url,
            cancel_url=validated_cancel_url,
            customer_email=customer_email,
            metadata=metadata or {},
        )

    def create_customer(self, email: str, name: str | None = None, metadata: dict | None = None):
        return stripe.Customer.create(email=email, name=name, metadata=metadata or {})

    def construct_webhook_event(self, payload: bytes, signature: str):
        if not self.webhook_secret:
            raise RuntimeError("STRIPE_WEBHOOK_SECRET is not configured.")
        return stripe.Webhook.construct_event(
            payload=payload,
            sig_header=signature,
            secret=self.webhook_secret,
        )

    # --------------------------------------------------------------- Persistence

    def handle_webhook_event(self, event) -> None:
        """Persist relevant state from a verified Stripe webhook event."""
        event_type = event["type"]
        data = event["data"]["object"]

        if event_type == "checkout.session.completed":
            self._record_checkout_session(data)
        elif event_type in (
            "payment_intent.succeeded",
            "payment_intent.payment_failed",
            "payment_intent.canceled",
        ):
            self._record_payment_intent(data)
        elif event_type in (
            "customer.subscription.created",
            "customer.subscription.updated",
            "customer.subscription.deleted",
        ):
            self._record_subscription(data)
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

    def _record_checkout_session(self, session_obj):
        session_id = session_obj.get("id")
        payment_intent_id = session_obj.get("payment_intent")
        metadata = session_obj.get("metadata") or {}
        tenant_id = self._resolve_tenant_id(metadata)
        if tenant_id is None:
            logger.warning(
                "checkout.session.completed received without tenant_id metadata (session=%s); skipping persist.",
                session_id,
            )
            return

        existing = self.payment_repo.get_by_stripe_checkout_session_id(session_id)
        payment_status = session_obj.get("payment_status")
        normalized_status = "succeeded" if payment_status == "paid" else (payment_status or "pending")

        if existing:
            existing.status = normalized_status
            if payment_intent_id and not existing.stripe_payment_intent_id:
                existing.stripe_payment_intent_id = payment_intent_id
            self.db.commit()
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
        self.payment_repo.create(payment)

    def _record_payment_intent(self, pi):
        pi_id = pi.get("id")
        metadata = pi.get("metadata") or {}
        tenant_id = self._resolve_tenant_id(metadata)

        existing = self.payment_repo.get_by_stripe_payment_intent_id(pi_id)
        if existing:
            existing.status = pi.get("status", existing.status)
            existing.amount = pi.get("amount") or existing.amount
            existing.currency = (pi.get("currency") or existing.currency).lower()
            self.db.commit()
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
        self.payment_repo.create(payment)

    def _record_subscription(self, sub):
        sub_id = sub.get("id")
        metadata = sub.get("metadata") or {}
        tenant_id = self._resolve_tenant_id(metadata)

        # Resolve plan via the price id of the first item.
        plan = None
        items = (sub.get("items") or {}).get("data") or []
        if items:
            price_id = (items[0].get("price") or {}).get("id")
            if price_id:
                plan = self.plan_repo.get_by_stripe_price_id(price_id)

        existing = self.subscription_repo.get_by_stripe_subscription_id(sub_id)
        if existing:
            existing.status = sub.get("status", existing.status)
            existing.current_period_start = _to_datetime(sub.get("current_period_start")) or existing.current_period_start
            existing.current_period_end = _to_datetime(sub.get("current_period_end")) or existing.current_period_end
            existing.canceled_at = _to_datetime(sub.get("canceled_at")) or existing.canceled_at
            if plan and not existing.plan_id:
                existing.plan_id = plan.id
            self.db.commit()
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
        self.subscription_repo.create(subscription)
