"""Tests for consistency fixes: safe ordering, startup DB check, threadpool offloading, and seed ADMIN_PASSWORD."""

from __future__ import annotations

import json
import threading
from datetime import datetime, timedelta, timezone

import bcrypt
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import create_async_engine

from app import main as main_module
from app.config import database as db_module
from app.config.database import check_database_connection, should_skip_db_startup_check
from app.models.tenant import Tenant
from app.models.user import User
from app.repositories.base import BaseRepository
from app.repositories.tenant import TenantRepository
from app.repositories.user import UserRepository
from app.services.auth import DUMMY_BCRYPT_HASH, AuthService
from app.services.notification import NotificationService
from app.services.user import UserService
from seed import seed


@pytest.mark.asyncio
async def test_repository_safe_ordering_and_validation(db_session):
    tenant_repo = TenantRepository(db_session)
    user_repo = UserRepository(db_session)
    base_tenant_repo = BaseRepository(db_session, Tenant)

    base_ts = datetime(2026, 1, 1, tzinfo=timezone.utc)
    t_b = await tenant_repo.create(
        Tenant(
            name="Bravo",
            subdomain="bravo",
            is_active=True,
            created_at=base_ts,
        )
    )
    t_a = await tenant_repo.create(
        Tenant(
            name="Alpha",
            subdomain="alpha",
            is_active=True,
            created_at=base_ts + timedelta(seconds=1),
        )
    )
    t_c = await tenant_repo.create(
        Tenant(
            name="Charlie",
            subdomain="charlie",
            is_active=True,
            created_at=base_ts + timedelta(seconds=2),
        )
    )

    # TenantRepository default order (created_at asc, id asc)
    default_tenants = await tenant_repo.get_all()
    assert [t.subdomain for t in default_tenants] == ["bravo", "alpha", "charlie"]

    # TenantRepository honors order_by (string & column) and descending
    asc_by_name = await tenant_repo.get_all(order_by="name", descending=False)
    assert [t.name for t in asc_by_name] == ["Alpha", "Bravo", "Charlie"]

    desc_by_name = await tenant_repo.get_all(order_by="name", descending=True)
    assert [t.name for t in desc_by_name] == ["Charlie", "Bravo", "Alpha"]

    asc_by_col = await tenant_repo.get_all(
        order_by=Tenant.subdomain, descending=False
    )
    assert [t.subdomain for t in asc_by_col] == ["alpha", "bravo", "charlie"]

    # BaseRepository honors order_by and descending
    base_desc = await base_tenant_repo.get_all(order_by="name", descending=True)
    assert [t.name for t in base_desc] == ["Charlie", "Bravo", "Alpha"]

    # UserRepository.get_all_by_tenant honors order_by and descending
    await user_repo.create(
        User(
            username="zoe",
            email="zoe@example.com",
            hashed_password="h",
            tenant_id=t_a.id,
        )
    )
    await user_repo.create(
        User(
            username="adam",
            email="adam@example.com",
            hashed_password="h",
            tenant_id=t_a.id,
        )
    )
    users_asc = await user_repo.get_all_by_tenant(
        t_a.id, order_by="username", descending=False
    )
    assert [u.username for u in users_asc] == ["adam", "zoe"]
    users_desc = await user_repo.get_all_by_tenant(
        t_a.id, order_by="username", descending=True
    )
    assert [u.username for u in users_desc] == ["zoe", "adam"]

    # Invalid columns, methods, relationships, and foreign model columns are rejected
    for bad_col in ("nonexistent_col", "__class__", "users", User.username):
        with pytest.raises(ValueError, match="Invalid order_by column"):
            await tenant_repo.get_all(order_by=bad_col)

    for bad_user_col in ("nonexistent_col", "to_dict", "tenant", Tenant.subdomain):
        with pytest.raises(ValueError, match="Invalid order_by column"):
            await user_repo.get_all_by_tenant(t_a.id, order_by=bad_user_col)
        with pytest.raises(ValueError, match="Invalid order_by column"):
            await user_repo.get_all(order_by=bad_user_col)

    assert t_b.id != t_c.id


