from app.dependencies import get_current_user
from app.models.user import User


def _override_auth(client):
    dummy_user = User(
        username="tester",
        email="tester@example.com",
        hashed_password="x",
        role="admin",
        status="active",
    )
    client.app.dependency_overrides[get_current_user] = lambda: dummy_user


def test_read_main(client):
    """
    Test that the app is running (health check or similar).
    Since we don't have a root endpoint, we check 404 or docs.
    """
    response = client.get("/docs")
    assert response.status_code == 200


def test_create_tenant(client):
    """
    Test creating a new tenant.
    """
    _override_auth(client)
    response = client.post(
        "/tenants",
        json={
            "name": "Test Tenant",
            "subdomain": "test-subdomain",
            "domain": "test.com",
        },
    )
    assert response.status_code == 200
    data = response.json()
    assert data["name"] == "Test Tenant"
    assert "id" in data


def test_read_tenants(client):
    """
    Test reading tenants.
    """
    _override_auth(client)
    # Create a tenant first
    client.post(
        "/tenants",
        json={"name": "Tenant 1", "subdomain": "subdomain1", "domain": "t1.com"},
    )
    client.post(
        "/tenants",
        json={"name": "Tenant 2", "subdomain": "subdomain2", "domain": "t2.com"},
    )

    response = client.get("/tenants")
    assert response.status_code == 200
    data = response.json()
    assert len(data) == 2
