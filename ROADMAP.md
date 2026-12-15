# 🗺️ Hatchback Roadmap

Living roadmap for upcoming features and optional modules. Tick the boxes as work lands.

> Want to help? Open an issue or PR on [GitHub](https://github.com/Neurothread-AI-Lab/hatchback) — every module on this list is a good first contribution.

---

## 🧩 Modular extensions system

Foundation for `hbk add <module>` / `hbk remove <module>`. Lets users add optional integrations to an *existing* project, not only at `init` time.

- [X] Refactor `_apply_stripe_integration` and `_register_in_init` into a generic `hatchback/modules/installer.py`
- [X] Declarative module manifest (`optional_templates/<name>/module.json`) — requirements, env vars, routes, models, repositories, post-install message
- [X] `.hatchback/modules.json` registry inside each project (source of truth for installed modules)
- [X] `hbk add <module>` command + `hbk add --list`
- [X] `hbk remove <module>` (extend existing `remove` to detect module names)
- [X] Idempotency guarantees (re-running `add` is a no-op)
- [X] Documentation in main `README.md`, generated-project `README.md`, and landing page

---

## 📦 Optional modules — Tier 1 (high value, low/medium effort)

The first batch of modules to ship once the extensions system is in place.

- [X] **stripe** — Checkout sessions, signed webhooks, `plans` / `subscriptions` / `payments` tables
- [X] **docker** — Moved `Dockerfile`, `docker-compose.yml`, `.dockerignore` to `optional_templates/docker/`; installable via `hbk add docker`
- [ ] **auth-oauth** — Google / GitHub login via Authlib, `OAuthAccount` model, callback routes
- [ ] **s3-storage** — `boto3` client + `StorageService` (upload / download / presigned URLs), env vars compatible with S3 / R2 / MinIO
- [ ] **arq** — Async worker on Redis, `app/tasks/` folder, example task, `WorkerSettings`, `hbk worker` command (lightweight asyncio-native alternative to Celery)
- [ ] **sentry** — Sentry SDK with FastAPI + SQLAlchemy integrations, env-driven config

---

## 📦 Optional modules — Tier 2 (high value, larger effort)

- [ ] **websockets** — `/ws` router, connection manager, example broadcast room
- [ ] **redis-cache** — Redis client, `@cache(ttl=...)` decorator, dependency integration
- [ ] **admin-panel** — SQLAdmin (or starlette-admin) wired up for `User`, `Tenant`, and scaffolded resources
- [ ] **api-versioning** — `routes/v1/`, `routes/v2/` structure, mounting helpers, deprecation headers
- [ ] **feature-flags** — `feature_flags` table + service + `require_feature()` dependency

---

## 🛠️ Optional modules — Tier 3 (nice-to-have, scoped)

- [ ] **logging-json** — Structlog + structured logging + request-ID middleware
- [ ] **opentelemetry** — OTel SDK + FastAPI / SQLAlchemy / HTTPx instrumentation + OTLP exporter
- [ ] **prometheus** — `/metrics` endpoint via `prometheus-fastapi-instrumentator`
- [ ] **cors-config** — Replace the current `["*"]` with an env-driven CORS config
- [ ] **i18n** — Babel + `Accept-Language` middleware + example catalogue
- [ ] **rate-limit-redis** — Swap SlowAPI in-memory backend for Redis (multi-instance deploys)
- [ ] **pre-commit** — `.pre-commit-config.yaml` with black / ruff / mypy + `pyproject.toml` config
- [ ] **github-actions** — CI workflows (test + lint + build Docker)
- [ ] **graphql** — Strawberry integrated with SQLAlchemy, base schema with `User` / `Tenant` types
- [ ] **websocket-auth** — JWT auth helpers for WS connections (depends on `websockets`)

---

## 🌐 Optional modules — Tier 4 (specialized, low priority)

- [ ] **mongodb** — Motor / Beanie as an alternative to SQLAlchemy *(probably better as a separate template than a module)*
- [ ] **elasticsearch** — Client + example full-text search
- [ ] **webhooks-outbound** — `webhooks` table + `WebhookService` with HMAC signing and retries via arq
- [ ] **audit-log** — `audit_log` table + middleware that records mutations per user
- [ ] **soft-delete** — `SoftDeleteMixin` + automatic filters on `BaseRepository`

---

## 🧹 Polish & DX

Smaller improvements that don't fit the module system.

- [X] Post-quantum hybrid authentication (`EdDSA+ML-DSA-65` / NIST FIPS 204 ML-DSA-65) for native access & password-reset tokens, with key-generation CLI (`python -m app.security.keys generate`) and opt-in legacy `HS256`
- [X] SQLAlchemy 2.x async migration (`create_async_engine`, `async_sessionmaker`, `AsyncSession`, `asyncpg`, `aiosqlite`, async Alembic, async `seed.py`, and async test suite)
- [ ] `hbk doctor` — diagnostic command (checks env vars, DB connectivity, migrations status, installed modules)
- [ ] `hbk make` flags for partial scaffolds (e.g. `--no-test`, `--no-route`)
- [ ] Better error messages when migrations fail
- [ ] Coverage of `hbk` commands in the test suite

---

*Last updated: 2026-06-01 — see [git history](https://github.com/Neurothread-AI-Lab/hatchback/commits/main/ROADMAP.md) for the latest changes.*
