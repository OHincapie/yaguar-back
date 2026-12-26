from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import text

from src.domains.dashboard.periods import Period

TZ = "tz=America/Bogota"


async def _move_sale(engine, code: str, moment: str) -> None:
    async with engine.begin() as conn:
        at = datetime.fromisoformat(moment).astimezone(timezone.utc)
        await conn.execute(text("UPDATE sales SET date = :at WHERE code = :code"), {"at": at, "code": code})


async def _expense(shop, day: str, amount: float) -> dict:
    account = (await shop.api.ok("GET", "/expenses/accounts"))[0]
    return await shop.api.ok(
        "POST", "/expenses", concept="Arriendo", account_id=account["id"], amount=amount, date=f"{day}T12:00:00Z"
    )


async def test_an_evening_sale_counts_on_the_local_day(shop, engine):
    sale = await shop.sell(1)
    # 8:30 pm on March 31 in Bogotá is already April 1 in UTC.
    await _move_sale(engine, sale["code"], "2026-03-31T20:30:00-05:00")

    march = await shop.api.ok("GET", f"/dashboard/overview?from=2026-03-01&to=2026-03-31&{TZ}")
    assert march["totals"]["sales_total"] == 100
    assert march["period"]["granularity"] == "day"
    assert len(march["series"]) == 31
    assert (march["series"][-1]["start"], march["series"][-1]["sales"]) == ("2026-03-31", 100)
    april = await shop.api.ok("GET", f"/dashboard/overview?from=2026-04-01&to=2026-04-30&{TZ}")
    assert april["totals"]["sales_total"] == 0
    assert april["previous"]["sales_total"] == 100

    # The same instant is April 1 for someone in Madrid.
    madrid = await shop.api.ok("GET", "/dashboard/overview?from=2026-04-01&to=2026-04-01&tz=Europe/Madrid")
    assert madrid["period"]["granularity"] == "hour"
    assert [p["start"] for p in madrid["series"] if p["sales"]] == ["2026-04-01T03:00"]


async def test_totals_explain_themselves(shop, engine):
    await shop.api.ok("PUT", "/auth/settings", discount_enabled=True, discount_pct=10, tax_enabled=True, tax_pct=19)
    sale = await shop.sell(2, method="Crédito", customer=True)  # 200 - 20 + 34.20
    await _move_sale(engine, sale["code"], "2026-03-10T10:00:00-05:00")
    await _expense(shop, "2026-03-31", 30)

    data = await shop.api.ok("GET", f"/dashboard/overview?from=2026-03-01&to=2026-03-31&{TZ}")
    totals = data["totals"]
    assert totals["sales_total"] == 214.2
    assert totals["cost_of_sales"] == 100
    assert totals["gross_profit"] == 80  # discount taken off, tax not counted
    assert totals["margin_pct"] == pytest.approx(44.4)
    assert totals["expenses"] == 30
    assert totals["net_profit"] == 50
    assert totals["avg_ticket"] == 214.2
    assert sum(p["sales"] for p in data["series"]) == totals["sales_total"]
    assert sum(p["outflow"] for p in data["series"]) == 30
    assert data["series"][-1]["outflow"] == 30
    assert [m["name"] for m in data["payment_methods"]] == ["Crédito"]
    assert data["top_products"][0]["qty_sold"] == 2
    assert data["top_customers"][0]["name"] == "Cliente"
    assert data["recent_sales"][0]["customer_name"] == "Cliente"
    assert data["snapshot"]["receivables"] == 214.2
    assert data["snapshot"]["inventory_value"] == 400


async def test_an_expense_saved_at_midnight_utc_stays_on_its_day(shop, engine):
    gasto = await _expense(shop, "2026-03-01", 30)
    async with engine.begin() as conn:
        await conn.execute(text("UPDATE ledger_entries SET date = '2026-03-01T00:00:00Z' WHERE id = :id"), gasto)
    march = await shop.api.ok("GET", f"/dashboard/overview?from=2026-03-01&to=2026-03-31&{TZ}")
    assert march["series"][0]["outflow"] == 30
    assert (await shop.api.ok("GET", "/expenses"))["data"][0]["date"].startswith("2026-03-01T12:00")
    assert (await shop.ledger())[0]["date"].startswith("2026-03-01T12:00")


