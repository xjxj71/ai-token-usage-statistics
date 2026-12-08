"""SSE typed-event fanout (desktop widget feature)."""

import asyncio
import json

import pytest

from backend.api import stream


@pytest.mark.unit
async def test_notify_event_fans_out_to_all_subscribers():
    q1: asyncio.Queue = asyncio.Queue()
    q2: asyncio.Queue = asyncio.Queue()
    stream._subscribers.update({q1, q2})
    try:
        stream.notify_event({"type": "agent_status", "agents": []})
        assert q1.get_nowait() == {"type": "agent_status", "agents": []}
        assert q2.get_nowait() == {"type": "agent_status", "agents": []}
    finally:
        stream._subscribers.difference_update({q1, q2})


@pytest.mark.unit
async def test_notify_new_records_keeps_legacy_shape():
    q: asyncio.Queue = asyncio.Queue()
    stream._subscribers.add(q)
    try:
        stream.notify_new_records()
        assert q.get_nowait() == {"type": "new_records"}
    finally:
        stream._subscribers.discard(q)


async def _start_stream(monkeypatch) -> tuple:
    """Start the SSE generator with polling enabled; return (iterator, first-frame task)."""
    monkeypatch.setattr(stream, "is_polling_active", lambda: True)
    resp = await stream.stream_events()
    it = resp.body_iterator
    task = asyncio.create_task(anext(it))
    # Wait until the generator has subscribed its queue before notifying.
    for _ in range(100):
        if stream._subscribers:
            break
        await asyncio.sleep(0.01)
    assert stream._subscribers, "generator never subscribed"
    return it, task


async def _close_stream(it, task) -> None:
    """Close the generator and assert the subscriber queue was cleaned up."""
    if not task.done():
        task.cancel()
        try:
            await task
        except (asyncio.CancelledError, StopAsyncIteration):
            pass
    await it.aclose()
    assert not stream._subscribers


@pytest.mark.unit
async def test_stream_wire_format_new_records(monkeypatch):
    it, task = await _start_stream(monkeypatch)
    try:
        stream.notify_new_records()
        frame = await asyncio.wait_for(task, timeout=5)
        assert frame == 'data: {"type": "new_records"}\n\n'
    finally:
        await _close_stream(it, task)


@pytest.mark.unit
async def test_stream_heartbeat_frame(monkeypatch):
    monkeypatch.setattr(stream, "is_polling_active", lambda: True)
    monkeypatch.setattr(stream.settings, "poll_interval_seconds", 0)
    resp = await stream.stream_events()
    it = resp.body_iterator
    task = asyncio.create_task(anext(it))
    try:
        # Empty queue + zero timeout: first frame must be the heartbeat.
        frame = await asyncio.wait_for(task, timeout=5)
        assert frame == 'data: {"type": "heartbeat"}\n\n'
    finally:
        await _close_stream(it, task)


@pytest.mark.unit
async def test_stream_typed_event_passthrough(monkeypatch):
    it, task = await _start_stream(monkeypatch)
    try:
        payload = {"type": "agent_status", "agents": [{"agent": "zcode", "state": "running"}]}
        stream.notify_event(payload)
        frame = await asyncio.wait_for(task, timeout=5)
        assert json.loads(frame[len("data: "):].strip()) == payload
    finally:
        await _close_stream(it, task)


@pytest.mark.unit
async def test_stream_polling_disabled_single_frame(monkeypatch):
    monkeypatch.setattr(stream, "is_polling_active", lambda: False)
    resp = await stream.stream_events()
    frames = [f async for f in resp.body_iterator]
    assert len(frames) == 1
    assert json.loads(frames[0][len("data: "):].strip())["type"] == "polling_disabled"
    assert not stream._subscribers