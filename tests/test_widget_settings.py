"""Widget/theme settings store: defaults, partial merge, validation."""

import asyncio
import json

import pytest

from backend import maintenance


@pytest.fixture
def settings_file(tmp_path, monkeypatch):
    path = tmp_path / "app_settings.json"
    monkeypatch.setattr(maintenance, "_app_settings_path", lambda: path)
    return path


@pytest.mark.unit
def test_defaults_include_theme_and_widget(settings_file):
    s = maintenance.get_app_settings()
    assert s["theme"] == "amber"
    assert s["widget"]["cards"] == ["today_tokens", "today_cost", "cache_ratio", "request_count"]
    assert s["widget"]["agents"] == []
    assert s["widget"]["on_top"] is True
    assert s["widget"]["bounds"] is None
    assert s["widget"]["opacity"] == 1.0
    assert s["widget"]["auto_dock"] is True
    assert s["widget"]["dock"] is None
    assert s["widget"]["hotkey"] == "Ctrl+Alt+W"


@pytest.mark.unit
async def test_widget_partial_merge_and_persist(settings_file):
    await maintenance.update_app_settings({"widget": {"on_top": False}})
    await maintenance.update_app_settings({"widget": {"cards": ["today_tokens"]}})
    s = maintenance.get_app_settings()
    assert s["widget"]["on_top"] is False
    assert s["widget"]["cards"] == ["today_tokens"]
    assert s["widget"]["agents"] == []  # 未触碰的字段保持


@pytest.mark.unit
async def test_widget_rejects_invalid(settings_file):
    with pytest.raises(ValueError):
        await maintenance.update_app_settings({"widget": {"cards": ["nope"]}})
    with pytest.raises(ValueError):
        await maintenance.update_app_settings({"widget": {"agents": ["not-an-agent"]}})
    with pytest.raises(ValueError):
        await maintenance.update_app_settings({"widget": {"bounds": {"x": "1"}}})
    with pytest.raises(ValueError):
        await maintenance.update_app_settings({"widget": {"on_top": "yes"}})
    with pytest.raises(ValueError):
        await maintenance.update_app_settings({"theme": "nope"})


@pytest.mark.unit
async def test_bounds_roundtrip_and_reset(settings_file):
    b = {"x": 10, "y": 20, "width": 320, "height": 480}
    await maintenance.update_app_settings({"widget": {"bounds": b}})
    assert maintenance.get_app_settings()["widget"]["bounds"] == b
    await maintenance.update_app_settings({"widget": {"bounds": None}})
    assert maintenance.get_app_settings()["widget"]["bounds"] is None


@pytest.mark.unit
async def test_opacity_roundtrip(settings_file):
    await maintenance.update_app_settings({"widget": {"opacity": 0.6}})
    s = maintenance.get_app_settings()
    assert s["widget"]["opacity"] == 0.6
    assert s["widget"]["on_top"] is True  # 未触碰的字段保持
    # 区间端点合法
    await maintenance.update_app_settings({"widget": {"opacity": 0.3}})
    assert maintenance.get_app_settings()["widget"]["opacity"] == 0.3
    await maintenance.update_app_settings({"widget": {"opacity": 1.0}})
    assert maintenance.get_app_settings()["widget"]["opacity"] == 1.0


@pytest.mark.unit
async def test_opacity_rejects_invalid(settings_file):
    for bad in (0.1, 1.5, "x", True):
        with pytest.raises(ValueError):
            await maintenance.update_app_settings({"widget": {"opacity": bad}})


@pytest.mark.unit
def test_corrupt_file_falls_back_to_defaults(settings_file):
    settings_file.write_text(
        json.dumps(
            {"widget": {"cards": "bad", "on_top": "yes", "opacity": "bad"}, "theme": "x"}
        ),
        encoding="utf-8",
    )
    s = maintenance.get_app_settings()
    assert s["theme"] == "amber"
    assert s["widget"]["cards"] == maintenance._DEFAULT_APP_SETTINGS["widget"]["cards"]
    assert s["widget"]["on_top"] is True
    assert s["widget"]["opacity"] == 1.0


@pytest.mark.unit
def test_unhashable_agents_tolerated_on_read(settings_file):
    settings_file.write_text(
        json.dumps({"widget": {"agents": [{}]}}), encoding="utf-8"
    )
    s = maintenance.get_app_settings()
    assert s["widget"]["agents"] == []


@pytest.mark.unit
async def test_unhashable_agents_rejected_on_put(settings_file):
    with pytest.raises(ValueError):
        await maintenance.update_app_settings({"widget": {"agents": [[]]}})


@pytest.mark.unit
def test_returned_lists_not_aliasing_defaults(settings_file):
    # 无文件时 raw 即默认 dict 本身（重建分支）；widget 非 dict 时走早退分支，
    # 后者才是别名污染源，两种路径都覆盖。断言用字面量而非引用默认值，
    # 避免默认值被污染后等式比较恒真。
    for payload in (None, {"widget": None}):
        if payload is not None:
            settings_file.write_text(json.dumps(payload), encoding="utf-8")
        s = maintenance.get_app_settings()
        s["widget"]["cards"].append("x")
        s["widget"]["agents"].append("y")
        s2 = maintenance.get_app_settings()
        assert s2["widget"]["cards"] == [
            "today_tokens", "today_cost", "cache_ratio", "request_count"
        ]
        assert s2["widget"]["agents"] == []
        assert "x" not in s2["widget"]["cards"]
        assert "y" not in s2["widget"]["agents"]


@pytest.mark.unit
async def test_agents_happy_path_read_and_put(settings_file):
    settings_file.write_text(
        json.dumps({"widget": {"agents": ["claude-code", "bogus", {}]}}),
        encoding="utf-8",
    )
    # 读路径：合法 id 保留，非法（未注册 / 不可哈希）过滤
    assert maintenance.get_app_settings()["widget"]["agents"] == ["claude-code"]
    # PUT 路径：合法列表严格校验通过并持久化
    await maintenance.update_app_settings({"widget": {"agents": ["claude-code", "zcode"]}})
    assert maintenance.get_app_settings()["widget"]["agents"] == ["claude-code", "zcode"]


@pytest.mark.unit
async def test_unknown_widget_key_rejected(settings_file):
    with pytest.raises(ValueError):
        await maintenance.update_app_settings({"widget": {"foo": 1}})


@pytest.mark.unit
async def test_widget_non_dict_rejected(settings_file):
    with pytest.raises(ValueError):
        await maintenance.update_app_settings({"widget": "bad"})


@pytest.mark.unit
async def test_concurrent_updates_no_lost_write(settings_file):
    # 读文件与写盘之间会让出事件循环（to_thread）；无锁时三个并发更新
    # 各自读到同一旧快照，后写覆盖先写 → 丢失更新。
    await asyncio.gather(
        maintenance.update_app_settings({"theme": "obsidian"}),
        maintenance.update_app_settings({"widget": {"on_top": False}}),
        maintenance.update_app_settings({"widget": {"cards": ["today_tokens"]}}),
    )
    s = maintenance.get_app_settings()
    assert s["theme"] == "obsidian"
    assert s["widget"]["on_top"] is False
    assert s["widget"]["cards"] == ["today_tokens"]
