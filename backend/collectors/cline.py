"""Cline token usage collector.

Reads Cline task histories from VS Code's extension global storage
(``saoudrizwan.claude-dev``) and the Cline CLI/SDK data directory
(``~/.cline/data``, ``CLINE_DATA_DIR`` or ``CLINE_DIR/data``).
"""

from __future__ import annotations

import os
from pathlib import Path

from backend.collectors.cline_family import ClineFamilyCollector


class ClineCollector(ClineFamilyCollector):
    agent_name = "cline"
    extension_ids = ("saoudrizwan.claude-dev",)

    def _roots(self) -> list[Path]:
        extra: list[Path] = []
        env_data = os.environ.get("CLINE_DATA_DIR")
        if env_data:
            extra.append(Path(env_data))
        env_dir = os.environ.get("CLINE_DIR")
        if env_dir:
            extra.append(Path(env_dir) / "data")
        extra.append(Path.home() / ".cline" / "data")
        return super()._roots() + [p for p in extra if p.exists()]
