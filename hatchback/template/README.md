# FastAPI Alembic Boilerplate

This is a boilerplate project for FastAPI with Alembic and SQLAlchemy, featuring a multi-tenant architecture with User and Tenant models.

## Features

- **FastAPI**: Modern, fast (high-performance), web framework for building APIs with Python 3.10+ (uses PEP 604 `X | Y` union syntax; CI tests Python 3.11 and 3.12).
- **Async SQLAlchemy 2.x**: Non-blocking ORM via `AsyncSession`, `create_async_engine`, `async_sessionmaker`, and `asyncpg` (`aiosqlite` for tests).
- **Alembic**: Database migration tool configured for async online (`connection.run_sync`) and offline migrations.
- **Multi-tenancy**: Built-in support for multi-tenant architecture.
- **Authentication**: Post-quantum hybrid (`EdDSA+ML-DSA-65`) bearer tokens by default, with bcrypt password hashing and optional legacy `HS256` compatibility.
- **Repository Pattern**: Clean architecture using the repository pattern.

## Setup

1.  **Create a virtual environment**:
    ```bash
    python -m venv venv
    source venv/bin/activate  # On Windows: venv\Scripts\activate
    ```

2.  **Install dependencies**:
    ```bash
    pip install -r requirements.txt
    ```

3.  **Environment Variables & Signing Keys**:
    Create a `.env` file in the root directory (copy from `.env.example` if available), configure your database connection, and generate persistent post-quantum signing keys:
    ```bash
    python -m app.security.keys generate --out-dir keys
    ```
    Or output base64 env vars directly for container/secret-manager deployments:
    ```bash
    python -m app.security.keys generate --format env
    ```
    ```env
    DATABASE_USERNAME=postgres
    DATABASE_PASSWORD=postgres
    DATABASE_HOSTNAME=localhost
    DATABASE_PORT=5432
    DATABASE_NAME=boilerplate_db
    # Optional full DATABASE_URL (postgresql:// / postgres:// normalized to postgresql+asyncpg://):
    # DATABASE_URL=postgresql+asyncpg://postgres:postgres@localhost:5432/boilerplate_db
    # Async PostgreSQL connection pool tuning (ignored for SQLite):
    DATABASE_POOL_SIZE=10
    DATABASE_POOL_SIZE_OVERFLOW=10
    APP_ENV=development
    AUTH_TOKEN_ALGORITHM=EdDSA+ML-DSA-65
    AUTH_TOKEN_LEEWAY_SECONDS=30
    PQ_SIGNING_KEY_PATH=keys/pq_private.json
    PQ_PUBLIC_KEY_PATH=keys/pq_public.json
    # Required only when AUTH_TOKEN_ALGORITHM=HS256 (enforced in all environments; fails fast if missing, placeholder, or < 32 chars):
    # Generate with: python -c "import secrets; print(secrets.token_urlsafe(48))"
    # SECRET_KEY=
    # Comma-separated allowed CORS origins (never use '*' with credentials)
    CORS_ORIGINS=http://localhost:3000,http://localhost:5173,http://localhost:8000
    ```
    > **Note:** Ephemeral in-memory keys are generated ONLY when `APP_ENV` (or `ENVIRONMENT` / `FASTAPI_ENV`) is explicitly `development`, `dev`, `local`, `test`, or `testing` (or `ALLOW_EPHEMERAL_PQ_KEYS=1`). Unset, `staging`, and `production` fail fast at startup (`lifespan`) if keys are missing. `lifespan` also runs a `SELECT 1` database connectivity check (skipped when `APP_ENV` is `test`/`testing` or `SKIP_DB_STARTUP_CHECK=1`). Never commit private keys to git (`.gitignore` and `.dockerignore` exclude `keys/`, `pq_private*.json`, `*.key`, and `.env`).

4.  **Database Migrations**:
    ```bash
    # Create a new migration
    hatchback migrate create -m "Initial migration"
    # Or manually: alembic revision --autogenerate -m "Initial migration"

    # Apply migrations
    hatchback migrate apply
    # Or manually: alembic upgrade head
    ```

5.  **Run the application**:
    ```bash
    hatchback run
    # Or manually: uvicorn app.main:app --reload
    ```

6.  **Seed Data**:
    ```bash
    hatchback seed
    # Or override the default admin password from seeds.json via env / --password:
    ADMIN_PASSWORD="your-strong-password" python seed.py
    ```

7.  **Run Tests**:
    ```bash
    hatchback test
    # Or manually: pytest
    ```

## Post-Quantum Authentication

Hatchback signs native access and password-reset tokens using **hybrid post-quantum signatures** (`EdDSA+ML-DSA-65`) via PyCA `cryptography>=48.0.0` (OpenSSL 3.5+):

