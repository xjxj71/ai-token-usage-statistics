from __future__ import annotations

import asyncio
import logging
from collections.abc import Sequence

from backend.collectors import health
from backend.collectors.aider import AiderCollector
from backend.collectors.base import BaseCollector
from backend.collectors.claude_code import ClaudeCodeCollector
from backend.collectors.cline import ClineCollector
from backend.collectors.codex import CodexCollector
from backend.collectors.continue_agent import ContinueCollector
from backend.collectors.copilot import CopilotCollector
from backend.collectors.cursor import CursorCollector
from backend.collectors.doubao import DoubaoCollector
from backend.collectors.dumate import DuMateCollector
from backend.collectors.gemini_cli import GeminiCliCollector
from backend.collectors.hanako import HanakoCollector
from backend.collectors.hermes import HermesCollector
from backend.collectors.hermes_win import HermesWindowsCollector
from backend.collectors.kilo_code import KiloCodeCollector
from backend.collectors.mimo_code import MimoCodeCollector
from backend.collectors.open_code import OpenCodeCollector
from backend.collectors.openclaude import OpenClaudeCollector
from backend.collectors.openclaw import OpenClawCollector
from backend.collectors.qoder import QoderCollector
from backend.collectors.qoder_cn import QoderCnCollector
from backend.collectors.qwen_code import QwenCodeCollector
from backend.collectors.roo_code import RooCodeCollector
from backend.collectors.trae import TraeCollector
from backend.collectors.windsurf import WindsurfCollector
from backend.collectors.workbuddy import WorkBuddyCollector
from backend.collectors.zcode import ZcodeCollector
from backend.config import settings
from backend.db.database import get_db
from backend.db.models import TokenRecord, insert_records, upsert_records


def _notify_sse(total_new: int) -> None:
    """Notify SSE listeners that new records are available."""
    if total_new <= 0:
        return
    _notify_sse_event({"type": "new_records"})


def _notify_sse_event(payload: dict) -> None:
    """Fan out one typed SSE event; the stream module may not be imported in tests."""
    try:
        from backend.api.stream import notify_event
        notify_event(payload)
    except Exception:
        logger.debug("SSE notification failed (stream module may not be loaded)", exc_info=True)

logger = logging.getLogger(__name__)

COLLECTORS: list[BaseCollector] = [
    ClaudeCodeCollector(),
    HanakoCollector(),
    HermesCollector(),
    HermesWindowsCollector(),
    OpenClawCollector(),
    OpenClaudeCollector(),
    MimoCodeCollector(),
    OpenCodeCollector(),
    ZcodeCollector(),
    CodexCollector(),
    QoderCollector(),
    QwenCodeCollector(),
    GeminiCliCollector(),
    CopilotCollector(),
    ClineCollector(),
    RooCodeCollector(),
    KiloCodeCollector(),
    ContinueCollector(),
    AiderCollector(),
    CursorCollector(),
    WindsurfCollector(),
    TraeCollector(),
    QoderCnCollector(),
    WorkBuddyCollector(),
    DoubaoCollector(),
    DuMateCollector(),
]

_task: asyncio.Task | None = None


def is_polling_active() -> bool:
    """Check if the background polling loop is running."""
    return _task is not None


async def run_collection_cycle() -> int:
    """Run every collector once; return the number of rows actually changed.

    The count comes from ``db.total_changes`` deltas, not ``len(records)``:
    collectors may re-emit rows that are already stored identically (Hermes
    hour rows, dedup'd inserts), and those must not trigger SSE ``new_records``
    — a browser tab left open for days would refetch the whole dashboard on
    every 5s poll for nothing.

    Every collector's outcome is also fed to the health module; a collector
    entering or leaving the error state is pushed to SSE clients as
    ``collector_status`` so the data-source panel updates without polling.
    """
    db = await get_db()
    total_new = 0
    failing_before = health.failing_names()

    for collector in COLLECTORS:
        try:
            records: Sequence[TokenRecord] = await collector.collect()
            changed = 0
            if records:
                before = db.total_changes
                if collector.upsert_mode:
                    await upsert_records(db, records)
                else:
                    await insert_records(db, records)
                changed = db.total_changes - before
                total_new += changed
                logger.info(
                    "Collected %d records from %s (%d rows changed)",
                    len(records), collector.name, changed,
                )
            health.record_success(collector.name, len(records), changed)
        except Exception as exc:
            logger.exception("Collector %s failed", collector.name)
            health.record_failure(collector.name, exc)

    health.record_cycle()
    failing_after = health.failing_names()
    if failing_after != failing_before:
        _notify_sse_event({"type": "collector_status", "errors": sorted(failing_after)})
    return total_new


async def _poll_loop() -> None:
    while True:
        try:
            total_new = await run_collection_cycle()
            _notify_sse(total_new)
        except Exception:
            logger.exception("Collection cycle error")
        await asyncio.sleep(settings.poll_interval_seconds)


def start_polling() -> bool:
    """Start the background polling loop.

    Returns True if the loop was started; False if it was already running.
    """
    global _task
    if _task is not None:
        logger.warning("start_polling() called while polling is already active; ignoring duplicate start")
        return False
    _task = asyncio.get_running_loop().create_task(_poll_loop())
    return True


def stop_polling() -> None:
    global _task
    if _task is None:
        return
    _task.cancel()
    _task = None
