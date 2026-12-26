"""Kilo Code token usage collector.

Covers both storage generations:

* **Legacy Kilo Code (Cline fork)** — task ``ui_messages.json`` files under
  the ``kilocode.kilo-code`` extension global storage or ``~/.kilocode`` /
  ``~/.kilo`` (same layout as Cline/Roo Code).
* **Kilo Code 7.x (OpenCode-based)** — the ``message`` table in
  ``~/.local/share/kilo/kilo.db`` (``KILO_DB`` override), whose assistant
  rows store ``tokens`` JSON in ``data``; parsed by the shared OpenCode
  database utility.
"""

from __future__ import annotations

import asyncio
import logging
import os
import sys
from collections.abc import Sequence
from pathlib import Path

from backend.collectors.cline_family import ClineFamilyCollector, scan_task_store
from backend.collectors.opencode_db_utils import extract_token_records
from backend.db.models import TokenRecord

logger = logging.getLogger(__name__)


def _kilo_db_candidates() -> list[Path]:
    candidates: list[Path] = []
    env_db = os.environ.get("KILO_DB")
    if env_db:
        candidates.append(Path(env_db))
    xdg = os.environ.get("XDG_DATA_HOME")
    if xdg:
        candidates.append(Path(xdg) / "kilo" / "kilo.db")
    home = Path.home()
    candidates.append(home / ".local" / "share" / "kilo" / "kilo.db")
    if sys.platform == "win32":
        local = os.environ.get("LOCALAPPDATA")
        if local:
            candidates.append(Path(local) / "kilo" / "kilo.db")
    return candidates


class KiloCodeCollector(ClineFamilyCollector):
    agent_name = "kilo-code"
    extension_ids = ("kilocode.kilo-code",)

    def _roots(self) -> list[Path]:
        extra = [Path.home() / ".kilocode", Path.home() / ".kilo"]
        return super()._roots() + [p for p in extra if p.exists()]

    async def collect(self) -> Sequence[TokenRecord]:
        state = self._load_state()
        signatures = state.get("file_sigs") or {}
        if not isinstance(signatures, dict):
            signatures = {}
        records: list[TokenRecord] = []
        new_sigs: dict[str, list] = {}
        for root in self._roots():
            part, sigs = await asyncio.to_thread(
                scan_task_store, root, self.name, signatures
            )
            records.extend(part)
            new_sigs.update(sigs)

        last_ts_ms = state.get("last_timestamp_ms", 0)
        if not isinstance(last_ts_ms, int):
            last_ts_ms = 0
        seen_dbs: set[str] = set()
        for db in _kilo_db_candidates():
            key = str(db)
            if key in seen_dbs or not db.exists():
                continue
            seen_dbs.add(key)
            part, last_ts_ms = await asyncio.to_thread(
                extract_token_records, db, self.name, last_ts_ms
            )
            records.extend(part)

        self._save_state(
            {"file_sigs": new_sigs, "last_timestamp_ms": last_ts_ms}
        )
        logger.info("Kilo Code: collected %d new records", len(records))
        return records
