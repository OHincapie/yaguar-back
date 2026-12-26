from src.domains.agents.models import PendingAgentTrigger
from src.domains.agents.repository import AgentRepository
from src.domains.inventory.service import InventoryService
from src.domains.ledger.models import LedgerCategory, LedgerEntry, LedgerType
from src.domains.ledger.repository import LedgerRepository
from src.domains.products.repository import ProductRepository
from src.domains.purchases.models import Purchase, PurchaseLine, PurchaseStatus
from src.domains.purchases.repository import PurchaseRepository
from src.domains.purchases.schemas import (
    PurchaseCreate,
    PurchaseItemBrief,
    PurchaseLineCreate,
    PurchaseRead,
    PurchaseStatusUpdate,
    PurchaseUpdate,
)
from src.shared.middleware.errors import BusinessError, NotFoundError
from src.shared.types import money

# Only a received purchase has had a real-world effect (stock added, a
# ledger entry written by receive()) — editing or deleting it after that
# would silently desync inventory/accounting from what actually happened.
# A "cancelado" purchase never went through receive(), so it never touched
# real data — still safe to edit or delete, e.g. cleaning up a mistake.


def _total(lines: list[PurchaseLineCreate]) -> float:
    return money(sum(line.qty * line.unit_cost for line in lines))


