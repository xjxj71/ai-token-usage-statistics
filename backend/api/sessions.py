from __future__ import annotations

import logging
from dataclasses import asdict
from datetime import UTC, datetime

from fastapi import APIRouter, Query

from backend.api.range_utils import resolve_range
from backend.db import database as db_module
from backend.db.models import fetch_sessions_page
from backend.monitor.agent_status import latest_states

logger = logging.getLogger(__name__)

router = APIRouter(tags=["sessions"])

# A session counts as "still going" while its agent is running and this is the
# agent's most recent session; without a running agent, activity within this
# window is merely "recent".
_RUNNING_MAX_AGE_SECONDS = 1800
_RECENT_WINDOW_SECONDS = 600


def _age_seconds(iso: str) -> float | None:
    try:
        parsed = datetime.fromisoformat(iso)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return (datetime.now(UTC) - parsed).total_seconds()


@router.get("/sessions")
async def get_sessions(
    page: int = Query(1, ge=1),
    limit: int = Query(20, ge=1, le=200),
    agent: str | None = Query(None),
    model: str | None = Query(None),
    project: str | None = Query(None),
    range_key: str | None = Query(None, alias="range"),
    from_date: str | None = Query(None, alias="from"),
    to_date: str | None = Query(None, alias="to"),
    sort: str = Query("last_activity", description="last_activity | tokens | cost | requests"),
):
    """Session-level usage aggregates.

    Sessions group records by (agent, session_id); use ``GET /api/usage``
    with the ``session_id`` parameter for a session's individual records.
    Each row also carries ``total_tokens``, ``duration_seconds``,
    ``cache_ratio`` and an ``activity`` tag (running / recent / ended).
    """
    db = await db_module.get_db()

    agents = agent.split(",") if agent else None
    models = model.split(",") if model else None
    projects = project.split(",") if project else None

    if range_key:
        from_ts, to_ts = resolve_range(range_key, from_date, to_date)
    else:
        from_ts, to_ts = from_date, to_date

    sessions, total = await fetch_sessions_page(
        db,
        page=page,
        limit=limit,
        agents=agents,
        models=models,
        projects=projects,
        from_ts=from_ts,
        to_ts=to_ts,
        sort=sort,
    )

    items = [asdict(s) for s in sessions]
    # Agent states come from the monitor loop's last pass; sessions whose agent
    # is currently running and that are the agent's latest get tagged "running".
    states = latest_states()
    newest: dict[str, str] = {}
    newest_ts: dict[str, str] = {}
    for item in items:
        a = item["agent"]
        if a not in newest_ts or item["last_ts"] > newest_ts[a]:
            newest_ts[a] = item["last_ts"]
            newest[a] = item["session_id"]
    for item in items:
        age = _age_seconds(item["last_ts"])
        agent_state = states.get(item["agent"], {}).get("state")
        if (
            age is not None
            and agent_state == "running"
            and newest.get(item["agent"]) == item["session_id"]
            and age < _RUNNING_MAX_AGE_SECONDS
        ):
            item["activity"] = "running"
        elif age is not None and age < _RECENT_WINDOW_SECONDS:
            item["activity"] = "recent"
        else:
            item["activity"] = "ended"

    return {
        "items": items,
        "total": total,
        "page": page,
    }
