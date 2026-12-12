"""Integration tests for the optional Stripe module installed into a temp project."""
import os
import shutil
import subprocess
import sys
from pathlib import Path

from hatchback.modules import install_module

PACKAGE_ROOT = Path(__file__).resolve().parents[1] / "hatchback"
TEMPLATE_DIR = PACKAGE_ROOT / "template"

STRIPE_TEST_SOURCE = r'''
import os
import sys
import types
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

os.environ["SECRET_KEY"] = "stripe-test-secret-key"
os.environ["STRIPE_API_KEY"] = "sk_test_fake"
os.environ["STRIPE_WEBHOOK_SECRET"] = "whsec_test_fake"
os.environ["FRONTEND_URL"] = "https://app.example.com"
os.environ["STRIPE_ALLOWED_REDIRECT_ORIGINS"] = "https://app.example.com,http://localhost:3000"

# Provide a lightweight stub if the stripe package is not installed in the test env.
if "stripe" not in sys.modules:
    try:
        import stripe  # noqa: F401
    except ImportError:
        fake_stripe = types.ModuleType("stripe")
        fake_stripe.api_key = None
        fake_checkout = types.SimpleNamespace(Session=types.SimpleNamespace(create=MagicMock()))
        fake_stripe.checkout = fake_checkout
        fake_stripe.Customer = types.SimpleNamespace(create=MagicMock())
        fake_stripe.Webhook = types.SimpleNamespace(construct_event=MagicMock())
        sys.modules["stripe"] = fake_stripe

import stripe  # noqa: E402
from app.models.payment import Payment  # noqa: E402
from app.models.plan import Plan  # noqa: E402
from app.models.tenant import Tenant  # noqa: E402
from app.models.user import User  # noqa: E402
from app.services.auth import AuthService  # noqa: E402
from app.services.payment import PaymentService  # noqa: E402


def _seed_user_and_plans(db_session):
    tenant = Tenant(name="Stripe Org", subdomain="stripe-org", is_active=True)
    db_session.add(tenant)
    db_session.commit()
    db_session.refresh(tenant)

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
    db_session.commit()
    db_session.refresh(user)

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


def test_webhook_returns_400_on_invalid_payload_or_signature(client):
    with patch.object(stripe.Webhook, "construct_event", side_effect=ValueError("bad json")):
        resp = client.post("/payments/webhook", content=b"bad", headers={"stripe-signature": "sig"})
        assert resp.status_code == 400

    with patch.object(stripe.Webhook, "construct_event", side_effect=Exception("invalid signature")):
        resp = client.post("/payments/webhook", content=b"{}", headers={"stripe-signature": "bad"})
        assert resp.status_code == 400


def test_webhook_returns_500_when_db_persistence_fails(client, db_session):
    tenant, _, _ = _seed_user_and_plans(db_session)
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
        resp = client.post("/payments/webhook", content=b"{}", headers={"stripe-signature": "valid"})
        assert resp.status_code == 500


def test_webhook_persists_valid_checkout_session_event(client, db_session):
    tenant, _, _ = _seed_user_and_plans(db_session)
    tenant_id = tenant.id
    event = {
        "type": "checkout.session.completed",
        "data": {
            "object": {
                "id": "cs_test_ok",
                "payment_intent": "pi_test_ok",
                "payment_status": "paid",
                "amount_total": 1000,
                "currency": "usd",
                "customer": "cus_test_ok",
                "metadata": {"tenant_id": str(tenant_id)},
            }
        },
    }

    with patch.object(stripe.Webhook, "construct_event", return_value=event):
        resp = client.post("/payments/webhook", content=b"{}", headers={"stripe-signature": "valid"})
        assert resp.status_code == 200
        assert resp.json() == {"received": True}

    stored = db_session.query(Payment).filter(Payment.stripe_checkout_session_id == "cs_test_ok").first()
    assert stored is not None
    assert stored.tenant_id == tenant_id
    assert stored.status == "succeeded"


def test_checkout_rejects_unknown_and_inactive_price_id(client, db_session):
    _, _, headers = _seed_user_and_plans(db_session)

    for bad_price in ("price_unknown_attacker", "price_legacy_inactive"):
        resp = client.post(
            "/payments/checkout-session",
            json={
                "price_id": bad_price,
                "success_url": "https://app.example.com/success",
                "cancel_url": "https://app.example.com/cancel",
            },
            headers=headers,
        )
        assert resp.status_code == 400


def test_checkout_rejects_disallowed_or_mismatched_mode(client, db_session):
    _, _, headers = _seed_user_and_plans(db_session)

    # Disallowed arbitrary mode
    resp_setup = client.post(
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
    resp_mismatch_sub = client.post(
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
    resp_mismatch_once = client.post(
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


def test_checkout_rejects_off_allowlist_redirect_urls(client, db_session):
    _, _, headers = _seed_user_and_plans(db_session)

    bad_urls = [
        "https://evil.com/steal",
        "https://app.example.com.evil.com/steal",
        "https://app.example.com@evil.com/steal",
        "javascript:alert(1)",
        "//evil.com/steal",
        "https://app.example.com\\@evil.com",
    ]

    for bad_url in bad_urls:
        r1 = client.post(
            "/payments/checkout-session",
            json={
                "price_id": "price_pro_monthly",
                "success_url": bad_url,
                "cancel_url": "https://app.example.com/cancel",
            },
            headers=headers,
        )
        assert r1.status_code == 400, f"Expected 400 for success_url={bad_url}"

        r2 = client.post(
            "/payments/checkout-session",
            json={
                "price_id": "price_pro_monthly",
                "success_url": "https://app.example.com/success",
                "cancel_url": bad_url,
            },
            headers=headers,
        )
        assert r2.status_code == 400, f"Expected 400 for cancel_url={bad_url}"


def test_checkout_succeeds_with_server_derived_mode_and_allowed_urls(client, db_session):
    _, _, headers = _seed_user_and_plans(db_session)

    fake_session = SimpleNamespace(id="cs_created_1", url="https://checkout.stripe.com/pay/cs_created_1")
    with patch.object(stripe.checkout.Session, "create", return_value=fake_session) as mock_create:
        resp = client.post(
            "/payments/checkout-session",
            json={
                "price_id": "price_pro_monthly",
                "success_url": "https://app.example.com/billing/success",
                "cancel_url": "http://localhost:3000/billing/cancel",
            },
            headers=headers,
        )
        assert resp.status_code == 200
        assert resp.json() == {"id": "cs_created_1", "url": "https://checkout.stripe.com/pay/cs_created_1"}
        kwargs = mock_create.call_args.kwargs
        assert kwargs["mode"] == "subscription"
        assert kwargs["line_items"] == [{"price": "price_pro_monthly", "quantity": 1}]
'''


