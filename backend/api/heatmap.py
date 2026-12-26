"""Long-range usage heatmap: per-day totals and a weekday × hour matrix.

Unlike the trend charts this view is deliberately filter-free — it answers
"when do I actually use these agents" across months, so it reads the whole
archive (``usage_daily`` included) and buckets by Asia/Shanghai wall-clock
time, the same convention as every other day-based read.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta, timezone

from fastapi import APIRouter, Query

from backend.api.range_utils import resolve_range
from backend.db import database as db_module
from backend.db.models import _ts_bound, _usage_source

router = APIRouter(tags=["heatmap"])

SHANGHAI = timezone(timedelta(hours=8))


def _window(from_date: str | None, to_date: str | None, days: int) -> tuple[str, str]:
    """(from_ts, to_ts) in ISO form: midnight-to-midnight over Shanghai dates."""
    if from_date and to_date:
        return resolve_range("custom", from_date, to_date)
    end = datetime.now(SHANGHAI).date()
    start = end - timedelta(days=days - 1)
    from_dt = datetime(start.year, start.month, start.day, tzinfo=SHANGHAI)
    to_dt = datetime(end.year, end.month, end.day, tzinfo=SHANGHAI) + timedelta(days=1)
    return from_dt.astimezone(UTC).isoformat(), to_dt.astimezone(UTC).isoformat()


@router.get("/heatmap")
async def get_heatmap(
    from_date: str | None = Query(None, alias="from"),
    to_date: str | None = Query(None, alias="to"),
    days: int = Query(90, ge=7, le=366, description="未指定 from/to 时回看的天数"),
):
    db = await db_module.get_db()
    from_ts, to_ts = _window(from_date, to_date, days)
    source = await _usage_source(db)

    # Shanghai wall-clock day / weekday / hour of every row, grouped by hour
    local = "datetime(replace(substr(timestamp,1,19),'T',' '),'+8 hours')"
    rows = await db.execute_fetchall(
        f"""SELECT substr({local},1,10) AS day,
                   CAST(strftime('%w', {local}) AS INTEGER) AS wd,
                   CAST(strftime('%H', {local}) AS INTEGER) AS hr,
                   SUM(input_tokens + output_tokens + cache_read_tokens + cache_write_tokens) AS tokens,
                   COUNT(*) AS calls,
                   COALESCE(SUM(cost_usd), 0) AS cost_usd
            FROM {source}
            WHERE timestamp >= ? AND timestamp < ?
            GROUP BY day, wd, hr""",
        [_ts_bound(from_ts), _ts_bound(to_ts)],
    )

    start = datetime.fromisoformat(from_ts).astimezone(SHANGHAI).date()
    end = datetime.fromisoformat(to_ts).astimezone(SHANGHAI).date() - timedelta(days=1)

    by_day: dict[str, dict] = {}
    # rows are [Monday … Sunday] × 24 hours
    hours = [[0] * 24 for _ in range(7)]
    for r in rows:
        slot = by_day.setdefault(r["day"], {"tokens": 0, "calls": 0, "cost_usd": 0.0})
        slot["tokens"] += r["tokens"] or 0
        slot["calls"] += r["calls"] or 0
        slot["cost_usd"] += r["cost_usd"] or 0.0
        weekday = 6 if r["wd"] == 0 else r["wd"] - 1  # SQLite: 0 = Sunday
        if 0 <= r["hr"] < 24:
            hours[weekday][r["hr"]] += r["tokens"] or 0

    days_out = []
    day = start
    while day <= end:
        slot = by_day.get(day.isoformat(), {"tokens": 0, "calls": 0, "cost_usd": 0.0})
        days_out.append({"date": day.isoformat(), **slot})
        day += timedelta(days=1)

    active = [d for d in days_out if d["tokens"] > 0]
    total = sum(d["tokens"] for d in days_out)
    peak_day = max(days_out, key=lambda d: d["tokens"]) if days_out else None
    peak_weekday, peak_hour, peak_tokens = 0, 0, -1
    for wd, row in enumerate(hours):
        for hr, value in enumerate(row):
            if value > peak_tokens:
                peak_weekday, peak_hour, peak_tokens = wd, hr, value

    return {
        "from": start.isoformat(),
        "to": end.isoformat(),
        "timezone": "Asia/Shanghai",
        "days": days_out,
        "hours": hours,
        "summary": {
            "total_tokens": total,
            "active_days": len(active),
            "avg_per_active_day": (total / len(active)) if active else 0,
            "peak_date": peak_day["date"] if peak_day and peak_day["tokens"] > 0 else None,
            "peak_date_tokens": peak_day["tokens"] if peak_day else 0,
            "peak_weekday": peak_weekday if peak_tokens > 0 else None,
            "peak_hour": peak_hour if peak_tokens > 0 else None,
        },
    }
