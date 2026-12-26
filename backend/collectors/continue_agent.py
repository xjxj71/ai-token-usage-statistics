"""Continue token usage collector.

Continue (VS Code / JetBrains extension and ``cn`` CLI) persists sessions in
``~/.continue/sessions/<sessionId>.json`` (``CONTINUE_GLOBAL_DIR`` override).
Each session file carries cumulative ``usage``:
``{promptTokens, completionTokens, totalCost, promptTokensDetails:
{cachedTokens, cacheWriteTokens}}``.

Because the counters are cumulative and rewritten in place, every poll diffs
them against the last seen snapshot for that session and writes only the
increment (at the session file's mtime).  A brand-new session emits its whole
usage once, stamped with ``dateCreated`` from ``sessions.json`` when present.
"""

from __future__ import annotations

import json
import logging
import os
from collections.abc import Sequence
from pathlib import Path

from backend.collectors.base import BaseCollector
from backend.collectors.file_scan import iso_ms_z, iso_z
from backend.db.models import TokenRecord, project_from_cwd
from backend.pricing.model_pricing import calculate_cost

logger = logging.getLogger(__name__)


def _session_model(data: dict) -> str:
    title = data.get("chatModelTitle") or data.get("model")
    if isinstance(title, str) and title.strip():
        return title.strip().lower()
    for item in reversed(data.get("history") or []):
        if not isinstance(item, dict):
            continue
        msg = item.get("message")
        if isinstance(msg, dict) and msg.get("role") == "assistant":
            model = msg.get("model") or msg.get("modelId")
            if isinstance(model, str) and model.strip():
                return model.strip().lower()
    return "unknown"


def _usage_vector(usage: dict) -> tuple[int, int, int, int, float]:
    prompt = int(usage.get("promptTokens") or 0)
    completion = int(usage.get("completionTokens") or 0)
    details = usage.get("promptTokensDetails") or {}
    if not isinstance(details, dict):
        details = {}
    cached = int(details.get("cachedTokens") or 0)
    cache_write = int(details.get("cacheWriteTokens") or 0)
    total_cost = float(usage.get("totalCost") or 0.0)
    return prompt, completion, cached, cache_write, total_cost


class ContinueCollector(BaseCollector):
    """Collect token usage from Continue session files."""

    upsert_mode = True

    @property
    def name(self) -> str:
        return "continue"

    @staticmethod
    def _sessions_dir() -> Path:
        env = os.environ.get("CONTINUE_GLOBAL_DIR")
        root = Path(env) if env else Path.home() / ".continue"
        return root / "sessions"

    async def collect(self) -> Sequence[TokenRecord]:
        state = self._load_state()
        sessions_dir = self._sessions_dir()
        if not sessions_dir.exists():
            logger.debug("Continue: sessions dir not found at %s", sessions_dir)
            return []

        old_sigs = state.get("file_sigs") or {}
        old_usage = state.get("usage") or {}
        if not isinstance(old_sigs, dict):
            old_sigs = {}
        if not isinstance(old_usage, dict):
            old_usage = {}

        date_created: dict[str, str] = {}
        sessions_json = sessions_dir / "sessions.json"
        try:
            meta = json.loads(sessions_json.read_text(encoding="utf-8"))
            if isinstance(meta, list):
                for item in meta:
                    if isinstance(item, dict) and item.get("sessionId"):
                        dc = item.get("dateCreated")
                        if dc is not None:
                            date_created[str(item["sessionId"])] = iso_z(dc)
        except (OSError, ValueError, json.JSONDecodeError):
            pass

        records: list[TokenRecord] = []
        new_sigs: dict[str, list] = {}
        new_usage: dict[str, list] = {}

        def key_of(fpath: Path) -> str:
            return fpath.name

        for fpath in sorted(sessions_dir.glob("*.json")):
            if fpath.name == "sessions.json":
                continue
            key = key_of(fpath)
            try:
                st = fpath.stat()
            except OSError:
                continue
            sig = [st.st_mtime_ns, st.st_size]
            prev_vec = old_usage.get(key)
            if old_sigs.get(key) == sig:
                new_sigs[key] = sig
                if isinstance(prev_vec, list):
                    new_usage[key] = prev_vec
                continue

            try:
                data = json.loads(fpath.read_text(encoding="utf-8"))
            except (OSError, ValueError, json.JSONDecodeError) as e:
                logger.debug("Continue: unreadable session %s: %s", fpath, e)
                if key in old_sigs:
                    new_sigs[key] = old_sigs[key]
                if isinstance(prev_vec, list):
                    new_usage[key] = prev_vec
                continue

            if not isinstance(data, dict):
                continue
            session_id = str(data.get("sessionId") or fpath.stem)
            usage = data.get("usage")
            new_sigs[key] = sig
            if not isinstance(usage, dict):
                continue
            cur = _usage_vector(usage)
            new_usage[key] = list(cur)
            if prev_vec is None or len(prev_vec) != 5:
                prev = (0, 0, 0, 0, 0.0)
            else:
                prev = (
                    int(prev_vec[0]), int(prev_vec[1]), int(prev_vec[2]),
                    int(prev_vec[3]), float(prev_vec[4]),
                )

            cur_uncached = max(cur[0] - cur[2] - cur[3], 0)
            prev_uncached = max(prev[0] - prev[2] - prev[3], 0)
            delta_in = max(cur_uncached - prev_uncached, 0)
            delta_out = max(cur[1] - prev[1], 0)
            delta_cached = max(cur[2] - prev[2], 0)
            delta_cw = max(cur[3] - prev[3], 0)
            delta_cost = max(cur[4] - prev[4], 0.0)
            if delta_in == 0 and delta_out == 0 and delta_cached == 0 and delta_cw == 0:
                continue

            model = _session_model(data)
            cost = calculate_cost(model, delta_in, delta_out, delta_cached, delta_cw)
            if cost == 0 and delta_cost > 0:
                cost = delta_cost

            initial = prev == (0, 0, 0, 0, 0.0)
            ts = (
                date_created.get(session_id)
                or iso_ms_z(st.st_mtime_ns / 1_000_000)
            ) if initial else iso_ms_z(st.st_mtime_ns / 1_000_000)
            cwd = str(data.get("workspaceDirectory") or "")
            raw = {
                "cwd": cwd,
                "session_id": session_id,
                "title": data.get("title"),
                "cumulative": {
                    "promptTokens": cur[0],
                    "completionTokens": cur[1],
                    "cachedTokens": cur[2],
                    "cacheWriteTokens": cur[3],
                    "totalCost": cur[4],
                },
            }
            records.append(
                TokenRecord(
                    timestamp=ts,
                    agent=self.name,
                    model=model,
                    session_id=session_id,
                    project=project_from_cwd(cwd),
                    input_tokens=delta_in,
                    output_tokens=delta_out,
                    cache_read_tokens=delta_cached,
                    cache_write_tokens=delta_cw,
                    cost_usd=round(cost, 6),
                    raw_data=json.dumps(raw, ensure_ascii=False),
                )
            )

        self._save_state({"file_sigs": new_sigs, "usage": new_usage})
        logger.info("Continue: collected %d new records", len(records))
        return records
