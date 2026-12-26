from datetime import datetime

from pydantic import BaseModel, model_validator

from src.domains.ledger.models import LedgerCategory, LedgerType, calendar_noon
from src.shared.types import NonNegative


class LedgerEntryCreate(BaseModel):
    concept: str
    category: LedgerCategory
    debit: NonNegative = 0.0
    credit: NonNegative = 0.0
    type: LedgerType
    reference_id: str | None = None
    reference_type: str | None = None


class LedgerEntryRead(BaseModel):
    id: int
    date: datetime
    concept: str
    category: LedgerCategory
    debit: float
    credit: float
    type: LedgerType
    reference_id: str | None
    reference_type: str | None
    account_id: str | None = None

    @model_validator(mode="after")
    def _keep_manual_dates_on_their_day(self):
        if self.account_id is not None:
            self.date = calendar_noon(self.date)
        return self

    model_config = {"from_attributes": True}
