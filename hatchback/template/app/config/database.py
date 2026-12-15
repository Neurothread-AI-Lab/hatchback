import logging
import os
from collections.abc import AsyncGenerator
from typing import Mapping, Optional

from dotenv import load_dotenv
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import (
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.orm import DeclarativeBase
from sqlalchemy.pool import NullPool, StaticPool

from app.config.settings import get_database_url

# Load environment variables from .env file
load_dotenv()

SQLALCHEMY_DATABASE_URL = get_database_url()
db_pool_size = int(os.getenv("DATABASE_POOL_SIZE", 10))
db_pool_size_overflow = int(os.getenv("DATABASE_POOL_SIZE_OVERFLOW", 10))

logger = logging.getLogger(__name__)


def _build_async_engine(database_url: str):
    if database_url.startswith("sqlite"):
        if ":memory:" in database_url:
            return create_async_engine(
                database_url,
                connect_args={"check_same_thread": False},
                poolclass=StaticPool,
            )
        return create_async_engine(database_url)
    return create_async_engine(
        database_url,
        pool_size=db_pool_size,
        max_overflow=db_pool_size_overflow,
        pool_pre_ping=True,
    )


engine = _build_async_engine(SQLALCHEMY_DATABASE_URL)

AsyncSessionLocal = async_sessionmaker(
    bind=engine,
    class_=AsyncSession,
    autocommit=False,
    autoflush=False,
    expire_on_commit=False,
)


class Base(DeclarativeBase):
    pass


_TRUTHY_ENV_VALUES = frozenset({"1", "true", "yes", "on"})
_FALSY_ENV_VALUES = frozenset({"0", "false", "no", "off"})
_TEST_ENV_VALUES = frozenset({"test", "testing"})


def should_skip_db_startup_check(
    environ: Optional[Mapping[str, str]] = None,
) -> bool:
    """Return True when startup DB connectivity checks should be skipped."""
    env = os.environ if environ is None else environ
    override = (env.get("SKIP_DB_STARTUP_CHECK") or "").strip().lower()
    if override in _TRUTHY_ENV_VALUES:
        return True
    if override in _FALSY_ENV_VALUES:
        return False

    app_env = (
        env.get("APP_ENV")
        or env.get("ENVIRONMENT")
        or env.get("FASTAPI_ENV")
        or ""
    ).strip().lower()
    return app_env in _TEST_ENV_VALUES


async def check_database_connection(target_engine=None) -> None:
    """Verify database connectivity at startup without mutating/creating databases."""
    eng = target_engine or engine
    safe_url = eng.url.render_as_string(hide_password=True)
    try:
        async with eng.connect() as conn:
            await conn.execute(text("SELECT 1"))
    except Exception as exc:
        raise RuntimeError(
            f"Database connectivity check failed ({safe_url}): {exc}. "
            "Verify DATABASE_URL / DATABASE_* settings and ensure the database is running and reachable."
        ) from exc
    logger.info("Database connectivity check succeeded (%s)", safe_url)


async def validate_database(database_url: Optional[str] = None) -> None:
    """Ensure target database exists when using PostgreSQL."""
    url = make_url(database_url or SQLALCHEMY_DATABASE_URL)
    if url.drivername.startswith("sqlite"):
        return
    if url.drivername.startswith("postgresql") and url.database:
        db_name = url.database
        admin_url = url.set(database="postgres")
        admin_engine = create_async_engine(
            admin_url,
            isolation_level="AUTOCOMMIT",
            poolclass=NullPool,
        )
        try:
            async with admin_engine.connect() as conn:
                result = await conn.execute(
                    text("SELECT 1 FROM pg_database WHERE datname = :name"),
                    {"name": db_name},
                )
                exists = result.scalar() is not None
                if not exists:
                    escaped = db_name.replace('"', '""')
                    await conn.execute(text(f'CREATE DATABASE "{escaped}"'))
                    logger.info("New database %s created", db_name)
                else:
                    logger.info(
                        "INFO: DB named %s already exists. Skipping creation", db_name
                    )
        finally:
            await admin_engine.dispose()


async def get_db() -> AsyncGenerator[AsyncSession, None]:
    async with AsyncSessionLocal() as session:
        yield session
