import asyncio


async def test_codes_keep_working_after_deleting_an_order(shop):
    codes = [(await shop.order())["code"] for _ in range(3)]
    assert codes == ["OC-00001", "OC-00002", "OC-00003"]
    await shop.api.ok("DELETE", "/purchases/OC-00001")
    assert (await shop.order())["code"] == "OC-00004"


async def test_simultaneous_orders_get_different_codes(shop):
    orders = await asyncio.gather(*[shop.order() for _ in range(5)])
    assert len({o["code"] for o in orders}) == 5


async def test_an_order_is_received_exactly_once(shop):
    code = (await shop.order(qty=5, unit_cost=60))["code"]
    # Marking it received by hand would skip stock and ledger.
    assert (await shop.api.call("PUT", f"/purchases/{code}/status", status="recibido"))[0] == 422
    assert await shop.stock() == 10

    results = await asyncio.gather(*[shop.api.call("POST", f"/purchases/{code}/receive") for _ in range(3)])
    assert sorted(status for status, _ in results) == [200, 422, 422]
    assert await shop.stock() == 15
    assert [e["debit"] for e in await shop.ledger()] == [300]
    product = (await shop.api.ok("GET", "/products"))["data"][0]
    assert product["cost"] == 60

    assert (await shop.api.call("PUT", f"/purchases/{code}/status", status="borrador"))[0] == 422
    assert (await shop.api.call("DELETE", f"/purchases/{code}"))[0] == 422


async def test_adjustments_need_a_real_product_and_never_go_below_zero(shop):
    assert (await shop.api.call("POST", "/inventory/no-existe/adjust", qty=1))[0] == 404
    assert (await shop.api.call("POST", f"/inventory/{shop.product_id}/adjust", qty=-11))[0] == 422
    level = await shop.api.ok("POST", f"/inventory/{shop.product_id}/adjust", qty=-10, min_stock=3)
    assert (level["stock_qty"], level["min_stock"]) == (0, 3)


async def test_low_stock_filter_and_pages_count_right(shop):
    for n in range(4):
        await shop.product(f"Extra {n}", stock=n + 1)
    page = await shop.api.ok("GET", "/inventory?page=2&page_size=2")
    assert (page["total"], page["pages"], len(page["data"])) == (5, 3, 2)
    products = await shop.api.ok("GET", "/products?page=1&page_size=2")
    assert (products["total"], products["pages"]) == (5, 3)


async def test_products_reject_references_that_do_not_exist(shop, other_shop):
    base = {"name": "Nuevo", "price": 1, "cost": 1, "unit": "und"}
    for refs in (
        {"category_id": other_shop.category_id, "supplier_id": None},
        {"category_id": shop.category_id, "supplier_id": other_shop.supplier_id},
        {
            "category_id": shop.category_id,
            "supplier_id": None,
            "components": [{"component_product_id": other_shop.product_id, "qty": 1}],
        },
    ):
        assert (await shop.api.call("POST", "/products", **base, **refs))[0] == 422
    assert (await shop.api.ok("GET", "/products"))["total"] == 1  # nothing left half-created