class PurchaseService:
    def __init__(
        self,
        repo: PurchaseRepository,
        inventory_service: InventoryService,
        ledger_repo: LedgerRepository,
        product_repo: ProductRepository,
        agent_repo: AgentRepository,
    ):
        self.repo = repo
        self.inventory_service = inventory_service
        self.ledger_repo = ledger_repo
        self.product_repo = product_repo
        self.agent_repo = agent_repo

    async def list_purchases(self, company_id: str, status, supplier_id: str | None, page: int, page_size: int):
        offset = (page - 1) * page_size
        purchases, total = await self.repo.get_all(
            company_id, status=status, supplier_id=supplier_id, offset=offset, limit=page_size
        )
        # Attach each order's items so a row can expand into its summary
        # without a second request. One extra query for the whole page.
        grouped = await self.repo.get_lines_for_purchases([p.id for p in purchases])
        enriched = [
            PurchaseRead(
                **{f: getattr(purchase, f) for f in PurchaseRead.model_fields if f != "items"},
                items=[
                    PurchaseItemBrief(qty=qty, name=name, unit_cost=unit_cost)
                    for qty, name, unit_cost in grouped.get(purchase.id, [])
                ],
            )
            for purchase in purchases
        ]
        return enriched, total

    async def get_purchase(self, company_id: str, code: str) -> Purchase:
        purchase = await self.repo.get_by_code(company_id, code)
        if not purchase:
            raise NotFoundError("Purchase", code)
        return purchase

    async def get_lines(self, company_id: str, code: str) -> list[PurchaseLine]:
        purchase = await self.get_purchase(company_id, code)
        return await self.repo.get_lines(purchase.id)

    async def _check_references(
        self, company_id: str, supplier_id: str | None, lines: list[PurchaseLineCreate] | None
    ) -> None:
        """Ids come from the client, so they're checked against this company
        before anything is written with them."""
        if supplier_id is not None and not await self.product_repo.supplier_exists(company_id, supplier_id):
            raise BusinessError("Ese proveedor no existe")
        if not lines:
            return
        products = await self.product_repo.get_by_ids(company_id, [line.product_id for line in lines])
        for line in lines:
            product = products.get(line.product_id)
            if product is None:
                raise BusinessError("Uno de los productos de la compra no existe")
            if product.is_bundle:
                raise BusinessError(f"'{product.name}' es un kit: compra los productos que lo componen")

    async def create_purchase(self, company_id: str, data: PurchaseCreate) -> Purchase:
        await self._check_references(company_id, data.supplier_id, data.lines)
        code = await self.repo.reserve_next_code(company_id)

        purchase = Purchase(
            company_id=company_id,
            code=code,
            supplier_id=data.supplier_id,
            total=_total(data.lines),
            eta=data.eta,
            notes=data.notes,
        )
        lines = [PurchaseLine(purchase_id=purchase.id, **line.model_dump()) for line in data.lines]
        return await self.repo.create(purchase, lines)

    async def update_status(self, company_id: str, code: str, data: PurchaseStatusUpdate) -> Purchase:
        await self.repo.lock(company_id)
        purchase = await self.get_purchase(company_id, code)
        if data.status == purchase.status:
            return purchase
        # "recibido" isn't just a label: it means the stock came in and the
        # expense was booked, and only receive() does that. Leaving it would
        # allow receiving the same order twice.
        if purchase.status == PurchaseStatus.RECIBIDO:
            raise BusinessError("Esta compra ya se recibió: su estado no se puede cambiar")
        if data.status == PurchaseStatus.RECIBIDO:
            raise BusinessError("Usa 'Recibir' para que el stock entre y el gasto quede en el libro")
        purchase.status = data.status
        return await self.repo.update(purchase)

    async def update_purchase(self, company_id: str, code: str, data: PurchaseUpdate) -> Purchase:
        await self.repo.lock(company_id)
        purchase = await self.get_purchase(company_id, code)
        if purchase.status == PurchaseStatus.RECIBIDO:
            raise BusinessError("Esta compra ya se recibió, no se puede editar")
        await self._check_references(company_id, data.supplier_id, data.lines)

        if data.supplier_id is not None:
            purchase.supplier_id = data.supplier_id
        if data.eta is not None:
            purchase.eta = data.eta
        if data.notes is not None:
            purchase.notes = data.notes
        if data.lines is not None:
            purchase.total = _total(data.lines)
            await self.repo.replace_lines(
                purchase.id, [PurchaseLine(purchase_id=purchase.id, **line.model_dump()) for line in data.lines]
            )

        return await self.repo.update(purchase)

    async def delete_purchase(self, company_id: str, code: str) -> None:
        await self.repo.lock(company_id)
        purchase = await self.get_purchase(company_id, code)
        if purchase.status == PurchaseStatus.RECIBIDO:
            raise BusinessError("Esta compra ya se recibió, no se puede eliminar")
        await self.repo.replace_lines(purchase.id, [])
        await self.repo.delete(purchase)

    async def receive(self, company_id: str, code: str) -> Purchase:
        """Stock, costs, ledger and status land together. The lock makes a
        double tap on "Recibir" wait and then find the order already received."""
        await self.repo.lock(company_id)
        purchase = await self.get_purchase(company_id, code)
        if purchase.status == PurchaseStatus.RECIBIDO:
            raise BusinessError("Esta compra ya se recibió")
        if purchase.status == PurchaseStatus.CANCELADO:
            raise BusinessError("Una compra cancelada no se puede recibir")

        lines = await self.repo.get_lines(purchase.id)
        for line in lines:
            await self.inventory_service.apply_purchase_receipt(
                company_id=company_id,
                product_id=line.product_id,
                qty=line.qty,
                purchase_id=purchase.id,
            )
            await self._sync_cost(company_id, line)

        await self.ledger_repo.create(
            LedgerEntry(
                company_id=company_id,
                concept=f"Recepción orden de compra {purchase.code}",
                category=LedgerCategory.COMPRAS,
                debit=purchase.total,
                type=LedgerType.OUT,
                reference_id=purchase.id,
                reference_type="purchase",
            ),
            commit=False,
        )

        purchase.status = PurchaseStatus.RECIBIDO
        return await self.repo.update(purchase)

    async def _sync_cost(self, company_id: str, line: PurchaseLine) -> None:
        """A supplier changing their price shows up here — the received
        line's unit_cost becomes the product's cost of record going forward,
        since it's the actual, current cost of restocking it. Also drops a
        trigger for Kuri (margins agent) so it can react if this moved the
        resulting margin. Staged only — receive() commits."""
        product = await self.product_repo.get_by_id(company_id, line.product_id)
        if not product or product.cost == line.unit_cost:
            return

        old_cost = product.cost
        product.cost = line.unit_cost
        await self.product_repo.update(product, commit=False)

        await self.agent_repo.create_trigger(
            PendingAgentTrigger(
                company_id=company_id,
                agent_key="precios",
                context={"product_id": product.id, "sku": product.sku, "old_cost": old_cost, "new_cost": line.unit_cost},
            ),
            commit=False,
        )
