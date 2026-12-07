"""Widget/theme settings store: defaults, partial merge, validation."""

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
def test_corrupt_file_falls_back_to_defaults(settings_file):
    settings_file.write_text(
        json.dumps({"widget": {"cards": "bad", "on_top": "yes"}, "theme": "x"}),
        encoding="utf-8",
    )
    s = maintenance.get_app_settings()
    assert s["theme"] == "amber"
    assert s["widget"]["cards"] == maintenance._DEFAULT_APP_SETTINGS["widget"]["cards"]
    assert s["widget"]["on_top"] is True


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