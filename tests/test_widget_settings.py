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