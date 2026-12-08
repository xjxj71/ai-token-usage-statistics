"""Agent session-activity status endpoint (desktop widget)."""

from __future__ import annotations

from datetime import UTC, datetime

from fastapi import APIRouter

router = APIRouter(tags=["agent-status"])


@router.get("/agent-status")
async def get_agent_status():
    from backend.monitor.agent_status import compute_status

    statuses = await compute_status()
    return {
        "generated_at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "agents": [s.to_dict() for s in statuses],
    }
