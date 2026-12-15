# Upgrading Existing Hatchback Projects to Post-Quantum Auth & Security Hardening

This guide walks you through upgrading an existing FastAPI project generated with an older version of **Hatchback** (v0.3.0 or earlier, before PR #4 audit fixes and PR #3 post-quantum authentication) to adopt:

- **Hybrid Post-Quantum Authentication (`EdDSA+ML-DSA-65`)**: Ed25519 + NIST FIPS 204 ML-DSA-65 tokens via PyCA `cryptography>=48.0.0`, replacing `python-jose`.
- **Fail-Fast Key & Configuration Validation**: Startup validation in FastAPI `lifespan`, environment-gated ephemeral keys, strict `SECRET_KEY` and `CORS_ORIGINS` enforcement.
- **Zero-Downtime Key Rotation**: Multi-key verification keyring (`PQ_VERIFY_KEYS_*`) dispatched by header `kid` with automatic disk-reload support.
- **Audit Security & Reliability Fixes (PR #4)**: Role-escalation prevention on `/auth/register`, `super_admin` RBAC & pagination on `/tenants`, hardened `/tenants/lookup`, active tenant checks, Stripe webhook idempotency & redirect validation, Docker `HEALTHCHECK` without `curl`, and `hbk test` exit code propagation.

> **Upgrading to Async SQLAlchemy too?**
> If you also plan to adopt Hatchback's async SQLAlchemy stack, **complete this guide first**, verify everything passes, and then apply the separate async upgrade guide (`docs/upgrading/async-sqlalchemy.md`, which lands with the async SQLAlchemy PR) **after** this one.

> **No database migrations required:** Neither PR #3 nor PR #4 changes SQLAlchemy models or database columns. No `alembic` revision is needed for this upgrade.

---

## Table of Contents

- [Automated Migration (`hbk migrate-post-quantum`)](#automated-migration-hbk-migrate-post-quantum)
- [Who Needs This Guide](#who-needs-this-guide)
- [Prerequisites](#prerequisites)
- [Back Up First](#back-up-first)
- [Step 1: Update Dependencies](#step-1-update-dependencies)
- [Step 2: Configure Settings & Environment Variables](#step-2-configure-settings--environment-variables)
- [Step 3: Generate & Store Post-Quantum Keys](#step-3-generate--store-post-quantum-keys)
- [Step 4: Files to Copy or Adapt](#step-4-files-to-copy-or-adapt)
- [Step 5: Zero-Downtime Rollout Plan](#step-5-zero-downtime-rollout-plan)
- [Step 6: Zero-Downtime Key Rotation](#step-6-zero-downtime-key-rotation)
- [Step 7: Token Size & Reverse Proxy / Client Implications](#step-7-token-size--reverse-proxy--client-implications)
- [Step 8: Docker, `.dockerignore`, and `.gitignore`](#step-8-docker-dockerignore-and-gitignore)
- [Step 9: Breaking & Behavior Changes (PR #4 & PR #3)](#step-9-breaking--behavior-changes-pr-4--pr-3)
- [Migration Checklist](#migration-checklist)
- [Verification & Testing](#verification--testing)
- [Rollback Procedure](#rollback-procedure)
- [Troubleshooting](#troubleshooting)

---

## Automated Migration (`hbk migrate-post-quantum`)

Starting with **Hatchback v0.4.1** ([hatchback.dev](https://hatchback.dev)), you can automate most of this upgrade with `hbk migrate-post-quantum`. It safely replaces unmodified pre-0.4.0 template files, backs up every modified file under `.hatchback-backup/`, and never overwrites user-customized code (writing `<file>.hatchback-new` alongside your file with a `diff -u` command instead).

**Always preview with `--dry-run` first:**

```bash
pip install --upgrade hatchback

# 1. Preview every change without modifying files, git, or keys
hbk migrate-post-quantum --dry-run

# 2. Interactive migration (prompts for Phase A/B and key format)
hbk migrate-post-quantum

# 3. Non-interactive Stage B cutover with local key files
hbk migrate-post-quantum --yes --phase b --key-format files

# 4. Non-interactive Stage A (HS256 legacy compatibility window)
hbk migrate-post-quantum --yes --phase a
```

### Command Flags

| Flag | Description |
|---|---|
| `--project-dir PATH` | Path to the Hatchback project root (default: current working directory). |
| `-y`, `--yes` | Non-interactive mode (defaults to Phase B and `--key-format files`). |
| `--dry-run` | Print what would change without modifying any files, backups, git, or keys. |
| `--phase {a,b}` | Rollout phase: `a` (`HS256` + `AUTH_ACCEPT_LEGACY_HS256_TOKENS=true`) or `b` (`EdDSA+ML-DSA-65`). |
| `--key-format {files,env}` | Phase B key output: `files` (`keys/pq_*.json`) or `env` (mode `0600` `.env.pq.generated`). |
| `--skip-git` | Skip creating git tag `pre-pq-auth-upgrade` and branch `chore/upgrade-pq-auth`. |
| `--skip-pip-upgrade` | Skip prompting to run `pip install --upgrade hatchback`. |
| `--skip-install` | Skip uninstalling `python-jose` and reinstalling `requirements.txt`. |
| `--skip-tests` | Skip running `APP_ENV=test pytest -q`. |
| `--skip-verify` | Skip the clean-environment `APP_ENV=production` fail-fast check. |

### What Is Automated vs. Manual (Mapped to Guide Steps)

| Step | Automation Level | Guide Section | What `hbk migrate-post-quantum` Does |
|---|---|---|---|
| **1. Back up** | Partial | [Back Up First](#back-up-first) | Offers/creates git tag `pre-pq-auth-upgrade` & branch `chore/upgrade-pq-auth`; backs up modified files (`.env` at `0600`) to `.hatchback-backup/`; prints `pg_dump` command (never executes it). |
| **2. Python `>= 3.10`** | Automated | [Prerequisites](#prerequisites) | Verifies current and project `venv` Python `>= 3.10`; fails fast otherwise. |
| **3. CLI & Skills sync** | Automated | [Who Needs This Guide](#who-needs-this-guide) | Uses installed `hatchback` templates (re-execing automatically if an interactive `pip install --upgrade hatchback` changes the installed version) and syncs `.github/skills/` (including Stripe skill if present). |
| **4. Dependencies** | Automated | [Step 1](#step-1-update-dependencies) | Replaces `python-jose[cryptography]` with `cryptography>=48.0.0` and pins unconstrained `sqlalchemy` to `sqlalchemy>=2.0,<2.1` (for non-async projects) in `requirements.txt` & `pyproject.toml`, reinstalls (unless `--skip-install`), and verifies `mldsa` import. |
| **5. `app/security/`** | Automated | [Step 4](#step-4-files-to-copy-or-adapt) | Copies `app/security/{__init__,keys,tokens}.py` (prompts or emits `.hatchback-new` if a differing file already exists). |
| **6. App & Optional files** | Automated / Safe `.hatchback-new` | [Step 4](#step-4-files-to-copy-or-adapt) | Auto-upgrades unmodified historical template files (core + optional Stripe/Docker if present), skips already-migrated files, and writes `<file>.hatchback-new` + `diff -u` instructions for customized files. |
| **7. Ignore files** | Automated | [Step 8](#step-8-docker-dockerignore-and-gitignore) | Idempotently appends `.env`, `.env.*`, `!.env.example`, `keys/`, `pq_private*.json`, `*.key`, `.hatchback-backup/` to `.gitignore` (and `.dockerignore` if present). |
| **8. `.env` & `.env.example`** | Automated | [Step 2](#step-2-configure-settings--environment-variables) | Adds missing env vars per chosen phase without overwriting unrelated values; in `--phase b`, backs up `.env` and switches Phase A's `AUTH_TOKEN_ALGORITHM=HS256` / `AUTH_ACCEPT_LEGACY_HS256_TOKENS=true` to `EdDSA+ML-DSA-65` / `false` (confirming interactively or auto-accepting with `--yes`, while preserving custom algorithms); warns on unsafe `CORS_ORIGINS=*`. |
| **9. Key generation** | Automated (Phase B) | [Step 3](#step-3-generate--store-post-quantum-keys) | Runs `python -m app.security.keys generate` (`keys/*.json` or `0600` `.env.pq.generated`) without overwriting existing keys or printing private key material. Skipped in Phase A. |
| **10. Tests & `pytest`** | Automated / Safe `.hatchback-new` | [Verification & Testing](#verification--testing) | Safe-merges hermetic `tests/*` (isolated from `.env` auth settings) and runs `APP_ENV=test pytest -q` (unless `--skip-tests`). |
| **11. Clients & Proxies** | Manual (Checklist) | [Step 7](#step-7-token-size--reverse-proxy--client-implications) | Prints cookie/header checklist (`~5 KB` tokens, `>= 8–16 KB` proxy headers) and warns if project Nginx configs omit `large_client_header_buffers`. |
| **12. Two-phase rollout** | Partial / Guidance | [Step 5](#step-5-zero-downtime-rollout-plan) | Validates `SECRET_KEY >= 32` chars in Phase A (never prints or invents secrets) and prints Stage A -> Stage B cutover instructions. |
| **13. Production fail-fast** | Automated (Phase B) | [Verification & Testing](#verification--testing) | Verifies `APP_ENV=production` without PQ keys exits non-zero with `TokenConfigurationError` (unless `--skip-verify`). |

> **Exit codes:** `0` = complete, `1` = prerequisite/runtime error, `2` = automated steps finished with one or more `*.hatchback-new` files awaiting manual merge. All manual steps below remain available as the complete fallback and reference.

---

## Who Needs This Guide

You need this guide if your project was generated with `hbk init` / `hatchback init` **before** commits `9793792` (PR #4) and `8e8deaa` (PR #3), and any of the following are true in your codebase:

- `requirements.txt` still lists `python-jose[cryptography]` instead of `cryptography>=48.0.0`.
- `app/security/` does not exist, and `app/services/auth.py` imports `from jose import JWTError, jwt` with a hardcoded fallback `SECRET_KEY`.
- `app/main.py` sets `origins = ["*"]` and does not call `get_token_manager()` inside `lifespan`.
- `app/routes/auth.py` passes `user.role` during `POST /auth/register`, or `app/routes/tenant.py` allows any authenticated user to call `GET /tenants` or `POST /tenants`.

> **Note on `hbk upgrade` vs `hbk migrate-post-quantum`:** Running `pip install --upgrade hatchback && hbk upgrade` updates the CLI and syncs `.github/skills/` inside your project, **but it intentionally skips** `app/`, `tests/`, `.env`, `.env.example`, `.gitignore`, `requirements.txt`, `pyproject.toml`, and Docker files so your application code is never overwritten. Use [`hbk migrate-post-quantum`](#automated-migration-hbk-migrate-post-quantum) to automate migrating those files safely, or follow the manual steps below as a fallback.

---

## Prerequisites

- **Python `>= 3.10`**: Template `pyproject.toml` sets `requires-python = ">=3.10"`, `Dockerfile` uses `python:3.10-slim`, and the Stripe module uses PEP 604 union syntax (`str | None`). CI runs on Python 3.11 and 3.12.
- **PyCA `cryptography>=48.0.0`** (verified with `51.0.1` on OpenSSL 3.5+ / FIPS 204 ML-DSA-65): Upgrade `pip` first (`python -m pip install --upgrade pip`) so binary wheels resolve cleanly on Linux/macOS/Windows.
- **Access to secrets & edge config**: Ability to update environment variables / secrets manager entries and reverse proxy header limits in staging and production.

---

## Back Up First

Before modifying your project:

1. **Create a dedicated upgrade branch and tag your current state:**
   ```bash
   git checkout -b chore/upgrade-pq-auth
   git tag pre-pq-auth-upgrade
   ```
2. **Back up your local/server `.env` files** to a secure location outside the repository:
   ```bash
   cp .env /tmp/hatchback-backup.env
   ```
3. **Back up your PostgreSQL database** before deploying to staging or production (even though no schema changes are included, always snapshot before production releases):
   ```bash
   pg_dump -h "$DATABASE_HOSTNAME" -p "$DATABASE_PORT" -U "$DATABASE_USERNAME" -Fc "$DATABASE_NAME" > "/tmp/${DATABASE_NAME}_pre_pq_upgrade.dump"
   ```

---

## Step 1: Update Dependencies

### 1.1 Update `requirements.txt`

Replace `python-jose[cryptography]` with `cryptography>=48.0.0`:

```diff
--- a/requirements.txt
+++ b/requirements.txt
@@ -5,7 +5,7 @@ alembic
 psycopg2-binary
 python-dotenv
 pydantic[email]
-python-jose[cryptography]
+cryptography>=48.0.0
 passlib[bcrypt]
 sqlalchemy-utils
 pytest
```

If you use the optional Stripe module, ensure `stripe` remains in `requirements.txt`.

### 1.2 Add or update `pyproject.toml`

Hatchback's template now ships a `pyproject.toml` defining project dependencies, `dev` extras, and Ruff / isort settings. Create or merge `pyproject.toml` at your project root:

```toml
[project]
name = "hatchback-app"
version = "0.1.0"
requires-python = ">=3.10"
dependencies = [
    "fastapi",
    "uvicorn",
    "sqlalchemy>=2.0,<2.1",
    "alembic",
    "psycopg2-binary",
    "python-dotenv",
    "pydantic[email]",
    "cryptography>=48.0.0",
    "passlib[bcrypt]",
    "sqlalchemy-utils",
    "slowapi",
    "mailersend",
]

[project.optional-dependencies]
dev = [
    "pytest",
    "httpx",
]

[tool.ruff]
line-length = 88
target-version = "py310"

[tool.ruff.lint]
select = ["E", "F", "I"]
ignore = []

[tool.isort]
profile = "black"
```

### 1.3 Reinstall in your virtual environment & verify ML-DSA-65 support

```bash
source venv/bin/activate
python -m pip install --upgrade pip
pip uninstall -y python-jose
pip install -r requirements.txt
python -c "import cryptography; from cryptography.hazmat.primitives.asymmetric import mldsa; print('cryptography:', cryptography.__version__)"
```

Expected output: `cryptography: <48.0.0 or higher>` without any `ImportError`.

> **Note (SQLAlchemy 2.1 / `No module named 'psycopg'`):** If `pip install -r requirements.txt` resolves SQLAlchemy `2.1.x` and your app fails with `ModuleNotFoundError: No module named 'psycopg'`, pin `sqlalchemy>=2.0,<2.1` in `requirements.txt` and `pyproject.toml` (SQLAlchemy 2.1 defaults plain `postgresql://` URLs to `psycopg` v3 instead of `psycopg2-binary`). `hbk migrate-post-quantum` applies this pin automatically for non-async projects.

---

## Step 2: Configure Settings & Environment Variables

### Complete Environment Variable Reference

| Variable | Default / Required | Allowed Values / Format | Behavior & Notes |
|---|---|---|---|
| `APP_ENV` | Unset (`.env.example`: `development`) | `development`, `dev`, `local`, `test`, `testing`, `staging`, `production` | Falls back to `ENVIRONMENT`, then `FASTAPI_ENV` if unset. **Ephemeral in-memory PQ keys are ONLY generated when explicitly `development`, `dev`, `local`, `test`, or `testing`** (with a `UserWarning`). **Unset, `staging`, `production`, or any other value fails fast at startup** if keys are missing. |
| `ALLOW_EPHEMERAL_PQ_KEYS` | Unset / `0` | `1`, `true`, `yes`, `on` (truthy) | Dev/CI escape hatch allowing ephemeral PQ keys when `APP_ENV` is not dev/test. **Never enable in production.** |
| `AUTH_TOKEN_ALGORITHM` | `EdDSA+ML-DSA-65` | `EdDSA+ML-DSA-65`, `ML-DSA-65`, `HS256` | If unset, falls back to deprecated `ALGORITHM` (emitting `DeprecationWarning`); if both unset, defaults to `EdDSA+ML-DSA-65`. Any other value raises `TokenConfigurationError` at startup. |
| `ACCESS_TOKEN_EXPIRE_MINUTES` | `30` | Positive integer | Lifetime in minutes for `type="access"` tokens. |
| `RESET_TOKEN_EXPIRE_MINUTES` | `15` | Positive integer | Lifetime in minutes for `type="reset_password"` tokens. |
| `AUTH_TOKEN_ISSUER` | `hatchback` | Non-empty string, or `""` to disable | Embedded as `iss` claim and verified strictly on decode (unless `AUTH_ACCEPT_LEGACY_HS256_TOKENS=true` in `HS256` mode). |
| `AUTH_TOKEN_AUDIENCE` | `hatchback-api` | Non-empty string, or `""` to disable | Embedded as `aud` claim and verified strictly on decode (unless `AUTH_ACCEPT_LEGACY_HS256_TOKENS=true` in `HS256` mode). |
| `AUTH_TOKEN_LEEWAY_SECONDS` | `30` | Integer `>= 0` | Clock-skew tolerance applied to `exp`, `iat`, and `nbf` checks. Non-integers or negatives raise `TokenConfigurationError`. |
| `PQ_SIGNING_KEY_PATH` | Unset | File path (e.g. `keys/pq_private.json`) | JSON private key bundle. Ignored if `PQ_SIGNING_KEY_B64` is set. |
| `PQ_SIGNING_KEY_B64` | Unset | Base64-encoded JSON private key bundle | Takes precedence over `PQ_SIGNING_KEY_PATH`. Ideal for secret managers / containers. |
| `PQ_PUBLIC_KEY_PATH` | Unset | File path (e.g. `keys/pq_public.json`) | Optional when signing key is set (derived automatically). If both are set, algorithm, `kid`, and raw key bytes are cross-checked. Use alone for verifier-only services. Ignored if `PQ_PUBLIC_KEY_B64` is set. |
| `PQ_PUBLIC_KEY_B64` | Unset | Base64-encoded JSON public key bundle | Takes precedence over `PQ_PUBLIC_KEY_PATH`. |
| `PQ_VERIFY_KEYS_PATH` | Unset | File path (e.g. `keys/pq_verify_keys.json`) | Path to a JSON **array** of `PQPublicKey` bundles for zero-downtime key rotation or verifier-only services. If both `*_PATH` and `*_B64` are set, both are loaded and merged; conflicting keys for the same `kid` fail fast. |
| `PQ_VERIFY_KEYS_B64` | Unset | Base64-encoded JSON array of public key bundles | Merged with `PQ_VERIFY_KEYS_PATH` (if set) and primary `PQ_PUBLIC_KEY_*` / `PQ_SIGNING_KEY_*`. |
| `PQ_KEY_ID` | Unset | Printable ASCII, `1..128` chars, no outer whitespace | Optional `kid` override for the primary signing/public key (takes precedence over the `kid` inside the JSON bundle). |
| `SECRET_KEY` | Required **only** in `HS256` mode | String `>= 32` chars (after `.strip()`), no placeholders or `<...>` | Not used by `EdDSA+ML-DSA-65` or `ML-DSA-65`. When `AUTH_TOKEN_ALGORITHM=HS256`, missing, placeholder, or `< 32`-char values fail fast with `TokenConfigurationError` in **all** environments (including `development`/`test`). |
| `AUTH_ACCEPT_LEGACY_HS256_TOKENS` | `true` in `HS256` mode; `false` in PQ modes | `true`/`false`/`1`/`0`/`yes`/`no`/`on`/`off` | **Only applies when `AUTH_TOKEN_ALGORITHM=HS256`** (forced `False` in `EdDSA+ML-DSA-65` and `ML-DSA-65` modes). When `true`, accepts pre-PR #3 HS256 access tokens lacking `iat`/`iss`/`aud`/`type` while still verifying signature and `exp`. Missing `type` is **never** accepted for `reset_password`. |
| `CORS_ORIGINS` | Unset -> local dev defaults | Comma-separated `http://` or `https://` origins | Unset falls back to `["http://localhost:3000", "http://localhost:5173", "http://localhost:8000"]`. Explicit empty `CORS_ORIGINS=""` disables CORS (`[]`). Rejects `*`, `null`, paths, queries, fragments, embedded `@` credentials, and non-`http(s)` schemes. Trailing slashes are stripped and scheme/host lowercased. |
| `STRIPE_WEBHOOK_SECRET` *(Stripe only)* | `""` (empty) | Real `whsec_...` from Stripe / `stripe listen` | Empty or placeholder (`whsec_your_webhook_secret`, `whsec_placeholder`, `whsec_changeme`, `whsec_...`, `your_webhook_secret`, `changeme`, `placeholder`, `secret`) fails webhook requests with HTTP `500`. |
| `FRONTEND_URL` *(Stripe only)* | `http://localhost:3000` | Single explicit `http(s)` origin | Used as the allowed checkout redirect origin when `STRIPE_ALLOWED_REDIRECT_ORIGINS` is unset. |
| `STRIPE_ALLOWED_REDIRECT_ORIGINS` *(Stripe only)* | `http://localhost:3000,http://localhost:5173` | Comma-separated `http(s)` origins (no `*`) | Supersedes `FRONTEND_URL` when set. Invalid config raises `RuntimeError` (HTTP `500`). |

### Updated `.env.example`

Update your `.env.example` to match the current template:

```env
DATABASE_USERNAME=postgres
DATABASE_PASSWORD=postgres
DATABASE_HOSTNAME=localhost
DATABASE_PORT=5432
DATABASE_NAME=boilerplate_db
# Application environment: "development", "test", "staging", or "production".
# Ephemeral PQ keys are ONLY generated when APP_ENV is explicitly one of
# development/dev/local/test/testing (or ALLOW_EPHEMERAL_PQ_KEYS=1).
# Unset, staging, and production fail fast at startup if signing keys are missing.
APP_ENV=development

# Authentication token algorithm:
#   EdDSA+ML-DSA-65 (default, hybrid classical Ed25519 + NIST FIPS 204 ML-DSA-65)
#   ML-DSA-65       (pure post-quantum NIST FIPS 204 ML-DSA-65)
#   HS256           (legacy symmetric HMAC-SHA256 opt-in; requires SECRET_KEY)
AUTH_TOKEN_ALGORITHM=EdDSA+ML-DSA-65
ACCESS_TOKEN_EXPIRE_MINUTES=30
RESET_TOKEN_EXPIRE_MINUTES=15
AUTH_TOKEN_ISSUER=hatchback
AUTH_TOKEN_AUDIENCE=hatchback-api
AUTH_TOKEN_LEEWAY_SECONDS=30

# Post-quantum signing keys (generate with: python -m app.security.keys generate)
# Configure EITHER file paths OR base64 env vars (never commit private keys!):
# PQ_SIGNING_KEY_PATH=keys/pq_private.json
# PQ_PUBLIC_KEY_PATH=keys/pq_public.json
# PQ_VERIFY_KEYS_PATH=keys/pq_verify_keys.json
# PQ_SIGNING_KEY_B64=
# PQ_PUBLIC_KEY_B64=
# PQ_VERIFY_KEYS_B64=
# PQ_KEY_ID=
# ALLOW_EPHEMERAL_PQ_KEYS=0

# Legacy HS256 secret & migration (ONLY required when AUTH_TOKEN_ALGORITHM=HS256;
# >=32 chars required, no placeholders; generate with:
# python -c "import secrets; print(secrets.token_urlsafe(48))";
# AUTH_ACCEPT_LEGACY_HS256_TOKENS=true accepts pre-upgrade HS256 tokens lacking
# iat/iss/aud/type while still enforcing signature and exp):
# SECRET_KEY=
# AUTH_ACCEPT_LEGACY_HS256_TOKENS=true

# Comma-separated list of allowed CORS origins (never use '*' with credentials)
CORS_ORIGINS=http://localhost:3000,http://localhost:5173,http://localhost:8000
MAILERSEND_API_KEY=mlsn.your_api_key
MAILERSEND_FROM_EMAIL=noreply@yourdomain.com
MAILERSEND_FROM_NAME=Your App Name
```

> **Note:** Check if your existing `.env` has `CORS_ORIGINS=*` or `SECRET_KEY=your_secret_key` — both will cause immediate startup errors once `app/config/settings.py` is applied. Replace them with explicit origins and a generated strong secret (`python -c "import secrets; print(secrets.token_urlsafe(48))"`).

---

## Step 3: Generate & Store Post-Quantum Keys

Once `app/security/` is copied into your project (see [Step 4](#step-4-files-to-copy-or-adapt)), use the built-in CLI `python -m app.security.keys generate`.

### CLI Options

```text
usage: python -m app.security.keys generate [-h]
                                            [--alg {EdDSA+ML-DSA-65,ML-DSA-65}]
                                            [--kid KID] [--format {files,env}]
                                            [--out-dir OUT_DIR]
                                            [--private-file PRIVATE_FILE]
                                            [--public-file PUBLIC_FILE]
                                            [--force]

options:
  -h, --help            show this help message and exit
  --alg {EdDSA+ML-DSA-65,ML-DSA-65}
                        Signature algorithm (default: EdDSA+ML-DSA-65).
  --kid KID             Optional custom Key ID (default: deterministic SHA-256
                        fingerprint).
  --format {files,env}  Output as key files (default) or base64 .env
                        variables.
  --out-dir OUT_DIR     Output directory when --format=files (default:
                        ./keys).
  --private-file PRIVATE_FILE
                        Private key filename (default: pq_private.json).
  --public-file PUBLIC_FILE
                        Public key filename (default: pq_public.json).
  --force               Overwrite existing key files if they already exist.
```

### Option A: Generate Key Files (Local Dev or Mounted Secrets)

```bash
python -m app.security.keys generate --out-dir keys
```

Example output:

```text
Generated EdDSA+ML-DSA-65 keypair (kid=pq-hyb-6676a2362a8e3890)
  Private key (mode 0600): keys/pq_private.json
  Public key  (mode 0644): keys/pq_public.json

Add to your .env:
  AUTH_TOKEN_ALGORITHM=EdDSA+ML-DSA-65
  PQ_SIGNING_KEY_PATH=keys/pq_private.json
  PQ_PUBLIC_KEY_PATH=keys/pq_public.json

IMPORTANT: Never commit the private key file to version control.
```

Both files are written atomically (`_atomic_write_bytes` using `O_CREAT | O_EXCL | O_NOFOLLOW` and `os.replace`) with mode `0600` on the private key (~236 bytes) and `0644` on the public key (~2,793 bytes). By default, `kid` is derived deterministically as `pq-hyb-<16-hex>` (or `pq-mldsa65-<16-hex>` for `--alg ML-DSA-65`).

JSON schema of `pq_private.json` (`version: 1`):

```json
{
  "alg": "EdDSA+ML-DSA-65",
  "ed25519_private_key_b64": "<base64url-32-byte-ed25519-key>",
  "kid": "pq-hyb-6676a2362a8e3890",
  "mldsa65_private_seed_b64": "<base64url-32-byte-mldsa65-seed>",
  "version": 1
}
```

JSON schema of `pq_public.json` (`version: 1`):

```json
{
  "alg": "EdDSA+ML-DSA-65",
  "ed25519_public_key_b64": "<base64url-32-byte-ed25519-pub>",
  "kid": "pq-hyb-6676a2362a8e3890",
  "mldsa65_public_key_b64": "<base64url-1952-byte-mldsa65-pub>",
  "version": 1
}
```

### Option B: Generate Base64 Env Vars (Containers & Secrets Managers)

```bash
python -m app.security.keys generate --format env
```

Example output (values truncated for readability):

```env
AUTH_TOKEN_ALGORITHM=EdDSA+ML-DSA-65
PQ_KEY_ID=pq-hyb-3394ea26df0d5dc0
PQ_SIGNING_KEY_B64=eyJhbGciOiJFZERTQStNTC1EU0EtNjUiLC...
PQ_PUBLIC_KEY_B64=eyJhbGciOiJFZERTQStNTC1EU0EtNjUiLC...
```

### Where to Store Keys

- **Local development**: Keep `keys/pq_private.json` and `keys/pq_public.json` inside `keys/` (excluded from Git and Docker builds — see [Step 8](#step-8-docker-dockerignore-and-gitignore)).
- **Production secrets managers (AWS Secrets Manager, GCP Secret Manager, HashiCorp Vault, Kubernetes Secrets)**:
  - **Env-var injection**: Store the `PQ_SIGNING_KEY_B64` (and `PQ_PUBLIC_KEY_B64` / `PQ_VERIFY_KEYS_B64`) strings as secrets and inject them as environment variables. Note that `PQ_SIGNING_KEY_B64` is ~316 chars and fits easily in all secret managers.
  - **File-mount injection**: Mount `pq_private.json` as a read-only secret file (e.g., `/run/secrets/pq_private.json`, mode `0400` or `0440` owned/readable by the container `app` user) and set `PQ_SIGNING_KEY_PATH=/run/secrets/pq_private.json`. File paths have the advantage that in-place file updates trigger automatic reload without restarting the process (see [Step 6](#step-6-zero-downtime-key-rotation)).
  - **Verifier-only services**: Microservices that only verify tokens should receive **only** `PQ_PUBLIC_KEY_PATH` / `PQ_PUBLIC_KEY_B64` or `PQ_VERIFY_KEYS_PATH` / `PQ_VERIFY_KEYS_B64` — never the private signing key.

---

## Step 4: Files to Copy or Adapt

To inspect exact diffs between your project and the latest Hatchback template, locate the installed package's template directory:

```bash
TEMPLATE_DIR=$(python -c "import hatchback, pathlib; print(pathlib.Path(hatchback.__file__).parent / 'template')")
diff -u app/services/auth.py "$TEMPLATE_DIR/app/services/auth.py"
```

Use the table below to copy new files and merge changes into existing files:

| File | Action | What Changed & How to Diff / Merge |
|---|---|---|
| `app/security/__init__.py` | **Copy (new)** | Lazy PEP 562 exports for `keys` and `tokens` (prevents `runpy` `RuntimeWarning` when running `python -m app.security.keys`). Copy verbatim. |
| `app/security/keys.py` | **Copy (new)** | `PQKeyPair`, `PQPublicKey`, `generate_keypair`, env/file loaders, `PQ_VERIFY_KEYS_*` loader, atomic `0600`/`0644` saves, and CLI. Copy verbatim. |
| `app/security/tokens.py` | **Copy (new)** | `TokenManager` (hybrid `EdDSA+ML-DSA-65`, `ML-DSA-65`, legacy `HS256`), strict JSON/base64url/claim validation, `kid` keyring lookup, `get_token_manager()` digest+stat cache. Copy verbatim. |
| `app/config/settings.py` | **Copy / Merge** | `validate_secret_key()`, `get_secret_key()`, `get_cors_origins()` (plus `get_jwt_algorithm()`). Copy if new; merge if you added custom settings here. |
| `app/config/database.py` | **Adapt** | Update SQLAlchemy URL scheme from `postgresql://` to `postgresql+psycopg2://`. Preserve any custom pool or SSL args you added. |
| `app/services/auth.py` | **Replace / Adapt** | Removes `python-jose`, `SECRET_KEY`, and `ALGORITHM` module globals; injects `TokenManager` via `get_token_manager()`; adds `create_password_reset_token()` & `decode_password_reset_token()`; replaces invalid `dummy_hash` with valid 60-char `$2b$12$` `DUMMY_BCRYPT_HASH`; wraps `bcrypt.checkpw` in `try/except ValueError`; validates UUID in `reset_password()`. Merge any custom claims/methods you added. |
| `app/main.py` | **Merge** | Import `get_cors_origins` from `app.config.settings` and `get_token_manager` from `app.security.tokens`; call `get_token_manager()` inside `lifespan` startup; replace `origins = ["*"]` with `origins = get_cors_origins()`. Keep your custom middleware/routers. |
| `app/dependencies.py` | **Merge** | Catch `ValueError` when parsing `UUID(str(user_id))` / `UUID(str(tenant_id))` in `get_current_user` (raises `401` instead of `500`); in `get_current_active_user`, reject inactive tenants with HTTP `403` (`detail="error.inactive_tenant"`). |
| `app/schemas/user.py` | **Adapt** | Move `role` and `status` out of `UserBase` (and thus `UserCreate`) into `UserResponse` so registration payloads cannot supply them. Keep any custom user fields. |
| `app/routes/auth.py` | **Adapt** | In `register_user`, pass `role="client"` instead of `user.role` to `user_service.create_user(...)`. Keep any custom auth routes. |
| `app/routes/tenant.py` | **Merge** | Harden `/lookup` (`@limiter.limit("20/minute")`, `subdomain: str = Query(..., min_length=3, max_length=63, pattern="^[a-z0-9-]+$")`, return `404` `"Workspace not found"` for inactive tenants); restrict `GET /tenants` & `POST /tenants` to `RoleChecker(["super_admin"])` + `get_current_active_user` + `Query` pagination bounds (`skip >= 0`, `1 <= limit <= 100`); harden `PUT /tenants/me` (allow `super_admin`, check `current_user.status == "active"` and `tenant.is_active`, strip `is_active` and construct `TenantUpdate(**update_data)`). |
| `app/services/tenant.py` | **Adapt** | Change `get_all_tenants` from Python slicing (`get_all()[skip:skip+limit]`) to `self.repository.get_all(skip=skip, limit=limit)`. |
| `app/repositories/tenant.py` | **Adapt** | Add `get_all(self, skip=0, limit=100, ...)` ordering by `(created_at.asc(), id.asc())` with `.offset(skip).limit(limit)`. |
| `app/repositories/base.py` | **Adapt** | Update `BaseRepository.update` to use `obj_in.model_dump(exclude_unset=True)` when available (Pydantic v2) with `.dict(...)` fallback. |
| `app/services/payment.py` | **Optional (Stripe)** | Only if Stripe is installed. Adds redirect origin validation (`FRONTEND_URL` / `STRIPE_ALLOWED_REDIRECT_ORIGINS`), active `Plan` & `mode` validation, `subscription_data`/`payment_intent_data` metadata propagation, out-of-order & `IntegrityError` idempotency, and `_validate_webhook_secret` rejecting empty/placeholder secrets. |
| `app/routes/payment.py` | **Optional (Stripe)** | Only if Stripe is installed. Adds `quantity >= 1`, optional `mode`, `Missing Stripe signature` `400`, `SignatureVerificationError` `400`, `RuntimeError` `500`, HTTP `500` on webhook persistence error (so Stripe retries), and sanitized checkout error responses. |
| `app/repositories/payment.py` & `subscription.py` | **Optional (Stripe)** | Only if Stripe is installed. Guard `get_by_stripe_*_id` against empty/falsy IDs (return `None`). |
| `Dockerfile` | **Optional (Docker)** | Replace `curl -f http://localhost:8000/health` in `HEALTHCHECK` with Python `urllib.request.urlopen(...)` (slim image lacks `curl`). |
| `.dockerignore` | **Optional (Docker)** | Ignore `.env.*`, `!.env.example`, `keys/`, `*.key`, `pq_private*.json`. |
| `.gitignore` | **Merge** | Add `.env`, `.env.*`, `!.env.example`, `keys/`, `pq_private*.json`, `*.key` (plus standard Python/cache ignores). |
| `.env.example`, `requirements.txt`, `pyproject.toml` | **Merge** | Add new env vars, replace `python-jose[cryptography]` with `cryptography>=48.0.0`, add Ruff/project metadata. |
| `tests/conftest.py` | **Merge** | Set `os.environ.setdefault("APP_ENV", "test")`, strong `SECRET_KEY`, explicit `CORS_ORIGINS`, add an autouse `isolate_auth_env` fixture neutralizing ambient `.env` auth/PQ variables, and call `reset_token_manager_cache()` and `limiter._storage.reset()` around `client` fixture. |
| `tests/test_pq_auth.py`, `tests/test_security.py`, `tests/test_tenants.py` | **Copy / Merge** | Copy `test_pq_auth.py` and `test_security.py`; merge new tenant RBAC/lookup/pagination tests in `test_tenants.py`. |
| `tests/test_auth_recovery.py`, `tests/test_users.py` | **Merge** | Use `create_password_reset_token(user_id)` in `test_auth_recovery.py`; clean up `dependency_overrides` safely in `test_users.py`. |
| `.github/skills/` | **Sync via CLI** | Run `pip install --upgrade hatchback && hbk upgrade` to sync updated `hatchback` and `stripe` agent skills. *(Note: `hbk init` updates in PR #3/#4 only affect newly initialized projects.)* |

---

## Step 5: Zero-Downtime Rollout Plan

> **Important behavior of `AUTH_ACCEPT_LEGACY_HS256_TOKENS`:**
> `TokenManager` pins a single algorithm (`AUTH_TOKEN_ALGORITHM`) and strictly rejects any token whose header `alg` does not match (`Algorithm mismatch: expected 'EdDSA+ML-DSA-65'.`). Therefore:
> - **`AUTH_ACCEPT_LEGACY_HS256_TOKENS=true` ONLY applies when `AUTH_TOKEN_ALGORITHM=HS256`**. It lets the server issue new strict HS256 tokens (`iat`, `nbf`, `iss`, `aud`, `type`) while still accepting pre-PR #3 HS256 access tokens that lack those claims.
> - When `AUTH_TOKEN_ALGORITHM=EdDSA+ML-DSA-65` (or `ML-DSA-65`), `TokenManager` forces `accept_legacy_hs256_tokens=False` and rejects all `HS256` tokens.

Use the two-stage rollout below to upgrade safely without breaking active sessions unexpectedly.

### Stage A: Upgrade Code & Security Fixes with Legacy HS256 Acceptance Enabled

1. **Ensure a strong `SECRET_KEY`** (`>= 32` characters, no placeholder value) is set in your production environment. If your existing production `SECRET_KEY` is shorter than 32 characters, you must rotate it first (which invalidates old HS256 tokens) — short keys fail fast at startup.
2. **Deploy the upgraded code** with:
   ```env
   APP_ENV=production
   AUTH_TOKEN_ALGORITHM=HS256
   SECRET_KEY=<your-existing-32plus-char-secret>
   AUTH_ACCEPT_LEGACY_HS256_TOKENS=true
   AUTH_TOKEN_LEEWAY_SECONDS=30
   CORS_ORIGINS=https://app.yourdomain.com
   ```
   - Users holding pre-upgrade HS256 access tokens (issued before PR #3, lacking `iat`/`iss`/`aud`/`type`) continue authenticating normally.
   - New logins and registrations receive strict HS256 tokens with `iat`, `nbf`, `iss`, `aud`, and `type="access"`.
   - Password resets always require `type="reset_password"` (tokens missing `type` are never accepted for password resets).
3. **Wait for all pre-upgrade tokens to expire**: wait at least `ACCESS_TOKEN_EXPIRE_MINUTES + ceil(AUTH_TOKEN_LEEWAY_SECONDS / 60)` (default: `30m 30s`).
4. **Disable legacy HS256 claim acceptance** (if remaining on HS256, or before switching):
   ```env
   AUTH_ACCEPT_LEGACY_HS256_TOKENS=false
   ```
   Restart/roll out and verify pre-upgrade tokens now return `401`.

### Stage B: Cut Over to Post-Quantum (`EdDSA+ML-DSA-65`)

1. **Prepare clients & reverse proxies first** (see [Step 7](#step-7-token-size--reverse-proxy--client-implications)):
   - Confirm no client stores access tokens in browser cookies (4 KB limit).
   - Confirm reverse proxies (Nginx, etc.) allow `>= 8 KB`–`16 KB` request headers.
2. **Generate and provision persistent PQ keys** (`PQ_SIGNING_KEY_PATH` / `PQ_SIGNING_KEY_B64`).
3. **Switch `AUTH_TOKEN_ALGORITHM` to `EdDSA+ML-DSA-65`** (or `ML-DSA-65`):
   ```env
   APP_ENV=production
   AUTH_TOKEN_ALGORITHM=EdDSA+ML-DSA-65
   PQ_SIGNING_KEY_PATH=/run/secrets/pq_private.json
   PQ_PUBLIC_KEY_PATH=/run/secrets/pq_public.json
   ```
   Remove `AUTH_ACCEPT_LEGACY_HS256_TOKENS` and `SECRET_KEY` once cutover is verified.
   - **Standard cutover impact**: Any remaining in-flight `HS256` access tokens (max age 30 minutes by default) will receive HTTP `401` (`error.invalid_authentication_credentials`) and users will re-authenticate to obtain a PQ token.
   - **Optional zero-relogin HS256-to-PQ bridge (if required)**: If you cannot tolerate even a 30-minute re-login window during the cutover from `HS256` to `EdDSA+ML-DSA-65`, you can temporarily keep `SECRET_KEY` in the environment and adapt `AuthService.decode_access_token` in `app/services/auth.py` for one release window:
     ```python
     def decode_access_token(self, token: str) -> Optional[dict]:
         try:
             return self.token_manager.verify_token(
                 token, expected_type=TOKEN_TYPE_ACCESS
             )
         except TokenInvalidError:
             # Temporary HS256 -> PQ cutover bridge; remove after ACCESS_TOKEN_EXPIRE_MINUTES
             legacy_secret = env.get("SECRET_KEY")
             if not legacy_secret:
                 return None
             try:
                 hs_mgr = TokenManager(
                     algorithm="HS256",
                     secret_key=legacy_secret,
                     issuer=self.token_manager.issuer,
                     audience=self.token_manager.audience,
                     leeway_seconds=self.token_manager.leeway_seconds,
                     accept_legacy_hs256_tokens=True,
                 )
                 return hs_mgr.verify_token(token, expected_type=TOKEN_TYPE_ACCESS)
             except TokenInvalidError:
                 return None
     ```
     Once `ACCESS_TOKEN_EXPIRE_MINUTES + AUTH_TOKEN_LEEWAY_SECONDS` has elapsed, remove this temporary fallback and remove `SECRET_KEY`.

### Verification `curl` Commands

1. **Check health & resolve `tenant_id`:**
   ```bash
   BASE_URL="https://api.yourdomain.com"
   curl -sSf "$BASE_URL/health"
   # {"status":"ok"}

   TENANT_ID=$(curl -sSf "$BASE_URL/tenants/lookup?subdomain=acme" | python -c "import sys, json; print(json.load(sys.stdin)['id'])")
   echo "TENANT_ID=$TENANT_ID"
   ```
2. **Log in and inspect the issued token's header and size:**
   ```bash
   TOKEN=$(curl -sSf -X POST "$BASE_URL/auth/login" \
     -H "Content-Type: application/json" \
     -d "{\"username\":\"admin\",\"password\":\"YourPassword123!\",\"tenant_id\":\"$TENANT_ID\"}" \
     | python -c "import sys, json; print(json.load(sys.stdin)['token']['access_token'])")

   python -c '
   import base64, json, os
   tok = os.environ["TOKEN"]
   h_b64 = tok.split(".")[0]
   header = json.loads(base64.urlsafe_b64decode(h_b64 + "=" * (-len(h_b64) % 4)))
   print("Token length:", len(tok), "bytes/chars")
   print("Header:", header)
   ' TOKEN="$TOKEN"
   ```
   In PQ mode you should see `Token length: ~4994 bytes/chars` and `Header: {'alg': 'EdDSA+ML-DSA-65', 'kid': 'pq-hyb-...', 'typ': 'JWT'}`.
3. **Call a protected endpoint with the Bearer token:**
   ```bash
   curl -i -sS "$BASE_URL/users/me" -H "Authorization: Bearer $TOKEN"
   ```
   Expect `HTTP/1.1 200 OK` (or `HTTP/2 200`).
4. **Confirm legacy/invalid token rejection after tightening:**
   Send a pre-upgrade `HS256` token after setting `AUTH_ACCEPT_LEGACY_HS256_TOKENS=false` or cutting over to `EdDSA+ML-DSA-65`:
   ```bash
   curl -i -sS "$BASE_URL/users/me" -H "Authorization: Bearer $OLD_HS256_TOKEN"
   ```
   Expect `HTTP/1.1 401 Unauthorized` with `{"detail":"error.invalid_authentication_credentials"}`.

---

## Step 6: Zero-Downtime Key Rotation

`TokenManager` supports multiple verification public keys simultaneously via `PQ_VERIFY_KEYS_PATH` or `PQ_VERIFY_KEYS_B64`. Every PQ token carries a `kid` header, and verification dispatches **strictly** by matching `kid` in constant time (`hmac.compare_digest` over UTF-8 bytes) — tokens without a `kid` or with an unknown `kid` are rejected with no trial-and-error fallback.

In addition, `get_token_manager()` caches a SHA-256 fingerprint of auth environment variables **and** `os.stat()` metadata (`st_mtime_ns:st_size:st_ino`) for `PQ_SIGNING_KEY_PATH`, `PQ_PUBLIC_KEY_PATH`, and `PQ_VERIFY_KEYS_PATH`. Replacing those files atomically on disk automatically reloads keys in running workers without a restart.

### Rotation Procedure (Zero Downtime)

1. **Generate the next keypair** (use a distinct `--kid` or let it derive a deterministic fingerprint):
   ```bash
   python -m app.security.keys generate --out-dir keys_next --kid pq-2026-02
   ```
2. **Build a verification keyring JSON array** containing **both** the current active public key (`keys/pq_public.json`) and the next public key (`keys_next/pq_public.json`):
   ```bash
   python -c '
   import json, pathlib
   ring = [
       json.loads(pathlib.Path("keys/pq_public.json").read_text(encoding="utf-8")),
       json.loads(pathlib.Path("keys_next/pq_public.json").read_text(encoding="utf-8")),
   ]
   pathlib.Path("keys/pq_verify_keys.json").write_text(json.dumps(ring, indent=2) + "\n", encoding="utf-8")
   '
   ```
   Or produce `PQ_VERIFY_KEYS_B64` for env-var deployments:
   ```bash
   python -c '
   import base64, json, pathlib
   ring = [
       json.loads(pathlib.Path("keys/pq_public.json").read_text(encoding="utf-8")),
       json.loads(pathlib.Path("keys_next/pq_public.json").read_text(encoding="utf-8")),
   ]
   print("PQ_VERIFY_KEYS_B64=" + base64.b64encode(json.dumps(ring, separators=(",", ":")).encode("utf-8")).decode("ascii"))
   '
   ```
3. **Roll out the verification keyring first**:
   Set `PQ_VERIFY_KEYS_PATH=keys/pq_verify_keys.json` (or `PQ_VERIFY_KEYS_B64=...`) across all app replicas. Every instance now trusts both the old and new `kid`.
4. **Switch the active signing key**:
   - **File-based (zero restart):** Atomically move `keys_next/pq_private.json` and `keys_next/pq_public.json` over `keys/pq_private.json` and `keys/pq_public.json` (ensure `0600` on private key). Because `st_mtime_ns`/`st_ino` changes, `get_token_manager()` reloads automatically on the next request.
   - **Env-var-based (rolling deploy):** Update `PQ_SIGNING_KEY_B64` and `PQ_PUBLIC_KEY_B64` (and `PQ_KEY_ID` if overriding) to the new keypair and trigger a rolling restart.
   *(If you keep `keys/pq_public.json` updated alongside `keys/pq_private.json`, remember both are checked against each other at load time — always update them together or omit `PQ_PUBLIC_KEY_*` on signer nodes so it is derived from the signing key.)*
5. **Wait for old tokens to expire**: Wait `max(ACCESS_TOKEN_EXPIRE_MINUTES, RESET_TOKEN_EXPIRE_MINUTES) + ceil(AUTH_TOKEN_LEEWAY_SECONDS / 60)` (default: 31 minutes).
6. **Retire the old public key**: Remove the old key entry from `PQ_VERIFY_KEYS_PATH` / `PQ_VERIFY_KEYS_B64` (leaving `[]` or unsetting `PQ_VERIFY_KEYS_*`) and securely delete the retired private key.

> **Verifier-only services:** Services that only validate tokens (and never call `create_token`) can omit `PQ_SIGNING_KEY_*` and set only `PQ_VERIFY_KEYS_PATH` / `PQ_VERIFY_KEYS_B64` (or `PQ_PUBLIC_KEY_*`). Attempting to call `create_token()` in that mode raises `TokenConfigurationError("Cannot sign token: TokenManager is in verify-only mode.")`.

---

## Step 7: Token Size & Reverse Proxy / Client Implications

### Measured Token Sizes

Measured directly against `app.security.tokens.TokenManager` using a realistic Hatchback `authenticate_user` payload (`id`, `tenant_id`, `username`, `email`, `name`, `surname`, `role`, plus `type`, `iat`, `nbf`, `exp`, `iss`, `aud`):

| Algorithm (`AUTH_TOKEN_ALGORITHM`) | Raw Signature Size | Header (b64url) | Payload (b64url) | Signature (b64url) | Total Token Size |
|---|---|---|---|---|---|
| `EdDSA+ML-DSA-65` *(default)* | 3,373 bytes (64 Ed25519 + 3,309 ML-DSA-65) | 92 chars | 402 chars | 4,498 chars | **4,994 chars (~5.0 KB)** |
| `ML-DSA-65` | 3,309 bytes | 90 chars | 402 chars | 4,412 chars | **4,906 chars (~4.9 KB)** |
| `HS256` *(legacy)* | 32 bytes | 36 chars | 402 chars | 43 chars | **483 chars (~0.5 KB)** |

Internal parser limits in `app/security/tokens.py`: `MAX_HEADER_LENGTH = 4096` bytes/chars and `MAX_TOKEN_LENGTH = 16384` bytes/chars.

### Client & Transport Rules

- **NEVER store PQ tokens in browser cookies**: RFC 6265 specifies a **4,096-byte** per-cookie limit (name + value + attributes). A ~5.0 KB `EdDSA+ML-DSA-65` or ~4.9 KB `ML-DSA-65` token exceeds that limit and will be silently dropped or truncated by browsers. Always store/send tokens via the `Authorization: Bearer <token>` HTTP header (Hatchback's `HTTPBearer` dependency reads `Authorization: Bearer`).
- **HTTP/2 HPACK header table**: HTTP/2 defaults to a 4,096-byte HPACK dynamic table, so a ~5 KB `Authorization` header bypasses dynamic table indexing on the wire (minor bandwidth cost, still valid HTTP/2), provided your proxy/LB allows `>= 8 KB`–`16 KB` single-header sizes.

### Reverse Proxy, Load Balancer & ASGI Configuration

Ensure every hop between client and FastAPI allows `Authorization` headers of at least **8 KB** (**16 KB recommended** to leave headroom for `User-Agent`, cookies, and `X-Forwarded-*` headers):

- **Nginx**:
  Default `client_header_buffer_size` is `1k` and `large_client_header_buffers` is `4 8k`. A 5 KB `Authorization` header fits in `8k`, **but** can easily exceed `8k` if combined with other headers or larger payloads, causing `400 Bad Request (Request Header Or Cookie Too Large)`. Raise to `16k`:
  ```nginx
  http {
      client_header_buffer_size 8k;
      large_client_header_buffers 4 16k;
  }
  ```
- **AWS Application Load Balancer (ALB)**:
  Supports up to **16 KB per individual header** and **64 KB total headers** by default. If you use **AWS WAF**, check any `SizeConstraintStatement` rules on `ALL` headers or `Authorization` (default managed rulesets or custom rules capped at 4 KB / 8 KB will block PQ tokens).
- **Cloudflare**:
  Allows up to **16 KB per header** and **32 KB total headers** by default. Verify custom WAF rules do not flag `http.request.headers["authorization"]` lengths above 4 KB.
- **Uvicorn**:
  Default `--h11-max-incomplete-event-size` is `16384` bytes (16 KB) for the entire HTTP head (`h11` limit). If clients also send large cookies or custom headers alongside a 5 KB Bearer token, pass e.g. `--h11-max-incomplete-event-size 32768`.

---

## Step 8: Docker, `.dockerignore`, and `.gitignore`

### 8.1 `.gitignore`

Ensure private keys and `.env` files are never committed (`hatchback/template/.gitignore`):

```gitignore
# Environment & secrets (never commit!)
.env
.env.*
!.env.example

# Post-quantum & TLS private keys
keys/
pq_private*.json
*.key
```

### 8.2 `.dockerignore`

Ensure private keys and `.env` files are never baked into container image layers (`hatchback/optional_templates/docker/.dockerignore`):

```dockerignore
.env
.env.*
!.env.example
keys/
*.key
pq_private*.json
```

### 8.3 `Dockerfile` `HEALTHCHECK` Fix (PR #4)

`python:3.10-slim` does not install `curl`, so the old `CMD curl -f http://localhost:8000/health || exit 1` healthcheck always failed. Update your `Dockerfile` to use Python's stdlib `urllib.request`:

```dockerfile
HEALTHCHECK --interval=30s --timeout=30s --start-period=5s --retries=3 \
  CMD python -c "import sys, urllib.request; sys.exit(0 if urllib.request.urlopen('http://localhost:8000/health', timeout=5).status == 200 else 1)"
```

### 8.4 Injecting Keys into Containers at Runtime

- **Via env vars** (`docker run` / ECS / Kubernetes Secret):
  ```bash
  docker run --rm -p 8000:8000 \
    -e APP_ENV=production \
    -e AUTH_TOKEN_ALGORITHM=EdDSA+ML-DSA-65 \
    -e PQ_SIGNING_KEY_B64="$PQ_SIGNING_KEY_B64" \
    my-hatchback-app
  ```
- **Via read-only file mount** (remember `Dockerfile` runs as non-root `USER app`!):
  ```bash
  docker run --rm -p 8000:8000 \
    -e APP_ENV=production \
    -e AUTH_TOKEN_ALGORITHM=EdDSA+ML-DSA-65 \
    -e PQ_SIGNING_KEY_PATH=/run/secrets/pq_private.json \
    -v /etc/hatchback/keys/pq_private.json:/run/secrets/pq_private.json:ro \
    my-hatchback-app
  ```
  Verify the mounted key file is readable by the container's `app` UID/GID (or mapped via Kubernetes `Secret` `defaultMode: 0440` + `fsGroup`).

---

## Step 9: Breaking & Behavior Changes (PR #4 & PR #3)

Review every behavior change below against your frontend, admin tools, integrations, and custom routes.

### 1. `POST /auth/register` Ignores `role` and `status`
- **What changed:** `UserBase` and `UserCreate` (`app/schemas/user.py`) no longer accept `role` or `status`; `app/routes/auth.py` (`register_user`) hardcodes `role="client"`.
- **Who is affected:** Any admin scripts, tests, or clients that passed `"role": "admin"` or `"status": ...` to `/auth/register`.
- **What to do:** Stop sending `role`/`status` to `/auth/register`. Create privileged users via `hbk seed`, database migration/seed scripts, or an admin endpoint.

### 2. `GET /tenants` and `POST /tenants` Restricted to `super_admin` + Bounded Pagination
- **What changed:** Both endpoints in `app/routes/tenant.py` now require `RoleChecker(["super_admin"])` and `get_current_active_user` (previously any authenticated user could list/create tenants). `GET /tenants` validates `skip: int = Query(0, ge=0)` and `limit: int = Query(100, ge=1, le=100)`, and `TenantRepository.get_all()` performs SQL `.order_by(created_at.asc(), id.asc()).offset(skip).limit(limit)` instead of in-memory slicing.
- **Who is affected:** Regular `client` or tenant `admin` accounts calling `GET /tenants` or `POST /tenants` (now receive `403 error.operation_not_permitted`), and callers passing `skip < 0`, `limit < 1`, or `limit > 100` (now receive `422`).
- **What to do:** Ensure tenant provisioning/listing uses a `super_admin` account and valid pagination parameters (`limit <= 100`).

### 3. `GET /tenants/lookup` Hardened (Minimal Fields, Rate Limit, Regex, `404` on Inactive)
- **What changed:**
  - Rate limited to `@limiter.limit("20/minute")` (`429` when exceeded).
  - `subdomain` query param validated with `min_length=3, max_length=63, pattern="^[a-z0-9-]+$"` (`422` on uppercase/spaces/dots/underscores/short strings).
  - Response schema `TenantPublic` exposes only `{id, name, subdomain}` (not `domain`, `is_active`, `created_at`).
  - Inactive tenants now return `404` (`{"detail": "Workspace not found"}`) instead of `403` (`"This workspace is inactive"`), preventing tenant enumeration.
- **Who is affected:** Frontends handling `403` from `/tenants/lookup` to show an "inactive workspace" banner, or passing uppercase subdomains.
- **What to do:** Lowercase subdomains before calling `/tenants/lookup` and treat `404` as workspace not found / unavailable.

### 4. `PUT /tenants/me` Active User/Tenant Checks & `is_active` Bug Fix
- **What changed:** `PUT /tenants/me` now allows `RoleChecker(["admin", "super_admin"])`, explicitly checks `current_user.status == "active"` (`400 error.inactive_user`) and `tenant.is_active` (`403 error.inactive_tenant`), and passes `TenantUpdate(**update_data)` after popping `is_active` (fixing a pre-PR #4 bug where `update_data` was stripped but the original `tenant_update` model was still passed to `service.update_tenant`).
- **Who is affected:** Tenant admins trying to self-deactivate via `PUT /tenants/me` (silently ignored now; previously succeeded) and inactive users/tenants.
- **What to do:** Deactivate tenants only via `PUT /tenants/{tenant_id}` as `super_admin`.

### 5. `get_current_active_user` Blocks Inactive Tenants & Malformed Token UUIDs Return `401`
- **What changed:** `app/dependencies.py`:
  - `get_current_active_user` now checks `current_user.tenant is not None and not current_user.tenant.is_active` and raises HTTP `403` (`detail="error.inactive_tenant"`).
  - `get_current_user` wraps `UUID(str(user_id))` and `UUID(str(tenant_id))` in `try/except ValueError`, returning HTTP `401` (`detail="error.invalid_authentication_credentials"`) instead of an unhandled `500`.
- **Who is affected:** Any authenticated endpoints using `get_current_active_user` when a tenant is deactivated (`is_active=False`).
- **What to do:** Ensure clients handle `403 error.inactive_tenant` gracefully.

### 6. Password-Reset Token Isolation & Bcrypt Timing/Error Fixes
- **What changed:**
  - `AuthService.create_password_reset_token()` sets `type="reset_password"` and uses `RESET_TOKEN_EXPIRE_MINUTES` (default `15`). `decode_password_reset_token()` enforces `expected_type="reset_password"`, while `decode_access_token()` enforces `expected_type="access"`. Access tokens can no longer be used at `/auth/reset-password`, and reset tokens cannot authenticate API routes.
  - `AuthService` replaces the invalid dummy hash string with a valid 60-character `$2b$12$` hash (`DUMMY_BCRYPT_HASH`) and catches `ValueError` in `verify_password()`.
- **Who is affected:** Tests or custom code calling `create_access_token({"sub": ..., "type": "reset_password"})` (note: `create_access_token` overwrites `payload["type"] = "access"` now!).
- **What to do:** Use `auth_service.create_password_reset_token(user.id)` and `auth_service.decode_password_reset_token(token)` for password recovery flows.

### 7. `SECRET_KEY` Validation & Startup Fail-Fast
- **What changed:** The hardcoded fallback `"CHANGE_THIS_TO_A_STRONG_SECRET_KEY_IN_PRODUCTION"` is gone. In `HS256` mode (`AUTH_TOKEN_ALGORITHM=HS256`), `validate_secret_key()` raises `RuntimeError` -> `TokenConfigurationError` at startup if `SECRET_KEY` is missing, whitespace, `< 32` characters, a known placeholder (`your_secret_key`, `changeme`, `secret`, `placeholder`, etc.), or wrapped in `<...>`.
- **Who is affected:** Local dev, CI, or test suites running in `HS256` mode without a `>= 32`-char `SECRET_KEY`.
- **What to do:** Use default `EdDSA+ML-DSA-65` (does not require `SECRET_KEY`), or set a strong `SECRET_KEY` (`python -c "import secrets; print(secrets.token_urlsafe(48))"`).

### 8. Strict `CORS_ORIGINS` Validation
- **What changed:** `app/main.py` calls `get_cors_origins()` instead of `origins = ["*"]`. `CORS_ORIGINS="*"`, `CORS_ORIGINS="null"`, wildcard subdomains (`https://*.example.com`), paths/queries, embedded credentials (`user@host`), or non-`http(s)` schemes raise `ValueError` at import time. Explicit `CORS_ORIGINS=""` returns `[]` (no CORS headers). Unset `CORS_ORIGINS` falls back to `http://localhost:3000`, `http://localhost:5173`, `http://localhost:8000`.
- **Who is affected:** Staging/production deployments that relied on `origins = ["*"]` or set `CORS_ORIGINS=*` in `.env`.
- **What to do:** Set `CORS_ORIGINS` to a comma-separated list of exact frontend origins (e.g. `https://app.example.com,https://admin.example.com`), or `CORS_ORIGINS=""` if no browser cross-origin access is needed.

### 9. Strict PQ Startup Validation & Token Parsing
- **What changed:** `lifespan` in `app/main.py` calls `get_token_manager()` eagerly on startup so misconfigured keys/env fail immediately instead of on the first login or silently returning `401` (`TokenConfigurationError` is no longer caught by `except TokenInvalidError`). Tokens with `alg: "none"`, duplicate JSON keys, `NaN`/`Infinity`, non-numeric/boolean timestamps, non-canonical base64url, or non-ASCII `kid` are rejected as `TokenInvalidError` (`401`).
- **Who is affected:** Deployments starting without `APP_ENV=development`/`test` and without `PQ_SIGNING_KEY_*` / `PQ_PUBLIC_KEY_*` / `PQ_VERIFY_KEYS_*`, or tests with malformed mock tokens.
- **What to do:** Set `APP_ENV` explicitly (`development` or `test` locally/CI; `production`/`staging` with configured keys in deployed environments).

### 10. Stripe Module Hardening (If Installed)
- **What changed:**
  - `STRIPE_WEBHOOK_SECRET` defaults to `""` (empty) instead of `"whsec_your_webhook_secret"`. Empty or placeholder secrets fail webhook requests with HTTP `500` (`"Webhook handler misconfigured"`).
  - Webhook persistence failures now roll back the DB session and return HTTP `500` (`"Failed to process webhook event"`) instead of swallowing errors with `200`, so Stripe retries failed deliveries.
  - Out-of-order `payment_intent.*` and `checkout.session.completed` events and concurrent `IntegrityError` races are handled idempotently (no 500 retry loops on duplicates).
  - `create_checkout_session` validates `quantity >= 1`, verifies `price_id` matches an active row in `plans`, enforces `mode` (`"subscription"` vs `"payment"`) matching `plan.interval`, validates `success_url`/`cancel_url` against `STRIPE_ALLOWED_REDIRECT_ORIGINS` (or `FRONTEND_URL`), propagates `tenant_id`/`user_id` metadata into `subscription_data` and `payment_intent_data`, and does not leak raw exception strings in HTTP responses.
- **Who is affected:** Stripe-enabled apps relying on a placeholder `STRIPE_WEBHOOK_SECRET`, redirecting to unlisted frontend origins, or sending arbitrary `price_id`/`mode` values.
- **What to do:** Set real `STRIPE_WEBHOOK_SECRET` (`whsec_...`), `FRONTEND_URL`, and `STRIPE_ALLOWED_REDIRECT_ORIGINS` in `.env`, seed `plans` rows with active `stripe_price_id`s, and update error assertions if your tests checked raw Stripe exception text.

### 11. Database URL Dialect, `BaseRepository.update`, `hbk test`, CI & Repo Docs
- **What changed:**
  - `app/config/database.py` uses `postgresql+psycopg2://` explicitly.
  - `BaseRepository.update` prefers Pydantic v2 `model_dump(exclude_unset=True)` (avoiding v1 `.dict()` deprecation).
  - `hbk test` (`hatchback/commands/test.py`) now propagates `pytest`'s non-zero exit code (`sys.exit(result.returncode)`), so CI/pre-commit hooks fail properly when tests fail.
  - Repo-level additions: `.github/workflows/ci.yml` (`contents: read`, Ruff `E9,F63,F7,F82`, root + template pytest on Python 3.11/3.12), `SECURITY.md` updated to GitHub Security Advisories, and project links updated to `Neurothread-AI-Lab/hatchback`.

---

## Migration Checklist

- [ ] **Backup**: Created upgrade branch (`chore/upgrade-pq-auth`), git tag, `.env` backup, and `pg_dump` snapshot.
- [ ] **Python version**: Confirmed runtime Python `>= 3.10`.
- [ ] **Dependencies**: Removed `python-jose[cryptography]`, added `cryptography>=48.0.0` in `requirements.txt` (and `pyproject.toml`), verified `from cryptography.hazmat.primitives.asymmetric import mldsa` succeeds.
- [ ] **Code merged**: Copied `app/security/*`, `app/config/settings.py`; merged `app/services/auth.py`, `app/main.py`, `app/dependencies.py`, `app/schemas/user.py`, `app/routes/auth.py`, `app/routes/tenant.py`, `app/services/tenant.py`, `app/repositories/{base,tenant}.py`, `app/config/database.py`.
- [ ] **Optional Stripe merged** *(if applicable)*: Merged `app/services/payment.py`, `app/routes/payment.py`, `app/repositories/{payment,subscription}.py`; configured `STRIPE_WEBHOOK_SECRET`, `FRONTEND_URL`, `STRIPE_ALLOWED_REDIRECT_ORIGINS`.
- [ ] **Docker & Git ignores**: Updated `.gitignore`, `.dockerignore` (`keys/`, `*.key`, `pq_private*.json`, `.env.*`), and `Dockerfile` Python `HEALTHCHECK`.
- [ ] **Secrets & Env vars**: Updated `.env.example` and environment configs (`APP_ENV`, `AUTH_TOKEN_ALGORITHM`, `CORS_ORIGINS`, `AUTH_TOKEN_LEEWAY_SECONDS`).
- [ ] **Keys generated**: Ran `python -m app.security.keys generate` for staging and production; stored keys securely outside Git/Docker images.
- [ ] **Client & Proxy check**: Verified clients pass `Authorization: Bearer <token>` (never cookies) and reverse proxies/WAFs allow `>= 8 KB`–`16 KB` headers.
- [ ] **Tests & Skills**: Merged updated tests (`tests/conftest.py`, `test_pq_auth.py`, `test_security.py`, `test_tenants.py`, `test_auth_recovery.py`, `test_users.py`), ran `hbk upgrade` for skills, and verified `pytest` passes.
- [ ] **Rollout executed**: Completed Stage A (`HS256` + `AUTH_ACCEPT_LEGACY_HS256_TOKENS=true` -> wait -> `false`) and Stage B (`EdDSA+ML-DSA-65`) with `curl` checks passing.
- [ ] **Post-upgrade**: If also migrating to async SQLAlchemy, proceed to `docs/upgrading/async-sqlalchemy.md` **now** (never before this upgrade).

---

## Verification & Testing

1. **Run the full test suite in test mode:**
   ```bash
   APP_ENV=test pytest -q
   ```
   *(Or `hbk test` if `.env` sets `APP_ENV=test` / `development`.)*
2. **Verify key generation works cleanly into a temporary directory:**
   ```bash
   python -m app.security.keys generate --out-dir /tmp/pq-verify-keys
   ls -l /tmp/pq-verify-keys
   rm -rf /tmp/pq-verify-keys
   ```
   Confirm `pq_private.json` has `-rw-------` (`0600`) and `pq_public.json` has `-rw-r--r--` (`0644`).
3. **Verify production fail-fast protection (from a clean working directory without `.env`):**
   ```bash
   PYTHONPATH="$PWD" APP_ENV=production python -c "
   from fastapi.testclient import TestClient
   from app.main import app
   with TestClient(app): pass
   "
   ```
   Confirm startup exits non-zero with `TokenConfigurationError` / `Post-quantum signing keys are not configured (APP_ENV=production)`.
4. **Verify live endpoints with `curl`** using the commands in [Stage B Verification](#verification-curl-commands).

---

## Rollback Procedure

Because this upgrade introduces **no database schema changes**, rolling back does not require any `alembic downgrade`.

### Rolling Back During Stage A (HS256 Mode)

1. Restore your previous application image/commit (`git checkout pre-pq-auth-upgrade`) and previous `.env` if needed.
2. Note that any new strict `HS256` tokens issued during Stage A remain valid on the old `python-jose` decoder (which ignores `iat`/`iss`/`aud`/`type` and checks signature + `exp`), **as long as `SECRET_KEY` did not change**.

### Rolling Back After Stage B (PQ Mode -> HS256 or Pre-Upgrade Release)

- **Fast config rollback (stays on upgraded code, reverts algorithm to HS256):**
  1. Set `AUTH_TOKEN_ALGORITHM=HS256`, `SECRET_KEY=<your-32plus-char-secret>`, and `AUTH_ACCEPT_LEGACY_HS256_TOKENS=true`.
  2. Restart/redeploy the app.
  3. **Impact:** Active `EdDSA+ML-DSA-65` / `ML-DSA-65` tokens issued after Stage B cutover will immediately return HTTP `401` and affected users will need to log in again.
- **Full code rollback (reverts to pre-upgrade release):**
  1. Redeploy the previous container/commit (`pre-pq-auth-upgrade`) with your backed-up `.env` (`pip install -r requirements.txt` to restore `python-jose[cryptography]` if not containerized).
  2. **Impact:** Same as above — PQ tokens issued during the cutover window become invalid (`401`), requiring users to re-login; no database rollback is required.

---

## Troubleshooting

| Symptom / Exact Error Message | Root Cause | Fix |
|---|---|---|
| `TokenConfigurationError: Post-quantum signing keys are not configured (APP_ENV=production). Generate a keypair with 'python -m app.security.keys generate' and set PQ_SIGNING_KEY_PATH or PQ_SIGNING_KEY_B64 (or set APP_ENV=development for ephemeral development keys).` | Running with `APP_ENV` unset, `staging`, or `production` without `PQ_SIGNING_KEY_*`, `PQ_PUBLIC_KEY_*`, or `PQ_VERIFY_KEYS_*`. | Generate keys with `python -m app.security.keys generate` and configure `PQ_SIGNING_KEY_PATH` or `PQ_SIGNING_KEY_B64` (or set `APP_ENV=development` / `test` for local dev). |
| `TokenConfigurationError: Signing key kid ('...') does not match public key kid ('...').` (or algorithm / key-bytes mismatch) | `PQ_SIGNING_KEY_*` and `PQ_PUBLIC_KEY_*` point to different keypairs or algorithms. | Point both to the matching pair from the same `keys generate` run, or omit `PQ_PUBLIC_KEY_*` on signing nodes (it is derived from `PQ_SIGNING_KEY_*`). |
| `TokenConfigurationError: Loaded signing key uses algorithm 'ML-DSA-65', but AUTH_TOKEN_ALGORITHM is 'EdDSA+ML-DSA-65'.` | Key JSON `alg` does not match `AUTH_TOKEN_ALGORITHM`. | Regenerate keys with `--alg EdDSA+ML-DSA-65` (or set `AUTH_TOKEN_ALGORITHM=ML-DSA-65` to match). |
| `TokenConfigurationError: Cannot sign token: TokenManager is in verify-only mode.` | Only `PQ_PUBLIC_KEY_*` or `PQ_VERIFY_KEYS_*` is configured on a service that called `create_token()` (login/register/forgot-password). | Configure `PQ_SIGNING_KEY_PATH` or `PQ_SIGNING_KEY_B64` on services that issue tokens. |
| `TokenConfigurationError: SECRET_KEY environment variable is required and must not be empty.` / `SECRET_KEY must not be a placeholder value.` / `SECRET_KEY must be at least 32 characters long.` | `AUTH_TOKEN_ALGORITHM=HS256` is active with a missing, placeholder (`your_secret_key`, `changeme`, `<...>`), or `< 32`-char `SECRET_KEY`. | Generate a strong secret (`python -c "import secrets; print(secrets.token_urlsafe(48))"`) or switch to default `EdDSA+ML-DSA-65`. |
| `ValueError: CORS_ORIGINS must not contain '*' when allow_credentials=True.` or `CORS_ORIGINS contains a disallowed origin.` | `CORS_ORIGINS` includes `*`, `null`, paths, queries, or non-`http(s)` schemes. | Set explicit comma-separated origins like `CORS_ORIGINS=https://app.example.com`, or `CORS_ORIGINS=""` to disable CORS. |
| `TokenInvalidError: Algorithm mismatch: expected 'EdDSA+ML-DSA-65'.` | Client sent an `HS256` or `ML-DSA-65` token to an `EdDSA+ML-DSA-65` server (e.g., pre-upgrade token after PQ cutover). | Expected after cutover — prompt client to re-login, or follow [Stage A / Stage B](#step-5-zero-downtime-rollout-plan). |
| `TokenInvalidError: Unknown or mismatched key ID (kid).` | Token was signed with a rotated or ephemeral key whose `kid` is not in `PQ_VERIFY_KEYS_*` / `PQ_PUBLIC_KEY_*`. | Include the old public key bundle in `PQ_VERIFY_KEYS_PATH` or `PQ_VERIFY_KEYS_B64`, and verify persistent keys are configured instead of ephemeral dev keys. |
| `TokenInvalidError: Invalid token type: expected 'access'.` (or `'reset_password'`) | Password-reset token used as a Bearer access token, or vice versa, or missing `type` when legacy HS256 acceptance is off. | Use `/auth/login` for access tokens and `/auth/forgot-password` for reset tokens. |
| `TokenInvalidError: Token 'iat' is in the future.` or `TokenExpiredError: Token has expired.` | Clock skew between token issuer and verifier exceeds `AUTH_TOKEN_LEEWAY_SECONDS` (default `30`s), or token expired. | Sync server clocks via NTP; adjust `AUTH_TOKEN_LEEWAY_SECONDS` if needed. |
| `HTTP 403` with `{"detail": "error.inactive_tenant"}` | User's tenant has `is_active=False` (enforced globally by `get_current_active_user` and `PUT /tenants/me`). | Reactivate the tenant via `super_admin` (`PUT /tenants/{tenant_id}` with `{"is_active": true}`). |
| `HTTP 404` with `{"detail": "Workspace not found"}` on `GET /tenants/lookup` | Subdomain does not exist **or** the tenant is inactive (changed from `403` in PR #4). | Confirm the subdomain is lowercase `[a-z0-9-]` (3–63 chars) and `is_active=True`. |
| `HTTP 500` with `{"detail": "Webhook handler misconfigured"}` on `POST /payments/webhook` | `STRIPE_WEBHOOK_SECRET` is empty or still a placeholder (`whsec_your_webhook_secret`, etc.). | Set your real `whsec_...` signing secret from the Stripe Dashboard or `stripe listen`. |
| `HTTP 400` with `{"detail": "Invalid checkout session request"}` on `POST /payments/checkout-session` | `price_id` is not an active `Plan` in the DB, `mode` disagrees with `plan.interval`, or `success_url`/`cancel_url` origin is not in `STRIPE_ALLOWED_REDIRECT_ORIGINS` / `FRONTEND_URL`. | Seed an active `Plan` matching `price_id`, omit `mode` (or match `subscription`/`payment`), and add your frontend origin to `STRIPE_ALLOWED_REDIRECT_ORIGINS`. |
| `ImportError: cannot import name 'mldsa' from 'cryptography.hazmat.primitives.asymmetric'` | Installed `cryptography` is older than `48.0.0`. | Upgrade `pip` and install `cryptography>=48.0.0`. |
| Nginx `400 Bad Request (Request Header Or Cookie Too Large)` or silent auth failure in browser | Reverse proxy header buffer `< 8 KB`, or frontend stored the ~5 KB PQ token in a cookie (truncated at 4,096 bytes). | Increase Nginx `large_client_header_buffers 4 16k;` and send tokens exclusively in `Authorization: Bearer <token>`. |
