"""百度搭子 (DuMate) token usage collector.

DuMate (Baidu Qianfan desktop app) embeds an OpenCode runtime whose SQLite
database uses the same ``message`` table schema as OpenCode.  Install data
lives under ``%APPDATA%/qianfan-desktop-app/qianfan_desk_xdg/<install-id>/
data/opencode/opencode.db`` (``DUMATE_HOME`` overrides the root).

Only the ``QianfanPersonalQuota`` provider is counted (imported Claude /
OpenCode history must not be double counted).  DuMate's OpenAI-compatible
adapter includes reasoning tokens inside ``tokens.output``; we subtract
``tokens.reasoning`` once so ``output_tokens`` and ``reasoning_tokens`` are
disjoint, matching the rest of the app.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import sqlite3
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path

from backend.collectors.base import BaseCollector
from backend.collectors.sqlite_utils import copy_sqlite_with_wal, remove_sqlite_temp
from backend.db.models import TokenRecord
from backend.pricing.model_pricing import calculate_cost

logger = logging.getLogger(__name__)

_PROVIDER = "qianfanpersonalquota"


def _db_candidates() -> list[Path]:
    env = os.environ.get("DUMATE_HOME") or os.environ.get("DUMATE_DATA_DIR")
    roots: list[Path] = []
    if env:
        roots.append(Path(env))
    else:
        appdata = os.environ.get("APPDATA")
        if not appdata:
            return []
        roots.append(Path(appdata) / "qianfan-desktop-app" / "qianfan_desk_xdg")
    candidates: list[Path] = []
    for root in roots:
        candidates.extend([
            root / "opencode.db",
            root / "data" / "opencode" / "opencode.db",
        ])
        if root.exists():
            try:
                for entry in root.iterdir():
                    if entry.is_dir():
                        candidates.append(
                            entry / "data" / "opencode" / "opencode.db"
                        )
            except OSError:
                pass
    seen: set[str] = set()
    out: list[Path] = []
    for path in sorted(candidates):
        try:
            if path.is_file():
                key = str(path.resolve())
                if key not in seen:
                    seen.add(key)
                    out.append(path)
        except OSError:
            continue
    return out


def _fmt_ms(ms: float) -> str:
    dt = datetime.fromtimestamp(ms / 1000.0, tz=UTC)
    return dt.strftime("%Y-%m-%dT%H:%M:%S.") + f"{dt.microsecond // 1000:03d}Z"


def _extract(db_path: Path, last_ms: int, agent_name: str) -> tuple[list[TokenRecord], int]:
    tmp = copy_sqlite_with_wal(db_path)
    if tmp is None:
        return [], last_ms
    records: list[TokenRecord] = []
    max_ms = last_ms
    try:
        conn = sqlite3.connect(tmp)
        conn.row_factory = sqlite3.Row
        try:
            rows = conn.execute(
                """
                SELECT id, session_id, time_created, data
                FROM message
                WHERE data LIKE '%"role":"assistant"%'
                  AND data LIKE '%"tokens"%'
                  AND time_created > ?
                ORDER BY time_created ASC
                """,
                (last_ms,),
            ).fetchall()
        except sqlite3.Error as e:
            logger.debug("DuMate: query failed on %s: %s", db_path, e)
            rows = []
        finally:
            conn.close()
    finally:
        remove_sqlite_temp(tmp)

    for row in rows:
        try:
            data = json.loads(row["data"])
        except (TypeError, json.JSONDecodeError):
            continue
        if not isinstance(data, dict) or data.get("role") != "assistant":
            continue
        model_info = data.get("model") if isinstance(data.get("model"), dict) else {}
        provider = str(data.get("providerID") or model_info.get("providerID") or "")
        if provider.lower() != _PROVIDER:
            continue
        tokens = data.get("tokens")
        if not isinstance(tokens, dict):
            continue
        cache = tokens.get("cache") if isinstance(tokens.get("cache"), dict) else {}
        input_tokens = int(tokens.get("input") or 0)
        output_raw = int(tokens.get("output") or 0)
        reasoning = int(tokens.get("reasoning") or 0)
        output_tokens = max(output_raw - reasoning, 0)
        cache_read = int(cache.get("read") or 0)
        cache_write = int(cache.get("write") or 0)
        if (
            input_tokens == 0
            and output_tokens == 0
            and reasoning == 0
            and cache_read == 0
            and cache_write == 0
        ):
            continue
        model_id = data.get("modelID") or model_info.get("modelID") or "unknown"
        model = f"{provider}/{model_id}" if provider and model_id != "unknown" else str(model_id)
        model = model.lower()
        time_data = data.get("time") if isinstance(data.get("time"), dict) else {}
        created_ms = time_data.get("created") or row["time_created"]
        try:
            ts = _fmt_ms(float(created_ms))
        except (TypeError, ValueError):
            continue
        cost = calculate_cost(model, input_tokens, output_tokens, cache_read, cache_write)
        raw = json.dumps(
            {
                "session_id": row["session_id"],
                "message_id": row["id"],
                "provider_id": provider,
                "model_id": model_id,
                "reasoning_tokens": reasoning,
                "db": str(db_path),
            },
            ensure_ascii=False,
        )
        records.append(
            TokenRecord(
                timestamp=ts,
                agent=agent_name,
                model=model,
                session_id=row["session_id"] or "",
                input_tokens=input_tokens,
                output_tokens=output_tokens,
                cache_read_tokens=cache_read,
                cache_write_tokens=cache_write,
                reasoning_tokens=reasoning,
                cost_usd=round(cost, 6),
                raw_data=raw,
            )
        )
        if created_ms and created_ms > max_ms:
            max_ms = int(created_ms)
    return records, max_ms


class DuMateCollector(BaseCollector):
    """Collect token usage from DuMate's embedded OpenCode databases."""

    upsert_mode = True

    @property
    def name(self) -> str:
        return "dumate"

    async def collect(self) -> Sequence[TokenRecord]:
        state = self._load_state()
        cursors = state.get("db_last_ms") or {}
        if not isinstance(cursors, dict):
            cursors = {}
        records: list[TokenRecord] = []
        new_cursors: dict[str, int] = {}
        for db in _db_candidates():
            key = str(db)
            last_ms = cursors.get(key, 0)
            if not isinstance(last_ms, int):
                last_ms = 0
            part, new_ms = await asyncio.to_thread(_extract, db, last_ms, self.name)
            records.extend(part)
            new_cursors[key] = new_ms
        self._save_state({"db_last_ms": new_cursors})
        logger.info("DuMate: collected %d new records", len(records))
        return records
