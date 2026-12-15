"""Integration tests for the optional Stripe module installed into a temp project."""
import importlib.util
import os
import shutil
import subprocess
import sys
from pathlib import Path

from hatchback.modules import install_module

PACKAGE_ROOT = Path(__file__).resolve().parents[1] / "hatchback"
TEMPLATE_DIR = PACKAGE_ROOT / "template"

STRIPE_TEST_SOURCE = r'''
import hashlib
import hmac
import json
import os
import sys
import time
import types
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

os.environ["SECRET_KEY"] = "stripe-test-secret-key-at-least-32-chars"
os.environ["CORS_ORIGINS"] = "http://localhost:3000,http://localhost:5173,http://localhost:8000"
os.environ["STRIPE_API_KEY"] = "sk_test_fake"
os.environ["STRIPE_WEBHOOK_SECRET"] = "whsec_test_fake_signing_secret_12345"
os.environ["FRONTEND_URL"] = "https://app.example.com"
os.environ["STRIPE_ALLOWED_REDIRECT_ORIGINS"] = "https://app.example.com,http://localhost:3000"

# Provide a lightweight stub only if the stripe package is not installed in the test env.
if "stripe" not in sys.modules:
    try:
        import stripe  # noqa: F401
    except ImportError:
        fake_stripe = types.ModuleType("stripe")
        fake_stripe.api_key = None

        class SignatureVerificationError(Exception):
            pass

        fake_stripe.SignatureVerificationError = SignatureVerificationError
        fake_checkout = types.SimpleNamespace(Session=types.SimpleNamespace(create=MagicMock()))
        fake_stripe.checkout = fake_checkout
        fake_stripe.Customer = types.SimpleNamespace(create=MagicMock())
        fake_stripe.Webhook = types.SimpleNamespace(construct_event=MagicMock())
        sys.modules["stripe"] = fake_stripe

import stripe  # noqa: E402
from app.models.payment import Payment  # noqa: E402
from app.models.plan import Plan  # noqa: E402
from app.models.subscription import Subscription  # noqa: E402
from app.models.tenant import Tenant  # noqa: E402
from app.models.user import User  # noqa: E402
from app.repositories.payment import PaymentRepository  # noqa: E402
from app.services.auth import AuthService  # noqa: E402
from app.services.payment import (  # noqa: E402
    PaymentService,
    _normalize_origin,
    _validate_redirect_url,
)


def _sign_stripe_payload(payload: bytes, secret: str, timestamp: int | None = None) -> str:
    ts = timestamp if timestamp is not None else int(time.time())
    signed_payload = f"{ts}.{payload.decode('utf-8')}".encode("utf-8")
    sig = hmac.new(secret.encode("utf-8"), signed_payload, hashlib.sha256).hexdigest()
    return f"t={ts},v1={sig}"


async def _seed_user_and_plans(db_session):
    tenant = Tenant(name="Stripe Org", subdomain="stripe-org", is_active=True)
    db_session.add(tenant)
    await db_session.commit()
    await db_session.refresh(tenant)

    user = User(
        username="buyer",
        email="buyer@example.com",
        hashed_password="hashed_password",
        role="client",
        status="active",
        tenant_id=tenant.id,
    )
    db_session.add(user)

    sub_plan = Plan(
        name="Pro Monthly",
        stripe_price_id="price_pro_monthly",
        amount=2900,
        currency="usd",
        interval="month",
        is_active=True,
    )
    onetime_plan = Plan(
        name="Credits Pack",
        stripe_price_id="price_credits_once",
        amount=1000,
        currency="usd",
        interval=None,
        is_active=True,
    )
    inactive_plan = Plan(
        name="Legacy Plan",
        stripe_price_id="price_legacy_inactive",
        amount=500,
        currency="usd",
        interval="month",
        is_active=False,
    )
    db_session.add_all([sub_plan, onetime_plan, inactive_plan])
    await db_session.commit()
    await db_session.refresh(user)

    token = AuthService(db_session).create_access_token(
        data={
            "id": str(user.id),
            "tenant_id": str(user.tenant_id),
            "username": user.username,
            "email": user.email,
            "role": user.role,
        }
    )
    return tenant, user, {"Authorization": f"Bearer {token}"}


@pytest.mark.asyncio
async def test_webhook_error_responses_are_static_and_never_leak_exceptions(client, monkeypatch):
    # Missing stripe-signature header -> 400 static
    resp_missing = await client.post("/payments/webhook", content=b"{}")
    assert resp_missing.status_code == 400
    assert resp_missing.json() == {"detail": "Missing Stripe signature"}

    # ValueError -> 400 static "Invalid payload" (no exception detail leaked)
    with patch.object(stripe.Webhook, "construct_event", side_effect=ValueError("secret_json_leak")):
        resp_val = await client.post("/payments/webhook", content=b"bad", headers={"stripe-signature": "sig"})
        assert resp_val.status_code == 400
        assert resp_val.json() == {"detail": "Invalid payload"}
        assert "secret_json_leak" not in resp_val.text

    # SignatureVerificationError -> 400 static "Invalid signature" (no exception detail leaked)
    sig_err = stripe.SignatureVerificationError("secret_sig_leak", "bad")
    with patch.object(stripe.Webhook, "construct_event", side_effect=sig_err):
        resp_sig = await client.post("/payments/webhook", content=b"{}", headers={"stripe-signature": "bad"})
        assert resp_sig.status_code == 400
        assert resp_sig.json() == {"detail": "Invalid signature"}
        assert "secret_sig_leak" not in resp_sig.text

    # Unexpected error -> 500 static (no exception detail leaked)
    with patch.object(stripe.Webhook, "construct_event", side_effect=Exception("internal_secret_traceback")):
        resp_exc = await client.post("/payments/webhook", content=b"{}", headers={"stripe-signature": "bad"})
        assert resp_exc.status_code == 500
        assert resp_exc.json() == {"detail": "Internal webhook processing error"}
        assert "internal_secret_traceback" not in resp_exc.text

    # Empty or placeholder STRIPE_WEBHOOK_SECRET -> 500 static
    for bad_secret in ("", "   ", "whsec_your_webhook_secret", "WHSEC_YOUR_WEBHOOK_SECRET"):
        monkeypatch.setenv("STRIPE_WEBHOOK_SECRET", bad_secret)
        resp_cfg = await client.post("/payments/webhook", content=b"{}", headers={"stripe-signature": "t=1,v1=abc"})
        assert resp_cfg.status_code == 500
        assert resp_cfg.json() == {"detail": "Webhook handler misconfigured"}
        assert "STRIPE_WEBHOOK_SECRET" not in resp_cfg.text


@pytest.mark.asyncio
async def test_real_hmac_webhook_construct_event(client, db_session, monkeypatch):
    # Ensure we are testing against the real stripe SDK when installed
    assert hasattr(stripe.Webhook, "construct_event")
    secret = "whsec_real_hmac_test_secret_123456"
    monkeypatch.setenv("STRIPE_WEBHOOK_SECRET", f"  {secret}  ")

    tenant, _, _ = await _seed_user_and_plans(db_session)
    tenant_id = tenant.id
    event_payload = {
        "id": "evt_real_hmac_1",
        "object": "event",
        "type": "checkout.session.completed",
        "data": {
            "object": {
                "id": "cs_real_hmac_1",
                "payment_intent": "pi_real_hmac_1",
                "payment_status": "paid",
                "amount_total": 2900,
                "currency": "usd",
                "customer": "cus_real_hmac_1",
                "metadata": {"tenant_id": str(tenant_id)},
            }
        },
    }
    raw_body = json.dumps(event_payload).encode("utf-8")
    valid_sig = _sign_stripe_payload(raw_body, secret)

    # 1. Missing header -> 400
    r_missing = await client.post("/payments/webhook", content=raw_body)
    assert r_missing.status_code == 400
    assert r_missing.json() == {"detail": "Missing Stripe signature"}

    # 2. Invalid signature -> 400
    r_bad_sig = await client.post(
        "/payments/webhook",
        content=raw_body,
        headers={"stripe-signature": _sign_stripe_payload(raw_body, "whsec_wrong_secret")},
    )
    assert r_bad_sig.status_code == 400
    assert r_bad_sig.json() == {"detail": "Invalid signature"}

    # 3. Valid HMAC signature over invalid JSON -> 400 "Invalid payload"
    bad_json_body = b"{not-valid-json"
    r_bad_json = await client.post(
        "/payments/webhook",
        content=bad_json_body,
        headers={"stripe-signature": _sign_stripe_payload(bad_json_body, secret)},
    )
    assert r_bad_json.status_code == 400
    assert r_bad_json.json() == {"detail": "Invalid payload"}

    # 4. Valid HMAC signature & valid JSON -> 200 and persisted
    r_ok = await client.post(
        "/payments/webhook",
        content=raw_body,
        headers={"stripe-signature": valid_sig},
    )
    assert r_ok.status_code == 200
    assert r_ok.json() == {"received": True}

    db_session.expire_all()
    stored = (
        await db_session.execute(
            select(Payment).where(Payment.stripe_checkout_session_id == "cs_real_hmac_1")
        )
    ).scalars().first()
    assert stored is not None
    assert stored.tenant_id == tenant_id
    assert stored.stripe_payment_intent_id == "pi_real_hmac_1"
    assert stored.status == "succeeded"


@pytest.mark.asyncio
async def test_webhook_returns_500_when_db_persistence_fails(client, db_session):
    tenant, _, _ = await _seed_user_and_plans(db_session)
    event = {
        "type": "checkout.session.completed",
        "data": {
            "object": {
                "id": "cs_test_123",
                "payment_intent": "pi_test_123",
                "payment_status": "paid",
                "amount_total": 2900,
                "currency": "usd",
                "customer": "cus_test_123",
                "metadata": {"tenant_id": str(tenant.id)},
            }
        },
    }

    with patch.object(stripe.Webhook, "construct_event", return_value=event), patch.object(
        PaymentService, "handle_webhook_event", side_effect=RuntimeError("DB write failed")
    ):
        resp = await client.post("/payments/webhook", content=b"{}", headers={"stripe-signature": "valid"})
        assert resp.status_code == 500
        assert "DB write failed" not in resp.text


@pytest.mark.asyncio
async def test_webhook_persists_both_event_orders_and_handles_integrity_error(client, db_session):
    tenant, _, _ = await _seed_user_and_plans(db_session)
    tenant_id = tenant.id

    # Order A: checkout.session.completed -> payment_intent.succeeded
    checkout_a = {
        "type": "checkout.session.completed",
        "data": {
            "object": {
                "id": "cs_order_a",
                "payment_intent": "pi_order_a",
                "payment_status": "unpaid",
                "amount_total": 1000,
                "currency": "usd",
                "customer": "cus_order_a",
                "metadata": {"tenant_id": str(tenant_id)},
            }
        },
    }
    pi_a = {
        "type": "payment_intent.succeeded",
        "data": {
            "object": {
                "id": "pi_order_a",
                "amount": 1000,
                "currency": "usd",
                "status": "succeeded",
                "customer": "cus_order_a",
                "metadata": {"tenant_id": str(tenant_id)},
            }
        },
    }

    for ev in (checkout_a, pi_a):
        with patch.object(stripe.Webhook, "construct_event", return_value=ev):
            r = await client.post("/payments/webhook", content=b"{}", headers={"stripe-signature": "valid"})
            assert r.status_code == 200

    db_session.expire_all()
    rows_a = (
        await db_session.execute(
            select(Payment).where(Payment.stripe_payment_intent_id == "pi_order_a")
        )
    ).scalars().all()
    assert len(rows_a) == 1
    assert rows_a[0].stripe_checkout_session_id == "cs_order_a"
    assert rows_a[0].status == "succeeded"

    # Order B (out-of-order race): payment_intent.succeeded arrives BEFORE checkout.session.completed
    pi_b = {
        "type": "payment_intent.succeeded",
        "data": {
            "object": {
                "id": "pi_order_b",
                "amount": 2500,
                "currency": "usd",
                "status": "succeeded",
                "customer": "cus_order_b",
                "metadata": {"tenant_id": str(tenant_id)},
            }
        },
    }
    checkout_b = {
        "type": "checkout.session.completed",
        "data": {
            "object": {
                "id": "cs_order_b",
                "payment_intent": "pi_order_b",
                "payment_status": "paid",
                "amount_total": 2500,
                "currency": "usd",
                "customer": "cus_order_b",
                "metadata": {"tenant_id": str(tenant_id)},
            }
        },
    }

    for ev in (pi_b, checkout_b):
        with patch.object(stripe.Webhook, "construct_event", return_value=ev):
            r = await client.post("/payments/webhook", content=b"{}", headers={"stripe-signature": "valid"})
            assert r.status_code == 200

    db_session.expire_all()
    rows_b = (
        await db_session.execute(
            select(Payment).where(Payment.stripe_payment_intent_id == "pi_order_b")
        )
    ).scalars().all()
    assert len(rows_b) == 1
    assert rows_b[0].stripe_checkout_session_id == "cs_order_b"
    assert rows_b[0].status == "succeeded"

    # Simulated IntegrityError race during insert -> rollback + re-fetch -> 200 idempotent
    original_create = PaymentRepository.create

    async def racing_create(repo_self, obj):
        # Simulate another worker inserting the row first, then hitting UNIQUE violation
        concurrent_row = Payment(
            tenant_id=obj.tenant_id,
            stripe_checkout_session_id=obj.stripe_checkout_session_id,
            stripe_payment_intent_id=obj.stripe_payment_intent_id,
            stripe_customer_id=obj.stripe_customer_id,
            amount=obj.amount,
            currency=obj.currency,
            status="pending",
            description="concurrent",
        )
        await original_create(repo_self, concurrent_row)
        raise IntegrityError("INSERT", {}, Exception("UNIQUE constraint failed"))

    race_event = {
        "type": "checkout.session.completed",
        "data": {
            "object": {
                "id": "cs_race_1",
                "payment_intent": "pi_race_1",
                "payment_status": "paid",
                "amount_total": 1500,
                "currency": "usd",
                "customer": "cus_race_1",
                "metadata": {"tenant_id": str(tenant_id)},
            }
        },
    }
    with patch.object(stripe.Webhook, "construct_event", return_value=race_event), patch.object(
        PaymentRepository, "create", autospec=True, side_effect=racing_create
    ):
        r_race = await client.post("/payments/webhook", content=b"{}", headers={"stripe-signature": "valid"})
        assert r_race.status_code == 200

    db_session.expire_all()
    rows_race = (
        await db_session.execute(
            select(Payment).where(Payment.stripe_checkout_session_id == "cs_race_1")
        )
    ).scalars().all()
    assert len(rows_race) == 1
    assert rows_race[0].status == "succeeded"

    # Subscription webhook persistence
    sub_event = {
        "type": "customer.subscription.created",
        "data": {
            "object": {
                "id": "sub_test_1",
                "customer": "cus_sub_1",
                "status": "active",
                "metadata": {"tenant_id": str(tenant_id)},
                "items": {"data": [{"price": {"id": "price_pro_monthly"}}]},
            }
        },
    }
    with patch.object(stripe.Webhook, "construct_event", return_value=sub_event):
        r_sub = await client.post("/payments/webhook", content=b"{}", headers={"stripe-signature": "valid"})
        assert r_sub.status_code == 200

    db_session.expire_all()
    sub_row = (
        await db_session.execute(
            select(Subscription).where(Subscription.stripe_subscription_id == "sub_test_1")
        )
    ).scalars().first()
    assert sub_row is not None
    assert sub_row.tenant_id == tenant_id
    assert sub_row.status == "active"


@pytest.mark.asyncio
async def test_checkout_rejects_unknown_and_inactive_price_id(client, db_session):
    _, _, headers = await _seed_user_and_plans(db_session)

    for bad_price in ("price_unknown_attacker", "price_legacy_inactive"):
        resp = await client.post(
            "/payments/checkout-session",
            json={
                "price_id": bad_price,
                "success_url": "https://app.example.com/success",
                "cancel_url": "https://app.example.com/cancel",
            },
            headers=headers,
        )
        assert resp.status_code == 400
        assert bad_price not in resp.text


@pytest.mark.asyncio
async def test_checkout_rejects_disallowed_or_mismatched_mode(client, db_session):
    _, _, headers = await _seed_user_and_plans(db_session)

    # Disallowed arbitrary mode
    resp_setup = await client.post(
        "/payments/checkout-session",
        json={
            "price_id": "price_pro_monthly",
            "mode": "setup",
            "success_url": "https://app.example.com/success",
            "cancel_url": "https://app.example.com/cancel",
        },
        headers=headers,
    )
    assert resp_setup.status_code == 400

    # Recurring plan cannot be checked out with mode="payment"
    resp_mismatch_sub = await client.post(
        "/payments/checkout-session",
        json={
            "price_id": "price_pro_monthly",
            "mode": "payment",
            "success_url": "https://app.example.com/success",
            "cancel_url": "https://app.example.com/cancel",
        },
        headers=headers,
    )
    assert resp_mismatch_sub.status_code == 400

    # One-time plan cannot be checked out with mode="subscription"
    resp_mismatch_once = await client.post(
        "/payments/checkout-session",
        json={
            "price_id": "price_credits_once",
            "mode": "subscription",
            "success_url": "https://app.example.com/success",
            "cancel_url": "https://app.example.com/cancel",
        },
        headers=headers,
    )
    assert resp_mismatch_once.status_code == 400


@pytest.mark.asyncio
async def test_checkout_rejects_off_allowlist_and_control_char_redirect_urls(client, db_session):
    _, _, headers = await _seed_user_and_plans(db_session)

    bad_urls = [
        "https://evil.com/steal",
        "https://app.example.com.evil.com/steal",
        "https://app.example.com@evil.com/steal",
        "https://@app.example.com/ok",
        "javascript:alert(1)",
        "//evil.com/steal",
        "https://app.example.com\\@evil.com",
        "https://app.example.com/ok\r\nX: 1",
        "ht\ttps://app.example.com/ok",
        " https://app.example.com/ok",
        "https://app.example.com/ok ",
        "https://app.example.com/\x00a",
        "https://app.example.com/\x7fa",
        "https://app.example.com/a b",
    ]

    invalid_origins = [
        "https://app.example.com@evil.com/steal",
        "https://@app.example.com/ok",
        "javascript:alert(1)",
        "//evil.com/steal",
        "https://app.example.com\\@evil.com",
        "https://app.example.com/ok\r\nX: 1",
        "ht\ttps://app.example.com/ok",
        " https://app.example.com/ok",
        "https://app.example.com/ok ",
        "https://app.example.com/\x00a",
        "https://app.example.com/\x7fa",
        "https://app.example.com/a b",
    ]

    for bad_origin in invalid_origins:
        assert _normalize_origin(bad_origin) is None, f"Expected None from _normalize_origin({bad_origin!r})"

    for bad_url in bad_urls:
        with pytest.raises(ValueError):
            _validate_redirect_url(bad_url, "success_url", {"https://app.example.com"})

        r1 = await client.post(
            "/payments/checkout-session",
            json={
                "price_id": "price_pro_monthly",
                "success_url": bad_url,
                "cancel_url": "https://app.example.com/cancel",
            },
            headers=headers,
        )
        assert r1.status_code == 400, f"Expected 400 for success_url={bad_url!r}"

        r2 = await client.post(
            "/payments/checkout-session",
            json={
                "price_id": "price_pro_monthly",
                "success_url": "https://app.example.com/success",
                "cancel_url": bad_url,
            },
            headers=headers,
        )
        assert r2.status_code == 400, f"Expected 400 for cancel_url={bad_url!r}"


@pytest.mark.asyncio
async def test_checkout_invalid_redirect_config_returns_500_without_leaking_env_name(client, db_session, monkeypatch):
    _, _, headers = await _seed_user_and_plans(db_session)

    for bad_cfg in ("*", "https://app.example.com,*", "not-a-valid-origin"):
        monkeypatch.setenv("STRIPE_ALLOWED_REDIRECT_ORIGINS", bad_cfg)
        resp = await client.post(
            "/payments/checkout-session",
            json={
                "price_id": "price_pro_monthly",
                "success_url": "https://app.example.com/success",
                "cancel_url": "https://app.example.com/cancel",
            },
            headers=headers,
        )
        assert resp.status_code == 500
        assert resp.json() == {"detail": "Payment service misconfigured"}
        assert "STRIPE_ALLOWED_REDIRECT_ORIGINS" not in resp.text


@pytest.mark.asyncio
async def test_explicit_allowed_redirect_origins_supersedes_frontend_url(client, db_session, monkeypatch):
    _, _, headers = await _seed_user_and_plans(db_session)
    monkeypatch.setenv("FRONTEND_URL", "http://localhost:3000")
    monkeypatch.setenv("STRIPE_ALLOWED_REDIRECT_ORIGINS", "https://prod.example.com")

    # FRONTEND_URL origin must NOT be accepted when STRIPE_ALLOWED_REDIRECT_ORIGINS is explicitly set
    r_old = await client.post(
        "/payments/checkout-session",
        json={
            "price_id": "price_pro_monthly",
            "success_url": "http://localhost:3000/success",
            "cancel_url": "https://prod.example.com/cancel",
        },
        headers=headers,
    )
    assert r_old.status_code == 400

    fake_session = SimpleNamespace(id="cs_prod_1", url="https://checkout.stripe.com/pay/cs_prod_1")
    with patch.object(stripe.checkout.Session, "create", return_value=fake_session):
        r_ok = await client.post(
            "/payments/checkout-session",
            json={
                "price_id": "price_pro_monthly",
                "success_url": "https://prod.example.com/success",
                "cancel_url": "https://prod.example.com/cancel",
            },
            headers=headers,
        )
        assert r_ok.status_code == 200


@pytest.mark.asyncio
async def test_checkout_propagates_metadata_for_subscription_and_one_time_payment(client, db_session):
    tenant, user, headers = await _seed_user_and_plans(db_session)
    expected_metadata = {"tenant_id": str(tenant.id), "user_id": str(user.id)}

    fake_sub_session = SimpleNamespace(id="cs_created_sub", url="https://checkout.stripe.com/pay/cs_created_sub")
    with patch.object(stripe.checkout.Session, "create", return_value=fake_sub_session) as mock_create:
        resp = await client.post(
            "/payments/checkout-session",
            json={
                "price_id": "price_pro_monthly",
                "success_url": "https://app.example.com/billing/success",
                "cancel_url": "http://localhost:3000/billing/cancel",
            },
            headers=headers,
        )
        assert resp.status_code == 200
        assert resp.json() == {"id": "cs_created_sub", "url": "https://checkout.stripe.com/pay/cs_created_sub"}
        kwargs = mock_create.call_args.kwargs
        assert kwargs["mode"] == "subscription"
        assert kwargs["line_items"] == [{"price": "price_pro_monthly", "quantity": 1}]
        assert kwargs["metadata"] == expected_metadata
        assert kwargs["subscription_data"] == {"metadata": expected_metadata}
        assert "payment_intent_data" not in kwargs

    fake_pay_session = SimpleNamespace(id="cs_created_pay", url="https://checkout.stripe.com/pay/cs_created_pay")
    with patch.object(stripe.checkout.Session, "create", return_value=fake_pay_session) as mock_create:
        resp = await client.post(
            "/payments/checkout-session",
            json={
                "price_id": "price_credits_once",
                "success_url": "https://app.example.com/billing/success",
                "cancel_url": "http://localhost:3000/billing/cancel",
            },
            headers=headers,
        )
        assert resp.status_code == 200
        kwargs = mock_create.call_args.kwargs
        assert kwargs["mode"] == "payment"
        assert kwargs["metadata"] == expected_metadata
        assert kwargs["payment_intent_data"] == {"metadata": expected_metadata}
        assert "subscription_data" not in kwargs


@pytest.mark.asyncio
async def test_payment_routes_delegate_to_payment_service_and_not_repositories(
    client, db_session
):
    from pathlib import Path

    route_src = (
        Path(__file__).resolve().parents[1] / "app" / "routes" / "payment.py"
    ).read_text(encoding="utf-8")
    assert "PlanRepository" not in route_src
    assert "SubscriptionRepository" not in route_src
    assert "PaymentRepository" not in route_src

    tenant, _, headers = await _seed_user_and_plans(db_session)

    with patch.object(
        PaymentService,
        "list_active_plans",
        return_value=[{"name": "Mocked Plan"}],
    ) as mock_plans, patch.object(
        PaymentService,
        "get_tenant_subscriptions",
        return_value=[{"id": "sub_1"}],
    ) as mock_subs, patch.object(
        PaymentService,
        "get_tenant_payments",
        return_value=[{"id": "pay_1"}],
    ) as mock_pays:
        r_plans = await client.get("/payments/plans")
        assert r_plans.status_code == 200
        assert r_plans.json() == [{"name": "Mocked Plan"}]
        mock_plans.assert_awaited_once()

        r_subs = await client.get("/payments/subscriptions/me", headers=headers)
        assert r_subs.status_code == 200
        assert r_subs.json() == [{"id": "sub_1"}]
        mock_subs.assert_awaited_once_with(tenant.id)

        r_pays = await client.get("/payments/me", headers=headers)
        assert r_pays.status_code == 200
        assert r_pays.json() == [{"id": "pay_1"}]
        mock_pays.assert_awaited_once_with(tenant.id)


@pytest.mark.asyncio
async def test_stripe_sdk_calls_run_off_event_loop(db_session):
    import threading

    loop_tid = threading.get_ident()
    tenant, _, _ = await _seed_user_and_plans(db_session)
    service = PaymentService(db_session)

    recorded_tids: dict[str, int] = {}

    def fake_session_create(**kwargs):
        recorded_tids["checkout"] = threading.get_ident()
        return SimpleNamespace(id="cs_thread_1", url="https://checkout.stripe.com/pay/cs_thread_1")

    def fake_customer_create(**kwargs):
        recorded_tids["customer"] = threading.get_ident()
        return SimpleNamespace(id="cus_thread_1")

    def fake_construct_event(**kwargs):
        recorded_tids["webhook"] = threading.get_ident()
        return {"type": "payment_intent.succeeded"}

    with patch.object(stripe.checkout.Session, "create", side_effect=fake_session_create):
        session = await service.create_checkout_session(
            price_id="price_pro_monthly",
            success_url="https://app.example.com/ok",
            cancel_url="https://app.example.com/cancel",
            metadata={"tenant_id": str(tenant.id)},
        )
        assert session.id == "cs_thread_1"

    with patch.object(stripe.Customer, "create", side_effect=fake_customer_create):
        cust = await service.create_customer("buyer@example.com", name="Buyer")
        assert cust.id == "cus_thread_1"

    with patch.object(stripe.Webhook, "construct_event", side_effect=fake_construct_event):
        ev = await service.construct_webhook_event(b"{}", "sig_123")
        assert ev["type"] == "payment_intent.succeeded"

    assert recorded_tids["checkout"] != loop_tid
    assert recorded_tids["customer"] != loop_tid
    assert recorded_tids["webhook"] != loop_tid


@pytest.mark.asyncio
async def test_stripe_repositories_safe_ordering(db_session):
    from app.repositories.plan import PlanRepository
    from app.repositories.subscription import SubscriptionRepository

    tenant, _, _ = await _seed_user_and_plans(db_session)
    plan_repo = PlanRepository(db_session)
    pay_repo = PaymentRepository(db_session)
    sub_repo = SubscriptionRepository(db_session)

    plans_asc = await plan_repo.get_active(order_by="amount", descending=False)
    assert [p.amount for p in plans_asc] == [1000, 2900]
    plans_desc = await plan_repo.get_active(order_by="amount", descending=True)
    assert [p.amount for p in plans_desc] == [2900, 1000]

    await pay_repo.create(
        Payment(tenant_id=tenant.id, amount=500, currency="usd", status="succeeded")
    )
    await pay_repo.create(
        Payment(tenant_id=tenant.id, amount=1500, currency="usd", status="pending")
    )
    pays_asc = await pay_repo.get_by_tenant(tenant.id, order_by="amount", descending=False)
    assert [p.amount for p in pays_asc] == [500, 1500]

    await sub_repo.create(
        Subscription(tenant_id=tenant.id, stripe_subscription_id="sub_b", status="active")
    )
    await sub_repo.create(
        Subscription(tenant_id=tenant.id, stripe_subscription_id="sub_a", status="trialing")
    )
    subs_asc = await sub_repo.get_by_tenant(
        tenant.id, order_by="stripe_subscription_id", descending=False
    )
    assert [s.stripe_subscription_id for s in subs_asc] == ["sub_a", "sub_b"]

    for repo, fn in (
        (plan_repo, lambda: plan_repo.get_active(order_by="bad_col")),
        (pay_repo, lambda: pay_repo.get_by_tenant(tenant.id, order_by="bad_col")),
        (sub_repo, lambda: sub_repo.get_by_tenant(tenant.id, order_by="bad_col")),
    ):
        with pytest.raises(ValueError, match="Invalid order_by column"):
            await fn()
'''