@pytest.mark.asyncio
async def test_startup_database_connectivity_check_and_lifespan(
    db_engine, tmp_path, monkeypatch
):
    # Reachable engine succeeds
    await check_database_connection(db_engine)

    # Unreachable engine fails fast with redacted URL
    unreachable = create_async_engine(
        "postgresql+asyncpg://alice:super-secret-pw@127.0.0.1:1/missing_db"
    )
    try:
        with pytest.raises(RuntimeError, match="Database connectivity check failed") as exc_info:
            await check_database_connection(unreachable)
        msg = str(exc_info.value)
        assert "127.0.0.1:1/missing_db" in msg
        assert "super-secret-pw" not in msg
    finally:
        await unreachable.dispose()

    # Environment skip policy
    assert should_skip_db_startup_check({"APP_ENV": "test"}) is True
    assert should_skip_db_startup_check({"APP_ENV": "testing"}) is True
    assert should_skip_db_startup_check({"APP_ENV": "development"}) is False
    assert should_skip_db_startup_check({"APP_ENV": "production"}) is False
    assert (
        should_skip_db_startup_check(
            {"APP_ENV": "test", "SKIP_DB_STARTUP_CHECK": "0"}
        )
        is False
    )
    assert (
        should_skip_db_startup_check(
            {"APP_ENV": "production", "SKIP_DB_STARTUP_CHECK": "1"}
        )
        is True
    )

    # Lifespan runs DB connectivity check in non-test env
    monkeypatch.setenv("APP_ENV", "development")
    monkeypatch.delenv("SKIP_DB_STARTUP_CHECK", raising=False)
    monkeypatch.setattr(main_module, "engine", db_engine)
    async with main_module.app.router.lifespan_context(main_module.app):
        pass

    # Lifespan fails fast when DB is unreachable in non-test env
    async def failing_check(eng):
        raise RuntimeError("Database connectivity check failed (simulated)")

    monkeypatch.setattr(main_module, "check_database_connection", failing_check)
    with pytest.raises(RuntimeError, match="Database connectivity check failed"):
        async with main_module.app.router.lifespan_context(main_module.app):
            pass

    # Lifespan skips DB connectivity check when APP_ENV=test
    monkeypatch.setenv("APP_ENV", "test")
    async with main_module.app.router.lifespan_context(main_module.app):
        pass

    # Keep db_module imported to confirm exported symbols
    assert hasattr(db_module, "validate_database")


@pytest.mark.asyncio
async def test_blocking_bcrypt_and_mailersend_offloaded_off_event_loop(
    db_session, monkeypatch
):
    loop_tid = threading.get_ident()
    hash_tids: list[int] = []
    check_tids: list[int] = []
    mail_tids: list[int] = []

    real_hashpw = bcrypt.hashpw
    real_checkpw = bcrypt.checkpw

    def tracked_hashpw(password: bytes, salt: bytes) -> bytes:
        hash_tids.append(threading.get_ident())
        return real_hashpw(password, salt)

    def tracked_checkpw(password: bytes, hashed: bytes) -> bool:
        check_tids.append(threading.get_ident())
        return real_checkpw(password, hashed)

    monkeypatch.setattr(bcrypt, "hashpw", tracked_hashpw)
    monkeypatch.setattr(bcrypt, "checkpw", tracked_checkpw)

    tenant = Tenant(name="Thread Org", subdomain="thread-org", is_active=True)
    db_session.add(tenant)
    await db_session.commit()
    await db_session.refresh(tenant)

    user_service = UserService(db_session)
    user = await user_service.create_user(
        username="threaduser",
        email="thread@example.com",
        password="InitialPassword123!",
        tenant=tenant,
    )
    assert len(hash_tids) == 1
    assert hash_tids[0] != loop_tid
    assert real_checkpw(b"InitialPassword123!", user.hashed_password.encode("utf-8"))

    auth_service = AuthService(db_session)

    # Real user login runs bcrypt.checkpw on worker thread
    authed = await auth_service.authenticate_user(
        "threaduser", "InitialPassword123!", tenant.id
    )
    assert authed is not None
    assert authed["username"] == "threaduser"
    assert len(check_tids) == 1 and check_tids[0] != loop_tid

    # Non-existent user timing-safe dummy hash path also runs off the loop
    missing = await auth_service.authenticate_user(
        "missinguser", "SomePassword123!", tenant.id
    )
    assert missing is None
    assert len(check_tids) == 2 and check_tids[1] != loop_tid
    assert len(DUMMY_BCRYPT_HASH) == 60

    # change_password verifies and re-hashes off the loop
    await auth_service.change_password(
        user.id, "InitialPassword123!", "RotatedPassword456!"
    )
    assert len(check_tids) == 3 and check_tids[2] != loop_tid
    assert len(hash_tids) == 2 and hash_tids[1] != loop_tid
    assert real_checkpw(b"RotatedPassword456!", user.hashed_password.encode("utf-8"))

    # forgot_password offloads MailerSend notification call off the loop
    sent_payloads: list[tuple[str, str]] = []

    def tracked_send(self, to_email: str, token: str):
        mail_tids.append(threading.get_ident())
        sent_payloads.append((to_email, token))

    monkeypatch.setattr(
        NotificationService, "send_password_recovery_email", tracked_send
    )
    await auth_service.forgot_password("thread@example.com", tenant.id)
    assert len(mail_tids) == 1 and mail_tids[0] != loop_tid
    assert len(sent_payloads) == 1 and sent_payloads[0][0] == "thread@example.com"


