"""Gemini CLI token usage collector.

Gemini CLI writes append-only session JSONL files under
``~/.gemini/tmp/<project-identifier>/chats/`` (subagents nested in a
``<parentSessionId>/`` subdirectory).  Each model response is a message
record of ``type: "gemini"`` carrying ``tokens``:
``{input, output, cached, thoughts?, tool?, total}`` where ``input`` is the
prompt total including cached tokens (Gemini ``promptTokenCount``).

Legacy pre-JSONL session files (``session-*.json``) are still read when no
migrated ``.jsonl`` twin exists.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
from collections.abc import Sequence
from pathlib import Path

from backend.collectors.base import BaseCollector
from backend.collectors.file_scan import iso_z, scan_json_snapshots, scan_jsonl_incremental
from backend.db.models import TokenRecord, project_from_cwd
from backend.pricing.model_pricing import calculate_cost

logger = logging.getLogger(__name__)


def _record_from_message(
    msg: dict,
    *,
    session_id: str,
    directories: list[str],
    ts_fallback: str = "",
) -> TokenRecord | None:
    tokens = msg.get("tokens")
    if not isinstance(tokens, dict):
        return None
    input_total = int(tokens.get("input") or 0)
    output = int(tokens.get("output") or 0)
    cached = int(tokens.get("cached") or 0)
    thoughts = int(tokens.get("thoughts") or 0)
    uncached = max(input_total - cached, 0)
    if uncached == 0 and output == 0 and cached == 0:
        return None
    model = str(msg.get("model") or "unknown").strip().lower()
    ts = iso_z(msg.get("timestamp") or ts_fallback)
    if not ts:
        return None
    cwd = directories[0] if directories else ""
    cost = calculate_cost(model, uncached, output, cached, 0)
    raw = {
        "cwd": cwd,
        "session_id": session_id,
        "model": model,
        "thoughts_tokens": thoughts,
        "tool_tokens": int(tokens.get("tool") or 0),
        "total_tokens": tokens.get("total"),
    }
    return TokenRecord(
        timestamp=ts,
        agent="gemini-cli",
        model=model,
        session_id=session_id,
        project=project_from_cwd(cwd),
        input_tokens=uncached,
        output_tokens=output,
        cache_read_tokens=cached,
        cache_write_tokens=0,
        reasoning_tokens=thoughts,
        cost_usd=round(cost, 6),
        raw_data=json.dumps(raw, ensure_ascii=False),
    )


def _records_from_messages(
    messages: list,
    *,
    session_id: str,
    directories: list[str],
    ts_fallback: str = "",
) -> list[TokenRecord]:
    out: list[TokenRecord] = []
    for msg in messages:
        if not isinstance(msg, dict):
            continue
        if msg.get("type") != "gemini":
            continue
        rec = _record_from_message(
            msg, session_id=session_id, directories=directories, ts_fallback=ts_fallback
        )
        if rec is not None:
            out.append(rec)
    return out


class GeminiCliCollector(BaseCollector):
    """Collect token usage from Gemini CLI chat JSONL files."""

    upsert_mode = True

    @property
    def name(self) -> str:
        return "gemini-cli"

    @staticmethod
    def _home() -> Path:
        env = os.environ.get("GEMINI_CLI_HOME")
        base = Path(env) if env else Path.home()
        return base / ".gemini"

    async def collect(self) -> Sequence[TokenRecord]:
        state = self._load_state()
        tmp_dir = self._home() / "tmp"
        if not tmp_dir.exists():
            logger.debug("Gemini CLI: tmp dir not found at %s", tmp_dir)
            return []

        all_files = [
            p for p in tmp_dir.rglob("*")
            if p.is_file() and "chats" in p.parts and p.suffix in (".jsonl", ".json")
        ]
        jsonl_files = [p for p in all_files if p.suffix == ".jsonl"]
        json_files = [
            p for p in all_files
            if p.suffix == ".json" and not p.with_suffix(".jsonl").exists()
        ]

        positions = {
            str(k): v for k, v in (state.get("file_positions") or {}).items()
            if isinstance(v, int)
        }
        signatures = state.get("legacy_sigs") or {}
        meta: dict[str, dict] = {
            str(k): v for k, v in (state.get("session_meta") or {}).items()
            if isinstance(v, dict)
        }

        def key_of(fpath: Path) -> str:
            return str(fpath.relative_to(tmp_dir))

        def parse_line(fpath: Path, data: dict) -> TokenRecord | None:
            key = key_of(fpath)
            info = meta.setdefault(key, {})

            patch_set = data.get("$set")
            if isinstance(patch_set, dict):
                for field in ("sessionId", "projectHash", "directories", "startTime"):
                    if field in patch_set:
                        info[field] = patch_set[field]
                return None
            if "$patch" in data:
                return None

            if "sessionId" in data and "projectHash" in data:
                for field in ("sessionId", "projectHash", "directories", "startTime"):
                    if field in data:
                        info[field] = data[field]
                return None

            if data.get("type") != "gemini" or not isinstance(data.get("tokens"), dict):
                return None
            session_id = str(
                info.get("sessionId") or data.get("sessionId") or fpath.stem
            )
            directories = info.get("directories") if isinstance(info.get("directories"), list) else []
            return _record_from_message(
                data,
                session_id=session_id,
                directories=[str(d) for d in directories if d],
                ts_fallback=str(info.get("startTime") or ""),
            )

        def parse_legacy_file(fpath: Path) -> list[TokenRecord]:
            data = json.loads(fpath.read_text(encoding="utf-8"))
            if isinstance(data, list):
                messages = data
                session_id = fpath.stem
                directories: list[str] = []
            elif isinstance(data, dict):
                messages = data.get("messages") or []
                session_id = str(data.get("sessionId") or fpath.stem)
                raw_dirs = data.get("directories")
                directories = [str(d) for d in raw_dirs if d] if isinstance(raw_dirs, list) else []
                key = key_of(fpath)
                meta[key] = {
                    "sessionId": session_id,
                    "projectHash": data.get("projectHash"),
                    "directories": directories,
                    "startTime": data.get("startTime"),
                }
            else:
                return []
            return _records_from_messages(
                messages,
                session_id=session_id,
                directories=directories,
                ts_fallback=str(data.get("startTime") or "") if isinstance(data, dict) else "",
            )

        records, new_positions = await asyncio.to_thread(
            scan_jsonl_incremental,
            jsonl_files,
            positions,
            key_fn=key_of,
            parse_line=parse_line,
            prefilter=lambda line: ('"tokens"' in line or '"sessionId"' in line or '"$set"' in line),
        )
        legacy_records, new_signatures = await asyncio.to_thread(
            scan_json_snapshots,
            json_files,
            signatures,
            key_fn=key_of,
            parse_file=parse_legacy_file,
        )
        records.extend(legacy_records)

        active_keys = {key_of(p) for p in all_files}
        meta = {k: v for k, v in meta.items() if k in active_keys}
        self._save_state(
            {
                "file_positions": new_positions,
                "legacy_sigs": new_signatures,
                "session_meta": meta,
            }
        )
        logger.info("Gemini CLI: collected %d new records", len(records))
        return records
