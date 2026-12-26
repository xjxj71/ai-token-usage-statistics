"""Shared task-history collector for Cline-family VS Code extensions.

Cline, Roo Code and legacy Kilo Code persist each task as
``tasks/<taskId>/ui_messages.json`` (a JSON array of ClineMessage records).
Successful model calls are ``say: "api_req_started"`` messages whose ``text``
is a JSON string carrying ``tokensIn`` / ``tokensOut`` / ``cacheWrites`` /
``cacheReads`` / ``cost``; ``deleted_api_reqs`` and ``subagent_usage`` carry
the same shape and are included too.

Snapshots are re-parsed only when a task's ui_messages/task_metadata/history
files change; records are upserted by
``(timestamp, agent, session_id, model)`` so re-reading a rewritten array is
idempotent while an incomplete request row later gaining its final tokens is
updated in place.
"""

from __future__ import annotations

import json
import logging
import os
import sys
from collections.abc import Iterable
from pathlib import Path

from backend.collectors.base import BaseCollector
from backend.collectors.file_scan import iso_ms_z, iso_z
from backend.db.models import TokenRecord, project_from_cwd
from backend.pricing.model_pricing import calculate_cost

logger = logging.getLogger(__name__)

_USAGE_SAY_TYPES = {"api_req_started", "deleted_api_reqs", "subagent_usage"}


def vscode_global_storage_roots() -> list[Path]:
    """Common ``User/globalStorage`` directories across VS Code-family editors."""
    home = Path.home()
    app_names = ["Code", "Code - Insiders", "Cursor", "Windsurf", "VSCodium", "Trae", "Trae CN"]
    roots: list[Path] = []
    if sys.platform == "win32":
        appdata = Path(os.environ.get("APPDATA") or (home / "AppData" / "Roaming"))
        for name in app_names:
            roots.append(appdata / name / "User" / "globalStorage")
    elif sys.platform == "darwin":
        base = home / "Library" / "Application Support"
        for name in app_names:
            roots.append(base / name / "User" / "globalStorage")
    else:
        config = Path(os.environ.get("XDG_CONFIG_HOME") or (home / ".config"))
        for name in app_names:
            roots.append(config / name / "User" / "globalStorage")
        for variant in ("vscode-server", "cursor-server", "windsurf-server"):
            roots.append(home / f".{variant}" / "data" / "User" / "globalStorage")
    return roots


def discover_task_roots(
    extension_ids: Iterable[str], extra_dirs: Iterable[Path] = ()
) -> list[Path]:
    """Return existing storage roots (extension globalStorage dirs + extras)."""
    roots: list[Path] = []
    seen: set[str] = set()
    for gs in vscode_global_storage_roots():
        for ext in extension_ids:
            candidate = gs / ext
            key = str(candidate).lower() if sys.platform == "win32" else str(candidate)
            if candidate.exists() and key not in seen:
                seen.add(key)
                roots.append(candidate)
    for candidate in extra_dirs:
        key = str(candidate).lower() if sys.platform == "win32" else str(candidate)
        if candidate.exists() and key not in seen:
            seen.add(key)
            roots.append(candidate)
    return roots


def _read_json(path: Path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, json.JSONDecodeError):
        return None


def _task_context(root: Path, task_id: str, history_map: dict[str, dict]) -> dict:
    """Collect model usage timeline and workspace for a task."""
    model_usage: list[dict] = []
    workspace = ""
    fallback_model = ""
    task_dir = root / "tasks" / task_id

    meta = _read_json(task_dir / "task_metadata.json")
    if isinstance(meta, dict):
        raw_usage = meta.get("model_usage")
        if isinstance(raw_usage, list):
            for entry in raw_usage:
                if isinstance(entry, dict):
                    model_usage.append(entry)
        cwd = meta.get("cwd") or meta.get("workspace")
        if isinstance(cwd, str) and cwd:
            workspace = cwd

    hist = _read_json(task_dir / "history_item.json")
    if isinstance(hist, dict):
        workspace = (
            hist.get("workspace")
            or hist.get("cwdOnTaskInitialization")
            or workspace
        )
        fallback_model = str(hist.get("modelId") or hist.get("model") or fallback_model)

    item = history_map.get(task_id)
    if isinstance(item, dict):
        workspace = (
            item.get("workspace")
            or item.get("cwdOnTaskInitialization")
            or workspace
        )
        fallback_model = str(item.get("modelId") or item.get("model") or fallback_model)

    return {
        "model_usage": model_usage,
        "workspace": str(workspace or ""),
        "fallback_model": fallback_model,
    }


def _load_history_map(root: Path) -> dict[str, dict]:
    result: dict[str, dict] = {}
    candidates: list[Path] = [root / "state" / "taskHistory.json"]
    index = _read_json(root / "tasks" / "_index.json")
    if isinstance(index, dict) and isinstance(index.get("entries"), list):
        for item in index["entries"]:
            if isinstance(item, dict) and item.get("id"):
                result[str(item["id"])] = item
    data = _read_json(candidates[0]) if candidates else None
    if isinstance(data, list):
        for item in data:
            if isinstance(item, dict) and item.get("id"):
                result[str(item["id"])] = item
    return result


