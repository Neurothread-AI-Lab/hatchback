import asyncio
import json
import os
import sys

import bcrypt
from sqlalchemy import select

# Add current directory to path
sys.path.insert(0, os.getcwd())

from app.config.database import AsyncSessionLocal, engine
from app.models.tenant import Tenant
from app.models.user import User


async def seed() -> None:
    try:
        async with AsyncSessionLocal() as db:
            try:
                print("Seeding database...")

                seeds_path = os.path.join(os.getcwd(), "seeds.json")
                if not os.path.exists(seeds_path):
                    print(f"Seeds file not found at {seeds_path}. Skipping seeding.")
                    return

                with open(seeds_path, "r") as f:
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
                for user_data in seeds_data.get("users", []):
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

                        password = user_payload.pop("password")
                        hashed_password = bcrypt.hashpw(
                            password.encode("utf-8"), bcrypt.gensalt()
                        ).decode("utf-8")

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
        await engine.dispose()


if __name__ == "__main__":
    asyncio.run(seed())
