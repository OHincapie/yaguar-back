from datetime import datetime

from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from src.domains.ledger.models import LedgerCategory, LedgerEntry
from src.shared.db import count_rows


class LedgerRepository:
    def __init__(self, session: AsyncSession):
        self.session = session

    async def get_all(
        self,
        company_id: str,
        category: LedgerCategory | None = None,
        from_date: datetime | None = None,
        to_date: datetime | None = None,
        offset: int = 0,
        limit: int = 50,
    ) -> tuple[list[LedgerEntry], int]:
        query = select(LedgerEntry).where(LedgerEntry.company_id == company_id)
        if category:
            query = query.where(LedgerEntry.category == category)
        if from_date:
            query = query.where(LedgerEntry.date >= from_date)
        if to_date:
            query = query.where(LedgerEntry.date <= to_date)

        total = await count_rows(self.session, query)

        # id breaks date ties — see the same note in the sales repository.
        result = await self.session.exec(query.order_by(LedgerEntry.date.desc(), LedgerEntry.id).offset(offset).limit(limit))  # type: ignore
        return result.all(), total

    async def get_by_id(self, company_id: str, id: int) -> LedgerEntry | None:
        result = await self.session.exec(  # type: ignore
            select(LedgerEntry).where(LedgerEntry.company_id == company_id, LedgerEntry.id == id)
        )
        return result.first()

    async def get_expenses(self, company_id: str, offset: int = 0, limit: int = 50) -> tuple[list[LedgerEntry], int]:
        """Manual operational expenses: ledger entries tagged with an
        expense account. Excludes auto entries from sales/purchases."""
        query = select(LedgerEntry).where(
            LedgerEntry.company_id == company_id, LedgerEntry.account_id.is_not(None)
        )
        total = await count_rows(self.session, query)
        result = await self.session.exec(query.order_by(LedgerEntry.date.desc(), LedgerEntry.id).offset(offset).limit(limit))  # type: ignore
        return result.all(), total

    async def create(self, entry: LedgerEntry, *, commit: bool = True) -> LedgerEntry:
        self.session.add(entry)
        if commit:
            await self.session.commit()
            await self.session.refresh(entry)
        else:
            await self.session.flush()
        return entry

    async def get_by_reference(self, company_id: str, reference_id: str, reference_type: str) -> LedgerEntry | None:
        result = await self.session.exec(  # type: ignore
            select(LedgerEntry).where(
                LedgerEntry.company_id == company_id,
                LedgerEntry.reference_id == reference_id,
                LedgerEntry.reference_type == reference_type,
            )
        )
        return result.first()

    async def update(self, entry: LedgerEntry, *, commit: bool = True) -> LedgerEntry:
        self.session.add(entry)
        if commit:
            await self.session.commit()
            await self.session.refresh(entry)
        else:
            await self.session.flush()
        return entry

    async def delete(self, entry: LedgerEntry, *, commit: bool = True) -> None:
        await self.session.delete(entry)
        if commit:
            await self.session.commit()
        else:
            await self.session.flush()
