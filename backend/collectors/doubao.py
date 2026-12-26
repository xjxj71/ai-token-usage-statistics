"""豆包桌面端 (Doubao desktop) Agent-mode usage collector (estimated).

Doubao desktop's work-task / Agent mode writes an append-only trajectory at
``%LOCALAPPDATA%\\Doubao\\User Data\\<profile>\\.doubao\\agent_mode\\workspace\\
.sessions\\<sessionId>\\agents\\<agent>\\system\\trajectory.jsonl`` (plus
``DoubaoWork``).  The trajectory has only ``user`` / ``assistant`` / ``tool``
messages — no timestamps and no token counters.  Doubao's exact per-call
input usage lives in Chromium IndexedDB LevelDB records
(``extra.ext.context_window_usage``) which needs a full LevelDB + Blink/V8
deserializer; this collector uses the trajectory-based estimate documented
by TokenTracker:

* input per assistant call = fixed overhead (system prompt ~4k + built-in
  skill catalog ~9.2k ≈ 13.2k tokens) + accumulated conversation tokens,
  capped at 232k;
* output = assistant text + tool-call names/arguments tokens;
* chars → tokens: CJK ≈ 1 token/char, other ≈ 1 token / 3.6 chars.

Records are marked ``estimated`` in ``raw_data``; output tokens are never
exact across any Doubao local store.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import sys
from collections.abc import Sequence
from pathlib import Path

from backend.collectors.base import BaseCollector
from backend.collectors.file_scan import iso_ms_z
from backend.db.models import TokenRecord
from backend.pricing.model_pricing import calculate_cost

logger = logging.getLogger(__name__)

_FIXED_OVERHEAD = 13200
_CONTEXT_LIMIT = 232000
_MODEL = "doubao-agent"


def _estimate_tokens(text: str) -> int:
    if not text:
        return 0
    cjk = 0
    other = 0
    for ch in text:
        code = ord(ch)
        if (
            0x4E00 <= code <= 0x9FFF
            or 0x3400 <= code <= 0x4DBF
            or 0x3000 <= code <= 0x303F
            or 0xFF00 <= code <= 0xFFEF
        ):
            cjk += 1
        else:
            other += 1
    return int(cjk + other / 3.6)


def _user_data_dirs() -> list[Path]:
    home = Path.home()
    dirs: list[Path] = []
    if sys.platform == "win32":
        local = os.environ.get("LOCALAPPDATA")
        if local:
            base = Path(local)
            for name in ("Doubao", "DoubaoWork"):
                dirs.append(base / name / "User Data")
    elif sys.platform == "darwin":
        base = home / "Library" / "Application Support"
        for name in ("Doubao", "DoubaoWork"):
            dirs.append(base / name)
    else:
        base = Path(os.environ.get("XDG_CONFIG_HOME") or (home / ".config"))
        for name in ("Doubao", "DoubaoWork"):
            dirs.append(base / name)
    env = os.environ.get("DOUBAO_HOME") or os.environ.get("DOUBAO_USER_DATA")
    if env:
        dirs.insert(0, Path(env))
    return [d for d in dirs if d.exists()]


def _trajectory_files() -> list[tuple[Path, str]]:
    files: list[tuple[Path, str]] = []
    for root in _user_data_dirs():
        profiles = [root]
        try:
            profiles.extend(p for p in root.iterdir() if p.is_dir())
        except OSError:
            pass
        for profile in profiles:
            sessions = (
                profile / ".doubao" / "agent_mode" / "workspace" / ".sessions"
            )
            if not sessions.is_dir():
                continue
            try:
                for fpath in sessions.rglob("trajectory.jsonl"):
                    parts = fpath.parts
                    try:
                        idx = parts.index(".sessions")
                        session_id = parts[idx + 1]
                    except (ValueError, IndexError):
                        session_id = fpath.parent.name
                    files.append((fpath, session_id))
            except OSError:
                continue
    return files


class DoubaoCollector(BaseCollector):
    """Estimated token usage from Doubao desktop agent trajectories."""

    @property
    def name(self) -> str:
        return "doubao"

    async def collect(self) -> Sequence[TokenRecord]:
        state = self._load_state()
        files_state: dict[str, dict] = {
            str(k): v for k, v in (state.get("files") or {}).items()
            if isinstance(v, dict)
        }
        files = _trajectory_files()
        if not files:
            return []

        records: list[TokenRecord] = []
        new_state: dict[str, dict] = {}

        for fpath, session_id in files:
            key = str(fpath)
            entry = files_state.get(key) or {}
            part, new_entry = await asyncio.to_thread(
                _scan_trajectory, fpath, session_id, key, entry, self.name
            )
            if new_entry is not None:
                new_state[key] = new_entry
                records.extend(part)

        self._save_state({"files": new_state})
        logger.info("Doubao: collected %d estimated records", len(records))
        return records


def _scan_trajectory(
    fpath: Path,
    session_id: str,
    key: str,
    entry: dict,
    agent_name: str,
) -> tuple[list[TokenRecord], dict | None]:
    """Read newly appended trajectory lines and estimate their tokens."""
    pos = int(entry.get("pos") or 0)
    context_tokens = float(entry.get("context_tokens") or 0)
    seq = int(entry.get("seq") or 0)
    try:
        st = fpath.stat()
    except OSError:
        return [], None
    if pos > st.st_size:
        pos = 0
        context_tokens = 0
    if pos == st.st_size:
        return [], {"pos": pos, "context_tokens": context_tokens, "seq": seq}
    base_ms = int(st.st_mtime * 1000)
    records: list[TokenRecord] = []
    with open(fpath, "rb") as fh:
        fh.seek(pos)
        while True:
            raw = fh.readline()
            if not raw or not raw.endswith(b"\n"):
                break
            pos = fh.tell()
            try:
                msg = json.loads(raw.decode("utf-8", errors="replace"))
            except json.JSONDecodeError:
                continue
            if not isinstance(msg, dict):
                continue
            role = msg.get("role")
            content = msg.get("content")
            text = content if isinstance(content, str) else json.dumps(
                content, ensure_ascii=False
            )
            if role == "user" or role == "tool":
                context_tokens += _estimate_tokens(text)
            elif role == "assistant":
                tool_calls = msg.get("tool_calls") or []
                tool_text = json.dumps(tool_calls, ensure_ascii=False)
                output_text = text + tool_text
                output_tokens = _estimate_tokens(output_text)
                input_tokens = int(
                    min(_FIXED_OVERHEAD + context_tokens, _CONTEXT_LIMIT)
                )
                context_tokens += _estimate_tokens(output_text)
                if input_tokens == 0 and output_tokens == 0:
                    continue
                ts = iso_ms_z(base_ms + (seq % 1000))
                seq += 1
                cost = calculate_cost(_MODEL, input_tokens, output_tokens, 0, 0)
                records.append(
                    TokenRecord(
                        timestamp=ts,
                        agent=agent_name,
                        model=_MODEL,
                        session_id=session_id,
                        input_tokens=input_tokens,
                        output_tokens=output_tokens,
                        cost_usd=round(cost, 6),
                        raw_data=json.dumps(
                            {
                                "trajectory": key,
                                "estimated": True,
                                "source": "trajectory_estimate",
                            },
                            ensure_ascii=False,
                        ),
                    )
                )
    return records, {"pos": pos, "context_tokens": context_tokens, "seq": seq}