@pytest.mark.asyncio
async def test_seed_honors_admin_password_env_or_falls_back_to_seeds_json(
    tmp_path, monkeypatch, capsys
):
    seeds_payload = {
        "tenants": [
            {
                "name": "Seed Org",
                "subdomain": "seed-org",
                "domain": "seed.example.com",
                "is_active": True,
            }
        ],
        "users": [
            {
                "username": "admin",
                "email": "admin@seed.example.com",
                "password": "default-json-password",
                "role": "admin",
                "status": "active",
                "name": "Admin",
                "surname": "User",
                "tenant": "Seed Org",
            },
            {
                "username": "member",
                "email": "member@seed.example.com",
                "password": "member-json-password",
                "role": "client",
                "status": "active",
                "name": "Regular",
                "surname": "Member",
                "tenant": "Seed Org",
            },
        ],
    }

    # 1. Without ADMIN_PASSWORD -> uses seeds.json password
    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
    from app.config.database import Base

    seeds_file = tmp_path / "seeds.json"
    seeds_file.write_text(json.dumps(seeds_payload), encoding="utf-8")

    db1 = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'seed1.db'}")
    async with db1.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    sf1 = async_sessionmaker(bind=db1, class_=AsyncSession, expire_on_commit=False)

    monkeypatch.delenv("ADMIN_PASSWORD", raising=False)
    await seed(seeds_path=str(seeds_file), session_factory=sf1, dispose_engine=False)
    async with sf1() as s1:
        admin1 = (
            await s1.execute(select(User).where(User.username == "admin"))
        ).scalars().first()
        assert admin1 is not None
        assert bcrypt.checkpw(
            b"default-json-password", admin1.hashed_password.encode("utf-8")
        )
    await db1.dispose()

    # 2. With ADMIN_PASSWORD -> overrides admin only, preserves member, never prints secret
    db2 = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'seed2.db'}")
    async with db2.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    sf2 = async_sessionmaker(bind=db2, class_=AsyncSession, expire_on_commit=False)

    override_pw = "SuperSecretSeedPassword!99"
    monkeypatch.setenv("ADMIN_PASSWORD", override_pw)
    capsys.readouterr()
    await seed(seeds_path=str(seeds_file), session_factory=sf2, dispose_engine=False)
    out = capsys.readouterr().out
    assert override_pw not in out

    async with sf2() as s2:
        admin2 = (
            await s2.execute(select(User).where(User.username == "admin"))
        ).scalars().first()
        member2 = (
            await s2.execute(select(User).where(User.username == "member"))
        ).scalars().first()
        assert admin2 is not None and member2 is not None
        assert bcrypt.checkpw(
            override_pw.encode("utf-8"), admin2.hashed_password.encode("utf-8")
        )
        assert not bcrypt.checkpw(
            b"default-json-password", admin2.hashed_password.encode("utf-8")
        )
        assert bcrypt.checkpw(
            b"member-json-password", member2.hashed_password.encode("utf-8")
        )
    await db2.dispose()
