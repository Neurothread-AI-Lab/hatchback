from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession


class BaseRepository:
    def __init__(self, db: AsyncSession, model):
        self.db = db
        self.model = model

    async def get_all(
        self,
        skip: int = 0,
        limit: int = 100,
        order_by=None,
        descending: bool = True,
    ):
        stmt = select(self.model)
        if order_by is not None:
            col = getattr(self.model, order_by) if isinstance(order_by, str) else order_by
            stmt = stmt.order_by(col.desc() if descending else col.asc())
        stmt = stmt.offset(skip).limit(limit)
        result = await self.db.execute(stmt)
        return list(result.scalars().all())

    async def get_by_id(self, id):
        result = await self.db.execute(select(self.model).where(self.model.id == id))
        return result.scalars().first()

    async def create(self, obj):
        if isinstance(obj, dict):
            obj = self.model(**obj)
        self.db.add(obj)
        await self.db.commit()
        await self.db.refresh(obj)
        return obj

    async def update(self, id, obj_in):
        db_obj = await self.get_by_id(id)
        if not db_obj:
            return None

        obj_data = (
            obj_in
            if isinstance(obj_in, dict)
            else (
                obj_in.model_dump(exclude_unset=True)
                if hasattr(obj_in, "model_dump")
                else obj_in.dict(exclude_unset=True)
            )
        )

        for field, value in obj_data.items():
            setattr(db_obj, field, value)

        self.db.add(db_obj)
        await self.db.commit()
        await self.db.refresh(db_obj)
        return db_obj

    async def delete(self, id):
        obj = await self.get_by_id(id)
        if obj:
            await self.db.delete(obj)
            await self.db.commit()
            return True
        return False
