from pydantic import BaseModel, Field

from src.domains.sales.schemas import PaymentLine, SaleRead
from src.shared.types import NonNegative, PositiveQty


class CheckoutLine(BaseModel):
    product_id: str
    qty: PositiveQty
    unit_price: NonNegative
    unit_cost: NonNegative


class CheckoutRequest(BaseModel):
    # None = walk-in/casual sale, no buyer registered.
    customer_id: str | None = None
    payments: list[PaymentLine] = Field(min_length=1)
    lines: list[CheckoutLine] = Field(min_length=1)
    notes: str | None = Field(default=None, max_length=500)


class CheckoutResponse(BaseModel):
    sale: SaleRead
    total: float
    items_count: int
