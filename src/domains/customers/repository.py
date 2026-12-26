from collections.abc import Iterable

from sqlalchemy.exc import IntegrityError
from sqlmodel import func, select
from sqlmodel.ext.asyncio.session import AsyncSession

from src.domains.customers.models import Customer, CustomerStatus, CustomerType
from src.domains.sales.models import Sale, SaleStatus
from src.shared.db import count_rows
from src.shared.middleware.errors import ConflictError


class CustomerRepository:
    def __init__(self, session: AsyncSession):
        self.session = session

    async def get_all(
        self,
        company_id: str,
        type: CustomerType | None = None,
        status: CustomerStatus | None = None,
        city: str | None = None,
        offset: int = 0,
        limit: int = 50,
    ) -> tuple[list[Customer], int]:
        query = select(Customer).where(Customer.company_id == company_id)
        if type:
            query = query.where(Customer.type == type)
        if status:
            query = query.where(Customer.status == status)
        if city:
            query = query.where(Customer.city.ilike(f"%{city}%"))

        total = await count_rows(self.session, query)

        # Deterministic key so paging past the first page can't repeat or skip
        # rows — see the same note in the products repository.
        result = await self.session.exec(query.order_by(Customer.code).offset(offset).limit(limit))  # type: ignore
        return result.all(), total

    async def purchases_by_customer(self, company_id: str, ids: Iterable[str]) -> dict[str, tuple[int, float]]:
        """How many sales each customer has and how much they add up to."""
        result = await self.session.exec(  # type: ignore
            select(Sale.customer_id, func.count(), func.sum(Sale.total))
            .where(
                Sale.company_id == company_id,
                Sale.customer_id.in_(list(ids)),  # type: ignore[union-attr]
                Sale.status != SaleStatus.CANCELADO,
            )
            .group_by(Sale.customer_id)
        )
        return {customer_id: (count, float(total or 0)) for customer_id, count, total in result.all()}

    async def get_by_id(self, company_id: str, id: str) -> Customer | None:
        result = await self.session.exec(  # type: ignore
            select(Customer).where(Customer.company_id == company_id, Customer.id == id)
        )
        return result.first()

    async def get_by_code(self, company_id: str, code: str) -> Customer | None:
        result = await self.session.exec(  # type: ignore
            select(Customer).where(Customer.company_id == company_id, Customer.code == code)
        )
        return result.first()

    async def create(self, customer: Customer) -> Customer:
        self.session.add(customer)
        await self.session.commit()
        await self.session.refresh(customer)
        return customer

    async def update(self, customer: Customer, *, commit: bool = True) -> Customer:
        self.session.add(customer)
        if commit:
            await self.session.commit()
            await self.session.refresh(customer)
        else:
            await self.session.flush()
        return customer

    async def delete(self, customer: Customer) -> None:
        code = customer.code  # read before rollback expires the instance's attributes
        await self.session.delete(customer)
        try:
            await self.session.commit()
        except IntegrityError as exc:
            await self.session.rollback()
            raise ConflictError(f"No se puede eliminar '{code}': tiene ventas asociadas") from exc
