import pytest

from app.dependencies import get_current_active_user
from app.main import app
from app.models.tenant import Tenant
from app.models.user import User


@pytest.mark.asyncio
async def test_get_users_admin(client, db_session):
    # Create a tenant
    tenant = Tenant(name="Test Tenant", subdomain="test-tenant")
    db_session.add(tenant)
    await db_session.commit()
    await db_session.refresh(tenant)

    # Create an admin user
    admin_user = User(
        username="admin",
        email="admin@example.com",
        hashed_password="hashed_password",
        name="Admin",
        surname="User",
        role="admin",
        tenant_id=tenant.id,
        status="active",
    )
    db_session.add(admin_user)

    # Create a regular user
    regular_user = User(
        username="regular",
        email="user@example.com",
        hashed_password="hashed_password",
        name="Regular",
        surname="User",
        role="client",
        tenant_id=tenant.id,
        status="active",
    )
    db_session.add(regular_user)
    await db_session.commit()

    try:
        # Override dependency to authenticate as admin
        app.dependency_overrides[get_current_active_user] = lambda: admin_user

        response = await client.get("/users")
        assert response.status_code == 200
        data = response.json()
        assert len(data) == 2
        assert data[0]["email"] == "admin@example.com"
        assert data[1]["email"] == "user@example.com"

        # Override dependency to authenticate as regular user
        app.dependency_overrides[get_current_active_user] = lambda: regular_user

        response = await client.get("/users")
        assert response.status_code == 403
    finally:
        # Clean up only our override
        app.dependency_overrides.pop(get_current_active_user, None)
