from __future__ import annotations

from dataclasses import asdict

from fastapi import APIRouter, Query

from backend.api.range_utils import resolve_range
from backend.db import database as db_module
from backend.db.models import fetch_usage_page

router = APIRouter(tags=["usage"])


@router.get("/usage")
async def get_usage(
    page: int = Query(1, ge=1),
    limit: int = Query(50, ge=1, le=500),
    agent: str | None = Query(None),
    model: str | None = Query(None),
    project: str | None = Query(None),
    session_id: str | None = Query(None),
    range_key: str | None = Query(None, alias="range"),
    from_date: str | None = Query(None, alias="from"),
    to_date: str | None = Query(None, alias="to"),
    q: str | None = Query(None, max_length=120, description="搜索 Agent / 模型 / 项目 / 会话 ID"),
):
    db = await db_module.get_db()

    agents = agent.split(",") if agent else None
    models = model.split(",") if model else None
    projects = project.split(",") if project else None

    # Use centralized range resolution when range_key is provided
    if range_key:
        from_ts, to_ts = resolve_range(range_key, from_date, to_date)
    else:
        from_ts, to_ts = from_date, to_date

    records, total = await fetch_usage_page(
        db,
        page=page,
        limit=limit,
        agents=agents,
        models=models,
        projects=projects,
        session_id=session_id,
        from_ts=from_ts,
        to_ts=to_ts,
        q=q,
    )

    return {
        "items": [asdict(r) for r in records],
        "total": total,
        "page": page,
    }
