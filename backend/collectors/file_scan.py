"""Shared incremental scanning helpers for file-based agent collectors.

Most new agents persist append-only JSONL logs or periodically rewritten
JSON snapshots.  These helpers centralise the boring parts: binary-offset
watermarks (safe truncation handling, skip unchanged files, ignore a
half-written trailing line), JSON snapshot signatures, and timestamp
formatting.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable, Iterable
from datetime import UTC, datetime
from pathlib import Path

from backend.db.models import TokenRecord

logger = logging.getLogger(__name__)


def iso_ms_z(ms: float) -> str:
    """Epoch milliseconds → ``YYYY-MM-DDTHH:MM:SS.mmmZ``."""
    dt = datetime.fromtimestamp(ms / 1000.0, tz=UTC)
    return dt.strftime("%Y-%m-%dT%H:%M:%S.") + f"{dt.microsecond // 1000:03d}Z"


def iso_z(value: str | float | None) -> str:
    """Normalize an ISO timestamp or epoch-ms value to a Z-suffixed string.

    Returns the original string when it already parses; epoch values are
    formatted with millisecond precision.  Empty/invalid values become "".
    """
    if value is None:
        return ""
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return iso_ms_z(value)
    text = str(value).strip()
    if not text:
        return ""
    if text.isdigit():
        return iso_ms_z(int(text))
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return text
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    dt = dt.astimezone(UTC)
    if dt.microsecond:
        return dt.strftime("%Y-%m-%dT%H:%M:%S.") + f"{dt.microsecond // 1000:03d}Z"
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def scan_jsonl_incremental(
    files: Iterable[Path],
    positions: dict[str, int],
    *,
    key_fn: Callable[[Path], str],
    parse_line: Callable[[Path, dict], TokenRecord | list[TokenRecord] | None],
    prefilter: Callable[[str], bool] | None = None,
) -> tuple[list[TokenRecord], dict[str, int]]:
    """Read newly appended JSONL lines from *files* past byte watermarks.

    Blocking — call via ``asyncio.to_thread``.  Only the files currently in
    *files* remain in the returned positions map (deleted files are pruned).
    A trailing line without a newline is left for the next poll.
    """
    records: list[TokenRecord] = []
    new_positions: dict[str, int] = {}

    for fpath in sorted(set(files)):
        key = key_fn(fpath)
        try:
            size = fpath.stat().st_size
        except OSError:
            continue
        start = positions.get(key, 0)
        if not isinstance(start, int) or start < 0:
            start = 0
        if start > size:
            start = 0
        if start == size:
            new_positions[key] = start
            continue

        try:
            with open(fpath, "rb") as fh:
                if start:
                    fh.seek(start)
                while True:
                    raw = fh.readline()
                    if not raw:
                        break
                    if not raw.endswith(b"\n"):
                        break
                    new_positions[key] = fh.tell()
                    line = raw.decode("utf-8", errors="replace")
                    if prefilter is not None and not prefilter(line):
                        continue
                    try:
                        data = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    if not isinstance(data, dict):
                        continue
                    parsed = parse_line(fpath, data)
                    if parsed is None:
                        continue
                    if isinstance(parsed, list):
                        records.extend(parsed)
                    else:
                        records.append(parsed)
        except OSError as e:
            logger.warning("Failed to read %s: %s", fpath, e)
            if key not in new_positions:
                new_positions[key] = start

        new_positions.setdefault(key, start)

    return records, new_positions


def scan_json_snapshots(
    files: Iterable[Path],
    signatures: dict[str, list],
    *,
    key_fn: Callable[[Path], str],
    parse_file: Callable[[Path], list[TokenRecord]],
) -> tuple[list[TokenRecord], dict[str, list]]:
    """Parse JSON files whose ``(mtime_ns, size)`` signature changed.

    For periodically rewritten JSON snapshots (VS Code extension task files,
    etc.).  Parse errors are logged and leave the previous signature in place
    so the file is retried on the next poll.
    """
    records: list[TokenRecord] = []
    new_signatures: dict[str, list] = {}

    for fpath in sorted(set(files)):
        key = key_fn(fpath)
        try:
            st = fpath.stat()
        except OSError:
            continue
        sig = [st.st_mtime_ns, st.st_size]
        if signatures.get(key) == sig:
            new_signatures[key] = sig
            continue
        try:
            parsed = parse_file(fpath)
        except (OSError, ValueError, TypeError) as e:
            logger.debug("Failed to parse %s: %s", fpath, e)
            old = signatures.get(key)
            if old is not None:
                new_signatures[key] = old
            continue
        records.extend(parsed)
        new_signatures[key] = sig

    return records, new_signatures
