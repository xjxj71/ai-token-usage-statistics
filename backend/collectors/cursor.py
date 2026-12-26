"""Cursor token usage collector (local ``state.vscdb`` bubbles).

Reads ``%APPDATA%/Cursor/User/globalStorage/state.vscdb`` (and platform
equivalents; ``CURSOR_STATE_DB`` override) ``cursorDiskKV`` bubble rows
carrying ``tokenCount`` / ``usage``.  Newer Cursor builds often leave the
local token fields at zero; such bubbles are skipped — real usage there is
only available through Cursor's cloud/Admin API.
"""

from __future__ import annotations

from backend.collectors.bubble_state import BubbleStateCollector


class CursorCollector(BubbleStateCollector):
    agent_name = "cursor"
    app_names = ("Cursor", "Cursor - Next")
    env_var = "CURSOR_STATE_DB"
