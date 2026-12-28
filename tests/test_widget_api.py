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


async def test_widget_opacity_roundtrip(client):
    r = await client.put("/api/widget/settings", json={"opacity": 0.6})
    assert r.status_code == 200
    assert r.json()["settings"]["opacity"] == 0.6
    r = await client.get("/api/widget/settings")
    assert r.json()["opacity"] == 0.6


async def test_widget_opacity_invalid_400(client):
    r = await client.put("/api/widget/settings", json={"opacity": 0.1})
    assert r.status_code == 400


async def test_widget_dock_autodock_hotkey_roundtrip(client):
    dock = {"edge": "top", "monitor": "\\\\.\\DISPLAY1", "offset": 0.25}
    r = await client.put(
        "/api/widget/settings",
        json={"auto_dock": False, "dock": dock, "hotkey": "ctrl+shift+w"},
    )
    assert r.status_code == 200
    s = r.json()["settings"]
    assert s["auto_dock"] is False
    assert s["dock"] == dock
    assert s["hotkey"] == "Ctrl+Shift+W"  # 规范化

    r = await client.put("/api/widget/settings", json={"dock": None, "hotkey": ""})
    assert r.status_code == 200
    s = r.json()["settings"]
    assert s["dock"] is None
    assert s["hotkey"] is None

    r = await client.get("/api/widget/settings")
    assert r.json()["auto_dock"] is False


async def test_widget_dock_hotkey_invalid_400(client):
    for body in (
        {"dock": {"edge": "bottom", "monitor": "x", "offset": 0.5}},
        {"dock": {"edge": "left", "monitor": "x", "offset": 1.5}},
        {"dock": {"edge": "left", "monitor": 123, "offset": 0.5}},
        {"hotkey": "W"},
        {"hotkey": "Ctrl+"},
        {"auto_dock": [1]},
    ):
        r = await client.put("/api/widget/settings", json=body)
        assert r.status_code in (400, 422), body


async def test_widget_settings_invalid_400(client):
    q: asyncio.Queue = asyncio.Queue()
    stream._subscribers.add(q)
    try:
        r = await client.put("/api/widget/settings", json={"cards": ["bogus"]})
        assert r.status_code == 400
        assert q.empty()  # 失败路径不广播
    finally:
        stream._subscribers.discard(q)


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
    q: asyncio.Queue = asyncio.Queue()
    stream._subscribers.add(q)
    try:
        r = await client.put("/api/theme", json={"theme": "nope"})
        assert r.status_code == 400
        assert q.empty()  # 失败路径不广播
    finally:
        stream._subscribers.discard(q)


async def test_widget_settings_empty_body_noop(client):
    q: asyncio.Queue = asyncio.Queue()
    stream._subscribers.add(q)
    try:
        r = await client.put("/api/widget/settings", json={})
        assert r.status_code == 200
        assert r.json()["settings"] == (await client.get("/api/widget/settings")).json()
        assert q.empty()  # 空更新不写盘、不广播
    finally:
        stream._subscribers.discard(q)


async def test_widget_and_theme_put_remote_requires_key():
    from httpx import ASGITransport, AsyncClient

    from backend.main import app

    transport = ASGITransport(app=app, client=("10.0.0.5", 1234))
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.put("/api/widget/settings", json={"on_top": False})
        assert r.status_code == 403
        r = await c.put("/api/theme", json={"theme": "obsidian"})
        assert r.status_code == 403