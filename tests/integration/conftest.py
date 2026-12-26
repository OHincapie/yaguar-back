"""API tests against a real Postgres.

They need TEST_DATABASE_URL and are skipped without it, e.g.:

    TEST_DATABASE_URL=postgresql+asyncpg://postgres@127.0.0.1:5432/yaguar_test \\
        uv run --extra dev pytest

THE DATABASE IS WIPED on every run. As a safety net the tests refuse to run
unless its name ends in "_test" — never point them at Neon.
"""

import os
from dataclasses import dataclass
from typing import Any

import httpx
import pytest
import pytest_asyncio
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool
from sqlmodel import SQLModel
from sqlmodel.ext.asyncio.session import AsyncSession

from src.app import app
from src.shared.database import get_session

TEST_DATABASE_URL = os.environ.get("TEST_DATABASE_URL", "")
_schema_ready = False


@pytest.fixture(scope="session")
def database_url() -> str:
    if not TEST_DATABASE_URL:
        pytest.skip("TEST_DATABASE_URL no está definida")
    if not TEST_DATABASE_URL.split("?")[0].endswith("_test"):
        pytest.exit("TEST_DATABASE_URL debe apuntar a una base cuyo nombre termine en _test: se borra entera", 1)
    return TEST_DATABASE_URL


@pytest_asyncio.fixture
async def engine(database_url):
    global _schema_ready
    engine = create_async_engine(database_url, poolclass=NullPool)
    async with engine.begin() as conn:
        if not _schema_ready:
            await conn.run_sync(SQLModel.metadata.drop_all)
            await conn.run_sync(SQLModel.metadata.create_all)
            _schema_ready = True
        else:
            # Emptying the tables is much faster than rebuilding them.
            tables = ", ".join(f'"{table.name}"' for table in SQLModel.metadata.sorted_tables)
            await conn.execute(text(f"TRUNCATE {tables} RESTART IDENTITY CASCADE"))
    yield engine
    await engine.dispose()


@dataclass
class Api:
    client: httpx.AsyncClient
    token: str | None = None

    def as_(self, token: str) -> "Api":
        return Api(self.client, token)

    async def call(self, method: str, path: str, **json: Any) -> tuple[int, Any]:
        headers = {"Authorization": f"Bearer {self.token}"} if self.token else {}
        response = await self.client.request(method, path, json=json or None, headers=headers)
        try:
            return response.status_code, response.json()
        except ValueError:
            return response.status_code, response.text

    async def ok(self, method: str, path: str, **json: Any) -> Any:
        status, body = await self.call(method, path, **json)
        assert status < 400, (method, path, status, body)
        return body

    async def register(self, company: str, email: str, password: str = "original1") -> "Api":
        body = await self.ok(
            "POST", "/auth/register", company_name=company, name=company, email=email, password=password
        )
        return self.as_(body["access_token"])

    async def login(self, email: str, password: str) -> "Api":
        body = await self.ok("POST", "/auth/login", email=email, password=password)
        return self.as_(body["access_token"])


@pytest_asyncio.fixture
async def api(engine):
    async def override():
        async with AsyncSession(engine, expire_on_commit=False) as session:
            yield session

    app.dependency_overrides[get_session] = override
    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    async with httpx.AsyncClient(transport=transport, base_url="http://test/api") as client:
        yield Api(client)
    app.dependency_overrides.clear()


@dataclass
class Shop:
    """A company with one supplier, one customer and one product (price 100,
    cost 50, 10 units in stock), without discount or tax."""

    api: Api
    category_id: str
    supplier_id: str
    customer_id: str
    customer_code: str
    product_id: str
    methods: dict[str, str]

    async def stock(self, product_id: str | None = None) -> float:
        return (await self.api.ok("GET", f"/inventory/{product_id or self.product_id}"))["stock_qty"]

    async def saldo(self) -> float:
        return (await self.api.ok("GET", f"/customers/{self.customer_code}"))["saldo"]

    async def ledger(self) -> list[dict]:
        return (await self.api.ok("GET", "/ledger"))["data"]

    def line(self, qty: float = 1, price: float = 100, product_id: str | None = None) -> dict:
        return {"product_id": product_id or self.product_id, "qty": qty, "unit_price": price, "unit_cost": 50}

    def pay(self, method: str = "Efectivo", amount: float | None = None) -> dict:
        return {"payment_method_id": self.methods[method], "amount": amount}

    async def sell(self, qty: float = 1, *, method: str = "Efectivo", customer: bool = False, **extra: Any) -> dict:
        return await self.api.ok(
            "POST",
            "/sales",
            customer_id=self.customer_id if customer else None,
            payments=[self.pay(method)],
            lines=[self.line(qty)],
            **extra,
        )

    async def product(self, name: str, *, stock: float = 0, **extra: Any) -> str:
        body = await self.api.ok(
            "POST",
            "/products",
            **{
                "name": name,
                "category_id": self.category_id,
                "supplier_id": self.supplier_id,
                "price": 100,
                "cost": 50,
                "unit": "und",
                **extra,
            },
        )
        if stock:
            await self.api.ok("POST", f"/inventory/{body['id']}/adjust", qty=stock)
        return body["id"]

    async def order(self, qty: float = 5, unit_cost: float = 50) -> dict:
        return await self.api.ok(
            "POST",
            "/purchases",
            supplier_id=self.supplier_id,
            lines=[{"product_id": self.product_id, "qty": qty, "unit_cost": unit_cost}],
        )


async def make_shop(api: Api, company: str, email: str) -> Shop:
    owner = await api.register(company, email)
    await owner.ok("PUT", "/auth/settings", discount_enabled=False, tax_enabled=False)
    category = await owner.ok("POST", "/categories", name="General")
    supplier = await owner.ok("POST", "/suppliers", code="S1", name="Proveedor", contact="c")
    customer = await owner.ok("POST", "/customers", code="C1", name="Cliente", type="Minorista", city="Cali")
    methods = {m["name"]: m["id"] for m in await owner.ok("GET", "/payment-methods")}
    shop = Shop(owner, category["id"], supplier["id"], customer["id"], "C1", "", methods)
    shop.product_id = await shop.product("Producto", stock=10)
    return shop


@pytest_asyncio.fixture
async def shop(api) -> Shop:
    return await make_shop(api, "Tienda", "dueno@example.com")


@pytest_asyncio.fixture
async def other_shop(api) -> Shop:
    return await make_shop(api, "Otra", "otra@example.com")
