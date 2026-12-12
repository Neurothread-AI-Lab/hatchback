# FastAPI Alembic Boilerplate

This is a boilerplate project for FastAPI with Alembic and SQLAlchemy, featuring a multi-tenant architecture with User and Tenant models.

## Features

- **FastAPI**: Modern, fast (high-performance), web framework for building APIs with Python 3.6+ based on standard Python type hints.
- **SQLAlchemy**: The Python SQL Toolkit and Object Relational Mapper.
- **Alembic**: A lightweight database migration tool for usage with the SQLAlchemy Database Toolkit for Python.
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
    AUTH_TOKEN_ALGORITHM=EdDSA+ML-DSA-65
    PQ_SIGNING_KEY_PATH=keys/pq_private.json
    PQ_PUBLIC_KEY_PATH=keys/pq_public.json
    ```
    > **Note:** In development (`APP_ENV=development`), if no PQ keys are configured, the app generates an ephemeral in-memory keypair with a loud warning (tokens invalidate on restart). In production (`APP_ENV=production`), missing keys fail fast at startup. Never commit private keys to git.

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
- **Legacy Compatibility (`HS256`, opt-in)**: Set `AUTH_TOKEN_ALGORITHM=HS256` and provide a strong `SECRET_KEY` (no insecure default fallback; missing or placeholder secrets fail fast).
- **Token Format & Strict Verification**: Compact JWT-like `header.payload.signature` with unpadded base64url, explicit `alg`, `typ="JWT"`, `kid`, timezone-aware UTC `iat`/`nbf`/`exp`, `iss`/`aud`, and strict `type` separation (`access` vs `reset_password` — reset tokens cannot authenticate API requests and access tokens cannot reset passwords). Algorithm confusion (`alg: "none"`, HS256-with-public-key, hybrid-to-single downgrade) is strictly rejected.
- **Password Hashing**: Passwords continue to use **bcrypt** (Blowfish-based Eksblowfish). Shor's algorithm threatens asymmetric factoring/discrete-log schemes, not symmetric/hash-based password stretching; Grover's algorithm provides at most a quadratic offline brute-force speedup, which is mitigated by bcrypt's work factor and password entropy.

### Key Generation & Configuration

```bash
# Write keys/pq_private.json (chmod 0600) and keys/pq_public.json (chmod 0644)
python -m app.security.keys generate --out-dir keys

# Or emit base64-encoded bundles for .env / Kubernetes Secrets / AWS Secrets Manager
python -m app.security.keys generate --format env
```

Verifier-only services can be configured with only `PQ_PUBLIC_KEY_PATH` (or `PQ_PUBLIC_KEY_B64`).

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
STRIPE_WEBHOOK_SECRET=whsec_...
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
