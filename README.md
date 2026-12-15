![Animated_Logo_GIF_Creation-ezgif com-video-to-gif-converter](https://github.com/user-attachments/assets/2a0bb698-bec4-4501-899e-fd4ab842d132)

**The high-performance, drift-ready boilerplate for FastAPI.**

Hatchback is a powerful CLI tool designed to bootstrap and manage production-ready FastAPI applications. It comes pre-loaded with best practices, security hardening, and a modular architecture that scales.

## ✨ Features

- **🚀 Production Ready**: Async SQLAlchemy 2.0 (`asyncpg`), Pydantic v2, and async Alembic pre-configured.
- **🛡️ Secure by Default**: Post-quantum hybrid (`EdDSA+ML-DSA-65`) token auth, rate limiting (SlowAPI), fail-fast key configuration, and non-root Docker containers.
- **⚡ Blazing Fast**: Optional `uv` support for lightning-fast dependency management.
- **🏗️ Clean Architecture**: Service-Repository pattern for maintainable code.
- **✅ Testing Ready**: Integrated `pytest` setup with `hbk test`.
- **🐳 Dockerized**: Ready-to-deploy `docker-compose` setup with healthchecks.
- **🤖 AI-Powered**: Built-in Agent Skills for GitHub Copilot and VS Code agent mode.
- **🧩 Modular**: Grow projects with `hbk add <module>` &mdash; install integrations like Stripe or Docker into an existing project, no re-init.
- **💳 Stripe Integration (opt-in)**: Checkout sessions, signed webhooks, and `plans`, `subscriptions` & `payments` tables wired into your DB.
- **🏎️ Drift Mode**: A CLI that drives as good as it looks.

## 📦 Installation

> **Requires Python 3.10+** (uses PEP 604 `X | Y` union type syntax in generated modules; CI tests on Python 3.11 and 3.12).

```bash
pip install hatchback
```

If you plan to use `hbk inspect` against a PostgreSQL database, install the optional sync driver extra:

```bash
pip install "hatchback[inspect]"
# or install psycopg / psycopg2-binary directly (SQLite works out of the box)
```

> **Tip:** Use `hbk` as a shortcut for `hatchback` — all commands work with either.
> For example, `hbk make product` is equivalent to `hatchback make product`.

## 🏁 Quick Start

### 1. Initialize a new project

```bash
hbk init my_project_name
```

You will be prompted for:

- Database Name
- Docker inclusion
- **`uv` usage** (if installed, for faster setup)
- **Stripe integration** (opt-in)

**Options:**

- `--use-uv`: Force usage of `uv` for virtualenv creation.
- `--no-docker`: Skip Docker file generation.
- `--stripe` / `--no-stripe`: Include or skip the Stripe payment stack.

### 2. Start the Engine

Before hitting the gas, ensure your database is running and the schema is initialized.

**1. Start Database:**

```bash
cd my_project_name
docker-compose up -d db
```

*(Or configure a local Postgres instance in `.env`)*

**2. Initialize Database:**
Create and apply the first migration for the built-in models (User, Tenant).

```bash
hbk migrate create -m "initial_setup"
hbk migrate apply
```

**3. Run Server:**
Start the development server with hot-reloading.

```bash
hbk run
```

🎉 **Success!** Your API is now live.

- **API Docs**: [http://localhost:8000/docs](http://localhost:8000/docs)
- **ReDoc**: [http://localhost:8000/redoc](http://localhost:8000/redoc)

### 3. Scaffold Resources

Don't write boilerplate. Generate Models, Schemas, Repositories, Services, and Routes in one go.
Hatchback automatically registers your new routes and services, so they are ready to use immediately.

```bash
hbk make product
```

### 4. Remove Resources

Changed your mind? Remove a scaffolded resource and clean up all imports automatically.

```bash
hbk remove product          # asks for confirmation
hbk remove product --force  # skips confirmation
```

### 5. Manage Migrations

Wrapper around Alembic to keep your database in sync.

```bash
# Create a migration
hbk migrate create -m "add products table"

# Apply migrations
hbk migrate apply

# Rollback the last migration
hbk migrate downgrade

# Rollback multiple steps
hbk migrate downgrade -r -2

# Rollback everything
hbk migrate downgrade -r base
```

### 6. Seed Data

Populate your database with initial data (default tenant and admin user).

```bash
hbk seed
```

Pass `--password <secret>` or set `ADMIN_PASSWORD` in your environment to override the default admin password from `seeds.json` without modifying `seeds.json`.

### 7. Import Existing Database

Have an existing database? Hatchback can inspect it and generate your entire project architecture automatically.

```bash
# Output models only to a file
hbk inspect --url postgresql://user:pass@localhost:5432/mydb --output app/models/legacy.py

# Full Scaffold Mode (Recommended)
# Generates Models, Services, Repositories, Schemas, and Routes for every table
hbk inspect --scaffold --url postgresql://user:pass@localhost:5432/mydb
```

`hbk inspect` accepts `postgres://`, `postgresql://`, `sqlite://`, and async URLs (`postgresql+asyncpg://`, `sqlite+aiosqlite://`) by converting them to a sync driver URL for `sqlacodegen`. SQLite works out of the box; PostgreSQL requires an installed sync driver (`psycopg`, `psycopg2`, or `pip install "hatchback[inspect]"`).

### 8. Upgrade Existing Projects

After upgrading Hatchback, sync the latest agent skills and infrastructure files into your project.

```bash
pip install --upgrade hatchback
hbk upgrade
```

This syncs new files (like agent skills) without touching your Docker config, user code, or environment files.

### 9. Run Tests

Hatchback projects come with `pytest` configured.

```bash
hbk test
```

## 🏗️ Architecture Explained

Hatchback follows a **Service-Repository** pattern to keep your code modular and testable.

1. **Routes (`app/routes/`)**: Handle HTTP requests/responses and dependency injection. They delegate business logic to Services.
2. **Services (`app/services/`)**: Contain the business logic. They orchestrate data operations using Repositories.
3. **Repositories (`app/repositories/`)**: Handle direct database interactions (CRUD). They abstract the SQL/ORM details from the rest of the app.
4. **Models (`app/models/`)**: SQLAlchemy database definitions.
5. **Schemas (`app/schemas/`)**: Pydantic validation and serialization schemas.

## 🤖 Agent Skills

Hatchback projects ship with built-in [Agent Skills](https://docs.github.com/en/copilot/concepts/agents/about-agent-skills) in `.github/skills/`:

- **`hatchback`** — Full project overview, CLI commands, database config, auth system, and conventions.
- **`clean-architecture`** — Layered architecture rules, code examples, anti-patterns, and testing patterns.
- **`stripe`** — *(only when initialized with `--stripe`)* Stripe conventions: required metadata, webhook events, the `Plan` / `Subscription` / `Payment` models, and required env vars.

These help AI coding assistants (GitHub Copilot, VS Code agent mode) understand your project structure and follow established patterns automatically.

## 💳 Stripe Integration (opt-in)

Enable Stripe at init time **or add it later** to an existing project &mdash; it ships as an [optional module](#-optional-modules-hbk-add):

```bash
hbk init my_project --stripe   # at init time
hbk add stripe                  # or later, in an existing project
```

This adds:

- `stripe` to `requirements.txt`
- `STRIPE_API_KEY` and `STRIPE_WEBHOOK_SECRET` to `.env` / `.env.example`
- `app/services/payment.py` — `PaymentService` wrapping the Stripe SDK + persistence helpers
- `app/routes/payment.py` — endpoints:
  - `GET  /payments/plans` — list active plans
  - `GET  /payments/subscriptions/me` — current tenant's subscriptions
  - `GET  /payments/me` — current tenant's payments
  - `POST /payments/checkout-session` — create a Stripe Checkout Session (auto-tags `tenant_id` & `user_id` in metadata)
  - `POST /payments/webhook` — verified Stripe webhook receiver (persists events)
- `app/models/{plan,subscription,payment}.py` + matching repositories
- Three new tables on the next migration: `plans`, `subscriptions`, `payments`

After init, set your keys in `.env` and run:

```bash
hbk migrate create -m "add stripe tables"
hbk migrate apply
```

> **Webhook events persisted:** `checkout.session.completed`, `payment_intent.succeeded|payment_failed|canceled`, and `customer.subscription.created|updated|deleted`. They are linked back to your tenant via the `tenant_id` metadata that the checkout endpoint sets automatically.

## 🧩 Optional Modules (`hbk add`)

Hatchback ships integrations as **opt-in modules** so you can grow a project after `init` without re-bootstrapping it.

```bash
hbk add --list        # see what's available
hbk add stripe        # add Stripe to an existing project
hbk add docker        # add Dockerfile + docker-compose.yml
hbk remove stripe     # uninstall (same command as for scaffolded resources; auto-detected)
```

Every module is described by a `module.json` manifest and the installer takes care of:

- copying files into the project
- appending pip packages to `requirements.txt` (encoding-preserving: utf-8 / utf-8-sig / utf-16)
- adding env vars to `.env` and `.env.example` (only the missing ones)
- registering routes in `app/routes/__init__.py`
- registering models / repositories / services in their `__init__.py`
- recording the install in `.hatchback/modules.json` so `hbk remove` can cleanly undo it

Current modules: `stripe`, `docker`. See [ROADMAP.md](./ROADMAP.md) for what's next.

## 📂 Project Structure

```
my_project/
├── .github/
│   └── skills/       # Agent Skills for AI assistants
├── app/
│   ├── config/       # Database, Security, Limiter config
│   ├── models/       # SQLAlchemy Database Models
│   ├── schemas/      # Pydantic Data Schemas
│   ├── security/     # Post-Quantum (EdDSA+ML-DSA-65) Keys & Tokens
│   ├── repositories/ # Data Access Layer (CRUD)
│   ├── services/     # Business Logic
│   ├── routes/       # API Endpoints
│   ├── dependencies.py
│   └── main.py
├── alembic/          # Database Migrations
├── tests/            # Pytest Suite
├── docker-compose.yml
└── requirements.txt
```

## 🛡️ Security Features

- **Post-Quantum Hybrid Auth (Default)**: Access and password-reset tokens are signed with composite **Ed25519 + NIST FIPS 204 ML-DSA-65** (`EdDSA+ML-DSA-65`) via PyCA `cryptography>=48.0.0`. Both classical and post-quantum signatures must verify, with strict algorithm pinning (no `alg: "none"` or downgrade/confusion), strict JSON parsing (no duplicate keys or `NaN`/`Infinity`), UTC `iat`/`nbf`/`exp` with configurable `AUTH_TOKEN_LEEWAY_SECONDS` (default `30`), `iss`/`aud`, `kid`, and `access` vs `reset_password` token-type isolation.
  - Generate persistent keys inside a generated project with `venv/bin/python -m app.security.keys generate --out-dir keys` (or `--format env`).
  - **Fail-closed startup**: `lifespan` validates token configuration (`get_token_manager()`) and verifies database connectivity (`check_database_connection()` via `SELECT 1`, skipped when `APP_ENV=test`/`testing` or `SKIP_DB_STARTUP_CHECK=1`) at boot. Ephemeral keys are only generated when `APP_ENV` (or `ENVIRONMENT` / `FASTAPI_ENV`) is explicitly `development`, `dev`, `local`, `test`, or `testing` (or `ALLOW_EPHEMERAL_PQ_KEYS=1`). Unset, `staging`, and `production` fail fast if signing/verification keys are missing.
  - **Zero-downtime key rotation**: Configure `PQ_VERIFY_KEYS_PATH` or `PQ_VERIFY_KEYS_B64` (JSON array of public key bundles) alongside your active signing key; tokens are dispatched strictly by header `kid` and `*_PATH` key files reload automatically when updated on disk.
  - **Token size & HTTP headers**: `EdDSA+ML-DSA-65` tokens are **~5.0 KB** (~4,991 chars; `ML-DSA-65` ~4,903 chars; `HS256` ~480 chars). Because PQ tokens **exceed the 4,096-byte RFC 6265 browser cookie limit** (and HTTP/2's 4,096-byte default HPACK table), always send them in the `Authorization: Bearer <token>` header—never in cookies—and ensure reverse proxies allow >= 8 KB request headers.
  - **Breaking HS256 migration**: Pre-PR #3 `HS256` tokens contained only user claims and `exp` (no `iat`/`iss`/`aud`/`type`), and upgrading without `.env` changes defaults to `EdDSA+ML-DSA-65`. Existing `HS256` deployments can migrate by setting `AUTH_TOKEN_ALGORITHM=HS256`, a strong `SECRET_KEY` (>= 32 chars and non-placeholder, enforced in **all** environments), and `AUTH_ACCEPT_LEGACY_HS256_TOKENS=true` (enabled by default in `HS256` mode; disable once pre-upgrade tokens expire).
  - **Threat model**: Digital signatures are not subject to harvest-now-decrypt-later; PQ signing provides forward-safety of token authenticity against future cryptographically relevant quantum computers (CRQCs) and crypto-agility today. Pair with TLS 1.3 (and PQ key exchange at your proxy/CDN) for transport confidentiality.
- **Password Hashing**: Uses **bcrypt** (symmetric/hash-based Eksblowfish, not threatened by Shor's algorithm) with constant-cost dummy-hash timing mitigation, offloaded off the event loop via `asyncio.to_thread`.
- **Rate Limiting**: Built-in protection against brute-force attacks.
- **Docker Security**: Runs as a non-root user to prevent container breakout.

## 🔧 CLI Reference

| Command                          | Description                                                                      |
| -------------------------------- | -------------------------------------------------------------------------------- |
| `hbk init <name>`              | Initialize a new project (add `--stripe` for payments)                         |
| `hbk add <module>`             | Install an optional module into the current project (e.g.`stripe`, `docker`) |
| `hbk add --list`               | List available optional modules                                                  |
| `hbk run`                      | Start dev server with hot-reload                                                 |
| `hbk make <resource>`          | Scaffold a new resource                                                          |
| `hbk remove <resource\|module>` | Remove a scaffolded resource or uninstall a module (auto-detected)               |
| `hbk migrate create -m "msg"`  | Create a new Alembic migration                                                   |
| `hbk migrate apply`            | Apply pending migrations                                                         |
| `hbk migrate downgrade`        | Rollback last migration (`-r -2` for multiple)                                 |
| `hbk seed`                     | Seed database with initial data                                                  |
| `hbk inspect --url <db_url>`   | Inspect existing DB and generate models                                          |
| `hbk upgrade`                  | Sync latest skills and infra files                                               |
| `hbk test`                     | Run the test suite                                                               |

## 🔄 Migrating an existing generated project to async

Projects generated with Hatchback now use **Async SQLAlchemy 2.x** (`create_async_engine`, `async_sessionmaker`, `AsyncSession`, `asyncpg`, and `aiosqlite` for tests). Key breaking changes when upgrading an older generated project:

- **Drivers & URLs**: Replaces `psycopg2-binary` and `sqlalchemy-utils` with `sqlalchemy[asyncio]>=2.0.0`, `asyncpg`, `aiosqlite`, and `pytest-asyncio`; `app/config/settings.py` normalizes `DATABASE_URL` schemes to `postgresql+asyncpg://` / `sqlite+aiosqlite://`.
- **Async ORM & Call Stack**: `AsyncSession` (`expire_on_commit=False`), `async def` repositories/services/routes using SQLAlchemy 2.0 `select(...)`, `lazy="selectin"` / `selectinload(...)` on accessed relationships, and `await engine.dispose()` on shutdown.
- **Tooling & Tests**: Async `alembic/env.py` (`connection.run_sync`) and `seed.py` (`asyncio.run`), plus `pytest-asyncio` + `httpx.AsyncClient` (`ASGITransport(app=app)`) in `tests/conftest.py`.

👉 **Follow the full step-by-step guide in [docs/upgrading/async-sqlalchemy.md](./docs/upgrading/async-sqlalchemy.md)** *(if upgrading from a pre-post-quantum-auth project, apply `docs/upgrading/post-quantum-auth.md` first — see the ordering note in the guide)*.

## 🗺️ Roadmap

Track upcoming features and the catalogue of optional modules (Stripe✓, Docker✓, OAuth, S3, Celery, Sentry and more) in [ROADMAP.md](./ROADMAP.md). Contributions welcome &mdash; every module is a good first PR.

---

*Built with 💖 and 🏎️ by Ignacio Bares(nachovoss) and the Hatchback Team.*

## Support

Hatchback is an open-source project. If you'd like to support the development, you can donate via Bitcoin:

**BTC Address:** \bc1q9fznxyf0skq8ux5ysrggw3veuqf92xtr25cccq\

![Bitcoin QR Code](https://api.qrserver.com/v1/create-qr-code/?size=150x150&data=bc1q9fznxyf0skq8ux5ysrggw3veuqf92xtr25cccq)

Thank you for your support!
