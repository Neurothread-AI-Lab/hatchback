import asyncio
import json
import os
import sys
from typing import Optional

import bcrypt
from sqlalchemy import select

# Add current directory to path
sys.path.insert(0, os.getcwd())

from app.config.database import AsyncSessionLocal, engine
from app.models.tenant import Tenant
from app.models.user import User


def _hash_password_sync(password: str) -> str:
    return bcrypt.hashpw(password.encode("utf-8"), bcrypt.gensalt()).decode("utf-8")


async def seed(
    seeds_path: Optional[str] = None,
    session_factory=None,
    dispose_engine: bool = True,
) -> None:
    resolved_session_factory = session_factory or AsyncSessionLocal
    admin_password_override = os.getenv("ADMIN_PASSWORD") or None

    try:
        async with resolved_session_factory() as db:
            try:
                print("Seeding database...")

                target_seeds_path = seeds_path or os.path.join(os.getcwd(), "seeds.json")
                if not os.path.exists(target_seeds_path):
                    print(
                        f"Seeds file not found at {target_seeds_path}. Skipping seeding."
                    )
                    return

                with open(target_seeds_path, "r") as f:
                    seeds_data = json.load(f)

                # 1. Seed Tenants
                for tenant_data in seeds_data.get("tenants", []):
                    result = await db.execute(
                        select(Tenant).where(Tenant.subdomain == tenant_data["subdomain"])
                    )
                    tenant = result.scalars().first()
                    if not tenant:
                        print(f"Creating tenant: {tenant_data['name']}")
                        tenant = Tenant(**tenant_data)
                        db.add(tenant)
                        await db.commit()
                        await db.refresh(tenant)

                # 2. Seed Users
                users_data = seeds_data.get("users", [])
                has_super_admin = any(
                    u.get("role") == "super_admin" for u in users_data
                )
                for user_data in users_data:
                    user_payload = dict(user_data)
                    tenant_name = user_payload.pop("tenant", None)
                    if not tenant_name:
                        print(
                            f"Skipping user {user_payload.get('username')} - No tenant specified."
                        )
                        continue

                    result = await db.execute(
                        select(Tenant).where(Tenant.name == tenant_name)
                    )
                    tenant = result.scalars().first()
                    if not tenant:
                        print(
                            f"Tenant '{tenant_name}' not found for user {user_payload.get('username')}."
                        )
                        continue

                    result = await db.execute(
                        select(User).where(
                            User.username == user_payload["username"],
                            User.tenant_id == tenant.id,
                        )
                    )
                    user = result.scalars().first()
                    if not user:
                        print(f"Creating user: {user_payload['username']}")

                        is_admin_seed = (
                            user_payload.get("role") == "super_admin"
                            if has_super_admin
                            else (
                                user_payload.get("role") == "admin"
                                or user_payload.get("username") == "admin"
                            )
                        )
                        password = user_payload.pop("password", None)
                        if is_admin_seed and admin_password_override:
                            password = admin_password_override

                        if not password:
                            print(
                                f"Skipping user {user_payload.get('username')} - No password configured."
                            )
                            continue

                        hashed_password = await asyncio.to_thread(
                            _hash_password_sync, password
                        )

                        user = User(
                            tenant_id=tenant.id,
                            hashed_password=hashed_password,
                            **user_payload,
                        )
                        db.add(user)
                        await db.commit()
                        print(
                            f"User {user_payload['username']} created successfully!"
                        )
                    else:
                        print(f"User {user_payload['username']} already exists.")

            except Exception as e:
                print(f"Error seeding database: {e}")
                await db.rollback()
    finally:
        if dispose_engine:
            await engine.dispose()


if __name__ == "__main__":
    asyncio.run(seed())
