import pytest
from sqlalchemy import select

from app.models.tenant import Tenant
from app.models.user import User
from app.services.auth import AuthService


def _make_auth_header(db_session, user: User) -> dict:
    auth_service = AuthService(db_session)
    token = auth_service.create_access_token(
        data={
            "id": str(user.id),
            "tenant_id": str(user.tenant_id),
            "username": user.username,
            "email": user.email,
            "role": user.role,
        }
    )
    return {"Authorization": f"Bearer {token}"}


async def _seed_tenant_and_user(
    db_session,
    *,
    subdomain="acme",
    is_active=True,
    role="admin",
    status="active",
    username="user1",
    email="user1@example.com",
):
    tenant = Tenant(
        name=f"Tenant {subdomain}",
        subdomain=subdomain,
        domain=f"{subdomain}.internal.example.com",
        is_active=is_active,
    )
    db_session.add(tenant)
    await db_session.commit()
    await db_session.refresh(tenant)

    user = User(
        username=username,
        email=email,
        hashed_password="hashed_password",
        role=role,
        status=status,
        tenant_id=tenant.id,
    )
    db_session.add(user)
    await db_session.commit()
    await db_session.refresh(user)
    return tenant, user


@pytest.mark.asyncio
async def test_read_main(client):
    """Test that docs and health check endpoints respond."""
    docs = await client.get("/docs")
    assert docs.status_code == 200
    health = await client.get("/health")
    assert health.status_code == 200
    assert health.json() == {"status": "ok"}


@pytest.mark.asyncio
async def test_tenants_require_authentication(client):
    assert (await client.get("/tenants")).status_code == 401
    assert (
        await client.post(
            "/tenants",
            json={"name": "Anon Tenant", "subdomain": "anon-tenant", "domain": "anon.com"},
        )
    ).status_code == 401


@pytest.mark.asyncio
async def test_non_admin_cannot_list_or_create_tenants(client, db_session):
    _, regular_user = await _seed_tenant_and_user(
        db_session,
        subdomain="client-org",
        role="client",
        username="clientuser",
        email="client@example.com",
    )
    headers = _make_auth_header(db_session, regular_user)

    list_resp = await client.get("/tenants", headers=headers)
    assert list_resp.status_code == 403

    create_resp = await client.post(
        "/tenants",
        json={"name": "Forbidden Tenant", "subdomain": "forbidden-tenant", "domain": "f.com"},
        headers=headers,
    )
    assert create_resp.status_code == 403


@pytest.mark.asyncio
async def test_tenant_admin_cannot_list_or_create_tenants(client, db_session):
    _, admin_user = await _seed_tenant_and_user(
        db_session,
        subdomain="admin-org",
        role="admin",
        username="adminuser",
        email="admin@example.com",
    )
    headers = _make_auth_header(db_session, admin_user)

    create_resp = await client.post(
        "/tenants",
        json={"name": "Test Tenant", "subdomain": "test-subdomain", "domain": "test.com"},
        headers=headers,
    )
    assert create_resp.status_code == 403

    list_resp = await client.get("/tenants", headers=headers)
    assert list_resp.status_code == 403


@pytest.mark.asyncio
async def test_super_admin_can_create_and_list_tenants_with_pagination(
    client, db_session
):
    _, super_admin = await _seed_tenant_and_user(
        db_session,
        subdomain="super-org",
        role="super_admin",
        username="superadmin",
        email="super@example.com",
    )
    headers = _make_auth_header(db_session, super_admin)

    for idx in range(3):
        create_resp = await client.post(
            "/tenants",
            json={
                "name": f"Test Tenant {idx}",
                "subdomain": f"test-sub-{idx}",
                "domain": f"t{idx}.com",
            },
            headers=headers,
        )
        assert create_resp.status_code == 200
        data = create_resp.json()
        assert data["name"] == f"Test Tenant {idx}"
        assert "id" in data

    list_resp = await client.get("/tenants", headers=headers)
    assert list_resp.status_code == 200
    tenants = list_resp.json()
    assert len(tenants) == 4

    page_resp = await client.get(
        "/tenants", params={"skip": 1, "limit": 2}, headers=headers
    )
    assert page_resp.status_code == 200
    page = page_resp.json()
    assert len(page) == 2
    assert [t["id"] for t in page] == [tenants[1]["id"], tenants[2]["id"]]

    assert (await client.get("/tenants", params={"skip": -1}, headers=headers)).status_code == 422
    assert (await client.get("/tenants", params={"limit": 0}, headers=headers)).status_code == 422
    assert (await client.get("/tenants", params={"limit": 101}, headers=headers)).status_code == 422


