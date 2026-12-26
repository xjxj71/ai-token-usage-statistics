"""GitHub Copilot CLI token usage collector.

Reads ``~/.copilot/session-state/<session-id>/events.jsonl`` (and the legacy
``history-session-state`` root) written by GitHub Copilot CLI.  Newer CLIs
append one ``session.usage_record`` per model call; older ones aggregate at
``session.shutdown`` under ``data.modelMetrics``.  When a session has any
usage_record events the shutdown snapshot is skipped to avoid double
counting.

Copilot's ``inputTokens`` includes cached tokens, so uncached input is
``inputTokens - cacheReadTokens - cacheWriteTokens``.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
from collections.abc import Sequence
from pathlib import Path

from backend.collectors.base import BaseCollector
from backend.collectors.file_scan import iso_z, scan_jsonl_incremental
from backend.db.models import TokenRecord, project_from_cwd
from backend.pricing.model_pricing import calculate_cost

logger = logging.getLogger(__name__)


def _normalize_model(model: str) -> str:
    model = (model or "").strip().lower()
    for suffix in ("-1m-internal", "-1m"):
        if model.endswith(suffix):
            return model[: -len(suffix)]
    return model


def _build_record(
    *,
    ts: str,
    model: str,
    session_id: str,
    cwd: str,
    usage: dict,
    metadata: dict,
) -> TokenRecord | None:
    model = _normalize_model(model)
    if not model:
        return None
    input_total = int(usage.get("inputTokens") or 0)
    output = int(usage.get("outputTokens") or 0)
    cache_read = int(usage.get("cacheReadTokens") or 0)
    cache_write = int(usage.get("cacheWriteTokens") or 0)
    reasoning = int(usage.get("reasoningTokens") or 0)
    uncached = max(input_total - cache_read - cache_write, 0)
    if uncached == 0 and output == 0 and cache_read == 0 and cache_write == 0:
        return None
    if not ts:
        return None
    cost = calculate_cost(model, uncached, output, cache_read, cache_write)
    return TokenRecord(
        timestamp=ts,
        agent="github-copilot",
        model=model,
        session_id=session_id,
        project=project_from_cwd(cwd),
        input_tokens=uncached,
        output_tokens=output,
        cache_read_tokens=cache_read,
        cache_write_tokens=cache_write,
        reasoning_tokens=reasoning,
        cost_usd=round(cost, 6),
        raw_data=json.dumps({"cwd": cwd, **metadata}, ensure_ascii=False),
    )


class CopilotCollector(BaseCollector):
    """Collect token usage from GitHub Copilot CLI session events."""

    upsert_mode = True

    @property
    def name(self) -> str:
        return "github-copilot"

    @staticmethod
    def _root() -> Path:
        env = os.environ.get("COPILOT_HOME")
        return Path(env) if env else Path.home() / ".copilot"

    async def collect(self) -> Sequence[TokenRecord]:
        state = self._load_state()
        root = self._root()
        files: list[Path] = []
        for sub in ("session-state", "history-session-state"):
            base = root / sub
            if base.exists():
                files.extend(base.glob("*/events.jsonl"))
        if not files:
            logger.debug("GitHub Copilot: no session-state events under %s", root)
            return []

        positions = {
            str(k): v for k, v in (state.get("file_positions") or {}).items()
            if isinstance(v, int)
        }
        session_cwd: dict[str, str] = {
            str(k): str(v) for k, v in (state.get("session_cwd") or {}).items()
        }
        usage_record_sessions: set[str] = set(state.get("usage_record_sessions") or [])

        def key_of(fpath: Path) -> str:
            return str(fpath.relative_to(root))

        def parse_line(fpath: Path, data: dict) -> TokenRecord | list[TokenRecord] | None:
            session_id = fpath.parent.name
            event_type = data.get("type")
            payload = data.get("data")
            if not isinstance(payload, dict):
                return None
            ts = iso_z(data.get("timestamp"))

            if event_type == "session.start":
                cwd = (
                    payload.get("cwd")
                    or payload.get("workingDirectory")
                    or payload.get("workspace")
                    or ""
                )
                if isinstance(cwd, str) and cwd:
                    session_cwd[session_id] = cwd
                return None

            if event_type == "session.usage_record":
                usage = payload.get("usage")
                if not isinstance(usage, dict):
                    return None
                record = _build_record(
                    ts=ts,
                    model=str(usage.get("model") or ""),
                    session_id=session_id,
                    cwd=session_cwd.get(session_id, ""),
                    usage=usage,
                    metadata={
                        "event_id": data.get("id", ""),
                        "api_call_id": usage.get("apiCallId", ""),
                        "service_request_id": usage.get("serviceRequestId", ""),
                        "source": "usage_record",
                    },
                )
                if record is not None:
                    usage_record_sessions.add(session_id)
                return record

            if event_type == "session.shutdown":
                if session_id in usage_record_sessions:
                    return None
                model_metrics = payload.get("modelMetrics")
                if not isinstance(model_metrics, dict):
                    return None
                out: list[TokenRecord] = []
                for logged_model, metrics in model_metrics.items():
                    if not isinstance(metrics, dict):
                        continue
                    usage = metrics.get("usage")
                    if not isinstance(usage, dict):
                        continue
                    requests = metrics.get("requests")
                    count = (
                        int(requests.get("count") or 0)
                        if isinstance(requests, dict)
                        else 0
                    )
                    record = _build_record(
                        ts=ts,
                        model=str(logged_model),
                        session_id=session_id,
                        cwd=session_cwd.get(session_id, ""),
                        usage=usage,
                        metadata={
                            "event_id": data.get("id", ""),
                            "requests": count,
                            "total_nano_aiu": metrics.get("totalNanoAiu"),
                            "source": "shutdown",
                        },
                    )
                    if record is not None:
                        out.append(record)
                return out
            return None

        records, new_positions = await asyncio.to_thread(
            scan_jsonl_incremental,
            files,
            positions,
            key_fn=key_of,
            parse_line=parse_line,
            prefilter=lambda line: (
                "session.usage_record" in line
                or "session.shutdown" in line
                or "session.start" in line
            ),
        )
        self._save_state(
            {
                "file_positions": new_positions,
                "session_cwd": session_cwd,
                "usage_record_sessions": sorted(usage_record_sessions),
            }
        )
        logger.info("GitHub Copilot: collected %d new records", len(records))
        return records
