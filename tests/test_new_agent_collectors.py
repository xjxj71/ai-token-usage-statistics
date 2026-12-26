"""Tests for the newly added agent collectors."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from backend.collectors.copilot import CopilotCollector
from backend.collectors.gemini_cli import GeminiCliCollector
from backend.collectors.qwen_code import QwenCodeCollector


@pytest.fixture(autouse=True)
def _state_file(tmp_path, monkeypatch):
    from backend.config import settings

    monkeypatch.setattr(settings, "collector_state_path", tmp_path / "state.json")


def _write_jsonl(path: Path, rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8"
    )


# ── Qwen Code ──────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_qwen_code_telemetry_preferred_over_assistant_metadata(tmp_path, monkeypatch):
    qwen_home = tmp_path / ".qwen"
    monkeypatch.setenv("QWEN_HOME", str(qwen_home))
    chat = qwen_home / "projects" / "p1" / "chats" / "s1.jsonl"
    _write_jsonl(chat, [
        {
            "uuid": "evt-1",
            "sessionId": "s1",
            "timestamp": "2026-12-01T10:00:00.000Z",
            "type": "system",
            "cwd": r"C:\repo\myproj",
            "subtype": "ui_telemetry",
            "systemPayload": {"uiEvent": {
                "event.name": "qwen-code.api_response",
                "model": "coder-model",
                "input_token_count": 1000,
                "output_token_count": 100,
                "cached_content_token_count": 800,
                "thoughts_token_count": 20,
                "response_id": "resp-1",
            }},
        },
        {
            "uuid": "asst-1",
            "parentUuid": "evt-1",
            "sessionId": "s1",
            "timestamp": "2026-12-01T10:00:00.200Z",
            "type": "assistant",
            "cwd": r"C:\repo\myproj",
            "model": "coder-model",
            "usageMetadata": {
                "promptTokenCount": 1000,
                "candidatesTokenCount": 100,
                "cachedContentTokenCount": 800,
                "thoughtsTokenCount": 20,
            },
        },
    ])
    collector = QwenCodeCollector()
    records = await collector.collect()
    assert len(records) == 1
    r = records[0]
    assert r.agent == "qwen-code"
    assert r.timestamp == "2026-12-01T10:00:00Z"
    assert r.session_id == "s1"
    assert r.project == "myproj"
    assert (r.input_tokens, r.output_tokens, r.cache_read_tokens) == (200, 100, 800)
    assert r.reasoning_tokens == 20
    assert r.model == "coder-model"

    # Unchanged -> nothing new.
    assert await collector.collect() == []

    # Appended response is picked up incrementally.
    with chat.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps({
            "uuid": "evt-2",
            "sessionId": "s1",
            "timestamp": "2026-12-01T10:01:00Z",
            "type": "system",
            "subtype": "ui_telemetry",
            "systemPayload": {"uiEvent": {
                "event.name": "qwen-code.api_response",
                "model": "coder-model",
                "input_token_count": 500,
                "output_token_count": 50,
                "cached_content_token_count": 400,
                "thoughts_token_count": 0,
                "response_id": "resp-2",
            }},
        }) + "\n")
    more = await collector.collect()
    assert len(more) == 1
    assert (more[0].input_tokens, more[0].output_tokens, more[0].cache_read_tokens) == (
        100, 50, 400,
    )


@pytest.mark.asyncio
async def test_qwen_code_assistant_fallback_when_no_telemetry(tmp_path, monkeypatch):
    qwen_home = tmp_path / ".qwen"
    monkeypatch.setenv("QWEN_HOME", str(qwen_home))
    chat = qwen_home / "projects" / "p1" / "chats" / "s2.jsonl"
    _write_jsonl(chat, [{
        "uuid": "asst-2",
        "sessionId": "s2",
        "timestamp": "2026-11-01T00:00:00Z",
        "type": "assistant",
        "cwd": "/home/me/proj2",
        "model": "qwen3-coder-plus",
        "usageMetadata": {
            "promptTokenCount": 500,
            "candidatesTokenCount": 50,
            "cachedContentTokenCount": 400,
            "thoughtsTokenCount": 5,
        },
    }])
    records = await QwenCodeCollector().collect()
    assert len(records) == 1
    r = records[0]
    assert (r.input_tokens, r.output_tokens, r.cache_read_tokens) == (100, 50, 400)
    assert r.project == "proj2"
    assert r.model == "qwen3-coder-plus"


# ── Gemini CLI ─────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_gemini_cli_reads_jsonl_messages_with_usage(tmp_path, monkeypatch):
    monkeypatch.setenv("GEMINI_CLI_HOME", str(tmp_path))
    chat = tmp_path / ".gemini" / "tmp" / "abc123" / "chats" / "session-2026-12-01T10-00-12345678.jsonl"
    _write_jsonl(chat, [
        {
            "sessionId": "gem-s1",
            "projectHash": "abc123",
            "startTime": "2026-12-01T10:00:00Z",
            "directories": ["/work/myrepo"],
        },
        {
            "id": "m1",
            "type": "gemini",
            "timestamp": "2026-12-01T10:00:05Z",
            "content": "hi",
            "model": "gemini-2.5-pro",
            "tokens": {
                "input": 1000,
                "output": 200,
                "cached": 700,
                "thoughts": 50,
                "tool": 10,
                "total": 1250,
            },
        },
        {"id": "m2", "type": "user", "timestamp": "2026-12-01T10:00:06Z", "content": "x"},
    ])
    collector = GeminiCliCollector()
    records = await collector.collect()
    assert len(records) == 1
    r = records[0]
    assert r.agent == "gemini-cli"
    assert r.session_id == "gem-s1"
    assert r.model == "gemini-2.5-pro"
    assert r.project == "myrepo"
    assert (r.input_tokens, r.output_tokens, r.cache_read_tokens) == (300, 200, 700)
    assert r.reasoning_tokens == 50
    assert await collector.collect() == []


@pytest.mark.asyncio
async def test_gemini_cli_reads_legacy_json_session(tmp_path, monkeypatch):
    monkeypatch.setenv("GEMINI_CLI_HOME", str(tmp_path))
    legacy = tmp_path / ".gemini" / "tmp" / "abc" / "chats" / "session-old.json"
    legacy.parent.mkdir(parents=True, exist_ok=True)
    legacy.write_text(json.dumps({
        "sessionId": "gem-old",
        "projectHash": "abc",
        "startTime": "2026-11-01T00:00:00Z",
        "messages": [
            {
                "id": "m1",
                "type": "gemini",
                "timestamp": "2026-11-01T00:00:01Z",
                "model": "gemini-2.5-flash",
                "tokens": {"input": 400, "output": 80, "cached": 300, "total": 480},
            }
        ],
    }), encoding="utf-8")
    records = await GeminiCliCollector().collect()
    assert len(records) == 1
    r = records[0]
    assert r.session_id == "gem-old"
    assert (r.input_tokens, r.output_tokens, r.cache_read_tokens) == (100, 80, 300)


# ── GitHub Copilot CLI ─────────────────────────────────────────


@pytest.mark.asyncio
async def test_copilot_usage_record_events_preferred_over_shutdown(tmp_path, monkeypatch):
    root = tmp_path / ".copilot"
    monkeypatch.setenv("COPILOT_HOME", str(root))
    events = root / "session-state" / "session-1" / "events.jsonl"
    _write_jsonl(events, [
        {
            "type": "session.start",
            "timestamp": "2026-12-01T10:00:00.000Z",
            "data": {"cwd": "/work/copilot-proj"},
        },
        {
            "type": "session.usage_record",
            "id": "rec-1",
            "timestamp": "2026-12-01T10:00:05.000Z",
            "data": {"usage": {
                "model": "claude-sonnet-4.5-1m",
                "inputTokens": 1000,
                "outputTokens": 100,
                "cacheReadTokens": 600,
                "cacheWriteTokens": 50,
                "reasoningTokens": 10,
            }},
        },
        {
            "type": "session.shutdown",
            "timestamp": "2026-12-01T10:05:00.000Z",
            "data": {"modelMetrics": {
                "claude-sonnet-4.5": {
                    "usage": {
                        "inputTokens": 1000,
                        "outputTokens": 100,
                        "cacheReadTokens": 600,
                        "cacheWriteTokens": 50,
                        "reasoningTokens": 10,
                    },
                    "requests": {"count": 1},
                }
            }},
        },
    ])
    collector = CopilotCollector()
    records = await collector.collect()
    assert len(records) == 1
    r = records[0]
    assert r.agent == "github-copilot"
    assert r.model == "claude-sonnet-4.5"
    assert r.session_id == "session-1"
    assert r.project == "copilot-proj"
    assert (r.input_tokens, r.output_tokens, r.cache_read_tokens, r.cache_write_tokens) == (
        350, 100, 600, 50,
    )
    assert r.reasoning_tokens == 10
    assert await collector.collect() == []


@pytest.mark.asyncio
async def test_copilot_shutdown_model_metrics_fallback(tmp_path, monkeypatch):
    root = tmp_path / ".copilot"
    monkeypatch.setenv("COPILOT_HOME", str(root))
    events = root / "session-state" / "session-2" / "events.jsonl"
    _write_jsonl(events, [
        {
            "type": "session.start",
            "timestamp": "2026-12-01T10:00:00.000Z",
            "data": {"cwd": r"D:\src\copilot-app"},
        },
        {
            "type": "session.shutdown",
            "id": "sd-1",
            "timestamp": "2026-12-01T10:05:00.000Z",
            "data": {"modelMetrics": {
                "gpt-5.2": {
                    "usage": {
                        "inputTokens": 2000,
                        "outputTokens": 300,
                        "cacheReadTokens": 1500,
                        "cacheWriteTokens": 0,
                        "reasoningTokens": 20,
                    },
                    "requests": {"count": 3},
                },
                "empty-model": {"usage": {}, "requests": {"count": 0}},
            }},
        },
    ])
    records = await CopilotCollector().collect()
    assert len(records) == 1
    r = records[0]
    assert r.model == "gpt-5.2"
    assert r.timestamp == "2026-12-01T10:05:00Z"
    assert r.project == "copilot-app"
    assert (r.input_tokens, r.output_tokens, r.cache_read_tokens) == (500, 300, 1500)
    assert r.reasoning_tokens == 20


# ── Cline family (Cline / Roo Code / Kilo Code) ────────────────


def _write_task_store(root: Path, task_id: str, messages: list[dict], *, meta=None, hist=None):
    task_dir = root / "tasks" / task_id
    task_dir.mkdir(parents=True, exist_ok=True)
    (task_dir / "ui_messages.json").write_text(
        json.dumps(messages, ensure_ascii=False), encoding="utf-8"
    )
    if meta is not None:
        (task_dir / "task_metadata.json").write_text(
            json.dumps(meta, ensure_ascii=False), encoding="utf-8"
        )
    if hist is not None:
        (task_dir / "history_item.json").write_text(
            json.dumps(hist, ensure_ascii=False), encoding="utf-8"
        )


@pytest.mark.asyncio
async def test_cline_task_ui_messages_usage_and_model_timeline(tmp_path, monkeypatch):
    from backend.collectors.cline import ClineCollector

    root = tmp_path / "cline-data"
    monkeypatch.setenv("CLINE_DATA_DIR", str(root))
    monkeypatch.setattr("backend.collectors.cline_family.vscode_global_storage_roots", list)

    ts1 = 1764576000000  # 2025-12-01T08:00:00Z
    ts2 = 1764576600000
    _write_task_store(
        root, "task-1",
        [
            {"ts": ts1, "type": "say", "say": "api_req_started", "text": json.dumps({
                "tokensIn": 1000, "tokensOut": 100, "cacheWrites": 20, "cacheReads": 300,
                "cost": 0.0123,
            })},
            {"ts": ts1 + 1000, "type": "say", "say": "api_req_finished", "text": "done"},
            {"ts": ts2, "type": "say", "say": "subagent_usage", "text": json.dumps({
                "tokensIn": 200, "tokensOut": 50, "cacheWrites": 0, "cacheReads": 100,
                "cost": 0.001,
            })},
        ],
        meta={"model_usage": [
            {"ts": ts1 - 10000, "model_id": "claude-sonnet-4.5"},
            {"ts": ts2 - 5000, "model_id": "gpt-5.2"},
        ]},
        hist={"workspace": "/work/myproject"},
    )
    collector = ClineCollector()
    records = await collector.collect()
    assert len(records) == 2
    r1, r2 = records
    assert r1.agent == "cline"
    assert r1.session_id == "task-1"
    assert r1.project == "myproject"
    assert r1.model == "claude-sonnet-4.5"
    assert r1.timestamp == "2025-12-01T08:00:00.000Z"
    assert (r1.input_tokens, r1.output_tokens, r1.cache_read_tokens, r1.cache_write_tokens) == (
        1000, 100, 300, 20,
    )
    assert r2.model == "gpt-5.2"
    assert (r2.input_tokens, r2.output_tokens) == (200, 50)
    assert await collector.collect() == []

    # Rewritten ui_messages: only the changed task is re-emitted, with final tokens.
    _write_task_store(
        root, "task-1",
        [
            {"ts": ts1, "type": "say", "say": "api_req_started", "text": json.dumps({
                "tokensIn": 1500, "tokensOut": 120, "cacheWrites": 20, "cacheReads": 400,
                "cost": 0.02,
            })},
        ],
        meta={"model_usage": [{"ts": ts1 - 10000, "model_id": "claude-sonnet-4.5"}]},
        hist={"workspace": "/work/myproject"},
    )
    records = await collector.collect()
    assert len(records) == 1
    assert records[0].timestamp == "2025-12-01T08:00:00.000Z"
    assert (records[0].input_tokens, records[0].cache_read_tokens) == (1500, 400)


@pytest.mark.asyncio
async def test_roo_code_reads_tasks_from_global_storage(tmp_path, monkeypatch):
    from backend.collectors.roo_code import RooCodeCollector

    gs = tmp_path / "globalStorage"
    root = gs / "RooVeterinaryInc.roo-cline"
    root.mkdir(parents=True)
    monkeypatch.setattr(
        "backend.collectors.cline_family.vscode_global_storage_roots", lambda: [gs]
    )
    monkeypatch.setattr("backend.collectors.roo_code.Path.home", lambda: tmp_path / "nohome")
    ts = 1764576000000
    _write_task_store(
        root, "roo-task",
        [{"ts": ts, "type": "say", "say": "api_req_started", "text": json.dumps({
            "tokensIn": 500, "tokensOut": 60, "cacheWrites": 0, "cacheReads": 50,
        })}],
        hist={"workspace": "/work/roo-proj", "modelId": "claude-sonnet-4.5"},
    )
    records = await RooCodeCollector().collect()
    assert len(records) == 1
    r = records[0]
    assert r.agent == "roo-code"
    assert r.session_id == "roo-task"
    assert r.project == "roo-proj"
    assert r.model == "claude-sonnet-4.5"
    assert (r.input_tokens, r.output_tokens, r.cache_read_tokens) == (500, 60, 50)


@pytest.mark.asyncio
async def test_kilo_code_new_sqlite_database(tmp_path, monkeypatch):
    import sqlite3

    from backend.collectors.kilo_code import KiloCodeCollector

    monkeypatch.setattr(KiloCodeCollector, "_roots", lambda self: [])
    db_path = tmp_path / "kilo.db"
    conn = sqlite3.connect(db_path)
    conn.executescript("""
        CREATE TABLE message (
            id TEXT PRIMARY KEY,
            session_id TEXT,
            time_created INTEGER,
            data TEXT
        );
    """)
    conn.execute(
        "INSERT INTO message VALUES (?, ?, ?, ?)",
        (
            "m1", "sess-k", 1764576000000,
            json.dumps({
                "role": "assistant",
                "providerID": "anthropic",
                "modelID": "claude-sonnet-4.5",
                "tokens": {
                    "input": 1000, "output": 100, "reasoning": 10,
                    "cache": {"read": 600, "write": 50},
                },
                "time": {"created": 1764576000000},
            }, separators=(",", ":")),
        ),
    )
    conn.commit()
    conn.close()
    monkeypatch.setenv("KILO_DB", str(db_path))

    records = await KiloCodeCollector().collect()
    assert len(records) == 1
    r = records[0]
    assert r.agent == "kilo-code"
    assert r.session_id == "sess-k"
    assert r.model == "anthropic/claude-sonnet-4.5"
    assert (r.input_tokens, r.output_tokens, r.cache_read_tokens, r.cache_write_tokens) == (
        1000, 100, 600, 50,
    )
    assert r.reasoning_tokens == 10


# ── Continue / Aider ───────────────────────────────────────────


@pytest.mark.asyncio
async def test_continue_emits_cumulative_usage_deltas(tmp_path, monkeypatch):
    from backend.collectors.continue_agent import ContinueCollector

    root = tmp_path / ".continue"
    sessions = root / "sessions"
    sessions.mkdir(parents=True)
    monkeypatch.setenv("CONTINUE_GLOBAL_DIR", str(root))
    (sessions / "sessions.json").write_text(json.dumps([
        {"sessionId": "c1", "title": "t", "dateCreated": "1764576000000", "workspaceDirectory": "/work/cont-proj", "messageCount": 1}
    ]), encoding="utf-8")
    session_file = sessions / "c1.json"
    session_file.write_text(json.dumps({
        "sessionId": "c1",
        "title": "t",
        "workspaceDirectory": "/work/cont-proj",
        "chatModelTitle": "claude-sonnet-4.5",
        "history": [],
        "usage": {
            "promptTokens": 1000,
            "completionTokens": 200,
            "totalCost": 0.05,
            "promptTokensDetails": {"cachedTokens": 600, "cacheWriteTokens": 100},
        },
    }), encoding="utf-8")
    collector = ContinueCollector()
    records = await collector.collect()
    assert len(records) == 1
    r = records[0]
    assert r.agent == "continue"
    assert r.session_id == "c1"
    assert r.project == "cont-proj"
    assert r.model == "claude-sonnet-4.5"
    assert r.timestamp == "2025-12-01T08:00:00.000Z"
    assert (r.input_tokens, r.output_tokens, r.cache_read_tokens, r.cache_write_tokens) == (
        300, 200, 600, 100,
    )
    assert await collector.collect() == []

    # Cumulative counters grew: only the increment is written.
    session_file.write_text(json.dumps({
        "sessionId": "c1",
        "title": "t",
        "workspaceDirectory": "/work/cont-proj",
        "chatModelTitle": "claude-sonnet-4.5",
        "history": [],
        "usage": {
            "promptTokens": 1500,
            "completionTokens": 300,
            "totalCost": 0.08,
            "promptTokensDetails": {"cachedTokens": 900, "cacheWriteTokens": 100},
        },
    }), encoding="utf-8")
    records = await collector.collect()
    assert len(records) == 1
    r = records[0]
    assert (r.input_tokens, r.output_tokens, r.cache_read_tokens, r.cache_write_tokens) == (
        200, 100, 300, 0,
    )


@pytest.mark.asyncio
async def test_aider_reads_analytics_jsonl_message_send(tmp_path, monkeypatch):
    from backend.collectors.aider import AiderCollector

    log = tmp_path / "aider-analytics.jsonl"
    monkeypatch.setenv("AIDER_ANALYTICS_LOG", str(log))
    log.write_text(
        json.dumps({"event": "launched", "properties": {}, "time": 1764575999}) + "\n" +
        json.dumps({"event": "message_send", "properties": {
            "main_model": "gpt-4o", "prompt_tokens": 500, "completion_tokens": 100, "cost": 0.01,
        }, "time": 1764576000}) + "\n" +
        json.dumps({"event": "message_send", "properties": {
            "main_model": "gpt-4o", "prompt_tokens": 700, "completion_tokens": 50, "cost": 0.02,
        }, "time": 1764576000}) + "\n",
        encoding="utf-8",
    )
    collector = AiderCollector()
    records = await collector.collect()
    assert len(records) == 2
    assert all(r.agent == "aider" for r in records)
    assert [r.model for r in records] == ["gpt-4o", "gpt-4o"]
    assert records[0].timestamp != records[1].timestamp
    assert (records[0].input_tokens, records[0].output_tokens) == (500, 100)
    assert (records[1].input_tokens, records[1].output_tokens) == (700, 50)
    assert await collector.collect() == []

    with log.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps({"event": "message_send", "properties": {
            "main_model": "gpt-4o", "prompt_tokens": 300, "completion_tokens": 20, "cost": 0.005,
        }, "time": 1764576001}) + "\n")
    more = await collector.collect()
    assert len(more) == 1
    assert (more[0].input_tokens, more[0].output_tokens) == (300, 20)


# ── Cursor / Windsurf / Trae / Qoder CN ───────────────────────


def _make_bubble_db(db_path: Path, rows: list[tuple[str, dict]], *, workspace_map=None):
    import sqlite3

    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path)
    conn.execute("CREATE TABLE IF NOT EXISTS cursorDiskKV (key TEXT PRIMARY KEY, value TEXT)")
    for key, value in rows:
        conn.execute(
            "INSERT OR REPLACE INTO cursorDiskKV VALUES (?, ?)",
            (key, json.dumps(value)),
        )
    conn.commit()
    conn.close()
    if workspace_map:
        user_dir = db_path.parent.parent
        for idx, (composer_id, folder) in enumerate(workspace_map.items()):
            ws_dir = user_dir / "workspaceStorage" / f"ws{idx}"
            ws_dir.mkdir(parents=True, exist_ok=True)
            (ws_dir / "workspace.json").write_text(json.dumps({"folder": folder}), encoding="utf-8")
            ws_db = ws_dir / "state.vscdb"
            wconn = sqlite3.connect(ws_db)
            wconn.execute("CREATE TABLE ItemTable (key TEXT UNIQUE, value BLOB)")
            wconn.execute(
                "INSERT INTO ItemTable VALUES (?, ?)",
                (
                    "composer.composerData",
                    json.dumps({"allComposers": [{"composerId": composer_id}]}).encode(),
                ),
            )
            wconn.commit()
            wconn.close()


@pytest.mark.asyncio
async def test_cursor_reads_bubble_token_count_and_usage(tmp_path, monkeypatch):
    from backend.collectors.cursor import CursorCollector

    db = tmp_path / "Cursor" / "User" / "globalStorage" / "state.vscdb"
    _make_bubble_db(
        db,
        [
            ("bubbleId:comp-1:b1", {
                "createdAt": "2026-12-01T10:00:00.000Z",
                "modelInfo": {"modelName": "claude-sonnet-4.5"},
                "tokenCount": {"inputTokens": 1000, "outputTokens": 200, "totalTokens": 1200},
            }),
            ("bubbleId:comp-1:b2", {
                "createdAt": "2026-12-01T10:01:00Z",
                "model": "gpt-5.2",
                "usage": {"input_tokens": 300, "output_tokens": 50},
            }),
            ("bubbleId:comp-1:b3", {"createdAt": "2026-12-01T10:02:00Z", "tokenCount": {"inputTokens": 0, "outputTokens": 0}}),
        ],
        workspace_map={"comp-1": "file:///C:/work/my-cursor-proj"},
    )
    monkeypatch.setenv("CURSOR_STATE_DB", str(db))
    collector = CursorCollector()
    records = await collector.collect()
    assert len(records) == 2
    r1, r2 = records
    assert r1.agent == "cursor"
    assert r1.session_id == "comp-1"
    assert r1.project == "my-cursor-proj"
    assert r1.model == "claude-sonnet-4.5"
    assert (r1.input_tokens, r1.output_tokens) == (1000, 200)
    assert r2.model == "gpt-5.2"
    assert (r2.input_tokens, r2.output_tokens) == (300, 50)
    assert await collector.collect() == []


@pytest.mark.asyncio
async def test_windsurf_reads_bubble_state_db(tmp_path, monkeypatch):
    from backend.collectors.windsurf import WindsurfCollector

    db = tmp_path / "Windsurf" / "User" / "globalStorage" / "state.vscdb"
    _make_bubble_db(db, [
        ("bubbleId:ws-comp:b1", {
            "createdAt": "2026-12-01T11:00:00Z",
            "model": "claude-sonnet-4.5",
            "tokenCount": {"inputTokens": 500, "outputTokens": 120, "totalTokens": 620},
        }),
    ])
    monkeypatch.setenv("WINDSURF_STATE_DB", str(db))
    records = await WindsurfCollector().collect()
    assert len(records) == 1
    r = records[0]
    assert r.agent == "windsurf"
    assert r.session_id == "ws-comp"
    assert (r.input_tokens, r.output_tokens) == (500, 120)


@pytest.mark.asyncio
async def test_trae_reads_memento_token_usage(tmp_path, monkeypatch):
    import sqlite3

    from backend.collectors.trae import TraeCollector

    user_dir = tmp_path / "Trae" / "User"
    db = user_dir / "globalStorage" / "state.vscdb"
    db.parent.mkdir(parents=True)
    data = {
        "list": [{
            "sessionId": "trae-s1",
            "updatedAt": 1764576000000,
            "messages": [{
                "role": "assistant",
                "timestamp": 1764576000000,
                "modelInfo": {"model_name": "deepseek-v3.1"},
                "tokenUsage": {"input": "1000.000", "output": "200.000"},
            }],
        }],
    }
    conn = sqlite3.connect(db)
    conn.execute("CREATE TABLE ItemTable (key TEXT UNIQUE, value BLOB)")
    conn.execute(
        "INSERT INTO ItemTable VALUES (?, ?)",
        ("memento/icube-ai-agent-storage", json.dumps(data).encode()),
    )
    conn.commit()
    conn.close()
    monkeypatch.setattr("backend.collectors.trae._user_dirs", lambda: [user_dir])
    records = await TraeCollector().collect()
    assert len(records) == 1
    r = records[0]
    assert r.agent == "trae"
    assert r.session_id == "trae-s1"
    assert r.model == "deepseek-v3.1"
    assert (r.input_tokens, r.output_tokens) == (1000, 200)


@pytest.mark.unit
def test_qoder_cn_name_and_env_root(tmp_path, monkeypatch):
    from backend.collectors.qoder_cn import QoderCnCollector

    monkeypatch.setenv("QODERCN_CONFIG_DIR", str(tmp_path / "qc"))
    c = QoderCnCollector()
    assert c.name == "qoder-cn"
    assert c._runs_dir() == tmp_path / "qc" / "logs" / "runs"
    assert c._projects_dir() == tmp_path / "qc" / "projects"



# ── WorkBuddy ──────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_workbuddy_raw_usage_and_subagent_rollup(tmp_path, monkeypatch):
    from backend.collectors.workbuddy import WorkBuddyCollector

    root = tmp_path / "wb"
    monkeypatch.setenv("WORKBUDDY_HOME", str(root))
    monkeypatch.setattr(
        "backend.collectors.workbuddy.Path.home", lambda: tmp_path / "nohome"
    )
    proj = root / "projects" / "-work-wb-proj"
    session = proj / "sess-wb.jsonl"
    session.parent.mkdir(parents=True)
    session.write_text(
        "\n".join(json.dumps(x) for x in [
            {"role": "user", "content": "hi", "timestamp": 1764575900000},
            {
                "id": "e1", "type": "message", "role": "assistant",
                "sessionId": "sess-wb", "cwd": r"C:\work\wb-proj",
                "timestamp": 1764576000000,
                "providerData": {
                    "model": "custom-local:claude-sonnet-4.5",
                    "messageId": "req-1",
                    "rawUsage": {
                        "prompt_tokens": 1000,
                        "prompt_cache_hit_tokens": 600,
                        "completion_tokens": 200,
                        "completion_tokens_details": {"reasoning_tokens": 50},
                    },
                },
            },
            {
                "id": "e2", "type": "message", "role": "assistant",
                "sessionId": "sess-wb", "cwd": r"C:\work\wb-proj",
                "timestamp": 1764576060000,
                "providerData": {
                    "model": "gpt-5.2",
                    "usage": {
                        "inputTokens": 500,
                        "outputTokens": 30,
                        "inputTokensDetails": [{"cached_tokens": 100}],
                        "outputTokensDetails": [{"reasoning_tokens": 7}],
                    },
                },
            },
        ]) + "\n",
        encoding="utf-8",
    )
    sub = proj / "sess-wb" / "subagents" / "agent-1.jsonl"
    sub.parent.mkdir(parents=True)
    sub.write_text(json.dumps({
        "id": "e3", "type": "function_call", "role": "assistant",
        "timestamp": 1764576120000,
        "providerData": {
            "model": "gpt-5.2",
            "rawUsage": {"prompt_tokens": 100, "completion_tokens": 20},
        },
    }) + "\n", encoding="utf-8")

    collector = WorkBuddyCollector()
    records = await collector.collect()
    assert len(records) == 3
    by_id = {(r.session_id, r.model, r.timestamp): r for r in records}
    r1 = by_id[("sess-wb", "claude-sonnet-4.5", "2025-12-01T08:00:00.000Z")]
    assert (r1.input_tokens, r1.output_tokens, r1.cache_read_tokens) == (400, 200, 600)
    assert r1.reasoning_tokens == 50
    assert r1.project == "wb-proj"
    r2 = by_id[("sess-wb", "gpt-5.2", "2025-12-01T08:01:00.000Z")]
    assert (r2.input_tokens, r2.output_tokens, r2.cache_read_tokens) == (400, 30, 100)
    assert r2.reasoning_tokens == 7
    r3 = by_id[("sess-wb", "gpt-5.2", "2025-12-01T08:02:00.000Z")]
    assert (r3.input_tokens, r3.output_tokens) == (100, 20)
    assert await collector.collect() == []


# ── DuMate / Doubao ────────────────────────────────────────────


@pytest.mark.asyncio
async def test_dumate_filters_qianfan_and_subtracts_reasoning(tmp_path, monkeypatch):
    import sqlite3

    from backend.collectors.dumate import DuMateCollector

    appdata = tmp_path / "appdata"
    db = (
        appdata / "qianfan-desktop-app" / "qianfan_desk_xdg" / "install-1"
        / "data" / "opencode" / "opencode.db"
    )
    db.parent.mkdir(parents=True)
    conn = sqlite3.connect(db)
    conn.executescript(
        "CREATE TABLE message (id TEXT PRIMARY KEY, session_id TEXT, "
        "time_created INTEGER, data TEXT);"
    )
    rows = [
        ("m1", "sess-d", 1764576000000, {
            "role": "assistant", "providerID": "QianfanPersonalQuota",
            "modelID": "ernie-x1",
            "tokens": {"input": 1000, "output": 888, "reasoning": 818,
                       "cache": {"read": 768, "write": 0}},
            "time": {"created": 1764576000000},
        }),
        ("m2", "sess-d", 1764576060000, {
            "role": "assistant", "providerID": "openai",
            "modelID": "gpt-5.2",
            "tokens": {"input": 100, "output": 10},
        }),
    ]
    for mid, sid, ts, payload in rows:
        conn.execute(
            "INSERT INTO message VALUES (?,?,?,?)",
            (mid, sid, ts, json.dumps(payload, separators=(",", ":"))),
        )
    conn.commit()
    conn.close()
    monkeypatch.setenv("APPDATA", str(appdata))
    monkeypatch.delenv("DUMATE_HOME", raising=False)
    records = await DuMateCollector().collect()
    assert len(records) == 1
    r = records[0]
    assert r.agent == "dumate"
    assert r.model == "qianfanpersonalquota/ernie-x1"
    assert r.session_id == "sess-d"
    assert (r.input_tokens, r.output_tokens, r.cache_read_tokens) == (1000, 70, 768)
    assert r.reasoning_tokens == 818


@pytest.mark.asyncio
async def test_doubao_trajectory_estimate(tmp_path, monkeypatch):
    from backend.collectors.doubao import DoubaoCollector

    base = tmp_path / "DoubaoUserData"
    traj = (
        base / "Default" / ".doubao" / "agent_mode" / "workspace" / ".sessions"
        / "sess-db" / "agents" / "main" / "system" / "trajectory.jsonl"
    )
    traj.parent.mkdir(parents=True)
    traj.write_text(
        json.dumps({"role": "user", "content": "你好世界"}) + "\n" +
        json.dumps({"role": "assistant", "content": "好的"}) + "\n",
        encoding="utf-8",
    )
    monkeypatch.setattr("backend.collectors.doubao._user_data_dirs", lambda: [base])
    collector = DoubaoCollector()
    records = await collector.collect()
    assert len(records) == 1
    r = records[0]
    assert r.agent == "doubao"
    assert r.session_id == "sess-db"
    assert r.model == "doubao-agent"
    assert r.input_tokens == 13200 + 4
    assert r.output_tokens == 2
    assert '"estimated": true' in r.raw_data
    assert await collector.collect() == []
