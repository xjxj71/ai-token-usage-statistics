"""Trae / Trae CN token usage collector (best-effort local state DB).

Trae is a VS Code fork.  Its local chat history lives in
``User/workspaceStorage/<hash>/state.vscdb`` and
``User/globalStorage/state.vscdb`` (``memento/icube-ai-agent-storage`` key),
where assistant messages may carry
``tokenUsage: {"input": "...", "output": "..."}``.  Many Trae builds leave
these counters at zero or keep them cloud-side; zero/non-numeric values are
skipped.  The encrypted ``ModularData/ai-agent/database.db`` is not readable.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import sqlite3
import sys
from collections.abc import Iterable
from pathlib import Path

from backend.collectors.base import BaseCollector
from backend.collectors.file_scan import iso_z
from backend.collectors.sqlite_utils import copy_sqlite_with_wal, remove_sqlite_temp
from backend.db.models import TokenRecord, project_from_cwd
from backend.pricing.model_pricing import calculate_cost

logger = logging.getLogger(__name__)

_APP_NAMES = ("Trae", "Trae CN")


def _user_dirs() -> list[Path]:
    home = Path.home()
    dirs: list[Path] = []
    if sys.platform == "win32":
        base = Path(os.environ.get("APPDATA") or (home / "AppData" / "Roaming"))
        dirs.extend(base / name / "User" for name in _APP_NAMES)
    elif sys.platform == "darwin":
        base = home / "Library" / "Application Support"
        dirs.extend(base / name / "User" for name in _APP_NAMES)
    else:
        base = Path(os.environ.get("XDG_CONFIG_HOME") or (home / ".config"))
        dirs.extend(base / name / "User" for name in _APP_NAMES)
    return [d for d in dirs if d.exists()]


def _state_dbs() -> list[tuple[Path, Path | None]]:
    """(state.vscdb, workspace folder if known)."""
    out: list[tuple[Path, Path | None]] = []
    for user_dir in _user_dirs():
        global_db = user_dir / "globalStorage" / "state.vscdb"
        if global_db.exists():
            out.append((global_db, None))
        ws_root = user_dir / "workspaceStorage"
        if not ws_root.exists():
            continue
        try:
            ws_dirs = list(ws_root.iterdir())
        except OSError:
            continue
        for ws_dir in ws_dirs:
            db = ws_dir / "state.vscdb"
            if not db.exists():
                continue
            folder = None
            try:
                ws = json.loads((ws_dir / "workspace.json").read_text(encoding="utf-8"))
                raw = ws.get("folder") if isinstance(ws, dict) else None
                if isinstance(raw, str):
                    folder = raw.removeprefix("file://")
            except (OSError, ValueError, json.JSONDecodeError):
                pass
            out.append((db, Path(folder) if folder else None))
    return out


def _num(value: object) -> int:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return max(int(value), 0)
    if isinstance(value, str):
        try:
            return max(int(float(value.strip())), 0)
        except ValueError:
            return 0
    return 0


def _extract_records(data: object, *, agent_name: str, cwd: str) -> list[TokenRecord]:
    records: list[TokenRecord] = []
    if not isinstance(data, dict):
        return records
    sessions = data.get("list") if isinstance(data.get("list"), list) else []
    for session in sessions:
        if not isinstance(session, dict):
            continue
        session_id = str(session.get("sessionId") or "")
        if not session_id:
            continue
        for msg in session.get("messages") or []:
            if not isinstance(msg, dict) or msg.get("role") != "assistant":
                continue
            usage = msg.get("tokenUsage")
            if not isinstance(usage, dict):
                continue
            inp = _num(usage.get("input"))
            out = _num(usage.get("output"))
            if inp == 0 and out == 0:
                continue
            ts = iso_z(msg.get("timestamp") or msg.get("createdAt") or session.get("updatedAt"))
            if not ts:
                continue
            info = msg.get("modelInfo") if isinstance(msg.get("modelInfo"), dict) else {}
            model = str(
                info.get("model_name")
                or info.get("display_model_name")
                or info.get("config_name")
                or "unknown"
            ).strip().lower()
            raw = {
                "cwd": cwd,
                "session_id": session_id,
                "message_id": msg.get("agentMessageId") or msg.get("messageId"),
                "token_usage": usage,
            }
            cost = calculate_cost(model, inp, out, 0, 0)
            records.append(
                TokenRecord(
                    timestamp=ts,
                    agent=agent_name,
                    model=model,
                    session_id=session_id,
                    project=project_from_cwd(cwd),
                    input_tokens=inp,
                    output_tokens=out,
                    cache_read_tokens=0,
                    cache_write_tokens=0,
                    cost_usd=round(cost, 6),
                    raw_data=json.dumps(raw, ensure_ascii=False),
                )
            )
    return records


def _scan_db(db_path: Path, agent_name: str, workspace: Path | None) -> list[TokenRecord]:
    tmp = copy_sqlite_with_wal(db_path)
    if tmp is None:
        return []
    try:
        conn = sqlite3.connect(tmp)
        try:
            row = conn.execute(
                "SELECT value FROM ItemTable WHERE key='memento/icube-ai-agent-storage'"
            ).fetchone()
        except sqlite3.Error:
            row = None
        finally:
            conn.close()
    finally:
        remove_sqlite_temp(tmp)
    if not row:
        return []
    raw = row[0]
    text = raw.decode("utf-8", "replace") if isinstance(raw, bytes) else str(raw)
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        return []
    cwd = str(workspace) if workspace else ""
    return _extract_records(data, agent_name=agent_name, cwd=cwd)


def _sig(db_path: Path) -> list | None:
    try:
        st = db_path.stat()
        sig = [st.st_mtime_ns, st.st_size]
        for suffix in ("-wal", "-shm"):
            side = Path(str(db_path) + suffix)
            if side.exists():
                sst = side.stat()
                sig.extend([sst.st_mtime_ns, sst.st_size])
            else:
                sig.extend([0, 0])
        return sig
    except OSError:
        return None


class TraeCollector(BaseCollector):
    """Best-effort Trae token usage from local VS Code-fork state DBs."""

    upsert_mode = True

    @property
    def name(self) -> str:
        return "trae"

    async def collect(self) -> Iterable[TokenRecord]:
        state = self._load_state()
        old_sigs = state.get("db_sigs") or {}
        if not isinstance(old_sigs, dict):
            old_sigs = {}
        dbs = _state_dbs()
        if not dbs:
            return []
        records: list[TokenRecord] = []
        new_sigs: dict[str, list] = {}
        for db, workspace in dbs:
            sig = await asyncio.to_thread(_sig, db)
            if sig is None:
                continue
            key = str(db)
            new_sigs[key] = sig
            if old_sigs.get(key) == sig:
                continue
            part = await asyncio.to_thread(_scan_db, db, self.name, workspace)
            records.extend(part)
        self._save_state({"db_sigs": new_sigs})
        logger.info("Trae: collected %d new records", len(records))
        return records