- **Hybrid Composite Scheme (`EdDSA+ML-DSA-65`, default)**: Combines classical RFC 8032 **Ed25519** (64 bytes) with NIST **FIPS 204 ML-DSA-65** (3,309 bytes) and FIPS 204 domain-separation context binding. **Both** signatures must verify over `base64url(header).base64url(payload)`, so token authenticity holds unless *both* classical elliptic-curve and post-quantum lattice assumptions are broken.
- **Pure Post-Quantum (`ML-DSA-65`, opt-in)**: Set `AUTH_TOKEN_ALGORITHM=ML-DSA-65` for NIST FIPS 204 ML-DSA-65 only.
- **Legacy Compatibility & Breaking Migration (`HS256`, opt-in)**: Set `AUTH_TOKEN_ALGORITHM=HS256` and provide a strong `SECRET_KEY` (enforced in **all** environments; missing, placeholder, or `<32`-character secrets fail fast at startup). **Breaking claim-schema change**: pre-PR #3 `HS256` tokens lacked `iat`, `iss`, `aud`, and `type`, and new deployments default to `EdDSA+ML-DSA-65`. To accept in-flight pre-upgrade `HS256` access tokens during a migration window, keep `AUTH_ACCEPT_LEGACY_HS256_TOKENS=true` (enabled by default in `HS256` mode; enforces signature and `exp`, treats missing `type` as `access` only) and set it to `false` once legacy tokens expire.
- **Token Format & Strict Verification**: Compact JWT-like `header.payload.signature` with unpadded base64url, explicit `alg`, `typ="JWT"`, printable-ASCII `kid` (`<= 128` chars), strict JSON parsing (rejecting duplicate keys and `NaN`/`Infinity`), timezone-aware UTC `iat`/`nbf`/`exp` with `AUTH_TOKEN_LEEWAY_SECONDS` (default `30`s), `iss`/`aud`, and strict `type` separation (`access` vs `reset_password` — reset tokens cannot authenticate API requests and access tokens cannot reset passwords). Algorithm confusion (`alg: "none"`, HS256-with-public-key, hybrid-to-single downgrade) is strictly rejected.
- **Token Size & Transport**: `EdDSA+ML-DSA-65` tokens are **~4,991 chars (~5.0 KB)** (`ML-DSA-65` **~4,903 chars**, `HS256` **~480 chars**). Because PQ tokens **exceed RFC 6265's 4,096-byte browser cookie limit** (and HTTP/2's 4,096-byte default HPACK table), always pass them via the `Authorization: Bearer <token>` header—never in cookies—and configure reverse proxies for >= 8 KB headers (e.g. Nginx `large_client_header_buffers`).
- **Password Hashing**: Passwords continue to use **bcrypt** (Blowfish-based Eksblowfish). Shor's algorithm threatens asymmetric factoring/discrete-log schemes, not symmetric/hash-based password stretching; Grover's algorithm provides at most a quadratic offline brute-force speedup, which is mitigated by bcrypt's work factor and password entropy.

### Key Generation, Rotation & Configuration

```bash
# Write keys/pq_private.json (chmod 0600) and keys/pq_public.json (chmod 0644)
python -m app.security.keys generate --out-dir keys

# Or emit base64-encoded bundles for .env / Kubernetes Secrets / AWS Secrets Manager
python -m app.security.keys generate --format env
```

Verifier-only services can be configured with only `PQ_PUBLIC_KEY_PATH` (or `PQ_PUBLIC_KEY_B64`), or a verification keyring via `PQ_VERIFY_KEYS_PATH` / `PQ_VERIFY_KEYS_B64` (JSON array of public key bundles). During zero-downtime key rotation, configure the new signing key (`PQ_SIGNING_KEY_*`) plus previous/next public keys in `PQ_VERIFY_KEYS_*`; verification dispatches strictly by header `kid` (unknown or missing `kid` is rejected), and updating `*_PATH` files on disk reloads automatically without restarting.

### Threat Model

- **What this protects against**: Future cryptographically relevant quantum computers (CRQCs) capable of forging classical asymmetric tokens (RSA/ECDSA/Ed25519) once deployed, plus crypto-agility readiness (key IDs, explicit algorithm pinning, FIPS 204 standardization). Note that "harvest-now, decrypt-later" applies to *encryption/key-exchange*, not digital signatures — you cannot retroactively forge an already-expired token, so the benefit for authentication is forward-safety of token authenticity and long-lived signing/verification infrastructure without an emergency migration.
- **What you still need**: Always terminate HTTPS with **TLS 1.3** (ideally with hybrid PQ key exchange such as `X25519MLKEM768` at your reverse proxy / load balancer) to protect bearer tokens and credentials in transit.