@pytest.mark.asyncio
async def test_tenant_lookup_exposes_only_minimal_public_fields(client, db_session):
    active_tenant, _ = await _seed_tenant_and_user(
        db_session,
        subdomain="public-org",
        is_active=True,
        username="u1",
        email="u1@example.com",
    )
    await _seed_tenant_and_user(
        db_session,
        subdomain="inactive-org",
        is_active=False,
        username="u2",
        email="u2@example.com",
    )

    resp = await client.get("/tenants/lookup", params={"subdomain": "public-org"})
    assert resp.status_code == 200
    body = resp.json()
    assert set(body.keys()) == {"id", "name", "subdomain"}
    assert body["id"] == str(active_tenant.id)
    assert body["subdomain"] == "public-org"
    assert "domain" not in body
    assert "is_active" not in body
    assert "created_at" not in body
    assert "users" not in body

    # Inactive tenant should not be exposed or distinguishable from non-existent
    inactive_resp = await client.get("/tenants/lookup", params={"subdomain": "inactive-org"})
    assert inactive_resp.status_code == 404

    missing_resp = await client.get("/tenants/lookup", params={"subdomain": "does-not-exist"})
    assert missing_resp.status_code == 404


@pytest.mark.asyncio
async def test_tenant_lookup_rejects_invalid_subdomain(client):
    for bad_sub in ("ab", "", "a" * 64, "UpperCase", "bad_sub", "bad.sub", "bad sub"):
        resp = await client.get("/tenants/lookup", params={"subdomain": bad_sub})
        assert resp.status_code == 422, f"Expected 422 for subdomain={bad_sub!r}"


@pytest.mark.asyncio
async def test_tenant_lookup_rate_limit(client, db_session):
    await _seed_tenant_and_user(
        db_session,
        subdomain="rate-org",
        is_active=True,
        username="rl1",
        email="rl1@example.com",
    )
    for i in range(20):
        resp = await client.get("/tenants/lookup", params={"subdomain": "rate-org"})
        assert resp.status_code == 200, f"Request {i + 1} failed with {resp.status_code}"

    limited = await client.get("/tenants/lookup", params={"subdomain": "rate-org"})
    assert limited.status_code == 429


@pytest.mark.asyncio
async def test_put_tenants_me_respects_is_active_and_cannot_self_deactivate(
    client, db_session
):
    # 1. Active admin on active tenant can update name, but cannot set is_active=False
    active_tenant, active_admin = await _seed_tenant_and_user(
        db_session,
        subdomain="live-org",
        is_active=True,
        role="admin",
        status="active",
        username="liveadmin",
        email="live@example.com",
    )
    headers = _make_auth_header(db_session, active_admin)

    tenant_id = active_tenant.id
    resp = await client.put(
        "/tenants/me",
        json={"name": "Updated Live Org", "is_active": False},
        headers=headers,
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["name"] == "Updated Live Org"
    assert body["is_active"] is True

    db_session.expire_all()
    refreshed = (
        await db_session.execute(select(Tenant).where(Tenant.id == tenant_id))
    ).scalars().first()
    assert refreshed is not None
    assert refreshed.is_active is True

    # 2. Inactive user is rejected
    _, suspended_admin = await _seed_tenant_and_user(
        db_session,
        subdomain="susp-org",
        is_active=True,
        role="admin",
        status="suspended",
        username="suspadmin",
        email="susp@example.com",
    )
    susp_headers = _make_auth_header(db_session, suspended_admin)
    resp_susp = await client.put(
        "/tenants/me", json={"name": "Should Fail"}, headers=susp_headers
    )
    assert resp_susp.status_code == 400

    # 3. Active admin belonging to an inactive tenant is rejected
    _, inactive_tenant_admin = await _seed_tenant_and_user(
        db_session,
        subdomain="dead-org",
        is_active=False,
        role="admin",
        status="active",
        username="deadadmin",
        email="dead@example.com",
    )
    dead_headers = _make_auth_header(db_session, inactive_tenant_admin)
    resp_dead = await client.put(
        "/tenants/me", json={"name": "Should Also Fail"}, headers=dead_headers
    )
    assert resp_dead.status_code == 403
