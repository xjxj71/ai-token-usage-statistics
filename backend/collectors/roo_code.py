"""Roo Code token usage collector.

Roo Code is a Cline fork and keeps the same per-task ``ui_messages.json``
usage records under its VS Code extension global storage
(``RooVeterinaryInc.roo-cline``); newer builds also write per-task
``history_item.json`` files alongside the legacy ``state/taskHistory.json``.
"""

from __future__ import annotations

import os
from pathlib import Path

from backend.collectors.cline_family import ClineFamilyCollector


class RooCodeCollector(ClineFamilyCollector):
    agent_name = "roo-code"
    extension_ids = ("RooVeterinaryInc.roo-cline",)

    def _roots(self) -> list[Path]:
        extra: list[Path] = []
        for env in ("ROO_DATA_DIR", "ROO_DIR"):
            val = os.environ.get(env)
            if val:
                extra.append(Path(val))
        extra.append(Path.home() / ".roo")
        return super()._roots() + [p for p in extra if p.exists()]
