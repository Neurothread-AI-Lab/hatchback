from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.repositories.__resource__ import __Resource__Repository


class __Resource__Service:
    def __init__(self, db: AsyncSession):
        self.repo = __Resource__Repository(db)

    async def get(self, id: UUID):
        return await self.repo.get_by_id(id)

    async def get_all(self, skip: int = 0, limit: int = 100):
        return await self.repo.get_all(skip, limit)

    async def create(self, data: dict):
        return await self.repo.create(data)

    async def update(self, id: UUID, data: dict):
        return await self.repo.update(id, data)

    async def delete(self, id: UUID):
        return await self.repo.delete(id)
