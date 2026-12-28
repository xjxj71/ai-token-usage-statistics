"""Qoder (international) token usage collector.

Reads local data that the Qoder desktop client / CLI writes natively under
its data root ``~/.qoder`` (international build — the CN build lives in
``~/.qoder-cn`` and is covered by the subclass).  Zero-intrusion: no hooks
or config needed.

1. **Session transcripts** ``~/.qoder/projects/**/*.jsonl`` — Claude-Code
   style session files, the primary source for Qoder 1.2.x:

   - *Per-request assistant usage*: the final content-block event of each
     model response carries ``message.usage`` (fragments with the same
     ``message.id`` are one response).  Builds since 1.2.6 zero the token
     counters unless the client runs with ``QODER_EXPOSE_TOKEN_USAGE=1``;
     the record still carries ``context_usage_ratio``
     (``input_tokens / context_window``) and ``credits``.  Exposed token
     counters are used directly; when they are zeroed the input is
     reconstructed from ``context_usage_ratio × 200000`` and the output is
     estimated from the response content (marked ``estimated: true`` in
     ``raw_data``).
   - *Compaction boundaries* (``type: "system"``, ``subtype:
     "compact_boundary"``) keep a full ``compactUsage`` object for the
     summarisation request.
   - Transcripts are also the only place that maps ``sessionId → cwd``,
     used to attribute records to a project.

2. **Run logs** ``~/.qoder/logs/runs/<run_id>/qodercli.log`` — older builds
   (verified on 1.1.86) dump the full request context
   (``[permission-check] ... context={"messages":[...]}``) on every tool
   permission check; those in-memory assistant events carry
   ``message.usage``.  The same response is re-dumped on every later tool
   call, so records are deduplicated by the assistant event ``uuid``
   (within a scan) and by the ``(timestamp, agent, session_id, model)``
   unique index (across scans).  Current builds log plain text instead and
   no longer contain this dump; the parser is kept for older logs.

Token mapping — Qoder reports ``input_tokens`` as the *total* prompt size
(``context_usage_ratio == input_tokens / window``), i.e. cache hits are
included; ``cache_read_input_tokens`` / ``cache_creation_input_tokens`` are
subsets.  This project's Claude-style accounting keeps them separate, so
both are split out of input and only the fresh remainder stays as input.
In estimated mode the cache split is unknown, so the reconstructed prompt
total is stored as input.

Known gaps (documented, deliberate):

- ``turn.finished`` / ``fork.agent.completed`` events carry token fields but
  they are always zero in current builds — not counted (and even when fixed
  they aggregate the requests already counted per-request above).
- Estimated transcript records (client without ``QODER_EXPOSE_TOKEN_USAGE``)
  do not know cache-hit breakdown or exact output tokens; forked helper
  agents (``Forked agent [...] finished`` log lines) are not counted.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from collections.abc import Sequence
from pathlib import Path

from backend.collectors.base import BaseCollector
from backend.db.models import TokenRecord, project_from_cwd
from backend.pricing.model_pricing import calculate_cost

logger = logging.getLogger(__name__)

# Data roots of the Qoder international client (Windows native).
_QODER_RUNS_DIR = Path.home() / ".qoder" / "logs" / "runs"
_QODER_PROJECTS_DIR = Path.home() / ".qoder" / "projects"

# Cheap pre-parse filter for run logs: only lines mentioning both can
# contribute records.
_LOG_INTERESTING = ('"usage":', '"type":"assistant"')

# Head of a serialized in-memory assistant event inside a permission dump.
# Tolerates optional whitespace around JSON punctuation.
_ASSISTANT_HEAD_RE = re.compile(
    r'\{"type"\s*:\s*"assistant","uuid"\s*:\s*"([0-9a-fA-F-]{36})",'
    r'"timestamp"\s*:\s*"([^"]+)",'
    r'"message"\s*:\s*\{"id"\s*:\s*"[^"]*","type"\s*:\s*"message",'
    r'"role"\s*:\s*"assistant","model"\s*:\s*"([^"]*)"'
)
_USAGE_KEY_RE = re.compile(r'"usage"\s*:\s*\{')
# Structural tail of a dumped assistant event: the session id follows the
# request anchor.  Message *content* can quote arbitrary JSON, so a plain
# first-match on "sessionId" would let pasted paths/ids poison the field.
_SESSION_ID_RE = re.compile(
    r'"requestTokenAnchor"\s*:\s*\{[^{}]*\}\s*,\s*"sessionId"\s*:\s*"([^"]*)"'
)
_SESSION_ID_FALLBACK_RE = re.compile(r'"sessionId"\s*:\s*"([0-9a-fA-F-]{36})"')
# Structural pair on dumped user events (… ,"businessModelKey":X,"businessIdentity":{…).
_BUSINESS_MODEL_RE = re.compile(
    r'"businessModelKey"\s*:\s*"([^"]*)"\s*,\s*"businessIdentity"\s*:\s*\{'
)
_BUSINESS_MODEL_FALLBACK_RE = re.compile(r'"businessModelKey"\s*:\s*"([^"]*)"')

# Reasoning/thinking tokens, when the usage object exposes them.
_REASONING_KEYS = ("reasoning_output_tokens", "thinking_tokens", "thoughts_token_count")

# Bump when the transcript parser learns a new source so already-consumed
# watermarks are rewound once and old transcripts are re-read.
_STATE_VERSION = 2

# Qoder's default context window (observed in auto-compact logs as
# ``window=200000`` for every model).  ``context_usage_ratio`` is defined as
# ``input_tokens / context_window``, so this reconstructs the cache-inclusive
# prompt total when Qoder zeroes the token counters.
_DEFAULT_CONTEXT_WINDOW = 200_000


def _content_char_counts(content: object) -> tuple[int, int]:
    """Return (CJK chars, other chars) for an assistant content payload.

    Mirrors the Doubao estimator heuristic: CJK ≈ 1 token/char, other
    characters ≈ 1 token per 3.6 chars.  Counts are kept instead of strings
    so fragments of one message can be accumulated cheaply.
    """
    parts: list[str] = []
    if isinstance(content, str):
        parts.append(content)
    elif isinstance(content, list):
        for block in content:
            if isinstance(block, str):
                parts.append(block)
                continue
            if not isinstance(block, dict):
                continue
            btype = block.get("type")
            if btype in ("text", "thinking", "reasoning"):
                for key in ("text", "thinking"):
                    value = block.get(key)
                    if isinstance(value, str):
                        parts.append(value)
            elif btype == "tool_use":
                name = block.get("name")
                if isinstance(name, str):
                    parts.append(name)
                payload = block.get("input")
                if payload is not None:
                    try:
                        parts.append(json.dumps(payload, ensure_ascii=False))
                    except (TypeError, ValueError):
                        pass
    cjk = 0
    other = 0
    for part in parts:
        for ch in part:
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
    return cjk, other


def _tokens_from_counts(cjk: int, other: int) -> int:
    return int(cjk + other / 3.6)


def _map_usage(usage: dict) -> tuple[int, int, int, int, int]:
    """Map a Qoder usage dict to (input, output, cache_read, cache_write, reasoning).

    ``input_tokens`` is the cache-inclusive prompt total; cache hits are
    split out so ``input + cache_read + cache_write`` reconstructs the full
    prompt without double counting.
    """
    total_input = int(usage.get("input_tokens") or 0)
    cache_read = int(usage.get("cache_read_input_tokens") or 0)
    cache_write = int(usage.get("cache_creation_input_tokens") or 0)
    uncached = max(total_input - cache_read - cache_write, 0)
    reasoning = 0
    for key in _REASONING_KEYS:
        if usage.get(key):
            reasoning = int(usage[key])
            break
    return (
        uncached,
        int(usage.get("output_tokens") or 0),
        cache_read,
        cache_write,
        reasoning,
    )


def _resolve_model(message_model: str, fallback_model: str) -> str:
    """Pick the most meaningful model name.

    The API layer reports ``model: "auto"`` for routed models — in that case
    fall back to the session's selected model (``businessModelKey`` from the
    dump or the transcript's ``runtime-config`` event, e.g. ``kmodel_latest``).
    """
    model = (message_model or "").strip()
    if model and model.lower() not in ("auto", "unknown"):
        return model.lower()
    fallback = (fallback_model or "").strip()
    return fallback.lower() if fallback else "unknown"


def _build_record(
    ts: str,
    usage: dict,
    model: str,
    session_id: str,
    cwd: str,
    agent_name: str,
    metadata: dict,
) -> TokenRecord | None:
    input_tokens, output_tokens, cache_read, cache_write, reasoning = _map_usage(usage)
    if input_tokens == 0 and output_tokens == 0 and cache_read == 0 and cache_write == 0:
        return None

    cost = calculate_cost(model, input_tokens, output_tokens, cache_read, cache_write)
    raw = json.dumps({"cwd": cwd, **metadata}, ensure_ascii=False)

    return TokenRecord(
        timestamp=ts,
        agent=agent_name,
        model=model,
        session_id=session_id,
        project=project_from_cwd(cwd),
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        cache_read_tokens=cache_read,
        cache_write_tokens=cache_write,
        reasoning_tokens=reasoning,
        cost_usd=cost,
        raw_data=raw,
    )


def _parse_usage_at(line: str, start: int) -> dict | None:
    """Parse the JSON object whose ``{`` sits at ``start`` in ``line``."""
    try:
        obj, _ = json.JSONDecoder().raw_decode(line, start)
    except json.JSONDecodeError:
        return None
    return obj if isinstance(obj, dict) else None


def _build_transcript_usage_record(
    *,
    ts: str,
    usage: dict,
    model: str,
    session_id: str,
    cwd: str,
    agent_name: str,
    request_id: str,
    uuid: str,
    output_hint_tokens: int,
) -> TokenRecord | None:
    """Build a record from a transcript assistant ``message.usage``.

    Exposed token counters win.  When Qoder zeroes them (1.2.6+ default), the
    prompt total is reconstructed from ``context_usage_ratio × 200000`` and
    output tokens are estimated from the response content; ``raw_data`` marks
    the record ``estimated`` so it is distinguishable from exact records.
    """
    total_input = int(usage.get("input_tokens") or 0)
    output_tokens = int(usage.get("output_tokens") or 0)
    cache_read = int(usage.get("cache_read_input_tokens") or 0)
    cache_write = int(usage.get("cache_creation_input_tokens") or 0)

    metadata: dict = {
        "uuid": uuid,
        "request_id": request_id,
        "source": "transcript-usage",
        "credits": usage.get("credits"),
        "billable": usage.get("billable"),
    }

    if total_input or output_tokens or cache_read or cache_write:
        return _build_record(
            ts=ts,
            usage=usage,
            model=model,
            session_id=session_id,
            cwd=cwd,
            agent_name=agent_name,
            metadata=metadata,
        )

    ratio = usage.get("context_usage_ratio")
    ratio_f = (
        float(ratio)
        if isinstance(ratio, (int, float)) and not isinstance(ratio, bool)
        else 0.0
    )
    if ratio_f <= 0 and not usage.get("credits"):
        return None
    input_tokens = round(ratio_f * _DEFAULT_CONTEXT_WINDOW) if ratio_f > 0 else 0
    if input_tokens == 0 and output_hint_tokens == 0:
        return None

    metadata.update(
        {
            "estimated": True,
            "context_usage_ratio": ratio_f,
            "context_window": _DEFAULT_CONTEXT_WINDOW,
        }
    )
    cost = calculate_cost(model, input_tokens, output_hint_tokens, 0, 0)
    raw = json.dumps({"cwd": cwd, **metadata}, ensure_ascii=False)
    return TokenRecord(
        timestamp=ts,
        agent=agent_name,
        model=model,
        session_id=session_id,
        project=project_from_cwd(cwd),
        input_tokens=input_tokens,
        output_tokens=output_hint_tokens,
        cache_read_tokens=0,
        cache_write_tokens=0,
        reasoning_tokens=0,
        cost_usd=cost,
        raw_data=raw,
    )


def _extract_records_from_log_line(
    line: str,
    agent_name: str,
    session_cwd: dict[str, str],
    seen_uuids: set[str],
) -> list[TokenRecord]:
    """Mine one permission-check dump line for assistant events with usage.

    Deduplicates by assistant event uuid within the scan — the same response
    is re-dumped on every later tool permission check.  Dump events carry no
    ``cwd``; the project comes from the transcript-derived ``session_cwd``
    map.
    """
    session_m = _SESSION_ID_RE.search(line) or _SESSION_ID_FALLBACK_RE.search(line)
    session_id = session_m.group(1) if session_m else ""
    business_m = _BUSINESS_MODEL_RE.search(line) or _BUSINESS_MODEL_FALLBACK_RE.search(line)
    business_model = business_m.group(1) if business_m else ""
    cwd = session_cwd.get(session_id, "")

    records: list[TokenRecord] = []
    heads = list(_ASSISTANT_HEAD_RE.finditer(line))
    for idx, head in enumerate(heads):
        uuid, ts, message_model = head.group(1), head.group(2), head.group(3)
        if uuid in seen_uuids:
            continue
        seg_end = heads[idx + 1].start() if idx + 1 < len(heads) else len(line)
        usage_m = _USAGE_KEY_RE.search(line, head.end(), seg_end)
        if usage_m is None:
            continue
        brace_at = line.index("{", usage_m.start())
        usage = _parse_usage_at(line, brace_at)
        if usage is None:
            continue
        model = _resolve_model(message_model, business_model)
        record = _build_record(
            ts=ts,
            usage=usage,
            model=model,
            session_id=session_id,
            cwd=cwd,
            agent_name=agent_name,
            metadata={"uuid": uuid, "source": "log-context"},
        )
        if record is not None:
            records.append(record)
            seen_uuids.add(uuid)
    return records


def scan_qoder_logs(
    runs_dir: Path,
    agent_name: str,
    file_positions: dict[str, int],
    session_cwd: dict[str, str],
) -> tuple[list[TokenRecord], dict[str, int]]:
    """Scan ``qodercli.log`` run logs for new token records.

    Blocking — call via ``asyncio.to_thread``.  Returns ``(records,
    new_positions)``; the watermark map carries untouched entries forward so
    consumed files are never re-read.
    """
    records: list[TokenRecord] = []
    new_positions: dict[str, int] = dict(file_positions)
    seen_uuids: set[str] = set()

    log_files = sorted(runs_dir.rglob("qodercli.log"))
    logger.debug("Qoder: scanning %d run logs", len(log_files))

    for fpath in log_files:
        rel_key = str(fpath.relative_to(runs_dir))

        try:
            file_size = fpath.stat().st_size
        except OSError:
            continue

        start_pos = file_positions.get(rel_key, 0)
        if start_pos > file_size:
            # File was truncated or replaced — reset position.
            start_pos = 0

        try:
            # Binary mode keeps tell() a plain byte offset (see jsonl_utils).
            with open(fpath, "rb") as f:
                if start_pos > 0:
                    f.seek(start_pos)

                while True:
                    raw_line = f.readline()
                    if not raw_line:
                        break
                    if not raw_line.endswith(b"\n"):
                        # Writer is mid-append; pick the tail up next cycle.
                        break
                    new_positions[rel_key] = f.tell()

                    line = raw_line.decode("utf-8", errors="replace")
                    if not all(s in line for s in _LOG_INTERESTING):
                        continue
                    records.extend(
                        _extract_records_from_log_line(
                            line, agent_name, session_cwd, seen_uuids
                        )
                    )
        except OSError as e:
            logger.warning("Qoder: failed to read %s: %s", fpath, e)
            continue

    return records, new_positions


def scan_qoder_transcripts(
    projects_dir: Path,
    agent_name: str,
    file_positions: dict[str, int],
    file_context: dict[str, dict],
) -> tuple[list[TokenRecord], dict[str, int], dict[str, dict], dict[str, str]]:
    """Scan session transcripts for usage records and session→cwd mapping.

    Blocking — call via ``asyncio.to_thread``.  Returns ``(records,
    new_positions, new_context, session_cwd)``; the context map learns each
    file's model from its ``runtime-config`` event so incremental reads that
    resume mid-file still attribute records correctly.  ``session_cwd`` is
    the accumulated ``sessionId → cwd`` map across all scanned files.
    """
    records: list[TokenRecord] = []
    new_positions: dict[str, int] = dict(file_positions)
    new_context: dict[str, dict] = {k: dict(v) for k, v in file_context.items()}
    session_cwd: dict[str, str] = {}
    seen_request_ids: set[str] = set()

    jsonl_files = sorted(projects_dir.rglob("*.jsonl"))
    logger.debug("Qoder: scanning %d transcripts", len(jsonl_files))

    for fpath in jsonl_files:
        rel_key = str(fpath.relative_to(projects_dir))

        try:
            file_size = fpath.stat().st_size
        except OSError:
            continue

        start_pos = file_positions.get(rel_key, 0)
        ctx = dict(new_context.get(rel_key, {}))
        if start_pos > file_size:
            # File was truncated or replaced — reset position and context.
            start_pos = 0
            ctx = {}

        # Fragments sharing a message id are one model response; accumulate
        # their content sizes until the usage-bearing fragment arrives (used
        # only to estimate output when Qoder zeroes the token counters).
        pending_counts: dict[str, tuple[int, int]] = {}

        try:
            with open(fpath, "rb") as f:
                if start_pos > 0:
                    f.seek(start_pos)

                while True:
                    raw_line = f.readline()
                    if not raw_line:
                        break
                    if not raw_line.endswith(b"\n"):
                        # Writer is mid-append; pick the tail up next cycle.
                        break
                    new_positions[rel_key] = f.tell()

                    line = raw_line.decode("utf-8", errors="replace")
                    if not line.strip():
                        continue
                    try:
                        data = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    if not isinstance(data, dict):
                        continue

                    # Any event carrying both fields teaches the session→cwd
                    # map (parsed from event structure, not message content).
                    if data.get("sessionId") and data.get("cwd"):
                        session_cwd.setdefault(data["sessionId"], data["cwd"])

                    etype = data.get("type")
                    if etype == "runtime-config":
                        if data.get("model"):
                            ctx["model"] = data["model"]
                        continue
                    if etype == "assistant":
                        message = data.get("message")
                        if not isinstance(message, dict):
                            continue
                        msg_key = str(
                            message.get("id")
                            or data.get("responseGroupId")
                            or data.get("uuid")
                            or ""
                        )
                        if msg_key:
                            cjk, other = _content_char_counts(message.get("content"))
                            if cjk or other:
                                prev = pending_counts.get(msg_key, (0, 0))
                                pending_counts[msg_key] = (
                                    prev[0] + cjk,
                                    prev[1] + other,
                                )
                        usage = message.get("usage")
                        if not isinstance(usage, dict):
                            continue
                        anchor = data.get("requestTokenAnchor")
                        request_id = str(
                            usage.get("request_id")
                            or (
                                anchor.get("requestId")
                                if isinstance(anchor, dict)
                                else ""
                            )
                            or message.get("id")
                            or data.get("uuid")
                            or ""
                        )
                        if request_id and request_id in seen_request_ids:
                            continue
                        cjk, other = pending_counts.pop(msg_key, (0, 0))
                        session_id = data.get("sessionId", "")
                        cwd = data.get("cwd", "") or session_cwd.get(session_id, "")
                        record = _build_transcript_usage_record(
                            ts=data.get("timestamp", ""),
                            usage=usage,
                            model=_resolve_model(
                                message.get("model", ""), ctx.get("model", "")
                            ),
                            session_id=session_id,
                            cwd=cwd,
                            agent_name=agent_name,
                            request_id=request_id,
                            uuid=data.get("uuid", ""),
                            output_hint_tokens=_tokens_from_counts(cjk, other),
                        )
                        if record is not None:
                            records.append(record)
                            if request_id:
                                seen_request_ids.add(request_id)
                        continue
                    if etype != "system":
                        continue

                    usage = data.get("compactUsage")
                    if not isinstance(usage, dict):
                        continue
                    model = _resolve_model("", ctx.get("model", ""))
                    record = _build_record(
                        ts=data.get("timestamp", ""),
                        usage=usage,
                        model=model,
                        session_id=data.get("sessionId", ""),
                        cwd=data.get("cwd", ""),
                        agent_name=agent_name,
                        metadata={
                            "uuid": data.get("uuid", ""),
                            "source": "compact",
                            "credits": usage.get("credits"),
                            "modelRequestIds": data.get("modelRequestIds", []),
                        },
                    )
                    if record is not None:
                        records.append(record)
        except OSError as e:
            logger.warning("Qoder: failed to read %s: %s", fpath, e)
            continue

        new_context[rel_key] = ctx

    return records, new_positions, new_context, session_cwd


def _validated_positions(raw: object) -> dict[str, int]:
    positions: dict[str, int] = {}
    if not isinstance(raw, dict):
        return positions
    for key, pos in raw.items():
        try:
            positions[key] = int(pos)
        except (TypeError, ValueError):
            logger.debug("Qoder: dropping bad file_position for %r", key)
    return positions


class QoderCollector(BaseCollector):
    """Collect token usage from the Qoder international client's local data."""

    @property
    def name(self) -> str:
        return "qoder"

    def _runs_dir(self) -> Path:
        return _QODER_RUNS_DIR

    def _projects_dir(self) -> Path:
        return _QODER_PROJECTS_DIR

    async def collect(self) -> Sequence[TokenRecord]:
        state = self._load_state()
        runs_dir = self._runs_dir()
        projects_dir = self._projects_dir()

        log_positions = _validated_positions(state.get("log_positions"))
        transcript_positions = _validated_positions(state.get("transcript_positions"))
        transcript_context = {
            k: v for k, v in (state.get("transcript_context") or {}).items()
            if isinstance(v, dict)
        }
        if state.get("version") != _STATE_VERSION:
            # Parser learned new sources (1.2.x transcript assistant usage):
            # rewind transcript watermarks once so already-consumed files are
            # re-read (old compact rows dedupe via the DB unique index).
            transcript_positions = {}
            transcript_context = {}
        session_cwd: dict[str, str] = {
            k: v for k, v in (state.get("session_cwd") or {}).items()
            if isinstance(v, str)
        }

        records: list[TokenRecord] = []
        # Transcripts first: they feed the sessionId → cwd map the log
        # records are enriched from.
        if projects_dir.exists():
            transcript_records, transcript_positions, transcript_context, learned_cwd = (
                await asyncio.to_thread(
                    scan_qoder_transcripts,
                    projects_dir=projects_dir,
                    agent_name=self.name,
                    file_positions=transcript_positions,
                    file_context=transcript_context,
                )
            )
            records.extend(transcript_records)
            session_cwd.update(learned_cwd)
        else:
            logger.debug("Qoder: projects dir not found at %s", projects_dir)

        if runs_dir.exists():
            log_records, log_positions = await asyncio.to_thread(
                scan_qoder_logs,
                runs_dir=runs_dir,
                agent_name=self.name,
                file_positions=log_positions,
                session_cwd=session_cwd,
            )
            records.extend(log_records)
        else:
            logger.debug("Qoder: run logs dir not found at %s", runs_dir)

        # Prune deleted-file state so it can't grow without bound.
        existing_logs = {
            str(p.relative_to(runs_dir))
            for p in runs_dir.rglob("qodercli.log")
        } if runs_dir.exists() else set()
        existing_transcripts = {
            str(p.relative_to(projects_dir))
            for p in projects_dir.rglob("*.jsonl")
        } if projects_dir.exists() else set()

        # Always persist watermarks even without new records: this preserves
        # truncation resets and prevents re-scanning already-consumed files.
        self._save_state(
            {
                "version": _STATE_VERSION,
                "log_positions": {
                    k: v for k, v in log_positions.items() if k in existing_logs
                },
                "transcript_positions": {
                    k: v
                    for k, v in transcript_positions.items()
                    if k in existing_transcripts
                },
                "transcript_context": {
                    k: v
                    for k, v in transcript_context.items()
                    if k in existing_transcripts
                },
                "session_cwd": session_cwd,
            }
        )

        logger.info("Qoder: collected %d new records", len(records))
        return records

    def last_activity_hint(self) -> float | None:
        """Newest mtime among tracked transcripts / run logs.

        Covers in-flight tasks and long tool-call gaps where no token record
        has been written yet, so the status monitor keeps reporting running
        while Qoder is still working.
        """
        state = self._load_state()
        newest: float | None = None
        for state_key, root in (
            ("transcript_positions", self._projects_dir()),
            ("log_positions", self._runs_dir()),
        ):
            keys = state.get(state_key)
            if not isinstance(keys, dict):
                continue
            for rel in keys:
                try:
                    mtime = (root / rel).stat().st_mtime
                except OSError:
                    continue
                if newest is None or mtime > newest:
                    newest = mtime
        return newest
