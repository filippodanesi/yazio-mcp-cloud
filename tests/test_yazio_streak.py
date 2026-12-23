"""Runs the real tools against a fake YAZIO API; nothing leaves the machine."""

import base64
import json
from datetime import date as Date
from datetime import timedelta
from types import SimpleNamespace

import httpx
import pytest
import respx
from yazio_mcp.server import build_server

import yazio_streak

API = "https://yzapi.yazio.com/v22"
TODAY = Date.today().isoformat()
YESTERDAY = (Date.today() - timedelta(days=1)).isoformat()
OLDER = (Date.today() - timedelta(days=3)).isoformat()


def day(count, *daytimes, freezes=1):
    return {
        "daytimes": list(daytimes),
        "streak_count": count,
        "freeze_count": freezes,
        "origin_of_recovery": None,
    }


@pytest.fixture
def yazio():
    with respx.mock(assert_all_called=False) as router:
        router.post(f"{API}/oauth/token").respond(
            json={"access_token": "t", "expires_in": 3600}
        )
        router.get(url__startswith=f"{API}/products/").respond(
            json={"name": "Riso", "base_unit": "g", "servings": [], "nutrients": {}}
        )
        router.post(f"{API}/user/consumed-items", name="food").respond(204)
        router.get(f"{API}/user/consumed-items").respond(
            json={
                "products": [{"id": "a", "daytime": "lunch"}],
                "recipe_portions": [{"id": "b", "daytime": "breakfast"}],
                "simple_products": [],
            }
        )
        router.post(f"{API}/user/streak/{TODAY}", name="streak").respond(204)
        yield router


async def call(name, **arguments):
    basic = base64.b64encode(b"me@example.com:pw").decode()
    request = SimpleNamespace(headers={"authorization": f"Basic {basic}"})
    ctx = SimpleNamespace(request_context=SimpleNamespace(request=request))
    mcp = yazio_streak.add_streak(build_server())
    return await mcp._tool_manager.get_tool(name).fn(ctx=ctx, **arguments)


async def log_lunch(**arguments):
    return await call(
        "track_product", product_id="p", daytime="lunch", amount=80, **arguments
    )


def sent(router):
    return json.loads(router["streak"].calls.last.request.content)


async def test_continues_yesterday_with_every_meal_logged_today(yazio):
    yazio.get(f"{API}/user/streak").respond(json={YESTERDAY: day(41, "dinner")})

    result = await log_lunch()

    assert result["tracked"] is True
    assert result["streak"] == {"updated": True, "streak_count": 42}
    assert sent(yazio) == {
        "daytimes": ["breakfast", "lunch"],
        "streak_count": 42,
        "freeze_count": 1,
    }


async def test_a_recipe_counts_too(yazio):
    yazio.get(f"{API}/user/streak").respond(json={YESTERDAY: day(41, "dinner")})
    result = await call("track_recipe", recipe_id="r", daytime="lunch")
    assert result["streak"]["streak_count"] == 42


async def test_keeps_the_counts_the_app_already_stored_for_today(yazio):
    yazio.get(f"{API}/user/streak").respond(
        json={YESTERDAY: day(41, "dinner"), TODAY: day(50, "snack", freezes=2)}
    )

    await log_lunch()

    assert sent(yazio) == {
        "daytimes": ["breakfast", "lunch", "snack"],
        "streak_count": 50,
        "freeze_count": 2,
        "origin_of_recovery": None,
    }


async def test_writes_nothing_when_today_is_up_to_date(yazio):
    yazio.get(f"{API}/user/streak").respond(
        json={TODAY: day(42, "breakfast", "lunch")}
    )
    result = await log_lunch()
    assert result["streak"]["streak_count"] == 42
    assert not yazio["streak"].called


async def test_writes_nothing_after_a_gap(yazio):
    """A freeze or a repair may still save it; uploading 1 would erase it."""
    yazio.get(f"{API}/user/streak").respond(json={OLDER: day(41, "dinner")})
    result = await log_lunch()
    assert result["tracked"] is True
    assert result["streak"]["updated"] is False
    assert not yazio["streak"].called


async def test_writes_nothing_without_a_freeze_count(yazio):
    yazio.get(f"{API}/user/streak").respond(
        json={YESTERDAY: {"daytimes": ["lunch"], "streak_count": 41}}
    )
    assert (await log_lunch())["streak"]["updated"] is False
    assert not yazio["streak"].called


async def test_the_first_ever_day_starts_at_one(yazio):
    yazio.get(f"{API}/user/streak").respond(json={})
    assert (await log_lunch())["streak"] == {"updated": True, "streak_count": 1}


async def test_another_day_does_not_touch_the_streak(yazio):
    read = yazio.get(f"{API}/user/streak").respond(json={})
    result = await log_lunch(date=YESTERDAY)
    assert result["tracked"] is True
    assert result["streak"]["updated"] is False
    assert not read.called and not yazio["streak"].called


@pytest.mark.parametrize(
    "failure", [httpx.Response(500), httpx.ConnectError("down"), httpx.Response(200, text="?")]
)
async def test_the_food_stays_logged_when_the_streak_fails(yazio, failure):
    yazio.get(f"{API}/user/streak").mock(side_effect=[failure])
    result = await log_lunch()
    assert result["tracked"] is True
    assert result["streak"]["updated"] is False
    assert yazio["food"].call_count == 1


async def test_a_rejected_upload_is_reported(yazio):
    yazio.get(f"{API}/user/streak").respond(json={YESTERDAY: day(41, "dinner")})
    yazio["streak"].respond(403)
    result = await log_lunch()
    assert result["tracked"] is True
    assert "403" in result["streak"]["reason"]


async def test_get_streak(yazio):
    yazio.get(f"{API}/user/streak").respond(
        json={OLDER: day(39, "lunch"), YESTERDAY: day(41, "dinner")}
    )
    result = await call("get_streak", days=1)
    assert result["current_streak"] == 41
    assert result["recorded_today"] is False
    assert list(result["recent_days"]) == [YESTERDAY]


async def test_a_broken_streak_reads_as_zero(yazio):
    yazio.get(f"{API}/user/streak").respond(json={OLDER: day(39, "lunch")})
    assert (await call("get_streak"))["current_streak"] == 0


async def test_the_tool_arguments_are_unchanged():
    before = {t.name: t.inputSchema for t in await build_server().list_tools()}
    after = {
        t.name: t.inputSchema
        for t in await yazio_streak.add_streak(build_server()).list_tools()
    }
    assert after.pop("get_streak")["properties"].keys() == {"days"}
    assert after == before
