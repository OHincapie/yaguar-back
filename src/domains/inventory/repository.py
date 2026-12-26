from datetime import datetime, timezone

from sqlmodel import func, select
from sqlmodel.ext.asyncio.session import AsyncSession

from src.domains.inventory.models import InventoryLevel, InventoryMovement, MovementType
from src.shared.db import count_rows


class InventoryRepository:
    def __init__(self, session: AsyncSession):
        self.session = session

    async def get_level(self, company_id: str, product_id: str) -> InventoryLevel | None:
        result = await self.session.exec(  # type: ignore
            select(InventoryLevel).where(
                InventoryLevel.company_id == company_id, InventoryLevel.product_id == product_id
            )
        )
        return result.first()

    async def get_all_levels(
        self, company_id: str, below_min: bool = False, offset: int = 0, limit: int = 50
    ) -> tuple[list[InventoryLevel], int]:
        query = select(InventoryLevel).where(InventoryLevel.company_id == company_id)
        if below_min:
            query = query.where(InventoryLevel.stock_qty <= InventoryLevel.min_stock)

        total = await count_rows(self.session, query)

        # Deterministic key: list_levels slices this in Python for paging, and
        # each page is a separate request that re-runs this query — an unordered
        # result could hand the caller a different slice each time.
        result = await self.session.exec(query.order_by(InventoryLevel.product_id).offset(offset).limit(limit))  # type: ignore
        return result.all(), total

    async def get_levels_by_product(self, company_id: str) -> dict[str, InventoryLevel]:
        """Every real level of the company, keyed by product id."""
        result = await self.session.exec(  # type: ignore
            select(InventoryLevel)
            .where(InventoryLevel.company_id == company_id)
            .order_by(InventoryLevel.product_id)
        )
        return {level.product_id: level for level in result.all()}

    async def net_by_product(
        self, company_id: str, reference_id: str, reference_types: tuple[str, ...]
    ) -> dict[str, float]:
        """What one document has moved so far, per product (negative = out)."""
        result = await self.session.exec(  # type: ignore
            select(InventoryMovement.product_id, func.sum(InventoryMovement.qty))
            .where(
                InventoryMovement.company_id == company_id,
                InventoryMovement.reference_id == reference_id,
                InventoryMovement.reference_type.in_(reference_types),  # type: ignore[union-attr]
            )
            .group_by(InventoryMovement.product_id)
        )
        return {product_id: float(qty) for product_id, qty in result.all()}

    async def outflow_by_product(self, company_id: str, since: datetime) -> dict[str, float]:
        """Units that left stock since `since`, per product (positive)."""
        result = await self.session.exec(  # type: ignore
            select(InventoryMovement.product_id, func.sum(-InventoryMovement.qty))
            .where(
                InventoryMovement.company_id == company_id,
                InventoryMovement.type == MovementType.SALIDA,
                InventoryMovement.date >= since,
            )
            .group_by(InventoryMovement.product_id)
        )
        return {product_id: float(qty) for product_id, qty in result.all()}

    async def last_outflow_by_product(self, company_id: str) -> dict[str, datetime]:
        result = await self.session.exec(  # type: ignore
            select(InventoryMovement.product_id, func.max(InventoryMovement.date))
            .where(InventoryMovement.company_id == company_id, InventoryMovement.type == MovementType.SALIDA)
            .group_by(InventoryMovement.product_id)
        )
        return {product_id: last for product_id, last in result.all()}

    async def upsert_level(
        self,
        company_id: str,
        product_id: str,
        qty_delta: float,
        min_stock: float | None = None,
        *,
        commit: bool = True,
    ) -> InventoryLevel:
        level = await self.get_level(company_id, product_id)
        if level is None:
            level = InventoryLevel(
                company_id=company_id, product_id=product_id, stock_qty=qty_delta, min_stock=min_stock or 0.0
            )
        else:
            # 0.1 + 0.2 - 0.3 isn't 0 in floating point: without rounding, a
            # product sold down to nothing could keep 0.00000000000000005 units.
            level.stock_qty = round(level.stock_qty + qty_delta, 6)
            if min_stock is not None:
                level.min_stock = min_stock
            level.last_updated = datetime.now(timezone.utc)
        self.session.add(level)
        if commit:
            await self.session.commit()
            await self.session.refresh(level)
        else:
            await self.session.flush()
        return level

    async def add_movement(
        self,
        company_id: str,
        product_id: str,
        type: MovementType,
        qty: float,
        reference_id: str | None = None,
        reference_type: str | None = None,
        notes: str | None = None,
        *,
        commit: bool = True,
    ) -> InventoryMovement:
        movement = InventoryMovement(
            company_id=company_id,
            product_id=product_id,
            type=type,
            qty=qty,
            reference_id=reference_id,
            reference_type=reference_type,
            notes=notes,
        )
        self.session.add(movement)
        if commit:
            await self.session.commit()
            await self.session.refresh(movement)
        else:
            await self.session.flush()
        return movement

    async def get_movements(
        self,
        company_id: str,
        product_id: str | None = None,
        type: MovementType | None = None,
        from_date: datetime | None = None,
        to_date: datetime | None = None,
        offset: int = 0,
        limit: int = 50,
    ) -> tuple[list[InventoryMovement], int]:
        query = select(InventoryMovement).where(InventoryMovement.company_id == company_id)
        if product_id:
            query = query.where(InventoryMovement.product_id == product_id)
        if type:
            query = query.where(InventoryMovement.type == type)
        if from_date:
            query = query.where(InventoryMovement.date >= from_date)
        if to_date:
            query = query.where(InventoryMovement.date <= to_date)

        total = await count_rows(self.session, query)

        result = await self.session.exec(query.order_by(InventoryMovement.date.desc(), InventoryMovement.id.desc()).offset(offset).limit(limit))  # type: ignore
        return result.all(), total
