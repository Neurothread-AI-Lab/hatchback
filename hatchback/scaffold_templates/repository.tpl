from sqlalchemy.ext.asyncio import AsyncSession

from app.models.__resource__ import __Resource__
from app.repositories.base import BaseRepository


class __Resource__Repository(BaseRepository):
    def __init__(self, db: AsyncSession):
        super().__init__(db, __Resource__)
