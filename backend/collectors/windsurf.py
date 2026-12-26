"""Windsurf token usage collector (local ``state.vscdb`` bubbles).

Reads ``%APPDATA%/Windsurf/User/globalStorage/state.vscdb`` (plus
``Windsurf - Next`` and platform equivalents; ``WINDSURF_STATE_DB`` override)
``cursorDiskKV`` bubble rows.  Windsurf bubbles carry ``tokenCount``
({inputTokens, outputTokens}) or ``usage`` in the same shape Cursor uses.
"""

from __future__ import annotations

from backend.collectors.bubble_state import BubbleStateCollector


class WindsurfCollector(BubbleStateCollector):
    agent_name = "windsurf"
    app_names = ("Windsurf", "Windsurf - Next", "windsurf", "windsurf-next")
    env_var = "WINDSURF_STATE_DB"