def test_stripe_module_security_and_webhooks(tmp_path):
    proj_dir = tmp_path / "stripe_proj"
    shutil.copytree(TEMPLATE_DIR, proj_dir)
    for fn in (".env", ".env.example"):
        (proj_dir / fn).write_text("DATABASE_NAME=app_db\nSECRET_KEY=stripe-test-secret-key\n", encoding="utf-8")

    install_module("stripe", str(proj_dir))

    test_file = proj_dir / "tests" / "test_stripe_integration.py"
    test_file.write_text(STRIPE_TEST_SOURCE, encoding="utf-8")

    # Provide a fallback stub stripe module on PYTHONPATH if stripe SDK is not installed
    stub_dir = tmp_path / "stubs"
    stub_dir.mkdir()
    (stub_dir / "stripe.py").write_text(
        "from types import SimpleNamespace\n"
        "from unittest.mock import MagicMock\n"
        "api_key = None\n"
        "checkout = SimpleNamespace(Session=SimpleNamespace(create=MagicMock()))\n"
        "Customer = SimpleNamespace(create=MagicMock())\n"
        "Webhook = SimpleNamespace(construct_event=MagicMock())\n",
        encoding="utf-8",
    )

    env = os.environ.copy()
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["SECRET_KEY"] = "stripe-test-secret-key"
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
