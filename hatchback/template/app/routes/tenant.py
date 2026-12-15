from typing import List
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.config.database import get_db
from app.config.limiter import limiter
from app.dependencies import RoleChecker, get_current_active_user
from app.schemas.tenant import TenantCreate, TenantPublic, TenantResponse, TenantUpdate
from app.services.tenant import TenantService

router = APIRouter(prefix="/tenants", tags=["Tenants"])


@router.get("/lookup", response_model=TenantPublic)
@limiter.limit("20/minute")
async def lookup_tenant(
    request: Request,
    subdomain: str = Query(..., min_length=3, max_length=63, pattern="^[a-z0-9-]+$"),
    db: AsyncSession = Depends(get_db),
):
    """
    Public endpoint to resolve an active tenant by subdomain.
    Exposes only minimal public fields (id, name, subdomain).
    """
    service = TenantService(db)
    tenant = await service.get_tenant_by_subdomain(subdomain)

    if not tenant or not tenant.is_active:
        raise HTTPException(
            status_code=404,
            detail="Workspace not found",
        )

    return tenant


@router.get(
    "",
    response_model=List[TenantResponse],
    dependencies=[Depends(RoleChecker(["super_admin"]))],
)
async def get_all_tenants(
    skip: int = Query(0, ge=0),
    limit: int = Query(100, ge=1, le=100),
    db: AsyncSession = Depends(get_db),
    current_user=Depends(get_current_active_user),
):
    service = TenantService(db)
    tenants = await service.get_all_tenants(skip, limit)
    return tenants


@router.put(
    "/me",
    response_model=TenantResponse,
    dependencies=[Depends(RoleChecker(["admin", "super_admin"]))],
)
async def update_current_tenant(
    tenant_update: TenantUpdate,
    db: AsyncSession = Depends(get_db),
    current_user=Depends(get_current_active_user),
):
    """
    Update the current tenant.
    Only accessible by active users with 'admin' or 'super_admin' role on an active tenant.
    """
    if current_user.status != "active":
        raise HTTPException(
            status_code=400,
            detail="error.inactive_user",
        )

    service = TenantService(db)
    tenant = await service.get_tenant(current_user.tenant_id)
    if not tenant or not tenant.is_active:
        raise HTTPException(
            status_code=403,
            detail="error.inactive_tenant",
        )

    # Admins can't change the active status of their own tenant to avoid locking themselves out
    update_data = tenant_update.model_dump(exclude_unset=True)
    update_data.pop("is_active", None)

    return await service.update_tenant(
        current_user.tenant_id, TenantUpdate(**update_data)
    )


@router.put(
    "/{tenant_id}",
    response_model=TenantResponse,
    dependencies=[Depends(RoleChecker(["admin", "super_admin"]))],
)
async def update_tenant(
    tenant_id: UUID,
    tenant_update: TenantUpdate,
    db: AsyncSession = Depends(get_db),
    current_user=Depends(get_current_active_user),
):
    """
    Update a tenant.
    - Admins can only update their own tenant.
    - Super Admins can update any tenant.
    """
    service = TenantService(db)

    # Check permissions
    if current_user.role != "super_admin" and str(current_user.tenant_id) != str(
        tenant_id
    ):
        raise HTTPException(
            status_code=403,
            detail="You do not have permission to update this tenant",
        )

    # Admins can't change the active status of their own tenant to avoid locking themselves out
    if current_user.role != "super_admin":
        update_data = tenant_update.model_dump(exclude_unset=True)
        if "is_active" in update_data:
            del update_data["is_active"]
            tenant_update = TenantUpdate(**update_data)

    return await service.update_tenant(tenant_id, tenant_update)


@router.post(
    "",
    response_model=TenantResponse,
    dependencies=[Depends(RoleChecker(["super_admin"]))],
)
async def create_tenant(
    tenant_data: TenantCreate,
    db: AsyncSession = Depends(get_db),
    current_user=Depends(get_current_active_user),
):
    service = TenantService(db)
    tenant = await service.create_tenant(tenant_data)
    return tenant