def _pick_model(ctx: dict, ts_ms: float | None) -> str:
    entries = []
    for entry in ctx.get("model_usage") or []:
        if not isinstance(entry, dict):
            continue
        m = entry.get("model_id") or entry.get("modelId") or entry.get("model")
        if not isinstance(m, str) or not m:
            continue
        ts = entry.get("ts")
        entries.append((float(ts) if isinstance(ts, (int, float)) else 0.0, m))
    if entries:
        entries.sort()
        if ts_ms is not None:
            before = [m for t, m in entries if t <= ts_ms]
            return before[-1] if before else entries[0][1]
        return entries[-1][1]
    fallback = ctx.get("fallback_model") or ""
    return str(fallback) if fallback else "unknown"


def _record_from_message(
    msg: dict,
    *,
    agent_name: str,
    task_id: str,
    ctx: dict,
) -> TokenRecord | None:
    if msg.get("type") != "say" or msg.get("say") not in _USAGE_SAY_TYPES:
        return None
    text = msg.get("text")
    payload = None
    if isinstance(text, str) and text.strip():
        try:
            payload = json.loads(text)
        except json.JSONDecodeError:
            return None
    elif isinstance(text, dict):
        payload = text
    if not isinstance(payload, dict):
        return None

    input_tokens = int(payload.get("tokensIn") or 0)
    output_tokens = int(payload.get("tokensOut") or 0)
    cache_read = int(payload.get("cacheReads") or 0)
    cache_write = int(payload.get("cacheWrites") or 0)
    if input_tokens == 0 and output_tokens == 0 and cache_read == 0 and cache_write == 0:
        return None

    raw_ts = msg.get("ts")
    ts = iso_z(raw_ts) if isinstance(raw_ts, str) else (
        iso_ms_z(raw_ts) if isinstance(raw_ts, (int, float)) else ""
    )
    if not ts:
        return None
    model = _pick_model(ctx, float(raw_ts) if isinstance(raw_ts, (int, float)) else None)
    model = model.strip().lower() or "unknown"
    cost = calculate_cost(model, input_tokens, output_tokens, cache_read, cache_write)
    reported_cost = payload.get("cost")
    if (
        cost == 0
        and model == "unknown"
        and isinstance(reported_cost, (int, float))
        and reported_cost > 0
    ):
        # Custom/unknown provider model: keep the extension's own reported cost.
        cost = float(reported_cost)

    cwd = ctx.get("workspace") or ""
    raw = {
        "cwd": cwd,
        "task_id": task_id,
        "say": msg.get("say"),
        "model": model,
        "cost_reported": payload.get("cost"),
    }
    return TokenRecord(
        timestamp=ts,
        agent=agent_name,
        model=model,
        session_id=task_id,
        project=project_from_cwd(cwd),
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        cache_read_tokens=cache_read,
        cache_write_tokens=cache_write,
        cost_usd=round(cost, 6),
        raw_data=json.dumps(raw, ensure_ascii=False),
    )


def scan_task_store(
    root: Path, agent_name: str, signatures: dict[str, list]
) -> tuple[list[TokenRecord], dict[str, list]]:
    """Scan one task store root.  Blocking — call via ``asyncio.to_thread``."""
    records: list[TokenRecord] = []
    new_sigs: dict[str, list] = {}
    tasks_dir = root / "tasks"
    if not tasks_dir.exists():
        return records, new_sigs

    history_map = _load_history_map(root)
    try:
        task_dirs = sorted(p for p in tasks_dir.iterdir() if p.is_dir())
    except OSError:
        return records, new_sigs

    for task_dir in task_dirs:
        task_id = task_dir.name
        ui_file = task_dir / "ui_messages.json"
        if not ui_file.exists():
            continue
        try:
            ui_stat = ui_file.stat()
        except OSError:
            continue
        sig: list = [ui_stat.st_mtime_ns, ui_stat.st_size]
        for dep in ("task_metadata.json", "history_item.json"):
            dep_file = task_dir / dep
            try:
                st = dep_file.stat()
                sig.extend([st.st_mtime_ns, st.st_size])
            except OSError:
                sig.extend([0, 0])

        key = f"{root}|{task_id}"
        if signatures.get(key) == sig:
            new_sigs[key] = sig
            continue

        messages = _read_json(ui_file)
        if not isinstance(messages, list):
            continue
        ctx = _task_context(root, task_id, history_map)
        for msg in messages:
            if not isinstance(msg, dict):
                continue
            rec = _record_from_message(
                msg, agent_name=agent_name, task_id=task_id, ctx=ctx
            )
            if rec is not None:
                records.append(rec)
        new_sigs[key] = sig

    return records, new_sigs


class ClineFamilyCollector(BaseCollector):
    """Base for Cline-family extension task stores."""

    upsert_mode = True
    agent_name: str = ""
    extension_ids: tuple[str, ...] = ()
    extra_dirs: tuple[Path, ...] = ()

    @property
    def name(self) -> str:
        return self.agent_name

    def _roots(self) -> list[Path]:
        return discover_task_roots(self.extension_ids, self.extra_dirs)

    async def collect(self) -> list[TokenRecord]:
        import asyncio

        state = self._load_state()
        signatures = state.get("file_sigs") or {}
        if not isinstance(signatures, dict):
            signatures = {}
        roots = self._roots()
        if not roots:
            return []
        all_records: list[TokenRecord] = []
        new_sigs: dict[str, list] = {}
        for root in roots:
            records, sigs = await asyncio.to_thread(
                scan_task_store, root, self.name, signatures
            )
            all_records.extend(records)
            new_sigs.update(sigs)
        self._save_state({"file_sigs": new_sigs})
        logger.info("%s: collected %d new records", self.name, len(all_records))
        return all_records