def test_stripe_module_security_and_webhooks(tmp_path):
    proj_dir = tmp_path / "stripe_proj"
    shutil.copytree(TEMPLATE_DIR, proj_dir)
    for fn in (".env", ".env.example"):
        (proj_dir / fn).write_text(
            "DATABASE_NAME=app_db\nSECRET_KEY=stripe-test-secret-key-at-least-32-chars\n",
            encoding="utf-8",
        )

    install_module("stripe", str(proj_dir))

    test_file = proj_dir / "tests" / "test_stripe_integration.py"
    test_file.write_text(STRIPE_TEST_SOURCE, encoding="utf-8")

    env = os.environ.copy()
    env["APP_ENV"] = "test"
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["SECRET_KEY"] = "stripe-test-secret-key-at-least-32-chars"

    # Provide a fallback stub stripe module on PYTHONPATH only when stripe SDK is not installed
    if importlib.util.find_spec("stripe") is None:
        stub_dir = tmp_path / "stubs"
        stub_dir.mkdir()
        (stub_dir / "stripe.py").write_text(
            "from types import SimpleNamespace\n"
            "from unittest.mock import MagicMock\n"
            "api_key = None\n"
            "class SignatureVerificationError(Exception):\n"
            "    pass\n"
            "checkout = SimpleNamespace(Session=SimpleNamespace(create=MagicMock()))\n"
            "Customer = SimpleNamespace(create=MagicMock())\n"
            "Webhook = SimpleNamespace(construct_event=MagicMock())\n",
            encoding="utf-8",
        )
        existing_pythonpath = env.get("PYTHONPATH", "")
        env["PYTHONPATH"] = (
            f"{existing_pythonpath}{os.pathsep}{stub_dir}" if existing_pythonpath else str(stub_dir)
        )

    proc = subprocess.run(
        [sys.executable, "-m", "pytest", "-p", "no:cacheprovider", "-q", "tests/test_stripe_integration.py"],
        cwd=str(proj_dir),
        env=env,
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 0, f"Stripe tests failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
