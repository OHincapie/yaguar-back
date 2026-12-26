import asyncio
import subprocess
import sys
import uuid
from datetime import datetime, timedelta, timezone

from sqlalchemy import text
from sqlmodel.ext.asyncio.session import AsyncSession

from src.domains.agents import service as agents_service
from src.domains.agents.detectors import detect_reorder_needs, detect_stock_issues
from src.domains.agents.models import AgentAlert


async def _company_id(shop) -> str:
    return (await shop.api.ok("GET", "/auth/me"))["company_id"]


async def test_reading_alerts_does_not_run_the_agents(shop, monkeypatch):
    calls = []

    async def fake_sweep(self, company_id, only_agents=None):
        calls.append(only_agents)
        return 1

    monkeypatch.setattr(agents_service.AgentService, "sweep_company", fake_sweep)
    # Falling to the minimum leaves a breadcrumb for the stock agent.
    await shop.api.ok("POST", f"/inventory/{shop.product_id}/adjust", qty=0, min_stock=5)
    await shop.sell(6)

    await shop.api.ok("GET", "/agents/alerts")
    assert calls == []
    results = await asyncio.gather(*[shop.api.ok("POST", "/agents/drain") for _ in range(3)])
    assert sum(r["proposals_started"] for r in results) == 1
    assert calls == [{"stock"}]


async def test_detectors_find_low_and_soon_to_run_out_products(shop, engine):
    low = await shop.product("Bajo", stock=2)
    await shop.api.ok("POST", f"/inventory/{low}/adjust", qty=0, min_stock=5)
    await shop.sell(9)  # 1 left, selling 0.3 a day
    company_id = await _company_id(shop)

    async with AsyncSession(engine) as session:
        stock = await detect_stock_issues(company_id, session)
        reorder = await detect_reorder_needs(company_id, session)
    by_type = {c["type"]: c for c in stock}
    assert set(by_type) == {"quiebre", "baja_rotacion"}
    assert (by_type["quiebre"]["name"], by_type["quiebre"]["supplier_name"]) == ("Bajo", "Proveedor")
    assert [(c["name"], c["daily_rate"]) for c in reorder] == [("Producto", 0.3)]


async def test_slow_moving_uses_the_last_real_sale(shop, engine):
    await shop.sell(1)
    old = datetime.now(timezone.utc) - timedelta(days=45)
    async with engine.begin() as conn:
        await conn.execute(text("UPDATE inventory_movements SET date = :old"), {"old": old})
    async with AsyncSession(engine) as session:
        found = await detect_stock_issues(await _company_id(shop), session)
    assert [(c["type"], c["days_since_last_sale"]) for c in found] == [("baja_rotacion", 45)]


async def test_conversations_are_saved_and_stay_private(shop, other_shop):
    path = f"/chat/conversations/{uuid.uuid4()}"
    first = {"id": "m1", "role": "user", "parts": [{"type": "text", "text": "Hola"}]}
    await shop.api.ok("PUT", f"{path}/sync", messages=[first])
    second = {"id": "m2", "role": "assistant", "parts": [{"type": "text", "text": "Dime"}]}
    await shop.api.ok("PUT", f"{path}/sync", messages=[first, second])
    saved = await shop.api.ok("GET", path)
    assert [m["id"] for m in saved["messages"]] == ["m1", "m2"]

    assert (await other_shop.api.call("GET", path))[0] == 404
    assert (await other_shop.api.call("PUT", f"{path}/sync", messages=[first]))[0] == 403
    # Nor by reusing the id of a message inside a conversation of their own.
    stolen = {**first, "parts": [{"type": "text", "text": "cambiado"}]}
    status, _ = await other_shop.api.call("PUT", f"/chat/conversations/{uuid.uuid4()}/sync", messages=[stolen])
    assert status == 403
    assert (await shop.api.ok("GET", path))["messages"][0]["parts"] == first["parts"]


async def test_the_badge_counts_only_pending_alerts_of_the_company(shop, other_shop, engine):
    async with AsyncSession(engine) as session:
        for company, status in ((shop, "pending"), (shop, "pending"), (shop, "approved"), (other_shop, "pending")):
            session.add(
                AgentAlert(
                    company_id=await _company_id(company),
                    agent_key="stock",
                    title="t",
                    body="b",
                    proposed_action={"name": "x", "args": {}},
                    status=status,
                    thread_id=str(uuid.uuid4()),
                )
            )
        await session.commit()
    assert await shop.api.ok("GET", "/agents/alerts/count") == {"pending": 2}


def test_opening_the_api_does_not_load_the_agent_libraries():
    code = "import sys, src.app; print([m for m in ('langgraph', 'langchain_core') if m in sys.modules])"
    result = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
    assert result.stdout.strip() == "[]"
