"""Qoder CN token usage collector.

The domestic Qoder build keeps its CLI data root at ``~/.qoder-cn``
(``QODERCN_CONFIG_DIR`` override) with the same ``logs/runs/*/qodercli.log``
and ``projects/**/*.jsonl`` layout as the international build.  The desktop
Electron shell (``%APPDATA%/com.qoder.app.stable/main.sqlite``) does not
persist per-request token counters locally, so the CLI logs/transcripts are
the collectable source.
"""

from __future__ import annotations

import os
from pathlib import Path

from backend.collectors.qoder import QoderCollector


class QoderCnCollector(QoderCollector):
    @property
    def name(self) -> str:
        return "qoder-cn"

    @staticmethod
    def _root() -> Path:
        env = os.environ.get("QODERCN_CONFIG_DIR") or os.environ.get("QODER_CN_CONFIG_DIR")
        return Path(env) if env else Path.home() / ".qoder-cn"

    def _runs_dir(self) -> Path:
        return self._root() / "logs" / "runs"

    def _projects_dir(self) -> Path:
        return self._root() / "projects"
