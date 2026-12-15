# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

## [0.4.2] - 2026-12-15

### Fixed

- Pinned `sqlalchemy>=2.0,<2.1` in `hatchback/template/requirements.txt`, `hatchback/template/pyproject.toml`, and `setup.py` (`install_requires`, used by `hbk inspect` alongside `sqlacodegen` and `psycopg2-binary`) so fresh installs stay on SQLAlchemy 2.0.x instead of resolving SQLAlchemy 2.1.x (where plain `postgresql://` URLs default to `psycopg` v3 and fail with `ModuleNotFoundError: No module named 'psycopg'` when only `psycopg2-binary` is installed).
- Updated `hbk migrate-post-quantum` Step 4 (`hatchback/commands/migrate_post_quantum.py`) to automatically pin unconstrained `sqlalchemy` entries in `requirements.txt` and `pyproject.toml` to `sqlalchemy>=2.0,<2.1` (dry-run aware, backed up, idempotent, preserving already-constrained pins and skipping async SQLAlchemy / `asyncpg` projects), and updated `hbk upgrade` (`hatchback/commands/upgrade.py`) to emit a non-destructive one-line warning when `requirements.txt` has an unpinned `sqlalchemy` entry.

## [0.4.1] - 2026-12-15

### Added

- **`hbk migrate-post-quantum` CLI command** (`hatchback/commands/migrate_post_quantum.py`): automates migrating existing pre-0.4.0 Hatchback projects to hybrid post-quantum (`EdDSA+ML-DSA-65`) authentication and PR #4 security hardening across all 13 guide steps:
  - Git branch/tag backup (`chore/upgrade-pq-auth` / `pre-pq-auth-upgrade`), lazy timestamped `.hatchback-backup/` backups (`.env` saved with mode `0600`), and `pg_dump` recommendation.
  - Python `>= 3.10` check, optional `pip install --upgrade hatchback` with automatic process re-exec (`python -m hatchback` via `hatchback/__main__.py`) when the installed version changes, skill sync (`hbk upgrade` equivalent), `requirements.txt` / `pyproject.toml` dependency update (`python-jose[cryptography]` -> `cryptography>=48.0.0`), and `mldsa` import verification.
  - Safe historical-template hash matching (`hatchback/commands/_pq_template_hashes.py`): unmodified pre-0.4.0 and 0.4.0 template files (including optional Stripe and Docker files when present) are upgraded cleanly, already-migrated files are skipped idempotently, and user-customized files are never overwritten (written as `<file>.hatchback-new` with ready-to-run `diff -u` instructions).
  - Idempotent `.gitignore` / `.dockerignore` secret exclusions, non-destructive `.env` / `.env.example` updates, two-phase rollout support (`--phase a` HS256 legacy compat vs `--phase b` `EdDSA+ML-DSA-65` cutover, including backing up and switching `.env` from Phase A's `AUTH_TOKEN_ALGORITHM=HS256` / `AUTH_ACCEPT_LEGACY_HS256_TOKENS=true` to `EdDSA+ML-DSA-65` / `false` while preserving custom algorithms), and key generation (`--key-format files|env` with restrictive `0600` `.env.pq.generated` output and zero private-key stdout logging).
  - Hermetic test suite merge + `APP_ENV=test pytest -q` run, client/proxy header checklist with Nginx config detection, and clean-environment production fail-fast verification.
  - Full dry-run (`--dry-run` with explicit dry-run summary labels and zero side effects), non-interactive (`--yes`/`-y`), and granular skip flags (`--skip-git`, `--skip-pip-upgrade`, `--skip-install`, `--skip-tests`, `--skip-verify`).
- Offline test suite (`tests/test_migrate_post_quantum.py` + `tests/fixtures/v0_3_0_snapshot.json`) covering dry-run wording, full Phase B and Phase A -> Phase B cutover migrations, idempotency, conflict `.hatchback-new` handling, `files` vs `env` key formats, private-key redaction, interactive prompts, Step 3 re-exec after `pip` upgrade, and CLI registration.

### Changed

- Updated documentation ([README.md](README.md), [docs/upgrading/post-quantum-auth.md](docs/upgrading/post-quantum-auth.md), template `README.md`, and `hatchback` agent skill) and the [hatchback.dev](https://hatchback.dev) landing page (`web/index.html`, `web/style.css`) for v0.4.1 and `hbk migrate-post-quantum`.

### Fixed

- Phase B `.env` cutover after Phase A (`hatchback/commands/migrate_post_quantum.py`): `--phase b` now detects Phase A's `AUTH_TOKEN_ALGORITHM=HS256` in `.env`, prompts for confirmation (auto-accepted with `--yes`, previewed in `--dry-run`), backs up `.env`, switches `AUTH_TOKEN_ALGORITHM` to `EdDSA+ML-DSA-65` and `AUTH_ACCEPT_LEGACY_HS256_TOKENS` to `false` (preserving comments, ordering, and custom algorithms), and prints clear cutover guidance.
- Hermetic template tests (`hatchback/template/tests/conftest.py`, `hatchback/template/tests/test_pq_auth.py`, `hatchback/template/tests/test_security.py`): added an autouse `isolate_auth_env` fixture neutralizing ambient `.env` auth/PQ variables (`AUTH_*`, `PQ_*`, `ALLOW_EPHEMERAL_PQ_KEYS`, `CORS_ORIGINS`), set `AUTH_TOKEN_ALGORITHM=EdDSA+ML-DSA-65` explicitly in `test_startup_fail_fast_and_config_error_not_swallowed`, and retained v0.4.0 template test hashes in `hatchback/commands/_pq_template_hashes.py` so previously migrated projects upgrade cleanly.
- Dry-run summary labels (`hatchback/commands/migrate_post_quantum.py`): `--dry-run` now labels steps `Would do (Auto)` / `Would need action` / `Skipped (Dry-run)` instead of `Done (Auto)` / `Partial / Needs Action` and uses dry-run wording in the footer and panels.
- Step 3 self-reload (`hatchback/commands/migrate_post_quantum.py`, `hatchback/__main__.py`): when an interactive `pip install --upgrade hatchback` changes the installed version, the CLI prints a notice and re-execs `python -m hatchback migrate-post-quantum` with `--skip-pip-upgrade --skip-git` so the newly installed code and templates take effect.

## [0.4.0] - 2026-12-15

### Breaking changes / Upgrade notes

- **Default token algorithm changed to `EdDSA+ML-DSA-65`**: Hybrid Ed25519 + NIST FIPS 204 ML-DSA-65 (`EdDSA+ML-DSA-65`) is now the default `AUTH_TOKEN_ALGORITHM`. Existing `HS256` deployments upgrading without updating `.env` will default to `EdDSA+ML-DSA-65`; either set `AUTH_TOKEN_ALGORITHM=HS256` with a strong `SECRET_KEY` or generate persistent PQ keys (`python -m app.security.keys generate --out-dir keys`).
- **Token size (~5 KB)**: `EdDSA+ML-DSA-65` tokens are ~5.0 KB (~4,991 chars; `ML-DSA-65` ~4,903 chars vs. ~480 chars for `HS256`), exceeding the 4,096-byte RFC 6265 browser cookie limit. Always send tokens in the `Authorization: Bearer <token>` header (never in cookies) and configure reverse proxies to allow >= 8 KB request headers.
- **Legacy HS256 token transition**: Pre-0.4.0 `HS256` tokens lack `iat`, `iss`, `aud`, and `type` claims. In `HS256` mode, `AUTH_ACCEPT_LEGACY_HS256_TOKENS` defaults to `true` so existing access tokens continue verifying (signature and `exp` still enforced) until they expire, after which it should be set to `false`. This option only applies in `HS256` mode.
- **Strict configuration and endpoint behavior changes**:
  - `SECRET_KEY` (required when `AUTH_TOKEN_ALGORITHM=HS256`) no longer falls back to a hardcoded default; it must be at least 32 characters and not a placeholder value (fail-fast).
  - `CORS_ORIGINS` is env-configured and strictly validated (rejects `*` and `null`; an explicit empty string disables CORS; unset defaults to `http://localhost:3000`, `http://localhost:5173`, `http://localhost:8000`).
  - `POST /auth/register` ignores client-supplied `role` and `status` and always assigns `role="client"`.
  - `GET /tenants` and `POST /tenants` now require `super_admin`; `GET /tenants/lookup` returns `404` (instead of `403`) for inactive tenants, validates subdomain format, and is rate-limited (`20/minute`); `PUT /tenants/me` requires an active user on an active tenant.
  - `STRIPE_WEBHOOK_SECRET` defaults to empty in `module.json`; missing or placeholder secrets are rejected at runtime.
- **Dependency replacement**: `python-jose[cryptography]` is removed and replaced with `cryptography>=48.0.0`.
- **`hbk upgrade` does not overwrite application code**: `hbk upgrade` only syncs agent skills and infrastructure files (it skips `app/`, `tests/`, `.env`, `.env.example`, `.gitignore`, `requirements.txt`, `pyproject.toml`, and Docker files). Follow the step-by-step upgrade guide at [docs/upgrading/post-quantum-auth.md](docs/upgrading/post-quantum-auth.md) (no database migrations are required).

### Added

- Hybrid post-quantum token signing (`EdDSA+ML-DSA-65`: Ed25519 + NIST FIPS 204 ML-DSA-65 via `cryptography>=48.0.0`) as the default in `app/security/tokens.py` and `app/security/keys.py`, plus pure `ML-DSA-65` and opt-in legacy `HS256` modes via `AUTH_TOKEN_ALGORITHM`.
- Key generation CLI (`python -m app.security.keys generate`, supporting `--format files` with mode `0600`/`0644` and `--format env`, `--alg`, `--kid`, `--out-dir`, `--force`) and automatic key generation + `.env` path configuration in `hbk init` when installing dependencies.
- Zero-downtime key rotation via verification keyring (`PQ_VERIFY_KEYS_PATH` / `PQ_VERIFY_KEYS_B64`), header `kid` dispatch, and automatic reload when key files change on disk.
- Legacy HS256 compatibility option (`AUTH_ACCEPT_LEGACY_HS256_TOKENS`, `HS256` mode only) and configurable clock-skew leeway (`AUTH_TOKEN_LEEWAY_SECONDS`, default `30` seconds).
- Strict header, JSON, and claim validation: algorithm pinning (rejects `alg: "none"` and mismatches), printable-ASCII `kid` validation with constant-time UTF-8 byte comparison, canonical unpadded base64url enforcement, strict JSON parsing rejecting duplicate keys and `NaN`/`Infinity`, finite numeric `exp`/`iat`/`nbf` checks, `iss`/`aud` verification, and `access` vs `reset_password` `type` isolation.
- Fail-fast startup validation of the token manager in FastAPI `lifespan` (`get_token_manager()`), restricting ephemeral PQ key generation to explicit dev/test `APP_ENV` (`development`, `dev`, `local`, `test`, `testing`) or `ALLOW_EPHEMERAL_PQ_KEYS=1`.
- Template `pyproject.toml` (dependencies, `dev` extras, Ruff/isort config) and template `.gitignore` ignoring `.env`, `keys/`, `pq_private*.json`, and `*.key`.
- GitHub Actions CI workflow (`.github/workflows/ci.yml`) running Ruff lint checks (`E9,F63,F7,F82`) and CLI, module, Stripe, and template test suites on Python 3.11 and 3.12 with `permissions: contents: read`.
- Upgrade guide at [docs/upgrading/post-quantum-auth.md](docs/upgrading/post-quantum-auth.md).
- Test suites for post-quantum auth (`hatchback/template/tests/test_pq_auth.py`), security hardening (`hatchback/template/tests/test_security.py`), `hbk init` (`tests/test_init.py`), CLI exit codes (`tests/test_cli.py`), and Stripe webhooks/checkout (`tests/test_stripe_module.py`).

### Changed

- Updated `python_requires` in `setup.py` to `>=3.9` (template `pyproject.toml` specifies `>=3.10`).
- Switched template database URL scheme in `app/config/database.py` to explicit `postgresql+psycopg2://`.
- Replaced `curl`-based Docker `HEALTHCHECK` in `hatchback/optional_templates/docker/Dockerfile` with Python stdlib `urllib.request`.
- Propagated `pytest` non-zero exit codes in `hbk test` (`hatchback/commands/test.py`).
- Added `.gitignore` to `EXCLUDE_FILES` in `hbk upgrade` (`hatchback/commands/upgrade.py`).
- Moved `GET /tenants` pagination (`skip >= 0`, `1 <= limit <= 100`) to SQL-level `BaseRepository.get_all(skip=..., limit=...)`.
- Updated `hbk init` to render `.env` line-by-line from `.env.example`, generate a random 48-byte URL-safe `SECRET_KEY`, and wire `PQ_SIGNING_KEY_PATH` / `PQ_PUBLIC_KEY_PATH`.
- Fixed repository/documentation URLs across `setup.py`, `CONTRIBUTING.md`, `ROADMAP.md`, and `web/index.html`, updated `SECURITY.md` to use GitHub Security Advisories and list `0.4.x` as supported, and repaired misplaced Docker notes in `.github/skills/hatchback/SKILL.md`.

### Security

- Prevented role escalation on `POST /auth/register`: removed `role` and `status` from `UserBase`/`UserCreate` and hardcoded `role="client"`.
- Restricted `GET /tenants` and `POST /tenants` to `super_admin` (`RoleChecker(["super_admin"])` + `get_current_active_user`).
- Hardened `GET /tenants/lookup` with `TenantPublic` minimal fields (`id`, `name`, `subdomain`), subdomain regex/length validation (`3-63`, `^[a-z0-9-]+$`), `20/minute` rate limit, and `404` for both missing and inactive tenants.
- Enforced active user and active tenant checks on `PUT /tenants/me` (and active tenant checks in `get_current_active_user`), stripping `is_active` from self-updates.
- Enforced `SECRET_KEY` validation (`>= 32` chars, rejects empty/placeholder values, fail-fast) and strict `CORS_ORIGINS` validation (rejects `*`, `null`, invalid schemes, control characters, and embedded credentials).
- Fixed bcrypt dummy-hash timing mitigation in `AuthService.authenticate_user` to use a valid 60-character `$2b$12$` hash.
- Hardened the optional Stripe module (`hatchback/optional_templates/stripe/`): idempotent webhook handling for out-of-order `checkout.session.completed`, `payment_intent.*`, and `customer.subscription.*` events with `IntegrityError` handling and `500` on persistence failures; propagates `tenant_id`/`user_id` into `subscription_data.metadata` and `payment_intent_data.metadata`; validates active `price_id`, `mode`, and redirect URLs against `STRIPE_ALLOWED_REDIRECT_ORIGINS`/`FRONTEND_URL`; defaults `STRIPE_WEBHOOK_SECRET` to empty and rejects missing/placeholder secrets; sanitizes error responses to prevent raw exception leaks.
- Added `keys/`, `*.key`, and `pq_private*.json` to `.dockerignore` and template `.gitignore`.
- Ensured `TokenConfigurationError` is no longer swallowed as `401`.

### Removed

- Removed `python-jose[cryptography]` from template dependencies (`hatchback/template/requirements.txt`), replaced by `cryptography>=48.0.0`.

## [0.3.0] - 2026-09-05

### Added

- Modular extensions system (`hbk add <module>`, `hbk add --list`, `hbk remove <module>`, `module.json` manifests, and `.hatchback/modules.json` project registry).
- `ROADMAP.md` with module catalogue and progress tracking.
- `tests/test_modules.py` covering module install/uninstall round-trips, idempotency, Docker, and UTF-16 encoding handling.

### Changed

- Ported Docker (`Dockerfile`, `docker-compose.yml`, `.dockerignore`) and Stripe integrations to optional modules under `hatchback/optional_templates/`.
- Updated `hbk remove` to auto-detect scaffolded resources vs. installed modules.

### Fixed

- Preserved original file encoding (`UTF-8`, `UTF-8-BOM`, `UTF-16`) when modifying `requirements.txt` and `.env`.

## [0.2.0] - 2026-05-23

### Added

- Opt-in Stripe payment integration (`hbk init --stripe`) with checkout sessions, signed webhooks, and `plans`, `subscriptions`, and `payments` tables.
- Static CLI logo.

For earlier releases (v0.1.x), see [GitHub Releases](https://github.com/Neurothread-AI-Lab/hatchback/releases).

[Unreleased]: https://github.com/Neurothread-AI-Lab/hatchback/compare/v0.4.2...HEAD
[0.4.2]: https://github.com/Neurothread-AI-Lab/hatchback/compare/v0.4.1...v0.4.2
[0.4.1]: https://github.com/Neurothread-AI-Lab/hatchback/compare/v0.4.0...v0.4.1
[0.4.0]: https://github.com/Neurothread-AI-Lab/hatchback/compare/v0.3.0...v0.4.0
[0.3.0]: https://github.com/Neurothread-AI-Lab/hatchback/compare/v0.2.0...v0.3.0
[0.2.0]: https://github.com/Neurothread-AI-Lab/hatchback/compare/v0.1.11...v0.2.0
