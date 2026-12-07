"""Widget settings + theme HTTP surface."""

import asyncio

import pytest

from backend.api import stream

pytestmark = pytest.mark.integration


async def test_widget_settings_roundtrip(client):
    r = await client.get("/api/widget/settings")
    assert r.status_code == 200
    assert r.json()["on_top"] is True

    r = await client.put("/api/widget/settings", json={"cards": ["today_tokens"], "on_top": False})
    assert r.status_code == 200
    assert r.json()["settings"]["cards"] == ["today_tokens"]
    assert r.json()["settings"]["on_top"] is False

    r = await client.get("/api/widget/settings")
    assert r.json()["cards"] == ["today_tokens"]
    assert r.json()["on_top"] is False


async def test_widget_settings_invalid_400(client):
    r = await client.put("/api/widget/settings", json={"cards": ["bogus"]})
    assert r.status_code == 400


async def test_theme_roundtrip_and_sse(client):
    q: asyncio.Queue = asyncio.Queue()
    stream._subscribers.add(q)
    try:
        r = await client.put("/api/theme", json={"theme": "obsidian"})
        assert r.status_code == 200
        assert r.json()["theme"] == "obsidian"
        assert q.get_nowait() == {"type": "settings_changed", "keys": ["theme"]}
        r = await client.get("/api/theme")
        assert r.json()["theme"] == "obsidian"
    finally:
        stream._subscribers.discard(q)


async def test_theme_invalid_400(client):
    r = await client.put("/api/theme", json={"theme": "nope"})
    assert r.status_code == 400