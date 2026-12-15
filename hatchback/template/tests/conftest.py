import os

os.environ.setdefault("APP_ENV", "test")
os.environ.setdefault("SECRET_KEY", "test-secret-key-for-pytest-only-32plus-chars")
os.environ["CORS_ORIGINS"] = "http://localhost:3000,http://localhost:5173,http://localhost:8000"

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.config.database import Base, get_db
from app.config.limiter import limiter
from app.main import app
from app.security.tokens import reset_token_manager_cache

# Use in-memory SQLite for tests
SQLALCHEMY_DATABASE_URL = "sqlite:///:memory:"

engine = create_engine(
    SQLALCHEMY_DATABASE_URL,
    connect_args={"check_same_thread": False},
    poolclass=StaticPool,
)

TestingSessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)

@pytest.fixture(autouse=True)
def isolate_auth_env(monkeypatch):
    """Neutralize ambient auth/PQ env vars (e.g. from .env) so every test is hermetic."""
    for var in (
        "AUTH_TOKEN_ALGORITHM",
        "ALGORITHM",
        "AUTH_TOKEN_ISSUER",
        "AUTH_TOKEN_AUDIENCE",
        "AUTH_TOKEN_LEEWAY_SECONDS",
        "AUTH_ACCEPT_LEGACY_HS256_TOKENS",
        "ACCESS_TOKEN_EXPIRE_MINUTES",
        "RESET_TOKEN_EXPIRE_MINUTES",
        "PQ_SIGNING_KEY_PATH",
        "PQ_PUBLIC_KEY_PATH",
        "PQ_VERIFY_KEYS_PATH",
        "PQ_SIGNING_KEY_B64",
        "PQ_PUBLIC_KEY_B64",
        "PQ_VERIFY_KEYS_B64",
        "PQ_KEY_ID",
        "ALLOW_EPHEMERAL_PQ_KEYS",
        "ENVIRONMENT",
        "FASTAPI_ENV",
    ):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("APP_ENV", "test")
    monkeypatch.setenv("SECRET_KEY", "test-secret-key-for-pytest-only-32plus-chars")
    monkeypatch.setenv(
        "CORS_ORIGINS",
        "http://localhost:3000,http://localhost:5173,http://localhost:8000",
    )
    reset_token_manager_cache()
    yield
    reset_token_manager_cache()


@pytest.fixture(autouse=True)
def reset_rate_limiter():
    """Reset in-memory rate limiter storage before and after each test."""
    limiter._storage.reset()
    yield
    limiter._storage.reset()


@pytest.fixture(scope="function")
def db_session():
    """
    Creates a fresh database session for a test.
    """
    # Create tables
    Base.metadata.create_all(bind=engine)
    
    db = TestingSessionLocal()
    try:
        yield db
    finally:
        db.close()
        # Drop tables after test
        Base.metadata.drop_all(bind=engine)

@pytest.fixture(scope="function")
def client(db_session):
    """
    FastAPI TestClient with overridden dependency.
    """
    def override_get_db():
        try:
            yield db_session
        finally:
            db_session.close()

    limiter._storage.reset()
    reset_token_manager_cache()
    app.dependency_overrides[get_db] = override_get_db
    
    with TestClient(app) as c:
        yield c
    
    app.dependency_overrides.clear()
    reset_token_manager_cache()
    limiter._storage.reset()