@pytest.mark.parametrize(
    ("first", "last", "granularity", "points", "previous"),
    [
        ("2026-03-05", "2026-03-11", "day", 7, ("2026-02-26", "2026-03-04")),
        ("2026-03-01", "2026-03-15", "day", 15, ("2026-02-01", "2026-02-15")),
        ("2026-03-01", "2026-03-31", "day", 31, ("2026-02-01", "2026-02-28")),
        ("2026-01-01", "2026-03-31", "week", 14, ("2025-10-03", "2025-12-31")),
        ("2025-01-01", "2025-12-31", "month", 12, ("2024-01-02", "2024-12-31")),
    ],
)
async def test_periods_and_what_they_compare_with(shop, first, last, granularity, points, previous):
    data = await shop.api.ok("GET", f"/dashboard/overview?from={first}&to={last}&{TZ}")
    assert data["period"]["granularity"] == granularity
    assert len(data["series"]) == points
    assert (data["period"]["previous_first"], data["period"]["previous_last"]) == previous


def test_a_running_period_is_compared_with_the_same_stretch():
    bogota = ZoneInfo("America/Bogota")
    now = datetime(2026, 3, 15, 14, 30, tzinfo=bogota)

    previous, until = Period(date(2026, 3, 15), date(2026, 3, 15), bogota).comparison(now)
    assert (previous.first, previous.last) == (date(2026, 3, 14), date(2026, 3, 14))
    assert until == now - timedelta(days=1)

    previous, until = Period(date(2026, 3, 1), date(2026, 3, 15), bogota).comparison(now)
    assert (previous.first, previous.last) == (date(2026, 2, 1), date(2026, 2, 15))
    assert until == datetime(2026, 2, 15, 14, 30, tzinfo=bogota)

    # A finished one, with all of the previous one.
    previous, until = Period(date(2026, 3, 14), date(2026, 3, 14), bogota).comparison(now)
    assert until == previous.end == datetime(2026, 3, 14, tzinfo=bogota)


async def test_today_is_compared_with_yesterday_until_now(shop, engine):
    now = datetime.now(timezone.utc)
    # A timezone where it's around noon, whatever time the tests run.
    tz = f"Etc/GMT{now.hour - 12:+d}"
    today = now.astimezone(ZoneInfo(tz)).date()
    before, after = await shop.sell(1), await shop.sell(2)
    await _move_sale(engine, before["code"], (now - timedelta(hours=25)).isoformat())
    await _move_sale(engine, after["code"], (now - timedelta(hours=23)).isoformat())
    data = await shop.api.ok("GET", f"/dashboard/overview?from={today}&to={today}&tz={tz.replace('+', '%2B')}")
    assert data["period"]["timezone"] == tz
    assert data["period"]["previous_partial"] is True
    assert data["previous"]["sales_total"] == 100


async def test_strange_input_does_not_break_the_screen(shop):
    data = await shop.api.ok("GET", "/dashboard/overview?tz=No/Existe")
    assert data["period"]["timezone"] == "America/Bogota"
    for bad in ("from=2026-03-02&to=2026-03-01", "from=2000-01-01&to=2026-01-01", "from=ayer"):
        assert (await shop.api.call("GET", f"/dashboard/overview?{bad}"))[0] == 422


async def test_older_endpoints_still_answer(shop, other_shop):
    await shop.sell(1)
    await other_shop.sell(5)
    kpis = await shop.api.ok("GET", f"/dashboard/kpis?{TZ}")
    assert (kpis["sales_today"], kpis["sales_month"], kpis["margin_30d_pct"]) == (100, 100, 50)
    charts = await shop.api.ok("GET", f"/dashboard/charts?{TZ}")
    assert len(charts["cashflow"]) == 6
    assert charts["cashflow"][-1]["inflow"] == 100
    assert charts["top_products"][0]["revenue"] == 100
