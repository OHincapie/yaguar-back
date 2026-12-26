import pytest

from src.shared.settings import INSECURE_DEFAULT, Settings, settings


async def test_an_admin_cannot_take_over_a_user_of_another_company(api):
    victim = await api.register("Víctima", "victima@example.com")
    attacker = await api.register("Atacante", "atacante@example.com")
    added = await attacker.ok(
        "POST", "/auth/users", name="x", email="victima@example.com", password="cualquiera1", role="member"
    )

    for change in ({"password": "hackeada1"}, {"is_active": False}, {"name": "Otro"}):
        status, _ = await attacker.call("PUT", f"/auth/users/{added['user_id']}", **change)
        assert status == 422, change

    assert (await api.call("POST", "/auth/login", email="victima@example.com", password="hackeada1"))[0] == 401
    same_session = await api.login("victima@example.com", "original1")
    # Being invited elsewhere doesn't change where the victim lands on login.
    assert (await same_session.ok("GET", "/auth/me"))["company_name"] == "Víctima"
    assert (await victim.ok("GET", "/auth/me"))["name"] == "Víctima"
    # What does belong to the inviting company is still editable.
    await attacker.ok("PUT", f"/auth/users/{added['user_id']}", role="member", modules=["ventas"])


async def test_deactivating_a_user_ends_their_open_session(api):
    owner = await api.register("Tienda", "d@example.com")
    user = await owner.ok("POST", "/auth/users", name="Ana", email="Ana@example.com", password="temporal1", role="member")
    session = await api.login("ana@example.com", "temporal1")
    await session.ok("GET", "/sales")

    await owner.ok("PUT", f"/auth/users/{user['user_id']}", is_active=False)

    assert (await session.call("GET", "/sales"))[0] == 401


async def test_changing_the_password_closes_the_other_sessions(api):
    owner = await api.register("Tienda", "d@example.com")
    other_device = await api.login("d@example.com", "original1")

    status, _ = await owner.call("POST", "/auth/change-password", current_password="mala", new_password="nueva1234")
    assert status == 422  # not 401: a typo must not log the person out

    body = await owner.ok("POST", "/auth/change-password", current_password="original1", new_password="nueva1234")
    await api.as_(body["access_token"]).ok("GET", "/auth/me")
    assert (await other_device.call("GET", "/auth/me"))[0] == 401


async def test_an_admin_cannot_touch_the_owner_or_create_one(api):
    owner = await api.register("Tienda", "d@example.com")
    owner_id = (await owner.ok("GET", "/auth/me"))["user_id"]
    await owner.ok("POST", "/auth/users", name="Admin", email="a@example.com", password="temporal1", role="admin")
    admin = await api.login("a@example.com", "temporal1")

    assert (await admin.call("PUT", f"/auth/users/{owner_id}", password="tomada123"))[0] == 403
    assert (await admin.call("PUT", f"/auth/users/{owner_id}", role="member"))[0] == 403
    assert (await admin.call("DELETE", f"/auth/users/{owner_id}"))[0] == 403
    status, _ = await admin.call(
        "POST", "/auth/users", name="z", email="z@example.com", password="temporal1", role="owner"
    )
    assert status == 403


async def test_the_company_always_keeps_someone_in_charge(api):
    owner = await api.register("Tienda", "d@example.com")
    owner_id = (await owner.ok("GET", "/auth/me"))["user_id"]
    for change in ({"role": "member"}, {"is_active": False}):
        assert (await owner.call("PUT", f"/auth/users/{owner_id}", **change))[0] == 422
    assert (await owner.call("DELETE", f"/auth/users/{owner_id}"))[0] == 422


async def test_short_passwords_and_odd_settings_are_rejected(api):
    status, body = await api.call(
        "POST", "/auth/register", company_name="T", name="T", email="t@example.com", password="1"
    )
    assert status == 422
    assert "8 caracteres" in body["detail"]
    assert "input" not in str(body)

    owner = await api.register("Tienda", "d@example.com")
    for bad in ({"discount_pct": 150}, {"tax_pct": -1}, {"credit_days": -5}, {"margin_basis": "otro"}):
        assert (await owner.call("PUT", "/auth/settings", **bad))[0] == 422, bad


async def test_the_cron_endpoint_stays_closed_with_the_public_secret(api, monkeypatch):
    monkeypatch.setattr(settings, "cron_secret", INSECURE_DEFAULT)
    headers = {"Authorization": f"Bearer {INSECURE_DEFAULT}"}
    assert (await api.client.get("/agents/sweep-all", headers=headers)).status_code == 401


def test_production_refuses_the_public_jwt_secret(monkeypatch):
    monkeypatch.setenv("VERCEL_ENV", "production")
    with pytest.raises(ValueError, match="JWT_SECRET"):
        Settings(jwt_secret=INSECURE_DEFAULT)
    assert Settings(jwt_secret="x" * 40).jwt_secret == "x" * 40
