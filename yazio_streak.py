"""yazio-mcp-server plus the YAZIO streak.

YAZIO does not derive the streak from the diary: the phone app computes each day
and uploads it, and the server only stores the result. Food logged through the
API therefore never counts on its own. This module starts the upstream server
with two additions:

- track_product and track_recipe also upload today's streak day;
- get_streak reads the streak back.

The upload carries absolute counts, so a wrong value would overwrite the real
streak. Counts are only ever kept or continued from yesterday; when yesterday is
missing nothing is written and the app is left to decide (freeze, repair, reset).
"""

from __future__ import annotations

import argparse
import asyncio
import functools
import logging
from datetime import date as Date
from datetime import timedelta
from typing import Any

import uvicorn
from mcp.server.fastmcp import Context, FastMCP
from starlette.applications import Starlette
from yazio_mcp.common import plain
from yazio_mcp.config import DAYTIMES
from yazio_mcp.middleware import BasicAuthMiddleware
from yazio_mcp.server import build_server
from yazio_mcp.session import expect_ok, expect_written, yazio_client
from yazio_sdk.api.diary import list_consumed_items
from yazio_sdk.api.streaks import get_streak as api_get_streak
from yazio_sdk.api.streaks import update_streak as api_update_streak
from yazio_sdk.models import StreakUpdate

logger = logging.getLogger(__name__)

FOOD_TOOLS = ("track_product", "track_recipe")

# The food is already saved when the streak is updated, so a slow streak call
# must not hold up the answer for long.
STREAK_TIMEOUT = 15.0

# Reading and rewriting a day is not atomic: without this, two foods logged at
# the same time could drop each other's meal.
_streak_lock = asyncio.Lock()


class StreakNotUpdated(Exception):
    """The streak was deliberately left alone; the message says why."""


def next_streak_day(
    calendar: dict[str, Any], today: Date, meals: set[str]
) -> dict[str, Any] | None:
    """Work out the streak day to upload for today, or None if it is up to date.

    Raises:
        StreakNotUpdated: if the count cannot be continued safely.
    """
    existing = calendar.get(today.isoformat()) or {}
    previous = calendar.get((today - timedelta(days=1)).isoformat()) or {}

    known = set(existing.get("daytimes") or [])
    daytimes = [slot for slot in DAYTIMES if slot in known | meals]

    if _is_count(existing.get("streak_count"), minimum=1):
        if set(daytimes) <= known:
            return None
        base, count = existing, int(existing["streak_count"])
    elif _is_count(previous.get("streak_count"), minimum=1):
        base, count = previous, int(previous["streak_count"]) + 1
    elif not calendar:
        base, count = {"freeze_count": 0}, 1
    else:
        raise StreakNotUpdated(
            "yesterday is not in the YAZIO streak, so today's count is unknown; "
            "log one food in the YAZIO app to continue or restart the streak"
        )

    if not _is_count(base.get("freeze_count"), minimum=0):
        raise StreakNotUpdated("YAZIO did not return the number of streak freezes")

    day = {
        "daytimes": daytimes,
        "streak_count": count,
        "freeze_count": int(base["freeze_count"]),
    }
    if "origin_of_recovery" in existing:
        day["origin_of_recovery"] = existing["origin_of_recovery"]
    return day


