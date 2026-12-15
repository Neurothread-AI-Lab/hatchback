---
name: stripe
description: >
  Guide for working with the Stripe payment integration in a Hatchback project.
  Use this skill when adding payment endpoints, modifying webhook handling,
  creating Stripe-backed models, or touching the Plan/Subscription/Payment
  domain. Only present in projects initialized with `hbk init --stripe`.
---

# Stripe Integration Skill

This project was generated with `--stripe`, so it ships with a complete Stripe
payment stack persisted to the database. Follow these conventions when
extending or debugging it.

## Files in this layer

```
app/
├── models/
│   ├── plan.py            # Plan: name, stripe_product_id, stripe_price_id, amount, currency, interval, is_active
│   ├── subscription.py    # Subscription: tenant_id, user_id, plan_id, stripe_subscription_id, status, periods
│   └── payment.py         # Payment: tenant_id, user_id, subscription_id, stripe_payment_intent_id, amount, status
├── repositories/
│   ├── plan.py            # PlanRepository (get_by_stripe_price_id, get_active)
│   ├── subscription.py    # SubscriptionRepository (get_by_stripe_subscription_id, get_active_for_tenant)
│   └── payment.py         # PaymentRepository (get_by_stripe_payment_intent_id, get_by_stripe_checkout_session_id)
├── services/
│   └── payment.py         # PaymentService: Stripe SDK + handle_webhook_event()
└── routes/
    └── payment.py         # /payments router
```

## Required environment variables

- `STRIPE_API_KEY` — secret key (`sk_test_...` or `sk_live_...`)
- `STRIPE_WEBHOOK_SECRET` — webhook signing secret from Stripe Dashboard or `stripe listen` (left empty by default; whitespace is stripped and empty or placeholder values fail fast with HTTP 500)
- `FRONTEND_URL` — primary frontend origin allowed for checkout redirects when `STRIPE_ALLOWED_REDIRECT_ORIGINS` is unset (e.g. `http://localhost:3000`)
- `STRIPE_ALLOWED_REDIRECT_ORIGINS` — optional comma-separated allowlist of origins for `success_url` / `cancel_url` (never `*`; when set, supersedes `FRONTEND_URL`; invalid server config raises `RuntimeError` / HTTP 500)

`STRIPE_API_KEY` and `STRIPE_WEBHOOK_SECRET` are read in `PaymentService.__init__`. Without a valid `STRIPE_WEBHOOK_SECRET`, webhook verification fails fast with HTTP 500. Checkout sessions reject unknown/inactive `price_id`s (must match an active
row in `plans`), derive/validate `mode` (`"subscription"` vs `"payment"`) from `plan.interval`, and reject redirect URLs
whose origin is not in `STRIPE_ALLOWED_REDIRECT_ORIGINS` (or `FRONTEND_URL` if unset). Webhook persistence errors return HTTP 500
so Stripe retries delivery.

## Endpoints

| Method | Path | Auth | Purpose |
|---|---|---|---|
| GET | `/payments/plans` | none | List active plans |
| GET | `/payments/subscriptions/me` | current user | Current tenant's subscriptions |
| GET | `/payments/me` | current user | Current tenant's payments |
| POST | `/payments/checkout-session` | current user | Create a Stripe Checkout Session |
| POST | `/payments/webhook` | none (signature) | Stripe webhook receiver |

## Critical conventions

1. **`tenant_id` metadata is required.** The checkout endpoint auto-injects
   `metadata = {"tenant_id": ..., "user_id": ...}` at the Checkout Session level
   AND forwards it via `subscription_data.metadata` (for subscriptions) or
   `payment_intent_data.metadata` (for one-time payments) so that the webhook can
   link the resulting `Subscription` / `Payment` row back to the correct tenant.
   If you create Stripe objects outside this endpoint (Dashboard, Billing
   Portal, manual API calls), **you must set `tenant_id` in metadata** — the
   service logs a warning and skips the insert when it is missing.

2. **Plans must be seeded.** The `plans` table is not auto-synced from Stripe.
   Populate rows whose `stripe_price_id` matches a real Stripe Price; the
   webhook resolves `Subscription.plan_id` by looking up `stripe_price_id` on
   the first item of the Stripe subscription.

3. **Amounts are stored in smallest currency units** (e.g. cents) as `Integer`,
   matching how Stripe sends them in `amount_total` / `amount`.

4. **Status strings mirror Stripe.** Use the raw Stripe values
   (`active`, `trialing`, `past_due`, `canceled`, `incomplete`,
   `succeeded`, `processing`, `requires_payment_method`, `failed`, `refunded`).
   Do not translate them to internal enums in this layer.

5. **Webhook events persisted** by `PaymentService.handle_webhook_event`:
   - `checkout.session.completed` → upserts `Payment` (linked by session id)
   - `payment_intent.succeeded` / `payment_failed` / `canceled` → upserts `Payment`
   - `customer.subscription.created` / `updated` / `deleted` → upserts `Subscription`

   Other event types are logged and ignored. If you need to react to a new
   event, add a branch in `handle_webhook_event` and a corresponding
   `_record_*` helper — keep the dispatcher thin and the helpers idempotent.

6. **Idempotency, layered routing & non-blocking Stripe calls.** Every `_record_*` helper looks up
   the existing row by its Stripe id first (including falling back to
   `stripe_payment_intent_id` and backfilling `stripe_checkout_session_id` when
   `payment_intent.succeeded` arrives before `checkout.session.completed`) and
   handles `IntegrityError` races idempotently via `await self.db.rollback()` +
   re-fetch instead of failing with a 500 retry loop. All Stripe repositories,
   `PaymentService` DB/API methods (offloading synchronous Stripe SDK calls via
   `asyncio.to_thread`), and `/payments` routes (all delegating through `PaymentService`,
   never instantiating repositories directly in routes) are `async def` using
   `AsyncSession`. Preserve this when adding new handlers; Stripe retries
   webhooks aggressively and does not guarantee event ordering.

## Local development

Forward live webhook events to your local server with the Stripe CLI:

```bash
stripe login
stripe listen --forward-to http://localhost:8000/payments/webhook
```

The CLI prints a `whsec_...` secret — set it as `STRIPE_WEBHOOK_SECRET` in
`.env` for this terminal session.

To trigger a test event:

```bash
stripe trigger checkout.session.completed
```

## Testing

- Mock `stripe.Webhook.construct_event` to return a hand-crafted event dict.
- Use sample payloads from the [Stripe webhook docs](https://stripe.com/docs/webhooks)
  or the output of `stripe events resend <id>`.
- Always include `metadata.tenant_id` in test fixtures; the service skips
  persistence without it.
