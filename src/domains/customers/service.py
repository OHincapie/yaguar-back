from src.domains.customers.models import Customer
from src.domains.customers.repository import CustomerRepository
from src.domains.customers.schemas import CustomerCreate, CustomerRead, CustomerUpdate
from src.shared.middleware.errors import ConflictError, NotFoundError
from src.shared.types import money


class CustomerService:
    def __init__(self, repo: CustomerRepository):
        self.repo = repo

    async def list_customers(self, company_id: str, type, status, city: str | None, page: int, page_size: int):
        offset = (page - 1) * page_size
        customers, total = await self.repo.get_all(
            company_id, type=type, status=status, city=city, offset=offset, limit=page_size
        )
        # `orders` and `ltv` are columns nothing ever updated, so they're read
        # from the sales themselves. On a copy: the stored values stay put.
        bought = await self.repo.purchases_by_customer(company_id, [c.id for c in customers])
        rows = []
        for customer in customers:
            count, amount = bought.get(customer.id, (0, 0.0))
            rows.append(CustomerRead.model_validate(customer).model_copy(update={"orders": count, "ltv": money(amount)}))
        return rows, total

    async def get_customer(self, company_id: str, code: str) -> Customer:
        customer = await self.repo.get_by_code(company_id, code)
        if not customer:
            raise NotFoundError("Customer", code)
        return customer

    async def create_customer(self, company_id: str, data: CustomerCreate) -> Customer:
        existing = await self.repo.get_by_code(company_id, data.code)
        if existing:
            raise ConflictError(f"Ya existe un cliente con el código '{data.code}'")
        customer = Customer(company_id=company_id, **data.model_dump())
        return await self.repo.create(customer)

    async def update_customer(self, company_id: str, code: str, data: CustomerUpdate) -> Customer:
        customer = await self.get_customer(company_id, code)
        for field, value in data.model_dump(exclude_unset=True).items():
            setattr(customer, field, value)
        return await self.repo.update(customer)

    async def delete_customer(self, company_id: str, code: str) -> None:
        customer = await self.get_customer(company_id, code)
        await self.repo.delete(customer)
