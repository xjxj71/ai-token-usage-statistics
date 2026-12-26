"""WorkBuddy (Tencent CodeBuddy engine) token usage collector.

WorkBuddy stores one JSONL transcript per session under
``~/.workbuddy/projects/<sanitized-cwd>/<sessionId>.jsonl`` (international
build: ``~/.workbuddy-ai/projects``).  Each model request writes its usage on
the request's final event as ``providerData.rawUsage`` (OpenAI/Anthropic
field variants); some versions use the Agents-SDK ``providerData.usage``
shape instead.  Subagent transcripts live under
``<project>/<sessionId>/subagents/*.jsonl`` and count toward the parent
session.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
from collections.abc import Sequence
from pathlib import Path

from backend.collectors.base import BaseCollector
from backend.collectors.file_scan import iso_z, scan_jsonl_incremental
from backend.db.models import TokenRecord, project_from_cwd
from backend.pricing.model_pricing import calculate_cost

logger = logging.getLogger(__name__)


def _count(obj: object, key: str) -> int:
    if not isinstance(obj, dict):
        return 0
    value = obj.get(key)
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return int(value)
    return 0


def _strip_custom_prefix(model: str) -> str:
    if model.startswith("custom-") and ":" in model:
        suffix = model.split(":", 1)[1].strip()
        if suffix:
            return suffix
    return model.strip()


def _usage_from_record(record: dict) -> tuple[str, int, int, int, int, int] | None:
    if record.get("role") == "user":
        return None
    provider = record.get("providerData")
    if not isinstance(provider, dict):
        return None
    model = provider.get("model") or provider.get("requestModelId") or ""
    model = _strip_custom_prefix(str(model)).lower() or "unknown"
    raw = provider.get("rawUsage")
    if isinstance(raw, dict):
        details = raw.get("prompt_tokens_details")
        cache_read = max(
            _count(raw, "prompt_cache_hit_tokens"),
            _count(raw, "cache_read_input_tokens"),
            _count(raw, "cached_tokens"),
            _count(details, "cached_tokens"),
        )
        cache_write = max(
            _count(raw, "cache_creation_input_tokens"),
            _count(raw, "prompt_cache_write_tokens"),
        )
        reasoning = max(
            _count(raw, "completion_thinking_tokens"),
            _count(raw.get("completion_tokens_details"), "reasoning_tokens"),
        )
        prompt = _count(raw, "prompt_tokens")
        fresh = max(prompt - cache_read - cache_write, 0)
        output = _count(raw, "completion_tokens")
        if fresh == 0 and output == 0 and cache_read == 0 and cache_write == 0:
            return None
        return model, fresh, output, cache_read, cache_write, reasoning

    if record.get("type") != "message" or record.get("role") != "assistant":
        return None
    usage = provider.get("usage")
    if not isinstance(usage, dict):
        return None
    input_tokens = _count(usage, "inputTokens")
    output_tokens = _count(usage, "outputTokens")
    cache_read = sum(
        _count(detail, "cached_tokens")
        for detail in (usage.get("inputTokensDetails") or [])
    )
    reasoning = sum(
        _count(detail, "reasoning_tokens")
        for detail in (usage.get("outputTokensDetails") or [])
    )
    fresh = max(input_tokens - cache_read, 0)
    if fresh == 0 and output_tokens == 0 and cache_read == 0:
        return None
    return model, fresh, output_tokens, cache_read, 0, reasoning


class WorkBuddyCollector(BaseCollector):
    """Collect token usage from WorkBuddy session JSONL transcripts."""

    @property
    def name(self) -> str:
        return "workbuddy"

    @staticmethod
    def _project_roots() -> list[Path]:
        roots: list[Path] = []
        env = os.environ.get("WORKBUDDY_HOME") or os.environ.get("WORKBUDDY_CONFIG_DIR")
        if env:
            roots.append(Path(env) / "projects")
        roots.extend([
            Path.home() / ".workbuddy" / "projects",
            Path.home() / ".workbuddy-ai" / "projects",
        ])
        seen: set[str] = set()
        out: list[Path] = []
        for root in roots:
            key = str(root)
            if key not in seen and root.exists():
                seen.add(key)
                out.append(root)
        return out

    async def collect(self) -> Sequence[TokenRecord]:
        state = self._load_state()
        positions = {
            str(k): v for k, v in (state.get("file_positions") or {}).items()
            if isinstance(v, int)
        }
        roots = self._project_roots()
        if not roots:
            return []

        files: list[Path] = []
        parent_map: dict[str, tuple[str, str]] = {}
        for root in roots:
            for project_dir in root.iterdir():
                if not project_dir.is_dir():
                    continue
                for fpath in project_dir.iterdir():
                    if fpath.is_file() and fpath.suffix == ".jsonl":
                        files.append(fpath)
                    elif fpath.is_dir():
                        sub = fpath / "subagents"
                        if sub.is_dir():
                            for sa in sub.iterdir():
                                if sa.is_file() and sa.suffix == ".jsonl":
                                    files.append(sa)
                                    parent_map[str(sa)] = (fpath.name, str(project_dir))

        def parse_line(fpath: Path, record: dict) -> TokenRecord | None:
            if record.get("role") == "user":
                return None
            parsed = _usage_from_record(record)
            if parsed is None:
                return None
            model, fresh, output, cache_read, cache_write, reasoning = parsed
            ts = iso_z(record.get("timestamp"))
            if not ts:
                return None
            parent_id, project_dir = parent_map.get(str(fpath), (None, None))
            session_id = (
                parent_id
                or str(record.get("sessionId") or fpath.stem)
            )
            cwd = str(record.get("cwd") or "")
            if not cwd and project_dir:
                # Project dir is sanitized (e.g. ``-D-proj``); leave project empty
                # when no raw cwd is recorded rather than guessing.
                cwd = ""
            cost = calculate_cost(model, fresh, output, cache_read, cache_write)
            provider = record.get("providerData") or {}
            raw_data = json.dumps(
                {
                    "cwd": cwd,
                    "message_id": provider.get("messageId"),
                    "event_id": record.get("id"),
                    "model": model,
                },
                ensure_ascii=False,
            )
            return TokenRecord(
                timestamp=ts,
                agent=self.name,
                model=model,
                session_id=session_id,
                project=project_from_cwd(cwd),
                input_tokens=fresh,
                output_tokens=output,
                cache_read_tokens=cache_read,
                cache_write_tokens=cache_write,
                reasoning_tokens=reasoning,
                cost_usd=round(cost, 6),
                raw_data=raw_data,
            )

        records, new_positions = await asyncio.to_thread(
            scan_jsonl_incremental,
            files,
            positions,
            key_fn=str,
            parse_line=parse_line,
            prefilter=lambda line: (
                '"providerData"' in line
                and ('"rawUsage"' in line or '"usage"' in line)
            ),
        )
        self._save_state({"file_positions": new_positions})
        logger.info("WorkBuddy: collected %d new records", len(records))
        return records
