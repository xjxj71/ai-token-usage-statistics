"""SSE typed-event fanout (desktop widget feature)."""

import asyncio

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