"""Aider token usage collector.

Aider does not persist token usage by default — its console report is only
printed to the terminal.  To make usage collectable Aider supports
``--analytics-log <file>`` (each JSONL event includes ``event``,
``properties`` and ``time``; ``message_send`` carries ``main_model``,
``prompt_tokens``, ``completion_tokens`` and ``cost``).

This collector reads that analytics JSONL file from ``AIDER_ANALYTICS_LOG``
or the conventional ``~/.aider/analytics.jsonl``.  Without the flag/env var
there is nothing on disk to read.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path

from backend.collectors.base import BaseCollector
from backend.collectors.file_scan import scan_jsonl_incremental
from backend.db.models import TokenRecord
from backend.pricing.model_pricing import calculate_cost

logger = logging.getLogger(__name__)


def _log_paths() -> list[Path]:
    paths: list[Path] = []
    env = os.environ.get("AIDER_ANALYTICS_LOG")
    if env:
        for piece in env.split(os.pathsep):
            if piece.strip():
                paths.append(Path(piece.strip()))
    base = Path.home() / ".aider"
    paths.extend([base / "analytics.jsonl", base / "analytics.log"])
    seen: set[str] = set()
    out: list[Path] = []
    for p in paths:
        key = str(p)
        if key not in seen:
            seen.add(key)
            out.append(p)
    return out


class AiderCollector(BaseCollector):
    """Collect token usage from Aider's optional analytics JSONL log."""

    @property
    def name(self) -> str:
        return "aider"

    async def collect(self) -> Sequence[TokenRecord]:
        state = self._load_state()
        positions = {
            str(k): v for k, v in (state.get("file_positions") or {}).items()
            if isinstance(v, int)
        }
        files = [p for p in _log_paths() if p.exists()]
        if not files:
            return []

        line_seq: dict[str, int] = {
            str(k): int(v) for k, v in (state.get("line_seq") or {}).items()
            if isinstance(v, int)
        }

        def parse_line(fpath: Path, data: dict) -> TokenRecord | None:
            if data.get("event") != "message_send":
                return None
            props = data.get("properties")
            if not isinstance(props, dict):
                return None
            prompt_tokens = int(props.get("prompt_tokens") or 0)
            completion_tokens = int(props.get("completion_tokens") or 0)
            if prompt_tokens == 0 and completion_tokens == 0:
                return None
            model = str(props.get("main_model") or "unknown").strip().lower()
            cost_val = props.get("cost")
            cost = (
                float(cost_val)
                if isinstance(cost_val, (int, float)) and cost_val > 0
                else calculate_cost(model, prompt_tokens, completion_tokens, 0, 0)
            )
            raw_time = data.get("time")
            if isinstance(raw_time, (int, float)) and not isinstance(raw_time, bool):
                dt = datetime.fromtimestamp(raw_time, tz=UTC)
                # Analytics timestamps are whole seconds; add a per-line
                # millisecond ordinal so multiple calls in one second do not
                # collide on the (timestamp, agent, session, model) index.
                key = str(fpath)
                seq = line_seq.get(key, 0)
                line_seq[key] = seq + 1
                ts = dt.strftime("%Y-%m-%dT%H:%M:%S.") + f"{seq % 1000:03d}Z"
            else:
                return None
            return TokenRecord(
                timestamp=ts,
                agent=self.name,
                model=model,
                session_id=fpath.stem,
                input_tokens=prompt_tokens,
                output_tokens=completion_tokens,
                cache_read_tokens=0,
                cache_write_tokens=0,
                cost_usd=round(cost, 6),
                raw_data=json.dumps(
                    {"log": str(fpath), "properties": props}, ensure_ascii=False
                ),
            )

        records, new_positions = await asyncio.to_thread(
            scan_jsonl_incremental,
            files,
            positions,
            key_fn=str,
            parse_line=parse_line,
            prefilter=lambda line: '"message_send"' in line,
        )
        self._save_state(
            {"file_positions": new_positions, "line_seq": line_seq}
        )
        logger.info("Aider: collected %d new records", len(records))
        return records