async def record_today(ctx: Context, day: str) -> dict[str, Any]:
    """Upload the streak for `day` if it is today. Never raises.

    The caller has already saved the food, and an error here would make it look
    as if that had failed and invite logging it twice.
    """
    today = Date.today()
    if day != today.isoformat():
        return {"updated": False, "reason": "only food logged for today counts"}

    try:
        async with asyncio.timeout(STREAK_TIMEOUT), _streak_lock:
            async with yazio_client(ctx) as client:
                calendar = await _load_calendar(ctx, client)
                diary = expect_ok(
                    ctx,
                    await list_consumed_items.asyncio_detailed(client=client, date=day),
                    "read today's meals for the streak",
                )
                update = next_streak_day(calendar, today, _meals(plain(diary)))
                if update is None:
                    current = calendar[day]
                    return {
                        "updated": True,
                        "streak_count": int(current["streak_count"]),
                        "note": "today was already up to date",
                    }

                response = await api_update_streak.asyncio_detailed(
                    day, client=client, body=StreakUpdate.from_dict(update)
                )
                expect_written(ctx, response, "update the streak")
    except StreakNotUpdated as exc:
        return {"updated": False, "reason": str(exc)}
    except TimeoutError:
        return {"updated": False, "reason": "YAZIO took too long to answer"}
    except Exception as exc:
        logger.warning("streak update failed: %s", type(exc).__name__)
        return {"updated": False, "reason": str(exc) or type(exc).__name__}

    return {"updated": True, "streak_count": update["streak_count"]}


def summarise(calendar: dict[str, Any], today: Date, days: int) -> dict[str, Any]:
    """Shape the streak history into the current count and the latest days."""
    recorded = sorted(calendar)
    last = recorded[-1] if recorded else None
    latest = (calendar[last] or {}) if last else {}
    alive = last is not None and last >= (today - timedelta(days=1)).isoformat()

    return {
        "current_streak": (latest.get("streak_count") or 0) if alive else 0,
        "freezes": latest.get("freeze_count"),
        "last_recorded_day": last,
        "recorded_today": today.isoformat() in calendar,
        "recent_days": {day: calendar[day] for day in recorded[-days:]},
    }


async def get_streak(ctx: Context, days: int = 7) -> dict[str, Any]:
    """Get the logging streak stored by YAZIO, and whether today counts yet.

    The phone app keeps its own copy, so it can show a different number until
    the user logs out of the app and in again.

    Args:
        days: How many of the latest recorded days to list. Defaults to 7.
    """
    async with yazio_client(ctx) as client:
        calendar = await _load_calendar(ctx, client)
    return summarise(calendar, Date.today(), max(days, 1))


async def _load_calendar(ctx: Context, client: Any) -> dict[str, Any]:
    response = await api_get_streak.asyncio_detailed(client=client)
    return plain(expect_ok(ctx, response, "load the streak")) or {}


def _meals(diary: dict[str, Any]) -> set[str]:
    """The meals with at least one entry, across the diary's three buckets."""
    return {
        item["daytime"]
        for bucket in ("products", "recipe_portions", "simple_products")
        for item in diary.get(bucket) or []
        if item.get("daytime")
    }


def _is_count(value: Any, minimum: int) -> bool:
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and value >= minimum
    )


def add_streak(mcp: FastMCP) -> FastMCP:
    """Add get_streak, and make the food tools record the streak."""
    mcp.add_tool(get_streak)

    for name in FOOD_TOOLS:
        tool = mcp._tool_manager.get_tool(name)
        if tool is None:
            raise RuntimeError(f"yazio-mcp-server no longer has a {name} tool")
        tool.fn = _with_streak(tool.fn)
        tool.description += (
            "\n\nLogging for today also updates the YAZIO streak; the result's "
            "`streak` field says whether that worked. If it did not, the food is "
            "still logged: do not log it again."
        )
    return mcp


def _with_streak(track: Any) -> Any:
    @functools.wraps(track)
    async def tracked(ctx: Context, **arguments: Any) -> dict[str, Any]:
        result = await track(ctx=ctx, **arguments)
        return {**result, "streak": await record_today(ctx, result["date"])}

    return tracked


def build_app() -> Starlette:
    """Upstream's build_app, with the streak added before the app is created."""
    app = add_streak(build_server()).streamable_http_app()
    app.add_middleware(BasicAuthMiddleware)
    return app


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8931)
    args = parser.parse_args()
    uvicorn.run(build_app(), host=args.host, port=args.port)


if __name__ == "__main__":
    main()
