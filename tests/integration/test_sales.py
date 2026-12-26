import asyncio

import pytest


async def test_a_failed_edit_leaves_sale_and_stock_untouched(shop):
    sale = await shop.sell(4)
    assert await shop.stock() == 6

    for _ in range(2):
        status, body = await shop.api.call("PUT", f"/sales/{sale['code']}", lines=[shop.line(999)])
        assert status == 422
        assert "Producto" in body["detail"]  # names the product, not its id

    assert await shop.stock() == 6
    lines = await shop.api.ok("GET", f"/sales/{sale['code']}/lines")
    assert [line["qty"] for line in lines] == [4]


async def test_editing_a_sale_moves_stock_payment_and_ledger_together(shop):
    sale = await shop.sell(4)
    edited = await shop.api.ok("PUT", f"/sales/{sale['code']}", lines=[shop.line(2)])

    assert edited["total"] == 200
    assert await shop.stock() == 8
    payments = await shop.api.ok("GET", f"/sales/{sale['code']}/payments")
    assert [p["amount"] for p in payments] == [200]
    assert [e["credit"] for e in await shop.ledger()] == [200]


async def test_editing_a_split_sale_asks_how_the_new_total_is_paid(shop):
    sale = await shop.api.ok(
        "POST", "/sales", payments=[shop.pay("Efectivo", 100), shop.pay("Tarjeta", 100)], lines=[shop.line(2)]
    )
    assert (await shop.api.call("PUT", f"/sales/{sale['code']}", lines=[shop.line(3)]))[0] == 422
    assert await shop.stock() == 8

    await shop.api.ok(
        "PUT",
        f"/sales/{sale['code']}",
        lines=[shop.line(3)],
        payments=[shop.pay("Efectivo", 200), shop.pay("Tarjeta", 100)],
    )
    assert await shop.stock() == 7


@pytest.mark.parametrize(
    "line", [{"qty": -5}, {"qty": 0}, {"unit_price": -1}, {"qty": "NaN"}, {"qty": "Infinity"}, {"unit_cost": -1}]
)
async def test_nonsense_lines_are_rejected(shop, line):
    payload = {**shop.line(1), **line}
    assert (await shop.api.call("POST", "/sales", payments=[shop.pay()], lines=[payload]))[0] == 422
    assert (await shop.api.call("POST", "/pos/checkout", payments=[shop.pay()], lines=[payload]))[0] == 422
    assert await shop.stock() == 10


async def test_a_sale_needs_lines_but_may_be_free(shop):
    assert (await shop.api.call("POST", "/sales", payments=[shop.pay()], lines=[]))[0] == 422
    gift = await shop.api.ok("POST", "/sales", payments=[shop.pay()], lines=[shop.line(1, price=0)])
    assert (gift["total"], gift["status"]) == (0, "pagado")
    assert await shop.stock() == 9


async def test_nothing_from_another_company_can_be_used(shop, other_shop):
    foreign_product = {**shop.line(1), "product_id": other_shop.product_id}
    assert (await shop.api.call("POST", "/sales", payments=[shop.pay()], lines=[foreign_product]))[0] == 422
    status, _ = await shop.api.call(
        "POST", "/sales", customer_id=other_shop.customer_id, payments=[shop.pay()], lines=[shop.line()]
    )
    assert status == 422
    assert (await shop.api.call("POST", "/sales", payments=[other_shop.pay()], lines=[shop.line()]))[0] == 422
    status, _ = await shop.api.call(
        "POST",
        "/purchases",
        supplier_id=other_shop.supplier_id,
        lines=[{"product_id": shop.product_id, "qty": 1, "unit_cost": 1}],
    )
    assert status == 422
    assert (await shop.api.call("POST", f"/inventory/{other_shop.product_id}/adjust", qty=5))[0] == 404
    assert await other_shop.stock() == 10


async def test_totals_are_kept_to_the_cent(shop):
    await shop.api.ok("PUT", "/auth/settings", tax_enabled=True, tax_pct=19)
    sale = await shop.api.ok("POST", "/sales", payments=[shop.pay()], lines=[shop.line(3, price=33.33)])
    assert (sale["subtotal"], sale["tax_amount"], sale["total"]) == (99.99, 19.0, 118.99)
    payments = await shop.api.ok("GET", f"/sales/{sale['code']}/payments")
    assert sum(p["amount"] for p in payments) == sale["total"]


