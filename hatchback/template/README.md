# FastAPI Alembic Boilerplate

This is a boilerplate project for FastAPI with Alembic and SQLAlchemy, featuring a multi-tenant architecture with User and Tenant models.

## Features

- **FastAPI**: Modern, fast (high-performance), web framework for building APIs with Python 3.6+ based on standard Python type hints.
- **SQLAlchemy**: The Python SQL Toolkit and Object Relational Mapper.
- **Alembic**: A lightweight database migration tool for usage with the SQLAlchemy Database Toolkit for Python.
- **Multi-tenancy**: Built-in support for multi-tenant architecture.
- **Authentication**: JWT-based authentication.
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

3.  **Environment Variables**:
    Create a `.env` file in the root directory (copy from `.env.example` if available) and configure your database connection.
    ```env
    DATABASE_USERNAME=postgres
    DATABASE_PASSWORD=postgres
    DATABASE_HOSTNAME=localhost
    DATABASE_PORT=5432
    DATABASE_NAME=boilerplate_db
    # Required: app fails fast at startup if SECRET_KEY is missing, a placeholder, or < 32 chars
    # Generate with: python -c "import secrets; print(secrets.token_urlsafe(32))"
    SECRET_KEY=
    # Comma-separated allowed CORS origins (never use '*' with credentials)
    CORS_ORIGINS=http://localhost:3000,http://localhost:5173,http://localhost:8000
    ```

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
│   ├── services/           # Business logic
│   ├── dependencies.py     # Dependency injection
│   └── main.py             # Application entry point
├── alembic.ini             # Alembic configuration
├── requirements.txt        # Project dependencies
└── README.md               # Project documentation
```
