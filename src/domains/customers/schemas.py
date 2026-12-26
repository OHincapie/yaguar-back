from pydantic import BaseModel

from src.domains.customers.models import CustomerStatus, CustomerType
from src.shared.types import NonNegative


class CustomerCreate(BaseModel):
    code: str
    name: str
    type: CustomerType
    city: str
    status: CustomerStatus = CustomerStatus.ACTIVO
    saldo: NonNegative = 0.0


class CustomerUpdate(BaseModel):
    name: str | None = None
    type: CustomerType | None = None
    city: str | None = None
    status: CustomerStatus | None = None
    saldo: NonNegative | None = None


class CustomerRead(BaseModel):
    id: str
    code: str
    name: str
    type: CustomerType
    city: str
    ltv: float
    orders: int
    status: CustomerStatus
    saldo: float

    model_config = {"from_attributes": True}