async def test_credit_sale_from_creation_to_the_last_abono(shop):
    sale = await shop.sell(3, method="Crédito", customer=True)
    assert (sale["status"], await shop.saldo()) == ("pendiente", 300)

    abonos = f"/sales/{sale['code']}/abonos"
    await shop.api.ok("POST", abonos, payment_method_id=shop.methods["Efectivo"], amount=100)
    assert await shop.saldo() == 200
    # Can't be edited below what was already collected.
    assert (await shop.api.call("PUT", f"/sales/{sale['code']}", lines=[shop.line(0.5)]))[0] == 422
    assert (await shop.api.call("POST", abonos, payment_method_id=shop.methods["Efectivo"], amount=201))[0] == 422

    await shop.api.ok("PUT", f"/sales/{sale['code']}", lines=[shop.line(4)])
    assert await shop.saldo() == 300

    done = await shop.api.ok("POST", abonos, payment_method_id=shop.methods["Efectivo"], amount=300)
    assert (done["sale_status"], done["saldo"], await shop.saldo()) == ("pagado", 0, 0)


async def test_simultaneous_abonos_cannot_overpay(shop):
    sale = await shop.sell(1, method="Crédito", customer=True)
    results = await asyncio.gather(
        *[
            shop.api.call(
                "POST", f"/sales/{sale['code']}/abonos", payment_method_id=shop.methods["Efectivo"], amount=100
            )
            for _ in range(4)
        ]
    )
    assert sorted(status for status, _ in results) == [201, 422, 422, 422]
    assert await shop.saldo() == 0


async def test_simultaneous_sales_never_oversell(shop):
    results = await asyncio.gather(
        *[shop.api.call("POST", "/sales", payments=[shop.pay()], lines=[shop.line(4)]) for _ in range(4)]
    )
    codes = [body["code"] for status, body in results if status == 201]
    assert len(codes) == 2 and len(set(codes)) == 2
    assert await shop.stock() == 2


async def test_deleting_a_sale_undoes_everything(shop):
    sale = await shop.sell(3, method="Crédito", customer=True)
    await shop.api.ok(
        "POST", f"/sales/{sale['code']}/abonos", payment_method_id=shop.methods["Efectivo"], amount=50
    )
    await shop.api.ok("DELETE", f"/sales/{sale['code']}")
    assert (await shop.stock(), await shop.saldo(), await shop.ledger()) == (10, 0, [])


async def test_a_sale_cannot_be_cancelled_by_status_alone(shop):
    sale = await shop.sell(1)
    assert (await shop.api.call("PUT", f"/sales/{sale['code']}/status", status="cancelado"))[0] == 422


async def test_kits_take_and_return_their_components(shop):
    kit = await shop.product("Combo", components=[{"component_product_id": shop.product_id, "qty": 2}])
    assert await shop.stock(kit) == 5
    sale = await shop.api.ok("POST", "/sales", payments=[shop.pay()], lines=[shop.line(3, product_id=kit)])
    assert (await shop.stock(), await shop.stock(kit)) == (4, 2)

    # The recipe changes after the sale; the sale still returns what it took.
    sku = next(p["sku"] for p in (await shop.api.ok("GET", "/products"))["data"] if p["id"] == kit)
    await shop.api.ok(
        "PUT", f"/products/{sku}/components", items=[{"component_product_id": shop.product_id, "qty": 1}]
    )
    await shop.api.ok("DELETE", f"/sales/{sale['code']}")
    assert await shop.stock() == 10

    levels = (await shop.api.ok("GET", "/inventory"))["data"]
    assert {lvl["product_id"]: lvl["stock_qty"] for lvl in levels} == {shop.product_id: 10, kit: 10}


async def test_customers_show_what_they_really_bought(shop):
    await shop.sell(qty=2, customer=True)
    sale = await shop.sell(qty=1, customer=True)
    await shop.sell(qty=1)  # walk-in, belongs to nobody
    [customer] = [c for c in (await shop.api.ok("GET", "/customers"))["data"] if c["id"] == shop.customer_id]
    assert (customer["orders"], customer["ltv"]) == (2, 300)

    await shop.api.ok("DELETE", f"/sales/{sale['code']}")
    [customer] = [c for c in (await shop.api.ok("GET", "/customers"))["data"] if c["id"] == shop.customer_id]
    assert (customer["orders"], customer["ltv"]) == (1, 200)
