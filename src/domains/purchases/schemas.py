from datetime import date as Date
from datetime import datetime
from typing import Annotated

from pydantic import BaseModel, Field

from src.domains.purchases.models import PurchaseStatus
from src.shared.types import NonNegative, PositiveQty


class PurchaseLineCreate(BaseModel):
    product_id: str
    qty: PositiveQty
    unit_cost: NonNegative


class PurchaseLineRead(BaseModel):
    id: int
    purchase_id: str
    product_id: str
    qty: float
    unit_cost: float

    model_config = {"from_attributes": True}


class PurchaseCreate(BaseModel):
    supplier_id: str
    eta: Date | None = None
    notes: str | None = Field(default=None, max_length=500)
    lines: list[PurchaseLineCreate] = Field(min_length=1)


class PurchaseStatusUpdate(BaseModel):
    status: PurchaseStatus


class PurchaseUpdate(BaseModel):
    supplier_id: str | None = None
    eta: Date | None = None
    notes: str | None = Field(default=None, max_length=500)
    # When provided, replaces the purchase's lines entirely and recalculates
    # total. Only allowed while the purchase hasn't been received/cancelled
    # yet — see PurchaseService.update_purchase.
    lines: Annotated[list[PurchaseLineCreate], Field(min_length=1)] | None = None


class PurchaseItemBrief(BaseModel):
    """Just enough of a purchase line to summarize the order in a list row,
    so expanding one doesn't need a second request."""

    qty: float
    name: str
    unit_cost: float


class PurchaseRead(BaseModel):
    id: str
    code: str
    supplier_id: str
    date: datetime
    total: float
    status: PurchaseStatus
    eta: Date | None
    notes: str | None
    # Populated on the list endpoint only.
    items: list[PurchaseItemBrief] = []

    model_config = {"from_attributes": True}
