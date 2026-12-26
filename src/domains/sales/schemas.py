from datetime import datetime
from typing import Annotated

from pydantic import BaseModel, Field, model_validator

from src.domains.sales.models import SaleStatus
from src.shared.types import NonNegative, PositiveQty


class SaleLineCreate(BaseModel):
    product_id: str
    qty: PositiveQty
    unit_price: NonNegative  # 0 is a gift line, on purpose
    unit_cost: NonNegative


class SaleLineRead(BaseModel):
    id: int
    sale_id: str
    product_id: str
    qty: float
    unit_price: float
    unit_cost: float

    model_config = {"from_attributes": True}


class PaymentLine(BaseModel):
    payment_method_id: str
    # None means "the whole sale total", and is only valid when this is the
    # sale's single payment line — the server fills it in from the total it
    # computed itself. Exists because the total depends on the company's
    # discount/tax settings, which some callers (notably the chat's LLM)
    # can't reliably reproduce; with one payment method the amount is
    # redundant information anyway. Split payments always need explicit
    # amounts — there's no way to infer how the caller wanted them divided.
    amount: NonNegative | None = None


class SaleCreate(BaseModel):
    # None = walk-in/casual sale, no buyer registered — see SaleService for
    # the rule that this can't be combined with a credit payment method.
    customer_id: str | None = None
    payments: list[PaymentLine]
    notes: str | None = Field(default=None, max_length=500)
    lines: list[SaleLineCreate] = Field(min_length=1)
    # Only meaningful for credit sales; ignored otherwise. When omitted on a
    # credit sale, the server fills it in as date + Company.credit_days.
    due_date: datetime | None = None
    # No `status` field on purpose — SaleService.create_sale derives it from
    # the payment methods used (any credit method → pendiente, otherwise
    # pagado) the same way regardless of caller (POS checkout, manual
    # "Nueva venta", the chat), so the paths can't drift out of sync again.

    @model_validator(mode="after")
    def _at_least_one_payment(self):
        if not self.payments:
            raise ValueError("La venta necesita al menos una forma de pago")
        return self


class SaleStatusUpdate(BaseModel):
    status: SaleStatus


class SaleUpdate(BaseModel):
    notes: str | None = Field(default=None, max_length=500)
    # When provided, replaces the sale's lines entirely and recalculates
    # subtotal/discount_amount/tax_amount/total from the company's current
    # discount_pct/tax_pct settings — same rule used at creation time.
    lines: Annotated[list[SaleLineCreate], Field(min_length=1)] | None = None
    # When provided, replaces the sale's payment lines entirely — must sum
    # to the (possibly just-recalculated) total. Optional independently of
    # `lines`: you can correct how a sale was paid without touching items.
    payments: Annotated[list[PaymentLine], Field(min_length=1)] | None = None


class SaleItemBrief(BaseModel):
    """Just enough of a sale line to summarize the sale in a list row
    ("2 Colágeno, 1 Melena de León") without fetching the full detail."""

    qty: float
    name: str
    unit_price: float


class SaleRead(BaseModel):
    id: str
    code: str
    customer_id: str | None
    date: datetime
    subtotal: float
    discount_amount: float
    tax_amount: float
    total: float
    payment_method: str
    status: SaleStatus
    notes: str | None
    due_date: datetime | None = None
    # Populated on the list endpoint only; empty elsewhere (create/update
    # return the sale before anyone needs its summary).
    items: list[SaleItemBrief] = []

    model_config = {"from_attributes": True}


class AbonoCreate(BaseModel):
    # Must be a real (non-credit) active payment method — you can't pay off
    # credit with more credit.
    payment_method_id: str
    amount: PositiveQty
    notes: str | None = Field(default=None, max_length=300)


class AbonoRead(BaseModel):
    id: int
    sale_id: str
    payment_method_id: str
    payment_method_name: str
    amount: float
    date: datetime
    notes: str | None


class AbonoResult(BaseModel):
    """What POST /sales/{code}/abonos returns — the abono plus where the
    sale stands afterwards, so the UI can update without a second fetch."""

    abono: AbonoRead
    sale_status: SaleStatus
    total: float
    abonado: float
    saldo: float


class CarteraItemRead(BaseModel):
    """One open credit sale in the receivables view. `overdue` is computed
    at read time from due_date — nothing persists a 'vencido' status, so
    the view is always correct without depending on the daily cron."""

    sale_id: str
    code: str
    customer_id: str | None
    customer_name: str
    date: datetime
    due_date: datetime | None
    total: float
    abonado: float
    saldo: float
    overdue: bool
    days_overdue: int


class SalePaymentRead(BaseModel):
    id: int
    sale_id: str
    payment_method_id: str
    payment_method_name: str
    amount: float


class PaymentMethodRead(BaseModel):
    id: str
    name: str
    is_credit: bool
    is_active: bool

    model_config = {"from_attributes": True}


class PaymentMethodCreate(BaseModel):
    name: Annotated[str, Field(min_length=1, max_length=50)]
    is_credit: bool = False


class PaymentMethodUpdate(BaseModel):
    name: Annotated[str, Field(min_length=1, max_length=50)] | None = None
    is_active: bool | None = None