## Stripe Integration (optional)

If this project was generated with `hbk init --stripe` (or you ran `hbk add stripe` later),
it includes a complete payment stack:

- `app/services/payment.py` — Stripe SDK wrapper + DB persistence
- `app/routes/payment.py` — checkout session, webhook, and read endpoints
- `app/models/{plan,subscription,payment}.py` — DB tables for plans, subscriptions, payments

**Required environment variables** (already present in `.env` / `.env.example`):

```env
STRIPE_API_KEY=sk_test_...
# Required for webhooks: set your real signing secret from Stripe Dashboard or `stripe listen`
# (empty or placeholder values fail fast with HTTP 500)
STRIPE_WEBHOOK_SECRET=
FRONTEND_URL=http://localhost:3000
STRIPE_ALLOWED_REDIRECT_ORIGINS=http://localhost:3000,http://localhost:5173
```

**Endpoints:**

| Method | Path | Description |
|---|---|---|
| GET | `/payments/plans` | List active plans |
| GET | `/payments/subscriptions/me` | Current tenant's subscriptions |
| GET | `/payments/me` | Current tenant's payments |
| POST | `/payments/checkout-session` | Create a Stripe Checkout Session (auth required) |
| POST | `/payments/webhook` | Stripe webhook receiver (signature-verified) |

> Populate the `plans` table with rows whose `stripe_price_id` matches a real Stripe Price.
> The checkout endpoint sets `tenant_id` and `user_id` in the session metadata so the webhook
> can link the resulting `Subscription` / `Payment` rows back to your data automatically.

For local development, forward events with the Stripe CLI:

```bash
stripe listen --forward-to http://localhost:8000/payments/webhook
```

## Adding Optional Modules

You can extend this project at any time by installing optional Hatchback modules:

```bash
hbk add --list       # see what's available
hbk add stripe       # add the Stripe payment stack
hbk add docker       # add Dockerfile + docker-compose.yml
hbk remove stripe    # uninstall a module (auto-detected vs scaffolded resources)
```

The installer wires up `requirements.txt`, `.env`, routes and models for you, and tracks
installs in `.hatchback/modules.json` so they can be cleanly removed later. After adding
a module that ships SQLAlchemy models, generate a migration:

```bash
hbk migrate create -m "add <module> tables"
hbk migrate apply
```

## Migrating an existing generated project to async

Projects generated with Hatchback now use **Async SQLAlchemy 2.x** (`create_async_engine`, `async_sessionmaker`, `AsyncSession`, `asyncpg`, and `aiosqlite` for tests). Key breaking changes when upgrading an older generated project:

- **Drivers & URLs**: Replaces `psycopg2-binary` and `sqlalchemy-utils` with `sqlalchemy[asyncio]>=2.0.0`, `asyncpg`, `aiosqlite`, and `pytest-asyncio`; `app/config/settings.py` normalizes `DATABASE_URL` schemes to `postgresql+asyncpg://` / `sqlite+aiosqlite://`.
- **Async ORM & Call Stack**: `AsyncSession` (`expire_on_commit=False`), `async def` repositories/services/routes using SQLAlchemy 2.0 `select(...)`, `lazy="selectin"` / `selectinload(...)` on accessed relationships, and `await engine.dispose()` on shutdown.
- **Tooling & Tests**: Async `alembic/env.py` (`connection.run_sync`) and `seed.py` (`asyncio.run`), plus `pytest-asyncio` + `httpx.AsyncClient` (`ASGITransport(app=app)`) in `tests/conftest.py`.

Follow the full step-by-step migration guide in [docs/upgrading/async-sqlalchemy.md](../../docs/upgrading/async-sqlalchemy.md) *(if upgrading from a pre-post-quantum-auth project, apply the post-quantum auth upgrade guide first — see the ordering note in the guide)*.

## Project Structure

```
fastapi-alembic-boilerplate/
├── alembic/                # Alembic migration scripts
├── app/
│   ├── config/             # Configuration files
│   ├── models/             # SQLAlchemy models
│   ├── repositories/       # Data access layer
│   ├── routes/             # API endpoints
│   ├── schemas/            # Pydantic schemas
│   ├── security/           # Post-quantum (EdDSA+ML-DSA-65) key & token management
│   ├── services/           # Business logic
│   ├── dependencies.py     # Dependency injection
│   └── main.py             # Application entry point
├── alembic.ini             # Alembic configuration
├── requirements.txt        # Project dependencies
└── README.md               # Project documentation
```
