"""Shared reader for Cursor/Windsurf ``globalStorage/state.vscdb`` bubble rows.

Both editors keep chat responses in ``cursorDiskKV`` rows keyed
``bubbleId:<composerId>:<bubbleUuid>``; each assistant bubble JSON may carry
``tokenCount`` ({inputTokens, outputTokens, totalTokens}) or ``usage``
(snake/camel variants).  Cursor's current builds often leave these at zero,
but older builds and Windsurf populate them.  The database is copied with
its WAL before reading, and only re-parsed when the file signature changes.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import sqlite3
import sys
import urllib.parse
from collections.abc import Iterable
from pathlib import Path

from backend.collectors.base import BaseCollector
from backend.collectors.file_scan import iso_z
from backend.collectors.sqlite_utils import copy_sqlite_with_wal, remove_sqlite_temp
from backend.db.models import TokenRecord, project_from_cwd
from backend.pricing.model_pricing import calculate_cost

logger = logging.getLogger(__name__)


def _state_db_paths(app_names: Iterable[str], env_var: str) -> list[Path]:
    paths: list[Path] = []
    env = os.environ.get(env_var)
    if env:
        for piece in env.split(os.pathsep):
            if piece.strip():
                paths.append(Path(piece.strip()))
    home = Path.home()
    names = list(app_names)
    if sys.platform == "win32":
        appdata = Path(os.environ.get("APPDATA") or (home / "AppData" / "Roaming"))
        for name in names:
            paths.append(appdata / name / "User" / "globalStorage" / "state.vscdb")
    elif sys.platform == "darwin":
        base = home / "Library" / "Application Support"
        for name in names:
            paths.append(base / name / "User" / "globalStorage" / "state.vscdb")
    else:
        base = Path(os.environ.get("XDG_CONFIG_HOME") or (home / ".config"))
        for name in names:
            paths.append(base / name / "User" / "globalStorage" / "state.vscdb")
    seen: set[str] = set()
    out: list[Path] = []
    for p in paths:
        key = str(p).lower() if sys.platform == "win32" else str(p)
        if key not in seen and p.exists():
            seen.add(key)
            out.append(p)
    return out


def _db_signature(db_path: Path) -> list | None:
    try:
        st = db_path.stat()
        sig: list = [st.st_mtime_ns, st.st_size]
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


def _cwd_from_uri(uri: str) -> str:
    if not isinstance(uri, str) or not uri:
        return ""
    if uri.startswith("file://"):
        raw = urllib.parse.unquote(uri[len("file://"):])
        return raw
    raw = uri.replace("://", "/").replace("+", "-")
    return urllib.parse.unquote(raw)


def _workspace_map(db_path: Path) -> dict[str, str]:
    """composerId → workspace cwd from sibling ``workspaceStorage`` dirs."""
    user_dir = db_path.parent.parent
    ws_root = user_dir / "workspaceStorage"
    result: dict[str, str] = {}
    if not ws_root.exists():
        return result
    try:
        entries = list(ws_root.iterdir())
    except OSError:
        return result
    for ws_dir in entries:
        try:
            ws_json = json.loads((ws_dir / "workspace.json").read_text(encoding="utf-8"))
        except (OSError, ValueError, json.JSONDecodeError):
            continue
        folder = ws_json.get("folder") if isinstance(ws_json, dict) else None
        if not isinstance(folder, str) or not folder:
            continue
        ws_db = ws_dir / "state.vscdb"
        if not ws_db.exists():
            continue
        tmp = copy_sqlite_with_wal(ws_db)
        if tmp is None:
            continue
        try:
            conn = sqlite3.connect(tmp)
            try:
                rows = conn.execute(
                    "SELECT value FROM ItemTable WHERE key IN "
                    "('composer.composerData','composer.composerHeaders')"
                ).fetchall()
            finally:
                conn.close()
        except sqlite3.Error:
            rows = []
        finally:
            remove_sqlite_temp(tmp)
        cwd = _cwd_from_uri(folder)
        for (value,) in rows:
            try:
                parsed = json.loads(value.decode("utf-8") if isinstance(value, bytes) else value)
            except (ValueError, json.JSONDecodeError, TypeError):
                continue
            if not isinstance(parsed, dict):
                continue
            for composer in parsed.get("allComposers") or []:
                if isinstance(composer, dict) and isinstance(composer.get("composerId"), str):
                    result[composer["composerId"]] = cwd
    return result


def _first_int(mapping: dict, *keys: str) -> int | None:
    for key in keys:
        value = mapping.get(key)
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            return int(value)
    return None


def _extract_tokens(obj: dict) -> tuple[int, int] | None:
    for container in ("tokenCount", "usage"):
        data = obj.get(container)
        if not isinstance(data, dict):
            continue
        input_tokens = _first_int(data, "inputTokens", "input_tokens")
        output_tokens = _first_int(data, "outputTokens", "output_tokens")
        total_tokens = _first_int(data, "totalTokens", "total_tokens")
        if input_tokens is None and output_tokens is None and total_tokens is None:
            continue
        inp = input_tokens or 0
        out = output_tokens
        if not out and total_tokens:
            out = max(total_tokens - inp, 0)
        out = out or 0
        if inp == 0 and out == 0:
            continue
        return inp, out
    return None


def _extract_model(obj: dict) -> str:
    info = obj.get("modelInfo")
    candidates: list = [info.get("modelName") if isinstance(info, dict) else None]
    for key in (
        "model", "modelName", "modelId", "modelID", "model_id",
        "modelSlug", "selectedModel", "selectedChatModel",
    ):
        value = obj.get(key)
        if isinstance(value, str):
            candidates.append(value)
        elif isinstance(value, dict):
            candidates.append(value.get("modelName") or value.get("name"))
    for value in candidates:
        if isinstance(value, str) and value.strip():
            return value.strip().lower()
    return "unknown"


def _composer_id(key: str) -> str | None:
    rest = key[len("bubbleId:"):]
    idx = rest.find(":")
    if idx <= 0:
        return None
    candidate = rest[:idx]
    if any(ch in candidate for ch in ("\r", "\n", "\x00")):
        return None
    return candidate


def _scan_db(db_path: Path, agent_name: str) -> list[TokenRecord]:
    tmp = copy_sqlite_with_wal(db_path)
    if tmp is None:
        return []
    records: list[TokenRecord] = []
    try:
        conn = sqlite3.connect(tmp)
        try:
            tables = {r[0] for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            )}
            if "cursorDiskKV" not in tables:
                return []
            rows = conn.execute(
                "SELECT key, CAST(value AS TEXT) FROM cursorDiskKV "
                "WHERE key LIKE 'bubbleId:%' AND json_valid(value)"
            ).fetchall()
        finally:
            conn.close()
    except sqlite3.Error as e:
        logger.debug("%s: failed reading %s: %s", agent_name, db_path, e)
        return []
    finally:
        remove_sqlite_temp(tmp)

    workspace = _workspace_map(db_path)
    for key, raw in rows:
        composer_id = _composer_id(key)
        if not composer_id:
            continue
        try:
            obj = json.loads(raw.decode("utf-8") if isinstance(raw, bytes) else raw)
        except (ValueError, json.JSONDecodeError, TypeError):
            continue
        if not isinstance(obj, dict):
            continue
        tokens = _extract_tokens(obj)
        if tokens is None:
            continue
        inp, out = tokens
        ts = iso_z(obj.get("createdAt") or obj.get("timestamp"))
        if not ts:
            continue
        model = _extract_model(obj)
        cwd = workspace.get(composer_id, "")
        cost = calculate_cost(model, inp, out, 0, 0)
        bubble_id = key.split(":")[-1]
        raw_data = json.dumps(
            {"cwd": cwd, "composer_id": composer_id, "bubble_id": bubble_id, "model": model},
            ensure_ascii=False,
        )
        records.append(
            TokenRecord(
                timestamp=ts,
                agent=agent_name,
                model=model,
                session_id=composer_id,
                project=project_from_cwd(cwd),
                input_tokens=inp,
                output_tokens=out,
                cache_read_tokens=0,
                cache_write_tokens=0,
                cost_usd=round(cost, 6),
                raw_data=raw_data,
            )
        )
    return records


class BubbleStateCollector(BaseCollector):
    """Cursor/Windsurf state.vscdb bubble reader."""

    upsert_mode = True
    agent_name = ""
    app_names: tuple[str, ...] = ()
    env_var = ""

    @property
    def name(self) -> str:
        return self.agent_name

    async def collect(self) -> list[TokenRecord]:
        state = self._load_state()
        sigs = state.get("db_sigs") or {}
        if not isinstance(sigs, dict):
            sigs = {}
        dbs = _state_db_paths(self.app_names, self.env_var)
        if not dbs:
            return []
        records: list[TokenRecord] = []
        new_sigs: dict[str, list] = {}
        for db in dbs:
            sig = await asyncio.to_thread(_db_signature, db)
            if sig is None:
                continue
            key = str(db)
            new_sigs[key] = sig
            if sigs.get(key) == sig:
                continue
            part = await asyncio.to_thread(_scan_db, db, self.name)
            records.extend(part)
        self._save_state({"db_sigs": new_sigs})
        logger.info("%s: collected %d new records", self.name, len(records))
        return records
