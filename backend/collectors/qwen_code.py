"""Qwen Code token usage collector.

Reads session JSONL files under ``~/.qwen/projects/<project>/chats/*.jsonl``.
Each model response is persisted both as an assistant message carrying
``usageMetadata`` and as a ``system``/``ui_telemetry`` event
(``qwen-code.api_response``) with ``input_token_count`` etc.  We prefer the
telemetry event (it includes responses that never became an assistant
message); the assistant message is used as a fallback only for files that
never emit telemetry.

Token mapping: ``input_token_count`` / ``promptTokenCount`` includes cached
tokens (Gemini-style), so uncached input = total input − cached.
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


def _token_record(
    *,
    ts: str,
    model: str,
    session_id: str,
    cwd: str,
    input_total: int,
    output: int,
    cached: int,
    reasoning: int,
    metadata: dict,
) -> TokenRecord | None:
    uncached = max(input_total - cached, 0)
    if uncached == 0 and output == 0 and cached == 0:
        return None
    model = (model or "unknown").strip().lower()
    cost = calculate_cost(model, uncached, output, cached, 0)
    return TokenRecord(
        timestamp=ts,
        agent="qwen-code",
        model=model,
        session_id=session_id,
        project=project_from_cwd(cwd),
        input_tokens=uncached,
        output_tokens=output,
        cache_read_tokens=cached,
        cache_write_tokens=0,
        reasoning_tokens=reasoning,
        cost_usd=round(cost, 6),
        raw_data=json.dumps({"cwd": cwd, **metadata}, ensure_ascii=False),
    )


class QwenCodeCollector(BaseCollector):
    """Collect token usage from Qwen Code session JSONL files."""

    upsert_mode = True

    @property
    def name(self) -> str:
        return "qwen-code"

    async def collect(self) -> Sequence[TokenRecord]:
        state = self._load_state()
        root_env = os.environ.get("QWEN_HOME")
        home = Path(root_env) if root_env else Path.home() / ".qwen"
        projects_dir = home / "projects"
        if not projects_dir.exists():
            logger.debug("Qwen Code: projects dir not found at %s", projects_dir)
            return []

        files = list(projects_dir.rglob("*.jsonl"))
        positions = {
            str(k): v for k, v in (state.get("file_positions") or {}).items()
            if isinstance(v, int)
        }
        telemetry_files: set[str] = set(state.get("telemetry_files") or [])

        def parse_line(fpath: Path, data: dict) -> TokenRecord | None:
            key = str(fpath.relative_to(projects_dir))
            ts = iso_z(data.get("timestamp"))
            session_id = str(data.get("sessionId") or fpath.stem)
            cwd = str(data.get("cwd") or "")

            if data.get("type") == "system" and data.get("subtype") == "ui_telemetry":
                event = (data.get("systemPayload") or {}).get("uiEvent") or {}
                if "input_token_count" not in event:
                    return None
                telemetry_files.add(key)
                cached = int(event.get("cached_content_token_count") or 0)
                return _token_record(
                    ts=ts,
                    model=str(event.get("model") or "unknown"),
                    session_id=session_id,
                    cwd=cwd,
                    input_total=int(event.get("input_token_count") or 0),
                    output=int(event.get("output_token_count") or 0),
                    cached=cached,
                    reasoning=int(event.get("thoughts_token_count") or 0),
                    metadata={
                        "uuid": data.get("uuid", ""),
                        "response_id": event.get("response_id", ""),
                        "prompt_id": event.get("prompt_id", ""),
                        "model": event.get("model", ""),
                    },
                )

            # Fallback for older Qwen Code builds without api_response telemetry.
            usage = data.get("usageMetadata")
            if data.get("type") == "assistant" and isinstance(usage, dict):
                if key in telemetry_files:
                    return None
                usage = usage or {}
                return _token_record(
                    ts=ts,
                    model=str(data.get("model") or "unknown"),
                    session_id=session_id,
                    cwd=cwd,
                    input_total=int(
                        usage.get("promptTokenCount") or usage.get("input_token_count") or 0
                    ),
                    output=int(
                        usage.get("candidatesTokenCount") or usage.get("output_token_count") or 0
                    ),
                    cached=int(
                        usage.get("cachedContentTokenCount")
                        or usage.get("cached_content_token_count")
                        or 0
                    ),
                    reasoning=int(
                        usage.get("thoughtsTokenCount") or usage.get("thoughts_token_count") or 0
                    ),
                    metadata={"uuid": data.get("uuid", ""), "cwd": cwd},
                )
            return None

        records, new_positions = await asyncio.to_thread(
            scan_jsonl_incremental,
            files,
            positions,
            key_fn=lambda p: str(p.relative_to(projects_dir)),
            parse_line=parse_line,
            prefilter=lambda line: (
                "token_count" in line or "usageMetadata" in line
            ),
        )
        self._save_state(
            {
                "file_positions": new_positions,
                "telemetry_files": sorted(telemetry_files),
            }
        )
        logger.info("Qwen Code: collected %d new records", len(records))
        return records
