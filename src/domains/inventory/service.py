import math
from datetime import datetime, timezone

from src.domains.inventory.models import InventoryLevel, InventoryMovement, MovementType
from src.domains.inventory.repository import InventoryRepository
from src.domains.products.models import ProductComponent
from src.domains.products.repository import ProductRepository
from src.shared.db import lock_company
from src.shared.middleware.errors import BusinessError, NotFoundError


class InventoryService:
    def __init__(self, repo: InventoryRepository, product_repo: ProductRepository):
        self.repo = repo
        self.product_repo = product_repo

    @staticmethod
    def _bundle_level(
        company_id: str,
        bundle_product_id: str,
        components: list[ProductComponent],
        levels: dict[str, InventoryLevel],
    ) -> InventoryLevel:
        """A kit has no stock of its own: as many kits as its scarcest
        component allows."""
        available: list[int] = []
        last_updated = None
        for comp in components:
            level = levels.get(comp.component_product_id)
            comp_stock = level.stock_qty if level else 0.0
            # The epsilon keeps 0.3 / 0.1 = 2.9999999999999996 from counting as 2.
            available.append(math.floor(comp_stock / comp.qty + 1e-9) if comp.qty > 0 else 0)
            if level and (last_updated is None or level.last_updated > last_updated):
                last_updated = level.last_updated

        return InventoryLevel(
            company_id=company_id,
            product_id=bundle_product_id,
            stock_qty=float(min(available, default=0)),
            min_stock=0.0,
            last_updated=last_updated or datetime.now(timezone.utc),
        )

    async def _derive_bundle_level(self, company_id: str, bundle_product_id: str) -> InventoryLevel:
        components = await self.product_repo.get_components(company_id, bundle_product_id)
        levels: dict[str, InventoryLevel] = {}
        for comp in components:
            level = await self.repo.get_level(company_id, comp.component_product_id)
            if level:
                levels[comp.component_product_id] = level
        return self._bundle_level(company_id, bundle_product_id, components, levels)

    async def all_levels(self, company_id: str) -> list[InventoryLevel]:
        """Every level of the company, kits included, in three queries no
        matter how many kits there are."""
        levels = await self.repo.get_levels_by_product(company_id)
        bundles = await self.product_repo.get_bundles(company_id)
        if not bundles:
            return list(levels.values())
        components = await self.product_repo.get_all_components(company_id)
        bundle_ids = {b.id for b in bundles}
        real = [level for product_id, level in levels.items() if product_id not in bundle_ids]
        return real + [self._bundle_level(company_id, b.id, components.get(b.id, []), levels) for b in bundles]

    async def list_levels(self, company_id: str, below_min: bool, page: int, page_size: int):
        combined = await self.all_levels(company_id)
        if below_min:
            combined = [lvl for lvl in combined if lvl.stock_qty <= lvl.min_stock]
        offset = (page - 1) * page_size
        return combined[offset : offset + page_size], len(combined)

    async def get_level(self, company_id: str, product_id: str) -> InventoryLevel:
        product = await self.product_repo.get_by_id(company_id, product_id)
        if product and product.is_bundle:
            return await self._derive_bundle_level(company_id, product_id)
        level = await self.repo.get_level(company_id, product_id)
        if not level:
            raise NotFoundError("InventoryLevel", product_id)
        return level

    async def adjust(
        self,
        company_id: str,
        product_id: str,
        qty: float,
        min_stock: float | None = None,
        notes: str | None = None,
    ) -> InventoryLevel:
        await lock_company(self.repo.session, company_id)
        product = await self.product_repo.get_by_id(company_id, product_id)
        if product is None:
            raise NotFoundError("Product", product_id)
        if product.is_bundle:
            raise BusinessError(
                f"'{product.name}' es un kit y no tiene stock propio: ajusta los productos que lo componen"
            )

        level = await self.repo.get_level(company_id, product_id)
        current = level.stock_qty if level else 0.0
        if round(current + qty, 6) < 0:
            raise BusinessError(f"No puedes dejar el stock por debajo de 0. Hay {current:g} y quieres restar {-qty:g}")
        if qty != 0:
            await self.repo.add_movement(
                company_id=company_id,
                product_id=product_id,
                type=MovementType.AJUSTE,
                qty=qty,
                notes=notes,
                commit=False,
            )
        return await self.repo.upsert_level(company_id, product_id, qty, min_stock=min_stock)

    # The three methods below never commit: each one is a step of a larger
    # operation (a sale, an edit, a received purchase) that has to land whole
    # or not at all. The caller holds the company lock and commits at the end.

    async def apply_sale(self, company_id: str, product_id: str, qty: float, sale_id: str) -> InventoryLevel | None:
        """Deducts one sale line. For a kit, deducts its components and returns
        the level that ended up closest to (or furthest below) its minimum."""
        product = await self.product_repo.get_by_id(company_id, product_id)
        if product is None:
            raise BusinessError("Uno de los productos de la venta ya no existe")

        if product.is_bundle:
            components = await self.product_repo.get_components(company_id, product_id)
            if not components:
                raise BusinessError(f"'{product.name}' es un kit sin componentes: agrégalos antes de venderlo")
            required: dict[str, float] = {}
            for comp in components:
                needed = required.get(comp.component_product_id, 0.0) + comp.qty * qty
                required[comp.component_product_id] = round(needed, 6)
        else:
            required = {product_id: qty}

        # Check everything before deducting anything, so the message names the
        # real shortage.
        for item_id, needed in required.items():
            level = await self.repo.get_level(company_id, item_id)
            available = level.stock_qty if level else 0.0
            if available + 1e-9 < needed:
                name = product.name
                if item_id != product_id:
                    component = await self.product_repo.get_by_id(company_id, item_id)
                    name = f"{component.name if component else 'un componente'} (parte de {product.name})"
                raise BusinessError(f"No hay stock suficiente de {name}. Hay {available:g} y necesitas {needed:g}")

        lowest: InventoryLevel | None = None
        for item_id, needed in required.items():
            await self.repo.add_movement(
                company_id=company_id,
                product_id=item_id,
                type=MovementType.SALIDA,
                qty=-needed,
                reference_id=sale_id,
                reference_type="sale",
                commit=False,
            )
            level = await self.repo.upsert_level(company_id, item_id, -needed, commit=False)
            if lowest is None or level.stock_qty - level.min_stock < lowest.stock_qty - lowest.min_stock:
                lowest = level
        return lowest

    async def reverse_sale(self, company_id: str, sale_id: str, lines: list[tuple[str, float]], *, notes: str) -> None:
        """Puts back exactly what a sale took out, before editing or deleting it.

        Works from the sale's own movements rather than from its lines: a kit
        whose recipe changed after the sale would otherwise return different
        products from the ones that left. `lines` (product_id, qty) is only
        used for old sales that have no movements recorded."""
        moved = await self.repo.net_by_product(company_id, sale_id, ("sale", "sale_edit"))
        if not moved:
            for product_id, qty in lines:
                product = await self.product_repo.get_by_id(company_id, product_id)
                if product and product.is_bundle:
                    for comp in await self.product_repo.get_components(company_id, product_id):
                        moved[comp.component_product_id] = moved.get(comp.component_product_id, 0) - comp.qty * qty
                else:
                    moved[product_id] = moved.get(product_id, 0) - qty

        for product_id, net in moved.items():
            restored = round(-net, 6)
            if restored < 0:
                # The sale gave back more than it took (failed edits used to do
                # this). Undo the excess, but never below zero.
                level = await self.repo.get_level(company_id, product_id)
                restored = max(restored, -(level.stock_qty if level else 0.0))
            if restored == 0:
                continue
            await self.repo.add_movement(
                company_id=company_id,
                product_id=product_id,
                type=MovementType.AJUSTE,
                qty=restored,
                reference_id=sale_id,
                reference_type="sale_edit",
                notes=notes,
                commit=False,
            )
            await self.repo.upsert_level(company_id, product_id, restored, commit=False)

    async def apply_purchase_receipt(self, company_id: str, product_id: str, qty: float, purchase_id: str) -> InventoryLevel:
        await self.repo.add_movement(
            company_id=company_id,
            product_id=product_id,
            type=MovementType.ENTRADA,
            qty=qty,
            reference_id=purchase_id,
            reference_type="purchase",
            commit=False,
        )
        return await self.repo.upsert_level(company_id, product_id, qty, commit=False)

    async def list_movements(self, company_id: str, product_id, type, from_date, to_date, page: int, page_size: int):
        offset = (page - 1) * page_size
        return await self.repo.get_movements(
            company_id, product_id=product_id, type=type, from_date=from_date, to_date=to_date,
            offset=offset, limit=page_size,
        )
