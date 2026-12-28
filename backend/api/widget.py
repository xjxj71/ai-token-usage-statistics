"""Desktop-widget settings and app-theme endpoints."""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from backend.api.deps import require_local_or_key
from backend.api.stream import notify_event
from backend.maintenance import get_app_settings, update_app_settings

router = APIRouter(tags=["widget"])


@router.get("/widget/settings")
async def get_widget_settings():
    return get_app_settings()["widget"]


class WidgetSettingsUpdate(BaseModel):
    cards: list[str] | None = None
    agents: list[str] | None = None
    on_top: bool | None = None
    bounds: dict | None = None
    opacity: float | None = None
    auto_dock: bool | None = None
    dock: dict | None = None
    hotkey: str | None = None


@router.put("/widget/settings")
async def put_widget_settings(body: WidgetSettingsUpdate, request: Request):
    require_local_or_key(request)
    # exclude_unset：bounds/dock/hotkey 显式 null（重置/禁用）与未传要区分开
    widget_updates = body.model_dump(exclude_unset=True)
    if not widget_updates:
        # 空更新：跳过无意义的写盘与广播
        return {"status": "ok", "settings": get_app_settings()["widget"]}

    prev_hotkey = get_app_settings()["widget"].get("hotkey")
    hotkey_changed = "hotkey" in widget_updates
    if hotkey_changed:
        from backend import hotkey as hotkey_mod

        raw_hk = widget_updates["hotkey"]
        if raw_hk is None or raw_hk == "":
            new_hk = None
        else:
            try:
                new_hk = hotkey_mod.normalize_hotkey(raw_hk)
            except (ValueError, TypeError) as e:
                raise HTTPException(status_code=400, detail=f"invalid hotkey: {e}")
        widget_updates["hotkey"] = new_hk
        ok, err = hotkey_mod.update_active_hotkey(new_hk)
        if not ok:
            raise HTTPException(status_code=400, detail=err or "快捷键注册失败")

    try:
        effective = await update_app_settings({"widget": widget_updates})
    except (ValueError, RuntimeError) as e:
        if hotkey_changed:
            # 其他字段校验失败：撤销已切换的全局快捷键
            from backend import hotkey as hotkey_mod

            hotkey_mod.update_active_hotkey(prev_hotkey)
        raise HTTPException(status_code=400, detail=str(e))
    notify_event({"type": "settings_changed", "keys": ["widget"]})
    return {"status": "ok", "settings": effective["widget"]}


class ThemeUpdate(BaseModel):
    theme: str


@router.get("/theme")
async def get_theme():
    return {"theme": get_app_settings()["theme"]}


@router.put("/theme")
async def put_theme(body: ThemeUpdate, request: Request):
    require_local_or_key(request)
    try:
        effective = await update_app_settings({"theme": body.theme})
    except (ValueError, RuntimeError) as e:
        raise HTTPException(status_code=400, detail=str(e))
    notify_event({"type": "settings_changed", "keys": ["theme"]})
    return {"status": "ok", "theme": effective["theme"]}