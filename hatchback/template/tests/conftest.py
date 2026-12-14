import os

os.environ.setdefault("APP_ENV", "test")
os.environ.setdefault("SECRET_KEY", "test-secret-key-for-pytest-only-32plus-chars")
os.environ["CORS_ORIGINS"] = (
    "http://localhost:3000,http://localhost:5173,http://localhost:8000"
)

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import (
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from app.config.database import Base, get_db
from app.config.limiter import limiter
from app.main import app
from app.security.tokens import reset_token_manager_cache


@pytest.fixture(autouse=True)
def reset_rate_limiter():
    """Reset in-memory rate limiter storage before and after each test."""
    limiter._storage.reset()
    yield
    limiter._storage.reset()


@pytest_asyncio.fixture(scope="function")
async def db_engine(tmp_path):
    """Create an isolated async SQLite engine per test."""
    db_path = tmp_path / "test.db"
    engine = create_async_engine(
        f"sqlite+aiosqlite:///{db_path}",
        connect_args={"timeout": 30},
    )
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    try:
        yield engine
    finally:
        await engine.dispose()


@pytest.fixture(scope="function")
def session_factory(db_engine):
    """Provide an async session factory bound to the test engine."""
    return async_sessionmaker(
        bind=db_engine,
        class_=AsyncSession,
        autocommit=False,
        autoflush=False,
        expire_on_commit=False,
    )


@pytest_asyncio.fixture(scope="function")
async def db_session(session_factory):
    """Create a fresh AsyncSession for a test."""
    async with session_factory() as session:
        yield session


@pytest_asyncio.fixture(scope="function")
async def client(session_factory):
    """Async httpx client with overridden async DB dependency."""

    async def override_get_db():
        async with session_factory() as session:
            yield session

    limiter._storage.reset()
    reset_token_manager_cache()
    app.dependency_overrides[get_db] = override_get_db

    try:
        async with app.router.lifespan_context(app):
            async with AsyncClient(
                transport=ASGITransport(app=app),
                base_url="http://test",
            ) as ac:
                yield ac
    finally:
        app.dependency_overrides.clear()
        reset_token_manager_cache()
        limiter._storage.reset()
