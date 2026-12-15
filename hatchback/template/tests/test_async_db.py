"""Tests for async database settings, repository CRUD, eager loading, and concurrency."""

import asyncio

import pytest

from app.config.settings import get_database_url, normalize_database_url
from app.models.tenant import Tenant
from app.models.user import User
from app.repositories.tenant import TenantRepository
from app.repositories.user import UserRepository
from app.services.auth import AuthService


def test_normalize_database_url_variants():
    assert (
        normalize_database_url("postgres://u:p@host:5432/db")
        == "postgresql+asyncpg://u:p@host:5432/db"
    )
    assert (
        normalize_database_url("postgresql://u:p@host:5432/db")
        == "postgresql+asyncpg://u:p@host:5432/db"
    )
    assert (
        normalize_database_url("postgresql+psycopg2://u:p@host:5432/db")
        == "postgresql+asyncpg://u:p@host:5432/db"
    )
    assert (
        normalize_database_url("postgresql+asyncpg://u:p@host:5432/db")
        == "postgresql+asyncpg://u:p@host:5432/db"
    )
    assert (
        normalize_database_url("sqlite:///./app.db")
        == "sqlite+aiosqlite:///./app.db"
    )
    assert (
        normalize_database_url("sqlite+aiosqlite:///./app.db")
        == "sqlite+aiosqlite:///./app.db"
    )
    with pytest.raises(ValueError):
        normalize_database_url("   ")


def test_get_database_url_prefers_database_url_and_normalizes():
    url = get_database_url({"DATABASE_URL": "postgresql://alice:pw@db:5432/app"})
    assert url == "postgresql+asyncpg://alice:pw@db:5432/app"

    fallback = get_database_url(
        {
            "DATABASE_USERNAME": "bob",
            "DATABASE_PASSWORD": "secret",
            "DATABASE_HOSTNAME": "pg",
            "DATABASE_PORT": "5433",
            "DATABASE_NAME": "prod_db",
        }
    )
    assert fallback == "postgresql+asyncpg://bob:secret@pg:5433/prod_db"


@pytest.mark.asyncio
async def test_async_repository_crud_and_eager_loading(db_session):
    tenant_repo = TenantRepository(db_session)
    user_repo = UserRepository(db_session)

    # Create tenant via model and dict
    tenant = await tenant_repo.create(
        Tenant(name="Async Corp", subdomain="async-corp", is_active=True)
    )
    tenant2 = await tenant_repo.create(
        {"name": "Beta Corp", "subdomain": "beta-corp", "is_active": True}
    )
    assert tenant.id is not None
    assert tenant2.id is not None

    # Read / lookup
    assert (await tenant_repo.get_by_id(tenant.id)).subdomain == "async-corp"
    assert (await tenant_repo.get_by_subdomain("beta-corp")).id == tenant2.id
    assert (await tenant_repo.get_by_name("Async Corp")).id == tenant.id
    assert len(await tenant_repo.get_all(skip=0, limit=10)) == 2

    # Update & delete tenant2
    updated_t2 = await tenant_repo.update(tenant2.id, {"name": "Beta Corp Updated"})
    assert updated_t2.name == "Beta Corp Updated"
    assert await tenant_repo.delete(tenant2.id) is True
    assert await tenant_repo.get_by_id(tenant2.id) is None
    assert await tenant_repo.delete(tenant2.id) is False

    # User CRUD
    user = await user_repo.create(
        User(
            username="async_user",
            email="async@example.com",
            hashed_password="hashed_password",
            tenant_id=tenant.id,
            role="client",
            status="active",
        )
    )
    assert (await user_repo.get_by_username("async_user")).id == user.id
    assert (await user_repo.get_by_email("async@example.com")).id == user.id
    assert len(await user_repo.get_all_by_tenant(tenant.id)) == 1

    # Verify relationship access does not raise MissingGreenlet
    loaded_user = await user_repo.get_by_id_and_tenant(user.id, tenant.id)
    assert loaded_user is not None
    assert loaded_user.tenant is not None
    assert loaded_user.tenant.is_active is True

    updated_user = await user_repo.update(user.id, {"name": "Async"})
    assert updated_user.name == "Async"
    assert await user_repo.delete(user.id) is True
    assert await user_repo.get_by_id(user.id) is None


@pytest.mark.asyncio
async def test_concurrent_async_sessions_and_http_requests(
    client, session_factory, db_session
):
    # 1. Concurrent independent AsyncSessions via asyncio.gather
    async def create_tenant(idx: int):
        async with session_factory() as session:
            repo = TenantRepository(session)
            return await repo.create(
                Tenant(
                    name=f"Concurrent {idx}",
                    subdomain=f"conc-{idx}",
                    is_active=True,
                )
            )

    created = await asyncio.gather(*(create_tenant(i) for i in range(5)))
    assert len(created) == 5
    assert {t.subdomain for t in created} == {f"conc-{i}" for i in range(5)}

    async def read_tenant(subdomain: str):
        async with session_factory() as session:
            repo = TenantRepository(session)
            return await repo.get_by_subdomain(subdomain)

    fetched = await asyncio.gather(*(read_tenant(f"conc-{i}") for i in range(5)))
    assert all(t is not None for t in fetched)

    # 2. Concurrent HTTP requests using separate AsyncSession per request
    target_tenant = created[0]
    user = User(
        username="concuser",
        email="conc@example.com",
        hashed_password="hashed_password",
        tenant_id=target_tenant.id,
        role="client",
        status="active",
    )
    db_session.add(user)
    await db_session.commit()
    await db_session.refresh(user)

    token = AuthService(db_session).create_access_token(
        data={
            "id": str(user.id),
            "tenant_id": str(user.tenant_id),
            "username": user.username,
            "email": user.email,
            "role": user.role,
        }
    )
    headers = {"Authorization": f"Bearer {token}"}

    responses = await asyncio.gather(
        client.get("/health"),
        client.get("/tenants/lookup", params={"subdomain": "conc-0"}),
        client.get("/tenants/lookup", params={"subdomain": "conc-1"}),
        client.get("/users/me", headers=headers),
        client.get("/users/me", headers=headers),
    )
    assert [r.status_code for r in responses] == [200, 200, 200, 200, 200]
    assert responses[3].json()["username"] == "concuser"
