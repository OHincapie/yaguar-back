from sqlalchemy import Integer, cast
from sqlmodel import func, select
from sqlmodel.ext.asyncio.session import AsyncSession

from src.domains.products.models import Product
from src.domains.purchases.models import Purchase, PurchaseLine, PurchaseStatus
from src.shared.db import count_rows, lock_company


class PurchaseRepository:
    def __init__(self, session: AsyncSession):
        self.session = session

    async def get_lines_for_purchases(
        self, purchase_ids: list[str]
    ) -> dict[str, list[tuple[float, str, float]]]:
        """(qty, product name, unit cost) per purchase, for the whole page in
        ONE query — feeds the expandable summary on the Compras list without a
        round-trip per row."""
        if not purchase_ids:
            return {}
        result = await self.session.exec(  # type: ignore
            select(PurchaseLine.purchase_id, PurchaseLine.qty, Product.name, PurchaseLine.unit_cost)
            .join(Product, Product.id == PurchaseLine.product_id)  # type: ignore[arg-type]
            .where(PurchaseLine.purchase_id.in_(purchase_ids))  # type: ignore[attr-defined]
            .order_by(PurchaseLine.id)  # type: ignore[arg-type]
        )
        grouped: dict[str, list[tuple[float, str, float]]] = {}
        for purchase_id, qty, name, unit_cost in result.all():
            grouped.setdefault(purchase_id, []).append((qty, name, unit_cost))
        return grouped

    async def get_all(
        self,
        company_id: str,
        status: PurchaseStatus | None = None,
        supplier_id: str | None = None,
        offset: int = 0,
        limit: int = 50,
    ) -> tuple[list[Purchase], int]:
        query = select(Purchase).where(Purchase.company_id == company_id)
        if status:
            query = query.where(Purchase.status == status)
        if supplier_id:
            query = query.where(Purchase.supplier_id == supplier_id)

        total = await count_rows(self.session, query)

        # id breaks date ties — see the same note in the sales repository.
        result = await self.session.exec(query.order_by(Purchase.date.desc(), Purchase.id).offset(offset).limit(limit))  # type: ignore
        return result.all(), total

    async def get_by_id(self, company_id: str, id: str) -> Purchase | None:
        result = await self.session.exec(  # type: ignore
            select(Purchase).where(Purchase.company_id == company_id, Purchase.id == id)
        )
        return result.first()

    async def get_by_code(self, company_id: str, code: str) -> Purchase | None:
        result = await self.session.exec(  # type: ignore
            select(Purchase).where(Purchase.company_id == company_id, Purchase.code == code)
        )
        return result.first()

    async def lock(self, company_id: str) -> None:
        await lock_company(self.session, company_id)

    async def reserve_next_code(self, company_id: str) -> str:
        """Next purchase code: one past the highest in use, held under the
        company lock until the caller commits. Counting rows instead broke
        after deleting an order — the "next" code was one already taken, and
        every new purchase failed from then on."""
        await self.lock(company_id)
        result = await self.session.exec(  # type: ignore
            select(func.max(cast(func.substring(Purchase.code, 4), Integer))).where(
                Purchase.company_id == company_id,
                Purchase.code.op("~")(r"^OC-\d+$"),  # type: ignore[attr-defined]
            )
        )
        return f"OC-{int(result.one() or 0) + 1:05d}"

    async def get_lines(self, purchase_id: str) -> list[PurchaseLine]:
        result = await self.session.exec(select(PurchaseLine).where(PurchaseLine.purchase_id == purchase_id).order_by(PurchaseLine.id))  # type: ignore
        return result.all()

    async def products_with_open_orders(self, company_id: str) -> set[str]:
        """Product ids sitting on a purchase order that hasn't landed yet
        (borrador/en camino/aduana). Yaco uses this to avoid re-proposing a
        reorder for something already on its way — a received or cancelled
        order no longer counts."""
        open_statuses = (PurchaseStatus.BORRADOR, PurchaseStatus.EN_CAMINO, PurchaseStatus.ADUANA)
        result = await self.session.exec(  # type: ignore
            select(PurchaseLine.product_id)
            .join(Purchase, PurchaseLine.purchase_id == Purchase.id)
            .where(Purchase.company_id == company_id, Purchase.status.in_(open_statuses))
        )
        return set(result.all())

    async def create(self, purchase: Purchase, lines: list[PurchaseLine]) -> Purchase:
        self.session.add(purchase)
        for line in lines:
            self.session.add(line)
        await self.session.commit()
        await self.session.refresh(purchase)
        return purchase

    async def update(self, purchase: Purchase) -> Purchase:
        self.session.add(purchase)
        await self.session.commit()
        await self.session.refresh(purchase)
        return purchase

    async def replace_lines(self, purchase_id: str, lines: list[PurchaseLine]) -> None:
        """Only stages the change; the service commits it with the rest."""
        for line in await self.get_lines(purchase_id):
            await self.session.delete(line)
        self.session.add_all(lines)
        await self.session.flush()

    async def delete(self, purchase: Purchase) -> None:
        await self.session.delete(purchase)
        await self.session.commit()
