from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession


class BaseRepository:
    def __init__(self, db: AsyncSession, model):
        self.db = db
        self.model = model

    def _resolve_order_by_column(self, order_by):
        """Resolve and validate an order_by column against the repository model."""
        valid_columns = self.model.__table__.columns
        if isinstance(order_by, str):
            if order_by not in valid_columns:
                raise ValueError(
                    f"Invalid order_by column '{order_by}' for {self.model.__name__}. "
                    f"Allowed columns: {sorted(valid_columns.keys())}."
                )
            return getattr(self.model, order_by)

        col_key = getattr(order_by, "key", None)
        col_table = getattr(order_by, "table", None)
        if col_table is None and hasattr(order_by, "property"):
            prop_cols = getattr(order_by.property, "columns", None)
            if prop_cols:
                col_table = getattr(prop_cols[0], "table", None)
        if col_key in valid_columns and col_table is self.model.__table__:
            return order_by

        raise ValueError(
            f"Invalid order_by column {order_by!r} for {self.model.__name__}. "
            f"Allowed columns: {sorted(valid_columns.keys())}."
        )

    def _apply_ordering(
        self,
        stmt,
        order_by=None,
        descending: bool = True,
        default_order=None,
    ):
        if order_by is not None:
            col = self._resolve_order_by_column(order_by)
            return stmt.order_by(col.desc() if descending else col.asc())
        if default_order is not None:
            return stmt.order_by(*default_order)
        return stmt

    async def get_all(
        self,
        skip: int = 0,
        limit: int = 100,
        order_by=None,
        descending: bool = True,
    ):
        stmt = select(self.model)
        stmt = self._apply_ordering(stmt, order_by=order_by, descending=descending)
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
