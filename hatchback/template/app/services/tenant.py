import uuid
from typing import Optional

from sqlalchemy.ext.asyncio import AsyncSession

from app.models.tenant import Tenant
from app.repositories.tenant import TenantRepository
from app.schemas.tenant import TenantCreate, TenantUpdate


class TenantService:
    def __init__(self, db: AsyncSession):
        self.db = db
        self.repository = TenantRepository(db)

    async def get_tenant_by_id(self, tenant_id: uuid.UUID) -> Optional[Tenant]:
        return await self.repository.get_by_id(tenant_id)

    async def get_tenant(self, tenant_id: uuid.UUID) -> Optional[Tenant]:
        return await self.get_tenant_by_id(tenant_id)

    async def get_tenant_by_subdomain(self, subdomain: str) -> Optional[Tenant]:
        return await self.repository.get_by_subdomain(subdomain)

    async def get_all_tenants(self, skip: int = 0, limit: int = 100):
        return await self.repository.get_all(skip=skip, limit=limit)

    async def create_tenant(self, tenant_data: TenantCreate) -> Tenant:
        tenant = Tenant(**tenant_data.model_dump())
        return await self.repository.create(tenant)

    async def update_tenant(
        self, tenant_id: uuid.UUID, update_data: TenantUpdate
    ) -> Optional[Tenant]:
        return await self.repository.update(tenant_id, update_data)
