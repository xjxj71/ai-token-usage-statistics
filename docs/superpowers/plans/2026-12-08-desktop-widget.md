# 桌面小组件 实现计划

> **面向 AI 代理的工作者：** 必需子技能：使用 superpowers:subagent-driven-development（推荐）或 superpowers:executing-plans 逐任务实现此计划。步骤使用复选框（`- [ ]`）语法来跟踪进度。

**目标：** Windows 托盘右键可开关的置顶桌面小组件，展示勾选的统计卡片实时数据 + 勾选 agent 的会话状态（运行中/已完成/空闲）。

**架构：** 同一 exe 新增 `--widget` 子进程分支（pywebview 无边框置顶 WebView2 窗口加载 `/widget.html`）；后端新增 agent 状态监控（5s 推导 + SSE 推送）与 widget/theme 设置 API；前端 Svelte 5 多入口复用主题与 SSE 客户端。规格：`docs/superpowers/specs/2026-12-07-desktop-widget-design.md`（commit c227988）。

**技术栈：** FastAPI + aiosqlite + pystray（现有）；新增 pywebview>=5（EdgeChromium）、psutil；Svelte 5 runes + Vite 6 多入口 + Tailwind 3。

## 执行状态（2026-12-08 补记）

- **任务 0-11 全部完成**，每任务经规格+质量双审查（含修复复审）。关键 commit：SSE 48168ab/6d99a55；设置 2a3df6b/1b7eeed/55444f8；API 4b264df/24fe006；推导 62b6cd7/26d851a；信号源 1f709db/62a1f36；监控 fde08d7/8a75691；窗口层 1bfd672/1e0cbca/887cf49；前端数据层 78ce0bd/56df624/0d682dd；界面 f26db76/75d808b；打包 cf58748/9656cc2/ad91518；冒烟修复 5576033/8b26cc6/bf3eea5；测试隔离 51afe5c。
- **任务 12a 完成**：原生窗口冒烟 PASS（右下角渲染、4 卡+状态区+底栏）；bounds 持久化 PASS（SetWindowPos 后坐标精确落盘）；closing flush PASS（防抖窗内 WM_CLOSE 最终位置落盘）；进程表校准无误匹配/漏匹配；重建 0 ERROR；289 测试绿 + check 0 errors。
- **最终整体审查**：发现跨任务契约 bug I-1（PROCESS_PATTERNS 键 "open-code" ≠ 注册 id "opencode"，opencode 进程信号静默失效）——修复 + 键集契约测试 + 重建（见任务 5 勘误）。残留观察（hermes 非 dict 守卫已顺手修；App unused import、回滚 GET 序号）留后续。
- **任务 12b 完成**（用户授权「安装更新并发布」）：首轮安装实测项 1-4 PASS（真实数据口径精确吻合、设置持久化、主题实时跟随），项 5 发现**尺寸冷启动缩水缺陷**（pywebview create 落 Form.Size/outer、frameless 切边框保留客户区 → 每轮 −16/−39）。修复 2aca556（shown 后重施加尺寸，保存/恢复精确不动点，任意 DPI 成立；复审含安装器字节码直检）。重装修复版补测：连续 3 轮冷启动尺寸恒等、自定义 360×520 关闭后逐字段精确恢复、重复开启互斥体静默退出、WM_CLOSE 退出码 0——项 5/6/7 全 PASS；项 8 托盘菜单视觉留用户随手验证、项 9 单测覆盖。实测清单闭环。
- **任务 12c 完成**：合并 main（1d2055b，干净 merge）→ 合并态 293 测试绿 + ruff 0 错 → 推送 main + annotated tag v0.1.18（cf58748）→ GitHub Release（唯一资产 AI-Token-Usage-Setup-0.1.18.exe，21,599,809 字节）。首轮 CI（ubuntu）2 个 Windows 专属 ctypes 测试失败 → 088be76 加平台 skipif 修复重推。

**本机环境约定（来自项目记忆，务必遵守）：**
- Python 一律用 `./.venv-win/Scripts/python.exe`（Git Bash 里 `python` 不在 PATH）。
- 构建前 `export PATH="/f/Tools/InnoSetup:/f/nvm/nodejs:$PATH"`；`build_exe.py` 找不到 ISCC 会**警告后 exit 0 但不产安装器**——必须检查日志里的 `Successful compile`。
- 安装版在 `F:\ai-token-usage\ai-token-usage.exe` 运行并持有互斥体 `Local\AiTokenUsageStatistics`：**不要未经用户同意退出它**；新 exe 无法在它运行时做托盘冒烟（会弹浏览器退出）。`--widget` 子进程分支在主互斥体之前，不受此限制。
- Svelte 5 runes 共享模块必须是 `*.svelte.ts`，导入写显式扩展名（如 `"./theme.svelte.ts"`）。
- 自定义 CSS 类名避开 Tailwind 工具类重名（本计划全部用 `w-`/`s-`/`c-`/`q-`/`t-`/`g-` 前缀）。
- Vite dev 只绑 IPv6：用 `http://localhost:5173`，不是 127.0.0.1。
- 本机 WebView2 里 `prefers-reduced-motion: reduce` 为真——小组件不做任何自主循环动画（运行中状态点为静态发光，无动画）。

---

## 文件结构

**后端（创建）**
- `backend/monitor/__init__.py` — 空包标记
- `backend/monitor/agent_status.py` — 状态推导 + 信号采集 + 5s 监控循环（单一职责：agent 会话状态）
- `backend/api/agent_status.py` — `GET /api/agent-status`
- `backend/api/widget.py` — `GET/PUT /api/widget/settings`、`GET/PUT /api/theme`
- `backend/widget_manager.py` — 托盘侧子进程生命周期（Popen/terminate/守护线程）
- `backend/widget_process.py` — `--widget` 子进程入口（pywebview 窗口、bounds 持久化、js_api）

**后端（修改）**
- `backend/api/stream.py` — 队列载荷 bool→dict，新增 `notify_event()`
- `backend/maintenance.py` — 设置默认值/校验扩展 theme + widget
- `backend/config.py` — 4 个状态阈值
- `backend/main.py` — 注册 2 个新路由 + lifespan 启停监控
- `backend/collectors/base.py` — 可选钩子 `last_activity_hint()`
- `backend/collectors/claude_code.py` — 实现钩子（会话文件 mtime）
- `backend/tray_app.py` — `--widget` 分支 + 托盘菜单项 + 退出清理

**前端（创建）**
- `frontend/widget.html`、`frontend/src/widget-main.ts`、`frontend/src/Widget.svelte`
- `frontend/src/components/widget/WidgetCard.svelte`、`AgentStatusRow.svelte`、`WidgetSettings.svelte`

**前端（修改）**
- `frontend/vite.config.ts` — 多入口
- `frontend/src/api/client.ts` — 新 fetcher + `createEventSource` 第 4 参 `onEvent`
- `frontend/src/theme.svelte.ts` — `applyRemoteTheme()` + `setTheme()` 后端同步
- `frontend/src/App.svelte` — onMount 挂 `onEvent` 处理远端主题

**打包/测试**
- `pyproject.toml`（+pywebview、psutil）、`build/tray_app.spec`（hiddenimports/binaries）
- `tests/test_stream_events.py`、`tests/test_widget_settings.py`、`tests/test_widget_api.py`、`tests/test_agent_status.py`、`tests/test_widget_manager.py`

---

### 任务 0：分支与依赖

**文件：**
- 修改：`pyproject.toml:6-16`（dependencies）

- [ ] **步骤 1：从 feat/ui-themes 创建开发分支**

```bash
cd "D:\research project\ai-token-usage-statistics"
git checkout -b feat/desktop-widget
```

预期：`Switched to a new branch 'feat/desktop-widget'`（包含规格 commit c227988）。

- [ ] **步骤 2：pyproject.toml dependencies 追加两项**

在 `"pillow>=10.0.0",` 之后加：

```toml
    "pywebview>=5.0",
    "psutil>=5.9",
```

- [ ] **步骤 3：安装到项目 venv（不全局安装）**

```bash
./.venv-win/Scripts/python.exe -m pip install -e ".[dev]"
```

预期：成功安装 pywebview、pythonnet、psutil 等；`Successfully installed ...`。

- [ ] **步骤 4：验证导入**

```bash
./.venv-win/Scripts/python.exe -c "import webview, psutil, clr; print('deps ok', webview.__version__ if hasattr(webview,'__version__') else 'n/a')"
```

预期：输出 `deps ok ...`，无 ImportError。

- [ ] **步骤 5：Commit**

```bash
git add pyproject.toml
git commit -m "chore: 新增 pywebview/psutil 依赖（桌面小组件准备）"
```

---

### 任务 1：SSE 泛化为 typed 事件

**文件：**
- 修改：`backend/api/stream.py:19-26,41-56`
- 测试：`tests/test_stream_events.py`（创建）

- [ ] **步骤 1：编写失败的测试**

创建 `tests/test_stream_events.py`：

```python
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
```

- [ ] **步骤 2：运行测试验证失败**

```bash
./.venv-win/Scripts/python.exe -m pytest tests/test_stream_events.py -v
```

预期：FAIL，`AttributeError: module 'backend.api.stream' has no attribute 'notify_event'`。

- [ ] **步骤 3：实现**

`backend/api/stream.py` 三处修改：

① 19-26 行替换为：

```python
# One queue per connected SSE client. A single shared asyncio.Event would let
# one client's clear() swallow notifications intended for other clients.
# Payload is a typed event dict (new_records / agent_status / settings_changed).
_subscribers: set[asyncio.Queue[dict]] = set()


def notify_event(payload: dict) -> None:
    """Fan out a typed SSE event to every connected client."""
    for q in list(_subscribers):
        q.put_nowait(payload)


def notify_new_records() -> None:
    """Called by the polling loop after a collection cycle with new records."""
    notify_event({"type": "new_records"})
```

② 41 行 `queue: asyncio.Queue[bool] = asyncio.Queue()` 改为：

```python
        queue: asyncio.Queue[dict] = asyncio.Queue()
```

③ 44-56 行 try 块内替换为（heartbeat/超时逻辑不变，载荷直接转发）：

```python
            while True:
                try:
                    # Heartbeat if no notification arrives within the poll
                    # interval — keeps proxies from closing the connection.
                    payload = await asyncio.wait_for(
                        queue.get(), timeout=settings.poll_interval_seconds
                    )
                    yield f"data: {json.dumps(payload)}\n\n"
                except TimeoutError:
                    yield f"data: {json.dumps({'type': 'heartbeat'})}\n\n"
```

（原 `if notified:` 分支删除；`except Exception` 分支保留不动。）

- [ ] **步骤 4：运行测试验证通过 + 回归**

```bash
./.venv-win/Scripts/python.exe -m pytest tests/test_stream_events.py tests/test_api.py -v
```

预期：全部 PASS（test_api.py 回归确认 new_records 行为不变）。

- [ ] **步骤 5：Commit**

```bash
git add backend/api/stream.py tests/test_stream_events.py
git commit -m "feat(sse): 事件队列泛化为 typed dict，新增 notify_event（小组件推送基础）"
```

---

### 任务 2：设置存储扩展 theme + widget

**文件：**
- 修改：`backend/maintenance.py:39-111`
- 测试：`tests/test_widget_settings.py`（创建）

- [ ] **步骤 1：编写失败的测试**

创建 `tests/test_widget_settings.py`：

```python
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
```

- [ ] **步骤 2：运行测试验证失败**

```bash
./.venv-win/Scripts/python.exe -m pytest tests/test_widget_settings.py -v
```

预期：FAIL，`KeyError: 'theme'` / `KeyError: 'widget'`。

- [ ] **步骤 3：实现**

`backend/maintenance.py`：

① 39-43 行 `_DEFAULT_APP_SETTINGS` 替换为：

```python
WIDGET_CARD_IDS = (
    "today_tokens", "today_cost", "cache_ratio",
    "request_count", "quota_summary", "agent_top",
)
THEME_IDS = ("classic", "obsidian", "daylight", "amber", "neon")

_DEFAULT_APP_SETTINGS: dict = {
    "retention_days": 0,  # 0 = keep raw records forever
    "backup_keep": 10,
    "auto_backup": True,
    "theme": "amber",
    "widget": {
        "cards": ["today_tokens", "today_cost", "cache_ratio", "request_count"],
        "agents": [],        # 空 = 默认「库里有数据的全部 agent」，由前端解析
        "on_top": True,
        "bounds": None,      # {x, y, width, height} 整数，或 None
    },
}
```

② `_read_app_settings_file` 之后新增两个函数：

```python
def _sanitize_widget(raw) -> dict:
    """Tolerant cleanup for values read from disk (corrupt → defaults)."""
    from backend.collectors.registry import COLLECTORS

    valid_agents = {c.name for c in COLLECTORS}
    w = dict(_DEFAULT_APP_SETTINGS["widget"])
    if not isinstance(raw, dict):
        return w
    if isinstance(raw.get("cards"), list):
        w["cards"] = [c for c in raw["cards"] if c in WIDGET_CARD_IDS]
    if isinstance(raw.get("agents"), list):
        w["agents"] = [a for a in raw["agents"] if a in valid_agents]
    if isinstance(raw.get("on_top"), bool):
        w["on_top"] = raw["on_top"]
    b = raw.get("bounds")
    if isinstance(b, dict) and all(
        isinstance(b.get(k), int) and not isinstance(b.get(k), bool)
        for k in ("x", "y", "width", "height")
    ):
        w["bounds"] = {k: b[k] for k in ("x", "y", "width", "height")}
    return w


def _validate_widget_update(incoming: dict, current: dict) -> dict:
    """Strict partial-merge validation for PUT (invalid → ValueError)."""
    from backend.collectors.registry import COLLECTORS

    valid_agents = {c.name for c in COLLECTORS}
    unknown = set(incoming) - {"cards", "agents", "on_top", "bounds"}
    if unknown:
        raise ValueError(f"unknown widget keys: {sorted(unknown)}")
    out = dict(current)
    if "cards" in incoming:
        cards = incoming["cards"]
        if not isinstance(cards, list) or any(c not in WIDGET_CARD_IDS for c in cards):
            raise ValueError(f"cards must be a list of {WIDGET_CARD_IDS}")
        out["cards"] = list(cards)
    if "agents" in incoming:
        agents = incoming["agents"]
        if not isinstance(agents, list) or any(a not in valid_agents for a in agents):
            raise ValueError("agents must be a list of registered agent ids")
        out["agents"] = list(agents)
    if "on_top" in incoming:
        if not isinstance(incoming["on_top"], bool):
            raise ValueError("on_top must be a boolean")
        out["on_top"] = incoming["on_top"]
    if "bounds" in incoming:
        b = incoming["bounds"]
        if b is not None:
            if not isinstance(b, dict) or not all(
                isinstance(b.get(k), int) and not isinstance(b.get(k), bool)
                for k in ("x", "y", "width", "height")
            ):
                raise ValueError("bounds must be null or {x,y,width,height} integers")
            b = {k: b[k] for k in ("x", "y", "width", "height")}
        out["bounds"] = b
    return out
```

③ `get_app_settings()` 的 `return merged` 之前插入：

```python
    if merged.get("theme") not in THEME_IDS:
        merged["theme"] = _DEFAULT_APP_SETTINGS["theme"]
    merged["widget"] = _sanitize_widget(merged.get("widget"))
```

④ `update_app_settings()` 中 `if "auto_backup" in updates ...` 块之后、`path = _app_settings_path()` 之前插入：

```python
    if "theme" in updates and updates["theme"] is not None:
        if updates["theme"] not in THEME_IDS:
            raise ValueError(f"theme must be one of {THEME_IDS}")
        current["theme"] = updates["theme"]
    if "widget" in updates and updates["widget"] is not None:
        if not isinstance(updates["widget"], dict):
            raise ValueError("widget must be an object")
        current["widget"] = _validate_widget_update(
            updates["widget"], _sanitize_widget(current.get("widget"))
        )
```

- [ ] **步骤 4：运行测试验证通过 + 回归**

```bash
./.venv-win/Scripts/python.exe -m pytest tests/test_widget_settings.py tests/test_maintenance.py -v
```

预期：全部 PASS。

- [ ] **步骤 5：Commit**

```bash
git add backend/maintenance.py tests/test_widget_settings.py
git commit -m "feat(settings): app_settings 扩展 theme 与 widget 节（校验 + 容错回退）"
```

---

### 任务 3：设置 / 主题 API

**文件：**
- 创建：`backend/api/widget.py`
- 修改：`backend/main.py:15-26,128-137`
- 测试：`tests/test_widget_api.py`（创建）

- [ ] **步骤 1：编写失败的测试**

创建 `tests/test_widget_api.py`：

```python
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
```

- [ ] **步骤 2：运行测试验证失败**

```bash
./.venv-win/Scripts/python.exe -m pytest tests/test_widget_api.py -v
```

预期：FAIL，404（路由不存在）。

- [ ] **步骤 3：实现路由**

创建 `backend/api/widget.py`：

```python
"""Desktop-widget settings and app-theme endpoints."""

from __future__ import annotations

import logging

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from backend.api.deps import require_local_or_key
from backend.api.stream import notify_event
from backend.maintenance import get_app_settings, update_app_settings

logger = logging.getLogger(__name__)

router = APIRouter(tags=["widget"])


@router.get("/widget/settings")
async def get_widget_settings():
    return get_app_settings()["widget"]


class WidgetSettingsUpdate(BaseModel):
    cards: list[str] | None = None
    agents: list[str] | None = None
    on_top: bool | None = None
    bounds: dict | None = None


@router.put("/widget/settings")
async def put_widget_settings(body: WidgetSettingsUpdate, request: Request):
    require_local_or_key(request)
    # exclude_unset：bounds 显式 null（重置）与未传要区分开
    widget_updates = body.model_dump(exclude_unset=True)
    try:
        effective = await update_app_settings({"widget": widget_updates})
    except (ValueError, RuntimeError) as e:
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
```

`backend/main.py`：import 块（15-26 行）的 `from backend.api import (...)` 列表里按字母序加入 `agent_status,`（任务 6 创建前先不加，本任务只加 `widget,`）——即本任务改为：

```python
from backend.api import (
    cache_ratio,
    maintenance,
    models,
    quota,
    report,
    sessions,
    stream,
    summary,
    trend,
    usage,
    widget,
)
```

路由注册块（137 行 `app.include_router(maintenance.router, ...)` 之后）加：

```python
    app.include_router(widget.router, prefix="/api")
```

- [ ] **步骤 4：运行测试验证通过**

```bash
./.venv-win/Scripts/python.exe -m pytest tests/test_widget_api.py -v
```

预期：4 passed。

- [ ] **步骤 5：Commit**

```bash
git add backend/api/widget.py backend/main.py tests/test_widget_api.py
git commit -m "feat(api): widget 设置与主题读写接口（PUT 广播 settings_changed）"
```

---

### 任务 4：状态阈值 + 纯函数推导

**文件：**
- 修改：`backend/config.py:57-59`（poll_interval_seconds 附近）
- 创建：`backend/monitor/__init__.py`、`backend/monitor/agent_status.py`（本任务只写推导部分）
- 测试：`tests/test_agent_status.py`（创建，本任务写推导测试）

- [ ] **步骤 1：编写失败的测试**

创建 `tests/test_agent_status.py`：

```python
"""Agent session-activity status: derivation rules (spec §3.3)."""

import pytest

from backend.config import settings
from backend.monitor.agent_status import derive_state

NOW = 1_800_000_000.0


@pytest.mark.unit
def test_exact_signal_running():
    assert derive_state(NOW, None, exact_running=True, process_alive=False, wsl_ok=True) == ("running", "exact")


@pytest.mark.unit
def test_recent_activity_running():
    assert derive_state(NOW, NOW - 30, exact_running=False, process_alive=False, wsl_ok=True) == ("running", "activity")


@pytest.mark.unit
def test_process_alive_extends_window():
    assert derive_state(NOW, NOW - 300, exact_running=False, process_alive=True, wsl_ok=True) == ("running", "process")
    assert derive_state(NOW, NOW - 300, exact_running=False, process_alive=False, wsl_ok=True) == ("completed", "activity")


@pytest.mark.unit
def test_completed_then_idle():
    assert derive_state(NOW, NOW - 1700, exact_running=False, process_alive=False, wsl_ok=True) == ("completed", "activity")
    assert derive_state(NOW, NOW - 1900, exact_running=False, process_alive=False, wsl_ok=True) == ("idle", "none")


@pytest.mark.unit
def test_no_data_idle():
    assert derive_state(NOW, None, exact_running=False, process_alive=False, wsl_ok=True) == ("idle", "none")


@pytest.mark.unit
def test_wsl_stopped_idle():
    assert derive_state(NOW, NOW - 5, exact_running=True, process_alive=True, wsl_ok=False) == ("idle", "none")


@pytest.mark.unit
def test_thresholds_from_settings(monkeypatch):
    monkeypatch.setattr(settings, "status_active_window_seconds", 10)
    state, _ = derive_state(NOW, NOW - 30, exact_running=False, process_alive=False, wsl_ok=True)
    assert state == "completed"
```

- [ ] **步骤 2：运行测试验证失败**

```bash
./.venv-win/Scripts/python.exe -m pytest tests/test_agent_status.py -v
```

预期：FAIL，`ModuleNotFoundError: No module named 'backend.monitor'`。

- [ ] **步骤 3：实现**

创建 `backend/monitor/__init__.py`（空文件，仅一行注释）：

```python
"""Background monitors (agent session-activity status for the widget)."""
```

创建 `backend/monitor/agent_status.py`：

```python
"""Agent session-activity status for the desktop widget.

Stateless derivation (spec §3.3): running / completed / idle from exact
signals, last-activity timestamps and best-effort process detection.
No collector ingestion semantics are touched — the ZCode running query
is a separate read-only path.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import UTC, datetime

from backend.config import settings

logger = logging.getLogger(__name__)

# Agents whose data lives inside the WSL distro — no Windows process scan.
WSL_AGENTS = frozenset({"claude-code", "hermes", "openclaw"})


@dataclass(frozen=True)
class AgentStatus:
    agent: str
    state: str  # "running" | "completed" | "idle"
    last_activity: str | None  # ISO8601 UTC
    source: str  # "exact" | "activity" | "process" | "none"

    def to_dict(self) -> dict:
        return {
            "agent": self.agent,
            "state": self.state,
            "last_activity": self.last_activity,
            "source": self.source,
        }


def derive_state(
    now: float,
    last_activity: float | None,
    *,
    exact_running: bool,
    process_alive: bool,
    wsl_ok: bool,
) -> tuple[str, str]:
    """Return (state, source). No I/O or side effects; thresholds read from settings.

    wsl_ok 短路仅用于 WSL 内 agent；Windows 原生 agent 调用方必须恒传 True。
    """
    if not wsl_ok:
        return "idle", "none"
    if exact_running:
        return "running", "exact"
    if last_activity is None:
        return "idle", "none"
    age = now - last_activity
    if age <= settings.status_active_window_seconds:
        return "running", "activity"
    if process_alive and age <= settings.status_process_window_seconds:
        return "running", "process"
    if age <= settings.status_completed_ttl_seconds:
        return "completed", "activity"
    return "idle", "none"


def _iso(ts: float | None) -> str | None:
    if ts is None:
        return None
    return datetime.fromtimestamp(ts, tz=UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse_ts(ts: str | None) -> float | None:
    """Parse ISO8601 to epoch seconds; naive strings are read as UTC
    (repo convention, see collectors/jsonl_utils.py)."""
    if ts is None:
        return None
    try:
        dt = datetime.fromisoformat(ts)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt.timestamp()
```

> **勘误（任务 4 质量审查）**：原稿 `ts.replace("Z", "+00:00")` 触发 ruff FURB162（py3.11+ fromisoformat 原生支持 Z，CI 阻断），且 naive 串按本地时区解释违背仓库「naive 即 UTC」约定。以上为修正版，已在 commit 62b6cd7 的后续修复中落地；另需补边界测试（age 恰 90/600/1800、进程不越窗、naive=UTC、None/坏串）。

`backend/config.py` 在 `poll_interval_seconds: int = 5` 之后加：

```python
    # Desktop-widget agent status derivation (spec §3.3)
    status_active_window_seconds: int = 90
    status_process_window_seconds: int = 600
    status_completed_ttl_seconds: int = 1800
    status_poll_seconds: int = 5
```

- [ ] **步骤 4：运行测试验证通过**

```bash
./.venv-win/Scripts/python.exe -m pytest tests/test_agent_status.py -v
```

预期：7 passed。

- [ ] **步骤 5：Commit**

```bash
git add backend/monitor backend/config.py tests/test_agent_status.py
git commit -m "feat(monitor): agent 会话状态无状态推导规则 + 可配置阈值"
```

---

### 任务 5：信号源（精确信号 / 活跃时间 / 进程 / 采集器钩子）

**文件：**
- 修改：`backend/monitor/agent_status.py`（追加信号采集）
- 修改：`backend/collectors/base.py:45`（collect 抽象方法后加钩子）
- 修改：`backend/collectors/claude_code.py`（实现钩子）
- 测试：`tests/test_agent_status.py`（追加）

- [ ] **步骤 1：编写失败的测试**

`tests/test_agent_status.py` 末尾追加：

```python
# ── Signal sources ──────────────────────────────────────────


@pytest.mark.unit
def test_zcode_running_query(tmp_path):
    import sqlite3

    from backend.monitor.agent_status import _zcode_running_sync

    db = tmp_path / "db.sqlite"
    conn = sqlite3.connect(str(db))
    conn.execute("CREATE TABLE model_usage (id INTEGER, status TEXT, completed_at INTEGER)")
    conn.execute("INSERT INTO model_usage VALUES (1, 'running', NULL)")
    conn.commit()
    conn.close()
    assert _zcode_running_sync(str(db)) is True

    conn = sqlite3.connect(str(db))
    conn.execute("UPDATE model_usage SET status='completed', completed_at=1")
    conn.commit()
    conn.close()
    assert _zcode_running_sync(str(db)) is False


@pytest.mark.unit
def test_zcode_missing_db_degrades(tmp_path):
    from backend.monitor.agent_status import _zcode_running_sync

    assert _zcode_running_sync(str(tmp_path / "nope.sqlite")) is None


@pytest.mark.unit
def test_hermes_exact_from_collector_state(monkeypatch):
    from backend.collectors import base
    from backend.monitor import agent_status

    monkeypatch.setattr(
        base, "_read_state_file",
        lambda: {"hermes": {"open_session_ids": ["s1"]}, "hermes-win": {}},
    )
    assert agent_status._hermes_exact("hermes") is True
    assert agent_status._hermes_exact("hermes-win") is False


@pytest.mark.unit
def test_scan_processes_matches_patterns(monkeypatch):
    import psutil

    from backend.monitor import agent_status

    class FakeProc:
        def __init__(self, info):
            self.info = info

    procs = [
        FakeProc({"name": "ZCode.exe", "cmdline": ["ZCode.exe"]}),
        FakeProc({"name": "node.exe", "cmdline": ["node", "codex.js"]}),
        FakeProc({"name": "explorer.exe", "cmdline": []}),
    ]
    monkeypatch.setattr(psutil, "process_iter", lambda attrs: procs)
    found = agent_status._scan_processes_sync()
    assert "zcode" in found
    assert "codex" in found
    assert "qoder" not in found


@pytest.mark.unit
def test_claude_code_activity_hint(tmp_path, monkeypatch):
    from backend.collectors import base
    from backend.collectors.claude_code import ClaudeCodeCollector
    from backend.config import settings

    projects = tmp_path / "projects"
    projects.mkdir()
    f = projects / "a.jsonl"
    f.write_text("{}", encoding="utf-8")

    monkeypatch.setattr(type(settings), "claude_projects_dir", property(lambda self: str(projects)))
    monkeypatch.setattr(type(settings), "is_wsl_running", lambda self: True)
    monkeypatch.setattr(
        base, "_read_state_file",
        lambda: {"claude-code": {"file_positions": {"a.jsonl": 10}}},
    )
    hint = ClaudeCodeCollector().last_activity_hint()
    assert hint == pytest.approx(f.stat().st_mtime)


@pytest.mark.unit
def test_base_collector_hint_default_none():
    from backend.collectors.zcode import ZcodeCollector

    assert ZcodeCollector().last_activity_hint() is None
```

- [ ] **步骤 2：运行测试验证失败**

```bash
./.venv-win/Scripts/python.exe -m pytest tests/test_agent_status.py -v
```

预期：新增 6 个 FAIL（`_zcode_running_sync` 等不存在），任务 4 的 7 个仍 PASS。

- [ ] **步骤 3：实现信号源**

`backend/monitor/agent_status.py` 顶部 import 区补充：

```python
import asyncio
import sqlite3
import time
from pathlib import Path
```

文件末尾追加：

```python
# ── Signal sources ──────────────────────────────────────────

# Best-effort process match: lowercased substrings of name + cmdline.
# Calibrated against real processes in task 12; agents without a reliable
# pattern simply fall back to activity/exact signals.
PROCESS_PATTERNS: dict[str, tuple[str, ...]] = {
    "zcode": ("zcode",),
    "codex": ("codex",),
    "qoder": ("qoder",),
    "hermes-win": ("hermes",),
    "mimo-code": ("mimo",),
    "opencode": ("opencode",),  # 勘误（最终整体审查 I-1）：原稿键 "open-code" 与注册 id "opencode" 不一致，进程信号静默失效；已修并补键集契约测试
    "openclaude": ("openclaude",),
    "hanako": ("hanako",),
}


def _zcode_running_sync(db_path: str) -> bool | None:
    """Snapshot the live ZCode db; True if any request is in flight.

    None = source unavailable (degrade to activity signals). Read-only:
    never touches the collector watermark or ingestion filter.
    """
    from backend.collectors.sqlite_utils import copy_sqlite_with_wal, remove_sqlite_temp

    src = Path(db_path)
    if not src.exists():
        return None
    tmp = copy_sqlite_with_wal(src)
    if tmp is None:
        return None
    try:
        conn = sqlite3.connect(tmp)
        try:
            row = conn.execute(
                "SELECT 1 FROM model_usage "
                "WHERE status='running' AND completed_at IS NULL LIMIT 1"
            ).fetchone()
            return row is not None
        finally:
            conn.close()
    except sqlite3.Error as e:
        logger.warning("agent-status: ZCode running query failed: %s", e)
        return None
    finally:
        remove_sqlite_temp(tmp)


# (signature, running) cache — skip the db copy when the source is unchanged.
_zcode_cache: dict = {"sig": None, "running": False}


async def _zcode_exact() -> bool:
    from backend.collectors.zcode import _source_signature

    src = Path(settings.zcode_db_path)
    sig = await asyncio.to_thread(_source_signature, src)
    if sig is not None and sig == _zcode_cache["sig"]:
        return _zcode_cache["running"]
    running = await asyncio.to_thread(_zcode_running_sync, str(src))
    if running is None:
        return False  # 降级：不更新缓存，下轮重试
    _zcode_cache.update(sig=sig, running=running)
    return running


def _hermes_exact(agent: str) -> bool:
    from backend.collectors.base import _read_state_file

    state = _read_state_file().get(agent, {})
    return bool(state.get("open_session_ids"))
# 勘误（任务 5 质量审查）：已重命名为 _hermes_exact_sync（阻塞读统一 _sync 后缀），
# 任务 6 调用侧经 asyncio.to_thread；另补 token_usage(agent,timestamp) 覆盖索引。


def _scan_processes_sync() -> set[str]:
    """One psutil pass shared by all agents; returns agents with a live process."""
    try:
        import psutil
    except ImportError:
        logger.warning("psutil unavailable; process signals disabled")
        return set()
    found: set[str] = set()
    for proc in psutil.process_iter(["name", "cmdline"]):
        try:
            info = proc.info
            hay = ((info.get("name") or "") + " " + " ".join(info.get("cmdline") or [])).lower()
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue
        for agent, subs in PROCESS_PATTERNS.items():
            if agent not in found and any(s in hay for s in subs):
                found.add(agent)
    return found


async def _db_last_activity() -> dict[str, float]:
    from backend.db.database import get_db

    db = await get_db()
    async with db.execute(
        "SELECT agent, MAX(timestamp) FROM token_usage GROUP BY agent"
    ) as cur:
        rows = await cur.fetchall()
    out: dict[str, float] = {}
    for agent, ts in rows:
        parsed = _parse_ts(ts)
        if parsed is not None:
            out[agent] = parsed
    return out
```

`backend/collectors/base.py` 在 `collect` 抽象方法（44-45 行）之后加：

```python
    def last_activity_hint(self) -> float | None:
        """Optional cheap liveness signal (epoch seconds) beyond DB rows.

        Blocking implementations are called via asyncio.to_thread by the
        status monitor. Default: no extra signal.
        """
        return None
```

`backend/collectors/claude_code.py` 的 `ClaudeCodeCollector` 类内（`collect` 方法之后）加：

```python
    def last_activity_hint(self) -> float | None:
        """Newest mtime among tracked session JSONLs (relative keys in state).

        Covers long tool-call gaps where no token rows are written yet.
        """
        if not settings.is_wsl_running():
            return None
        state = self._load_state()
        projects_dir = Path(settings.claude_projects_dir)
        newest: float | None = None
        for rel_key in state.get("file_positions", {}):
            try:
                mtime = (projects_dir / rel_key).stat().st_mtime
            except OSError:
                continue
            if newest is None or mtime > newest:
                newest = mtime
        return newest
```

- [ ] **步骤 4：运行测试验证通过 + 采集器回归**

```bash
./.venv-win/Scripts/python.exe -m pytest tests/test_agent_status.py tests/test_collectors.py tests/test_hermes_collector.py -v
```

预期：全部 PASS。

- [ ] **步骤 5：Commit**

```bash
git add backend/monitor/agent_status.py backend/collectors/base.py backend/collectors/claude_code.py tests/test_agent_status.py
git commit -m "feat(monitor): 状态信号源 — ZCode/Hermes 精确信号、进程扫描、会话 mtime 钩子"
```

---

### 任务 6：监控循环 + /api/agent-status + lifespan 接线

**文件：**
- 修改：`backend/monitor/agent_status.py`（追加 compute_status + 循环）
- 创建：`backend/api/agent_status.py`
- 修改：`backend/main.py`（import + 路由 + lifespan）
- 测试：`tests/test_agent_status.py`（追加）

- [ ] **步骤 1：编写失败的测试**

`tests/test_agent_status.py` 末尾追加：

```python
# ── compute_status / API / loop ─────────────────────────────


@pytest.fixture
def quiet_signals(monkeypatch):
    """Hermetic signals: no real process scan / WSL / ZCode db touches."""
    from backend.collectors.claude_code import ClaudeCodeCollector
    from backend.monitor import agent_status

    async def _no_zcode():
        return False

    monkeypatch.setattr(agent_status, "_zcode_exact", _no_zcode)
    monkeypatch.setattr(agent_status, "_zcode_cache", {"sig": None, "running": False})
    monkeypatch.setattr(agent_status, "_scan_processes_sync", lambda: set())
    monkeypatch.setattr(type(settings), "is_wsl_running", lambda self: True)
    monkeypatch.setattr(ClaudeCodeCollector, "last_activity_hint", lambda self: None)


@pytest.mark.integration
async def test_agent_status_api(client, quiet_signals):
    from datetime import UTC, datetime

    from backend.db import database as db_module
    from backend.db.models import TokenRecord, insert_records

    db = await db_module.get_db()
    recent = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    await insert_records(db, [TokenRecord(
        timestamp=recent, agent="zcode", model="m", session_id="s",
        project="p", input_tokens=10, output_tokens=5,
    )])

    r = await client.get("/api/agent-status")
    assert r.status_code == 200
    agents = {a["agent"]: a for a in r.json()["agents"]}
    assert len(agents) == 11
    assert agents["zcode"]["state"] == "running"
    assert agents["codex"]["state"] == "idle"
    assert agents["zcode"]["last_activity"] is not None


@pytest.mark.unit
async def test_status_loop_pushes_only_on_change(monkeypatch, quiet_signals):
    import asyncio

    from backend.api import stream
    from backend.monitor import agent_status

    monkeypatch.setattr(agent_status, "_last_states", {})
    monkeypatch.setattr(settings, "status_poll_seconds", 0)
    statuses = [agent_status.AgentStatus("zcode", "running", None, "exact")]

    async def fake_compute():
        return statuses

    monkeypatch.setattr(agent_status, "compute_status", fake_compute)
    q: asyncio.Queue = asyncio.Queue()
    stream._subscribers.add(q)
    agent_status.start_status_monitor()
    try:
        evt = await asyncio.wait_for(q.get(), 2)
        assert evt["type"] == "agent_status"
        assert evt["agents"][0]["agent"] == "zcode"
        with pytest.raises(asyncio.TimeoutError):
            await asyncio.wait_for(q.get(), 0.2)  # 无变化不推
    finally:
        agent_status.stop_status_monitor()
        stream._subscribers.discard(q)
```

- [ ] **步骤 2：运行测试验证失败**

```bash
./.venv-win/Scripts/python.exe -m pytest tests/test_agent_status.py -v -k "api or loop"
```

预期：FAIL（`compute_status` / 路由不存在）。

- [ ] **步骤 3：实现**

`backend/monitor/agent_status.py` 顶部补 `import time`（任务 5 因未使用省略了它），末尾追加：

```python
# ── Snapshot + monitor loop ─────────────────────────────────


async def compute_status() -> list[AgentStatus]:
    from backend.collectors.registry import COLLECTORS

    now = time.time()
    db_activity = await _db_last_activity()
    wsl_ok = await asyncio.to_thread(settings.is_wsl_running)
    zcode_running = await _zcode_exact()
    processes = await asyncio.to_thread(_scan_processes_sync)

    hints: dict[str, float] = {}
    for c in COLLECTORS:
        hint = await asyncio.to_thread(c.last_activity_hint)
        if hint is not None:
            hints[c.name] = hint

    out: list[AgentStatus] = []
    for c in COLLECTORS:
        name = c.name
        last = db_activity.get(name)
        hint = hints.get(name)
        if hint is not None and (last is None or hint > last):
            last = hint
        if name == "zcode":
            exact = zcode_running
        elif name in ("hermes", "hermes-win"):
            exact = await asyncio.to_thread(_hermes_exact_sync, name)
        else:
            exact = False
        is_wsl_agent = name in WSL_AGENTS
        state, source = derive_state(
            now,
            last,
            exact_running=exact,
            process_alive=(not is_wsl_agent) and name in processes,
            wsl_ok=(wsl_ok if is_wsl_agent else True),
        )
        out.append(AgentStatus(name, state, _iso(last), source))
    return out


_task: asyncio.Task | None = None
_last_states: dict[str, dict] = {}


async def _status_loop() -> None:
    global _last_states
    while True:
        try:
            statuses = await compute_status()
            payload = {s.agent: s.to_dict() for s in statuses}
            if payload != _last_states:
                _last_states = payload
                from backend.api.stream import notify_event

                notify_event({
                    "type": "agent_status",
                    "agents": [s.to_dict() for s in statuses],
                })
        except Exception:
            logger.exception("agent status cycle error")
        await asyncio.sleep(settings.status_poll_seconds)


def start_status_monitor() -> bool:
    global _task
    if _task is not None:
        return False
    _task = asyncio.get_running_loop().create_task(_status_loop())
    return True


def stop_status_monitor() -> None:
    global _task
    if _task is None:
        return
    _task.cancel()
    _task = None
```

创建 `backend/api/agent_status.py`：

```python
"""Agent session-activity status endpoint (desktop widget)."""

from __future__ import annotations

from datetime import UTC, datetime

from fastapi import APIRouter

router = APIRouter(tags=["agent-status"])


@router.get("/agent-status")
async def get_agent_status():
    from backend.monitor.agent_status import compute_status

    statuses = await compute_status()
    return {
        "generated_at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "agents": [s.to_dict() for s in statuses],
    }
```

`backend/main.py`：
① import 块加入 `agent_status,`（`from backend.api import (...)` 列表首位）；
② `from backend.collectors.registry import start_polling, stop_polling` 之后加：

```python
from backend.monitor.agent_status import start_status_monitor, stop_status_monitor
```

③ lifespan 中 `start_polling()` 之后加 `start_status_monitor()`；`stop_polling()` 之前加 `stop_status_monitor()`；
④ 路由注册：`app.include_router(widget.router, prefix="/api")` 之后加：

```python
    app.include_router(agent_status.router, prefix="/api")
```

- [ ] **步骤 4：运行测试验证通过 + 全量回归**

```bash
./.venv-win/Scripts/python.exe -m pytest tests/ -x -q
```

预期：全部 PASS（无回归）。

- [ ] **步骤 5：Commit**

```bash
git add backend/monitor/agent_status.py backend/api/agent_status.py backend/main.py tests/test_agent_status.py
git commit -m "feat(monitor): 5s 状态循环 + /api/agent-status + SSE agent_status 推送"
```

---

### 任务 7：托盘侧子进程管理 + 菜单 + --widget 分支

**文件：**
- 创建：`backend/widget_manager.py`
- 修改：`backend/tray_app.py:280-310`（show_tray）、`329-341`（main 分支）、`290-293`（on_exit）、`377-382`（finally）
- 测试：`tests/test_widget_manager.py`（创建）

- [ ] **步骤 1：编写失败的测试**

创建 `tests/test_widget_manager.py`：

```python
"""Widget child-process lifecycle (tray side) — no GUI needed."""

from __future__ import annotations

import sys

import pytest

from backend import paths, tray_app, widget_manager


class FakePopen:
    def __init__(self, cmd, **kw):
        self.cmd = cmd
        self.pid = 12345
        self._alive = True

    def poll(self):
        return None if self._alive else 0

    def terminate(self):
        self._alive = False

    def wait(self, timeout=None):
        return 0

    def kill(self):
        self._alive = False


@pytest.mark.unit
def test_widget_manager_lifecycle(monkeypatch):
    monkeypatch.setattr(widget_manager.subprocess, "Popen", FakePopen)
    monkeypatch.setattr(paths, "is_frozen", lambda: True)
    widget_manager.start_widget()
    assert widget_manager.widget_running() is True
    widget_manager.start_widget()  # 幂等
    assert widget_manager.widget_running() is True
    widget_manager.stop_widget()
    assert widget_manager.widget_running() is False
    widget_manager.stop_widget()  # 再次停止不报错


@pytest.mark.unit
def test_start_cmd_frozen_vs_dev(monkeypatch):
    created = []

    class RecordingPopen(FakePopen):
        def __init__(self, cmd, **kw):
            super().__init__(cmd, **kw)
            created.append(cmd)

    monkeypatch.setattr(widget_manager.subprocess, "Popen", RecordingPopen)
    monkeypatch.setattr(paths, "is_frozen", lambda: True)
    widget_manager.start_widget()
    widget_manager.stop_widget()
    assert created[-1] == [sys.executable, "--widget"]

    monkeypatch.setattr(paths, "is_frozen", lambda: False)
    widget_manager.start_widget()
    widget_manager.stop_widget()
    assert created[-1] == [sys.executable, "-m", "backend.tray_app", "--widget"]


@pytest.mark.unit
def test_main_dispatches_widget_branch(monkeypatch):
    import backend.widget_process as wp

    called = []
    monkeypatch.setattr(wp, "run_widget", lambda: called.append(1) or 0)
    monkeypatch.setattr(sys, "argv", ["ai-token-usage.exe", "--widget"])
    monkeypatch.setattr(tray_app.paths, "init_user_dirs", lambda: None)
    monkeypatch.setattr(tray_app, "redirect_stdio_and_logging", lambda: None)
    assert tray_app.main() == 0
    assert called == [1]
```

- [ ] **步骤 2：运行测试验证失败**

```bash
./.venv-win/Scripts/python.exe -m pytest tests/test_widget_manager.py -v
```

预期：FAIL，`ModuleNotFoundError: No module named 'backend.widget_manager'`。

- [ ] **步骤 3：实现 widget_manager**

创建 `backend/widget_manager.py`：

```python
"""Lifecycle of the desktop-widget child process (tray side)."""

from __future__ import annotations

import logging
import subprocess
import sys
import threading
import time

from backend import paths

logger = logging.getLogger(__name__)

_proc: subprocess.Popen | None = None
_lock = threading.Lock()
_on_change = None


def set_change_callback(cb) -> None:
    """Called (from the watcher thread) when the child exits on its own."""
    global _on_change
    _on_change = cb


def widget_running() -> bool:
    with _lock:
        return _proc is not None and _proc.poll() is None


def start_widget() -> None:
    global _proc
    with _lock:
        if _proc is not None and _proc.poll() is None:
            return
        if paths.is_frozen():
            cmd = [sys.executable, "--widget"]
        else:
            cmd = [sys.executable, "-m", "backend.tray_app", "--widget"]
        flags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
        _proc = subprocess.Popen(cmd, creationflags=flags)
        pid = _proc.pid
    logger.info("widget started (pid=%s)", pid)


def stop_widget() -> None:
    global _proc
    with _lock:
        proc = _proc
        _proc = None
    if proc is None or proc.poll() is not None:
        return
    proc.terminate()
    try:
        proc.wait(timeout=3)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(timeout=3)


def watch_widget() -> None:
    """Daemon thread body: sync tray menu when the child exits on its own."""
    global _proc  # 勘误：原稿缺此行，函数内赋值会局部化 _proc → UnboundLocalError
    while True:
        time.sleep(1)
        with _lock:
            exited = _proc is not None and _proc.poll() is not None
            if exited:
                _proc = None
        if exited and _on_change is not None:
            try:
                _on_change()
            except Exception:
                logger.debug("widget menu refresh failed", exc_info=True)
```

- [ ] **步骤 4：tray_app.py 接线**

① `main()` 中 `minimized = "--minimized" in sys.argv[1:]`（335 行）之后、`handle = acquire_single_instance()` 之前插入：

```python
    # Desktop widget child process: own mutex, no server, no tray.
    if "--widget" in sys.argv[1:]:
        from backend.widget_process import run_widget

        return run_widget()
```

② `show_tray()` 中 `def on_exit` 改为（先停小组件）：

```python
    def on_exit(icon, _item):
        from backend import widget_manager

        widget_manager.stop_widget()
        request_shutdown()
        clear_instance_state()
        icon.stop()
```

③ `menu = Menu(...)`（295-298 行）替换为：

```python
    from backend import widget_manager

    def on_toggle_widget(icon, _item):
        if widget_manager.widget_running():
            widget_manager.stop_widget()
        else:
            widget_manager.start_widget()
        icon.update_menu()

    items = [MenuItem("打开面板", on_open, default=True)]
    if sys.platform == "win32":
        items.append(MenuItem(
            "显示小组件", on_toggle_widget,
            checked=lambda item: widget_manager.widget_running(),
        ))
    items.append(MenuItem("退出", on_exit))
    menu = Menu(*items)
```

④ `icon = pystray.Icon(...)` 创建之后、`try: icon.run()` 之前插入：

```python
    widget_manager.set_change_callback(icon.update_menu)
    threading.Thread(target=widget_manager.watch_widget, daemon=True).start()
```

⑤ `main()` 的 `finally:`（379 行）块首行加：

```python
        from backend import widget_manager

        widget_manager.stop_widget()
```

- [ ] **步骤 5：运行测试验证通过 + 托盘回归**

```bash
./.venv-win/Scripts/python.exe -m pytest tests/test_widget_manager.py tests/test_tray_app.py -v
```

预期：全部 PASS。（`test_main_dispatches_widget_branch` 此时会因 `backend.widget_process` 尚不存在而 ImportError——若如此，先完成任务 8 的步骤 3 再回来跑；两个任务允许合并执行到此步。）

- [ ] **步骤 6：Commit**

```bash
git add backend/widget_manager.py backend/tray_app.py tests/test_widget_manager.py
git commit -m "feat(tray): 显示小组件菜单项 + --widget 分支 + 子进程生命周期管理"
```

---

### 任务 8：小组件子进程（pywebview 窗口）

**文件：**
- 创建：`backend/widget_process.py`

GUI 层无法用 pytest 单测（需要真实窗口）；本任务验证 = 导入检查 + 任务 12 的开发态/安装版实测。

- [ ] **步骤 1：实现**

创建 `backend/widget_process.py`：

```python
"""Desktop-widget child process: frameless always-on-top WebView2 window.

Launched by the tray via ``ai-token-usage.exe --widget`` (or
``python -m backend.tray_app --widget`` in dev). Discovers the running
server through data/instance.json, hosts /widget.html, persists window
bounds, and exits when the window closes.
"""

from __future__ import annotations

import ctypes
import json
import logging
import sys
import threading
import urllib.request

logger = logging.getLogger(__name__)

WIDGET_MUTEX_NAME = "Local\\AiTokenUsageWidget"
_ERROR_ALREADY_EXISTS = 183


def _message_box(text: str, title: str = "AI 用量统计") -> None:
    if sys.platform == "win32":
        ctypes.windll.user32.MessageBoxW(None, text, title, 0x40)


def _http_json(url: str, method: str = "GET", payload: dict | None = None) -> dict | None:
    try:
        data = json.dumps(payload).encode() if payload is not None else None
        req = urllib.request.Request(
            url, data=data, method=method,
            headers={"Content-Type": "application/json"},
        )
        with urllib.request.urlopen(req, timeout=3) as resp:
            return json.loads(resp.read().decode())
    except Exception:
        logger.debug("widget http failed: %s %s", method, url, exc_info=True)
        return None


class _WidgetApi:
    """pywebview js_api — called from the widget frontend."""

    def __init__(self, base_url: str):
        self._window = None
        self._base_url = base_url

    def set_on_top(self, on_top: bool) -> None:
        if self._window is not None:
            self._window.on_top = bool(on_top)
        threading.Thread(
            target=_http_json,
            args=(f"{self._base_url}/api/widget/settings", "PUT", {"on_top": bool(on_top)}),
            daemon=True,
        ).start()

    def close_widget(self) -> None:
        if self._window is not None:
            self._window.destroy()


class _BoundsSaver:
    """Debounced moved/resized → PUT bounds (1s)."""

    def __init__(self, window, base_url: str):
        self._window = window
        self._base_url = base_url
        self._timer: threading.Timer | None = None
        self._lock = threading.Lock()

    def schedule(self, *args) -> None:
        with self._lock:
            if self._timer is not None:
                self._timer.cancel()
            self._timer = threading.Timer(1.0, self._save)
            self._timer.daemon = True
            self._timer.start()

    def _save(self) -> None:
        w = self._window
        bounds = {"x": w.x, "y": w.y, "width": w.width, "height": w.height}
        _http_json(f"{self._base_url}/api/widget/settings", "PUT", {"bounds": bounds})


def _default_xy(width: int, height: int) -> tuple[int, int]:
    """Bottom-right of the primary work area, 16px margin."""
    from ctypes import wintypes

    rect = wintypes.RECT()
    ctypes.windll.user32.SystemParametersInfoW(0x0030, 0, ctypes.byref(rect), 0)  # SPI_GETWORKAREA
    return max(rect.left, rect.right - width - 16), max(rect.top, rect.bottom - height - 16)


def _clamp_bounds(b: dict) -> tuple[int, int, int, int]:
    """Clamp restored bounds into the current virtual screen (multi-monitor safe)."""
    user32 = ctypes.windll.user32
    vx, vy = user32.GetSystemMetrics(76), user32.GetSystemMetrics(77)
    vw, vh = user32.GetSystemMetrics(78), user32.GetSystemMetrics(79)
    width = min(max(int(b["width"]), 280), 480)
    height = min(max(int(b["height"]), 240), 900)
    x = min(max(int(b["x"]), vx), max(vx, vx + vw - width))
    y = min(max(int(b["y"]), vy), max(vy, vy + vh - height))
    return x, y, width, height


def run_widget() -> int:
    if sys.platform != "win32":
        logger.error("desktop widget is Windows-only")
        return 1

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateMutexW.restype = ctypes.c_void_p
    kernel32.CreateMutexW.argtypes = (ctypes.c_void_p, ctypes.c_int, ctypes.c_wchar_p)
    # 勘误：补 CloseHandle 原型（与 tray_app 既有模式一致，64 位句柄安全）
    kernel32.CloseHandle.restype = ctypes.c_int
    kernel32.CloseHandle.argtypes = (ctypes.c_void_p,)
    handle = kernel32.CreateMutexW(None, False, WIDGET_MUTEX_NAME)
    if not handle or ctypes.get_last_error() == _ERROR_ALREADY_EXISTS:
        if handle:
            kernel32.CloseHandle(handle)
        return 0  # 已有小组件实例，静默退出

    try:
        from backend.tray_app import read_instance_state, wait_ready

        state = read_instance_state()
        if not state:
            _message_box("未找到运行中的主服务，请先启动 AI 用量统计。")
            return 1
        base_url = str(state["base_url"]).rstrip("/")
        if not wait_ready(base_url, timeout=10):
            _message_box("主服务未就绪，小组件启动失败。")
            return 1

        resp = _http_json(f"{base_url}/api/widget/settings") or {}
        on_top = bool(resp.get("on_top", True))
        bounds = resp.get("bounds")
        if isinstance(bounds, dict) and all(k in bounds for k in ("x", "y", "width", "height")):
            x, y, width, height = _clamp_bounds(bounds)
        else:
            width, height = 320, 480
            x, y = _default_xy(width, height)

        import webview

        api = _WidgetApi(base_url)
        window = webview.create_window(
            "Token 小组件",
            f"{base_url}/widget.html",
            x=x, y=y, width=width, height=height,
            min_size=(280, 240),
            resizable=True, frameless=True, on_top=on_top, easy_drag=True,
            js_api=api,
        )
        api._window = window
        saver = _BoundsSaver(window, base_url)
        window.events.moved += saver.schedule
        window.events.resized += saver.schedule
        webview.start()
        return 0
    except Exception as e:
        logger.exception("widget process failed")
        _message_box(
            f"小组件启动/运行失败：{e}\n\n"
            "请确认已安装 Microsoft Edge WebView2 运行时（Win11 自带；"
            "Win10 可随 Edge 安装或从微软官网下载 Evergreen 运行时）。"
        )
        return 1
    finally:
        kernel32.CloseHandle(handle)
```

- [ ] **步骤 2：导入与语法检查**

```bash
./.venv-win/Scripts/python.exe -c "import backend.widget_process as wp; print('ok', wp.WIDGET_MUTEX_NAME)"
```

预期：`ok Local\AiTokenUsageWidget`。

- [ ] **步骤 3：补跑任务 7 的测试（若当时跳过）**

```bash
./.venv-win/Scripts/python.exe -m pytest tests/test_widget_manager.py tests/test_tray_app.py -v
```

预期：全部 PASS。

- [ ] **步骤 4：Commit**

```bash
git add backend/widget_process.py
git commit -m "feat(widget): --widget 子进程 — 无边框置顶 WebView2 窗口 + bounds 持久化"
```

---

### 任务 9：前端 API 客户端 + 主题后端同步

**文件：**
- 修改：`frontend/src/api/client.ts`（末尾追加 + createEventSource 第 4 参）
- 修改：`frontend/src/theme.svelte.ts:32-40`
- 修改：`frontend/src/App.svelte:6,261-274`

前端无单测框架；验证 = `npm run check` + `npm run build` + 任务 12 GUI 冒烟。

- [ ] **步骤 1：client.ts 追加类型与 fetcher**

`frontend/src/api/client.ts` 末尾追加：

```typescript
// ── Desktop widget ─────────────────────────────────────────

export interface AgentStatusItem {
  agent: string;
  state: "running" | "completed" | "idle";
  last_activity: string | null;
  source: string;
}

export interface AgentStatusResponse {
  generated_at: string;
  agents: AgentStatusItem[];
}

export interface WidgetBounds {
  x: number;
  y: number;
  width: number;
  height: number;
}

export interface WidgetSettings {
  cards: string[];
  agents: string[];
  on_top: boolean;
  bounds: WidgetBounds | null;
}

export async function fetchAgentStatus(): Promise<AgentStatusResponse> {
  const res = await fetchWithTimeout(`${BASE}/agent-status`);
  if (!res.ok) throw new Error(`Agent 状态请求失败: ${res.status}`);
  return (await res.json()) as AgentStatusResponse;
}

export async function fetchWidgetSettings(): Promise<WidgetSettings> {
  const res = await fetchWithTimeout(`${BASE}/widget/settings`);
  if (!res.ok) throw new Error(`小组件设置请求失败: ${res.status}`);
  return (await res.json()) as WidgetSettings;
}

export async function updateWidgetSettings(patch: Partial<WidgetSettings>): Promise<WidgetSettings> {
  const res = await fetchWithTimeout(`${BASE}/widget/settings`, {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(patch),
  });
  if (!res.ok) throw await parseErr(res, "保存小组件设置失败");
  return (await res.json()).settings as WidgetSettings;
}

export async function fetchTheme(): Promise<string> {
  const res = await fetchWithTimeout(`${BASE}/theme`);
  if (!res.ok) throw new Error(`主题请求失败: ${res.status}`);
  return (await res.json()).theme as string;
}
```

- [ ] **步骤 2：createEventSource 增加第 4 参 onEvent**

签名（68-72 行）改为：

```typescript
export function createEventSource(
  onMessage: (data: unknown) => void,
  onError?: () => void,
  onOpen?: () => void,
  onEvent?: (data: any) => void,
): { close: () => void } {
```

message 监听器内，`polling_disabled` 处理块之后、`if (parsed?.type !== "new_records") return;`（121 行）之前插入：

```typescript
        // Typed events for the widget / theme sync (agent_status,
        // settings_changed). new_records keeps its debounced path below.
        onEvent?.(parsed);
```

- [ ] **步骤 3：theme.svelte.ts 远端主题 + 后端同步**

`setTheme`（32-40 行）替换为：

```typescript
/** 应用远端（SSE）主题：只写本地，不再 PUT，避免回环 */
export function applyRemoteTheme(id: string) {
  if (!VALID.has(id as ThemeId) || id === themeState.current) return;
  document.documentElement.dataset.theme = id;
  try {
    localStorage.setItem(STORAGE_KEY, id);
  } catch {
    // 忽略持久化失败
  }
  themeState.current = id as ThemeId;
}

export function setTheme(id: ThemeId) {
  applyRemoteTheme(id);
  // 同步到后端：小组件（WebView2 独立 profile，localStorage 不共享）靠 SSE 跟随
  fetch("/api/theme", {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ theme: id }),
  }).catch(() => {});
}
```

- [ ] **步骤 4：App.svelte 挂远端主题事件**

第 6 行 client import 列表追加 `fetchTheme`；script 顶部 import 区追加：

```typescript
  import { applyRemoteTheme } from "./theme.svelte.ts";
```

onMount 里 `createEventSource(...)` 调用（261-274 行）追加第 4 个实参：

```typescript
    const es = createEventSource(
      () => {
        loadData();
        // New agents/models appear in the DB while the page is open —
        // refresh the filter lists too, not just the data.
        loadMeta();
      },
      () => {
        sseConnected = false;
      },
      () => {
        sseConnected = true;
      },
      (event: any) => {
        if (event?.type === "settings_changed" && event.keys?.includes("theme")) {
          fetchTheme().then((t) => applyRemoteTheme(t)).catch(() => {});
        }
      },
    );
```

- [ ] **步骤 5：类型检查 + 构建**

```bash
cd frontend && npm run check && npm run build && cd ..
```

预期：svelte-check 0 errors；vite build 成功。

> **勘误（任务 9 实施发现）**：基线 svelte-check 本有 27 个存量错误——tsconfig 缺 `allowImportingTsExtensions`，与项目「.svelte.ts 显式扩展名导入」约定冲突。已前置修复（commit 56df624：tsconfig 加该选项 + Sidebar onNavigate 收窄为 ViewId 的 3 行纯类型修正），验证门恢复 0 errors 可达。任务 10 直接沿用。

- [ ] **步骤 6：Commit**

```bash
git add frontend/src/api/client.ts frontend/src/theme.svelte.ts frontend/src/App.svelte
git commit -m "feat(frontend): widget/agent-status/theme API 封装 + SSE typed 事件 + 主题后端同步"
```

---

### 任务 10：小组件前端（widget.html 入口 + 组件）

**文件：**
- 修改：`frontend/vite.config.ts`
- 创建：`frontend/widget.html`、`frontend/src/widget-main.ts`、`frontend/src/Widget.svelte`、`frontend/src/components/widget/WidgetCard.svelte`、`frontend/src/components/widget/AgentStatusRow.svelte`、`frontend/src/components/widget/WidgetSettings.svelte`

- [ ] **步骤 1：vite 多入口**

`frontend/vite.config.ts` 替换为：

```typescript
import { svelte } from "@sveltejs/vite-plugin-svelte";
import { defineConfig } from "vite";

export default defineConfig({
  plugins: [svelte()],
  build: {
    outDir: "dist",
    emptyOutDir: true,
    rollupOptions: {
      input: {
        main: "index.html",
        widget: "widget.html",
      },
    },
  },
  server: {
    proxy: {
      "/api": "http://127.0.0.1:8001",
    },
  },
});
```

- [ ] **步骤 2：widget.html + widget-main.ts**

创建 `frontend/widget.html`：

```html
<!DOCTYPE html>
<html lang="zh-CN">
  <head>
    <meta charset="UTF-8" />
    <meta name="viewport" content="width=device-width, initial-scale=1.0" />
    <title>Token 小组件</title>
    <script>
      // 首帧主题：WebView2 profile 里 localStorage 可能为空，随后由 GET /api/theme 校正
      try {
        var t = localStorage.getItem("token-stat-theme") || "amber";
        if (t && ["classic", "obsidian", "daylight", "amber", "neon"].indexOf(t) >= 0)
          document.documentElement.dataset.theme = t;
      } catch (e) {}
    </script>
  </head>
  <body>
    <div id="app"></div>
    <script type="module" src="/src/widget-main.ts"></script>
  </body>
</html>
```

创建 `frontend/src/widget-main.ts`：

```typescript
import "./app.css";
import Widget from "./Widget.svelte";
import { mount } from "svelte";

const app = mount(Widget, { target: document.getElementById("app")! });

export default app;
```

- [ ] **步骤 3：WidgetCard.svelte**

创建 `frontend/src/components/widget/WidgetCard.svelte`：

```svelte
<script lang="ts">
  let { label, value, sub = "" }: { label: string; value: string; sub?: string } = $props();
</script>

<div class="w-card">
  <div class="c-label">{label}</div>
  <div class="c-value">{value}</div>
  {#if sub}<div class="c-sub">{sub}</div>{/if}
</div>

<style>
  .w-card {
    background: var(--card);
    border: 1px solid var(--border);
    border-radius: 10px;
    padding: 8px 10px;
    min-width: 0;
  }
  .c-label { font-size: 11px; color: var(--text-2); }
  .c-value {
    font-size: 18px;
    font-weight: 700;
    color: var(--text);
    font-variant-numeric: tabular-nums;
    white-space: nowrap;
  }
  .c-sub { font-size: 10px; color: var(--text-3); white-space: nowrap; }
</style>
```

- [ ] **步骤 4：AgentStatusRow.svelte**

创建 `frontend/src/components/widget/AgentStatusRow.svelte`：

```svelte
<script lang="ts">
  import type { AgentStatusItem } from "../../api/client";
  import { agentColor } from "../../theme.svelte.ts";

  let { status, now }: { status: AgentStatusItem; now: number } = $props();

  const STATE_TEXT: Record<AgentStatusItem["state"], string> = {
    running: "运行中",
    completed: "已完成",
    idle: "空闲",
  };

  const ago = $derived.by(() => {
    if (status.state !== "completed" || !status.last_activity) return "";
    const mins = Math.max(0, Math.floor((now - new Date(status.last_activity).getTime()) / 60000));
    return mins < 1 ? "刚刚" : `${mins} 分钟前`;
  });
</script>

<div class="s-row">
  <span class="s-dot {status.state}"></span>
  <span class="s-name" style="color:{agentColor(status.agent)}">{status.agent}</span>
  <span class="s-state {status.state}">
    {STATE_TEXT[status.state]}{#if ago} · {ago}{/if}
  </span>
</div>

<style>
  .s-row {
    display: flex;
    align-items: center;
    gap: 7px;
    padding: 3px 0;
    font-size: 12px;
  }
  .s-dot { width: 8px; height: 8px; border-radius: 50%; flex: none; }
  .s-dot.running { background: var(--green); box-shadow: 0 0 6px rgba(var(--green-rgb), 0.6); }
  .s-dot.completed { background: var(--blue); }
  .s-dot.idle { background: var(--text-3); opacity: 0.5; }
  .s-name {
    flex: 1;
    min-width: 0;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
    font-weight: 600;
  }
  .s-state { color: var(--text-2); white-space: nowrap; font-size: 11px; }
  .s-state.running { color: var(--green); }
  .s-state.idle { color: var(--text-3); }
</style>
```

- [ ] **步骤 5：WidgetSettings.svelte**

创建 `frontend/src/components/widget/WidgetSettings.svelte`：

```svelte
<script lang="ts">
  let {
    cards,
    selectedCards,
    agents,
    selectedAgents,
    onTop,
    onToggleCard,
    onToggleAgent,
    onToggleOnTop,
  }: {
    cards: { id: string; label: string }[];
    selectedCards: string[];
    agents: string[];
    selectedAgents: string[];
    onTop: boolean;
    onToggleCard: (id: string) => void;
    onToggleAgent: (id: string) => void;
    onToggleOnTop: () => void;
  } = $props();
</script>

<div class="w-settings">
  <div class="g-title">统计卡片</div>
  {#each cards as c (c.id)}
    <label class="g-item">
      <input type="checkbox" checked={selectedCards.includes(c.id)} onchange={() => onToggleCard(c.id)} />
      {c.label}
    </label>
  {/each}
  <div class="g-title">监控 Agent</div>
  {#each agents as a (a)}
    <label class="g-item">
      <input type="checkbox" checked={selectedAgents.includes(a)} onchange={() => onToggleAgent(a)} />
      {a}
    </label>
  {/each}
  <div class="g-title">窗口</div>
  <label class="g-item">
    <input type="checkbox" checked={onTop} onchange={onToggleOnTop} />
    窗口置顶
  </label>
</div>

<style>
  .w-settings {
    background: var(--card);
    border: 1px solid var(--border);
    border-radius: 10px;
    padding: 8px 10px;
    margin-bottom: 8px;
    max-height: 260px;
    overflow-y: auto;
  }
  .g-title {
    font-size: 10px;
    color: var(--text-3);
    margin: 6px 0 2px;
    text-transform: uppercase;
    letter-spacing: 0.05em;
  }
  .g-title:first-child { margin-top: 0; }
  .g-item {
    display: flex;
    align-items: center;
    gap: 6px;
    font-size: 12px;
    color: var(--text-2);
    padding: 2px 0;
    cursor: pointer;
  }
  .g-item input { accent-color: var(--primary); }
</style>
```

- [ ] **步骤 6：Widget.svelte**

创建 `frontend/src/Widget.svelte`：

```svelte
<script lang="ts">
  import { onMount } from "svelte";
  import {
    fetchSummary, fetchCacheRatio, fetchQuota, fetchConfig, fetchAgents,
    fetchAgentStatus, fetchWidgetSettings, updateWidgetSettings, fetchTheme,
    createEventSource,
    type AgentStatusItem, type WidgetSettings,
  } from "./api/client";
  import { formatNumber } from "./motion";
  import { agentColor, applyRemoteTheme } from "./theme.svelte.ts";
  import type { SummaryResponse, QuotaSnapshot } from "./types";
  import WidgetCard from "./components/widget/WidgetCard.svelte";
  import AgentStatusRow from "./components/widget/AgentStatusRow.svelte";
  import WidgetSettingsPanel from "./components/widget/WidgetSettings.svelte";

  let summary = $state<SummaryResponse | null>(null);
  let cacheRatio = $state(0);
  let quotaItems = $state<QuotaSnapshot[]>([]);
  let rate = $state(7.25);
  let statuses = $state<AgentStatusItem[]>([]);
  let knownAgents = $state<string[]>([]);
  let settings = $state<WidgetSettings>({
    cards: ["today_tokens", "today_cost", "cache_ratio", "request_count"],
    agents: [], on_top: true, bounds: null,
  });
  let showSettings = $state(false);
  let connected = $state(false);
  let updatedAt = $state("");
  let now = $state(Date.now());

  const ALL_CARDS = [
    { id: "today_tokens", label: "今日 Token" },
    { id: "today_cost", label: "今日费用" },
    { id: "cache_ratio", label: "缓存命中率" },
    { id: "request_count", label: "请求次数" },
    { id: "quota_summary", label: "套餐余量" },
    { id: "agent_top", label: "Agent 用量 Top" },
  ];

  // agents=[] 语义为默认（有数据的全部 agent）；全部取消勾选会回到默认
  const monitoredAgents = $derived(settings.agents.length ? settings.agents : knownAgents);
  const visibleStatuses = $derived(statuses.filter((s) => monitoredAgents.includes(s.agent)));
  const allAgentIds = $derived(statuses.length ? statuses.map((s) => s.agent) : knownAgents);
  const agentTotals = $derived.by(() => {
    const m = new Map<string, number>();
    for (const b of summary?.breakdown ?? []) {
      m.set(b.agent, (m.get(b.agent) ?? 0) + b.input_tokens + b.output_tokens + b.cache_read_tokens + b.cache_write_tokens);
    }
    return [...m.entries()].sort((a, b) => b[1] - a[1]).slice(0, 5);
  });
  const maxAgentTokens = $derived(agentTotals.length ? agentTotals[0][1] : 1);
  const has = (id: string) => settings.cards.includes(id);

  function delta(key: "total_tokens" | "cost_usd" | "call_count"): string {
    const prev = summary?.previous;
    if (!summary || !prev || !prev[key]) return "";
    const d = ((summary[key] - prev[key]) / prev[key]) * 100;
    return `${d >= 0 ? "↑" : "↓"} ${Math.abs(d).toFixed(1)}% 较昨日`;
  }

  async function loadAll() {
    try {
      const [s, c, q] = await Promise.all([
        fetchSummary({ range: "today", group_by: "agent", compare: "true" }),
        fetchCacheRatio({ range: "today" }),
        fetchQuota().catch(() => ({ items: [] as QuotaSnapshot[], total: 0 })),
      ]);
      summary = s;
      cacheRatio = c.overall_cache_ratio ?? 0;
      quotaItems = q.items ?? [];
      updatedAt = new Date().toLocaleTimeString("zh-CN", { hour12: false });
    } catch (e) {
      console.warn("widget load failed", e);
    }
  }

  onMount(() => {
    fetchConfig().then((c) => (rate = c.usd_to_cny_rate)).catch(() => {});
    fetchAgents().then((a) => (knownAgents = a)).catch(() => {});
    fetchWidgetSettings().then((s) => (settings = s)).catch(() => {});
    fetchTheme().then((t) => applyRemoteTheme(t)).catch(() => {});
    fetchAgentStatus().then((r) => (statuses = r.agents)).catch(() => {});
    loadAll();
    const es = createEventSource(
      () => loadAll(),
      () => (connected = false),
      () => (connected = true),
      (event: any) => {
        if (event?.type === "agent_status") {
          statuses = event.agents;
        } else if (event?.type === "settings_changed" && event.keys?.includes("theme")) {
          fetchTheme().then((t) => applyRemoteTheme(t)).catch(() => {});
        }
        // keys 仅含 widget 的事件忽略：那是自身写入触发的，避免回环
      },
    );
    const tick = setInterval(() => (now = Date.now()), 30_000);
    return () => {
      es.close();
      clearInterval(tick);
    };
  });

  function saveSettings(patch: Partial<WidgetSettings>) {
    settings = { ...settings, ...patch };
    updateWidgetSettings(patch).catch(() => {});
  }
  function toggleCard(id: string) {
    const cards = settings.cards.includes(id)
      ? settings.cards.filter((c) => c !== id)
      : [...settings.cards, id];
    saveSettings({ cards });
  }
  function toggleAgent(id: string) {
    const base = monitoredAgents;
    const agents = base.includes(id) ? base.filter((a) => a !== id) : [...base, id];
    saveSettings({ agents });
  }
  function toggleOnTop() {
    const v = !settings.on_top;
    saveSettings({ on_top: v });
    (window as any).pywebview?.api?.set_on_top(v);
  }
  function closeWidget() {
    (window as any).pywebview?.api?.close_widget();
  }
</script>

<div class="widget">
  <header class="w-head">
    <span class="w-title">≡ Token 统计</span>
    <span class="w-actions">
      <button class="w-btn" title="设置" onclick={() => (showSettings = !showSettings)}>⚙</button>
      <button class="w-btn" class:active={settings.on_top} title="置顶" onclick={toggleOnTop}>📌</button>
      <button class="w-btn" title="关闭" onclick={closeWidget}>✕</button>
    </span>
  </header>

  {#if showSettings}
    <WidgetSettingsPanel
      cards={ALL_CARDS}
      selectedCards={settings.cards}
      agents={allAgentIds}
      selectedAgents={monitoredAgents}
      onTop={settings.on_top}
      onToggleCard={toggleCard}
      onToggleAgent={toggleAgent}
      onToggleOnTop={toggleOnTop}
    />
  {/if}

  <section class="w-cards">
    {#if has("today_tokens")}
      <WidgetCard label="今日 Token" value={summary ? formatNumber(summary.total_tokens) : "—"} sub={delta("total_tokens")} />
    {/if}
    {#if has("today_cost")}
      <WidgetCard label="今日费用" value={summary ? `¥ ${(summary.cost_usd * rate).toFixed(2)}` : "—"} sub={delta("cost_usd")} />
    {/if}
    {#if has("cache_ratio")}
      <WidgetCard label="缓存命中率" value={`${(cacheRatio * 100).toFixed(1)}%`} />
    {/if}
    {#if has("request_count")}
      <WidgetCard label="请求次数" value={summary ? formatNumber(summary.call_count) : "—"} />
    {/if}
  </section>

  {#if has("quota_summary") && quotaItems.length}
    <section class="w-quota">
      {#each quotaItems as q (q.provider)}
        <div class="q-row">
          <span class="q-name">{q.display_name}</span>
          {#if q.source === "error"}
            <span class="q-err">获取失败</span>
          {:else if q.main_window}
            <span class="q-bar"><i style="width:{Math.round((1 - q.main_window.ratio) * 100)}%"></i></span>
            <span class="q-pct">{Math.round((1 - q.main_window.ratio) * 100)}%</span>
          {/if}
        </div>
      {/each}
    </section>
  {/if}

  {#if has("agent_top") && agentTotals.length}
    <section class="w-top">
      {#each agentTotals as [agent, tokens] (agent)}
        <div class="t-row">
          <span class="t-name" style="color:{agentColor(agent)}">{agent}</span>
          <span class="t-bar"><i style="width:{(tokens / maxAgentTokens) * 100}%;background:{agentColor(agent)}"></i></span>
          <span class="t-val">{formatNumber(tokens)}</span>
        </div>
      {/each}
    </section>
  {/if}

  <section class="w-status">
    <div class="w-sec-title">Agent 状态</div>
    {#each visibleStatuses as s (s.agent)}
      <AgentStatusRow status={s} {now} />
    {:else}
      <div class="w-empty">暂无勾选的 agent</div>
    {/each}
  </section>

  <footer class="w-foot">
    <span class="w-conn" class:ok={connected}>{connected ? "🟢 实时连接" : "⚪ 连接断开"}</span>
    <span>{updatedAt}</span>
  </footer>
</div>

<style>
  .widget {
    display: flex;
    flex-direction: column;
    gap: 8px;
    padding: 8px 10px 6px;
    min-height: 100vh;
    /* 勘误（任务 12a 冒烟）：min-height:100vh 已改 height:100vh（底栏恒驻），.w-quota/.w-top 加 min-height:0 overflow-y:auto（最小窗口全卡边界） */
    box-sizing: border-box;
    background: var(--bg);
    color: var(--text);
    font-size: 13px;
    user-select: none;
  }
  .w-head {
    display: flex;
    align-items: center;
    justify-content: space-between;
    cursor: grab;
  }
  .w-title { font-weight: 700; font-size: 13px; color: var(--text-2); }
  .w-actions { display: flex; gap: 2px; }
  .w-btn {
    background: none;
    border: none;
    color: var(--text-3);
    font-size: 12px;
    padding: 2px 5px;
    border-radius: 6px;
    cursor: pointer;
  }
  .w-btn:hover { background: var(--card-hover); color: var(--text); }
  .w-btn.active { color: var(--primary); }
  .w-cards { display: grid; grid-template-columns: 1fr 1fr; gap: 6px; }
  .w-quota, .w-top, .w-status {
    background: var(--card);
    border: 1px solid var(--border);
    border-radius: 10px;
    padding: 7px 10px;
  }
  .q-row { display: flex; align-items: center; gap: 6px; padding: 2px 0; font-size: 11px; }
  .q-name { color: var(--text-2); flex: none; max-width: 45%; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .q-bar { flex: 1; height: 5px; border-radius: 3px; background: rgba(var(--border-rgb), 0.6); overflow: hidden; }
  .q-bar i { display: block; height: 100%; background: var(--primary); border-radius: 3px; }
  .q-pct { color: var(--text); font-variant-numeric: tabular-nums; flex: none; }
  .q-err { color: var(--red); font-size: 10px; }
  .t-row { display: flex; align-items: center; gap: 6px; padding: 2px 0; font-size: 11px; }
  .t-name { flex: none; width: 74px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; font-weight: 600; }
  .t-bar { flex: 1; height: 5px; border-radius: 3px; background: rgba(var(--border-rgb), 0.6); overflow: hidden; }
  .t-bar i { display: block; height: 100%; border-radius: 3px; }
  .t-val { flex: none; color: var(--text-2); font-variant-numeric: tabular-nums; }
  .w-sec-title { font-size: 10px; color: var(--text-3); margin-bottom: 3px; letter-spacing: 0.05em; }
  .w-empty { font-size: 11px; color: var(--text-3); padding: 4px 0; }
  .w-foot {
    display: flex;
    justify-content: space-between;
    font-size: 10px;
    color: var(--text-3);
    padding-top: 2px;
  }
  .w-conn.ok { color: var(--green); }
</style>
```

> **勘误（任务 10 质量审查）**：原稿 saveSettings 即发 PUT 缺失规格 §2.4 要求的防抖 500ms 与乱序防护——已改为 latest-wins 合并队列（500ms 防抖 + 在途保留 pending + 成功用生效值校正 + 失败重拉）；另修 quota 超额钳制（1-ratio 可为负）、缓存卡 null 态（后端未起不显示假 0.0%）、on_top 双重 PUT 消除（pywebview api 已持久化）、长驻窗口 knownAgents 随 loadAll 刷新、状态区 flex 滚动、EOF 换行。

- [ ] **步骤 7：类型检查 + 构建**

```bash
cd frontend && npm run check && npm run build && cd ..
```

预期：0 errors；`dist/widget.html` 与 `dist/index.html` 都生成（`ls frontend/dist` 确认）。

- [ ] **步骤 8：Commit**

```bash
git add frontend/vite.config.ts frontend/widget.html frontend/src/widget-main.ts frontend/src/Widget.svelte frontend/src/components/widget
git commit -m "feat(widget): 小组件前端 — 统计卡片/agent 状态/设置弹层，复用主题与 SSE"
```

---

### 任务 11：打包适配与构建

**文件：**
- 修改：`pyproject.toml`（version）、`CHANGELOG.md`、`build/tray_app.spec:21-41`（hiddenimports）、`_extra_binaries` 段

- [ ] **步骤 0：bump 版本 + CHANGELOG（先于构建，build_exe 从 pyproject 读版本）**

`pyproject.toml` `version = "0.1.17"` → `"0.1.18"`；`CHANGELOG.md` 顶部按现有格式加 0.1.18 条目（桌面小组件：托盘开关、统计卡片、agent 会话状态监控、主题跟随）。

```bash
git add pyproject.toml CHANGELOG.md
git commit -m "chore(release): bump installer version to 0.1.18 (桌面小组件)"
```

- [ ] **步骤 1：spec hiddenimports 追加**

`hiddenimports = [...]` 列表末尾追加：

```python
    "backend.widget_process",
    "backend.widget_manager",
    "backend.monitor.agent_status",
    "backend.api.widget",
    "backend.api.agent_status",
    "webview",
    "webview.platforms.edgechromium",
    "clr",
    "psutil",
```

> **勘误（任务 11 规格审查）**：原稿的 `"Python.Runtime"` hiddenimport 是 no-op——它是 .NET 程序集非 Python 模块，PyInstaller 永远报 not found（构建日志唯一 ERROR，可能掩盖真实错误）。DLL 收编由 hook-clr.py + collect_dynamic_libs("pythonnet") 覆盖，已删除该行。

- [ ] **步骤 2：spec binaries 收集 webview/pythonnet DLL**

在 `_extra_binaries = []` 之前加 import，并在 conda OpenSSL 段之后追加：

```python
from PyInstaller.utils.hooks import collect_dynamic_libs

# pywebview (EdgeChromium) 与 pythonnet 的原生 DLL；包不存在时静默跳过。
for _pkg in ("webview", "pythonnet", "clr"):
    try:
        _extra_binaries += collect_dynamic_libs(_pkg)
    except Exception:
        pass
```

- [ ] **步骤 3：构建（后台 + 日志，约 8-20 分钟）**

```bash
export PATH="/f/Tools/InnoSetup:/f/nvm/nodejs:$PATH"
cd "D:\research project\ai-token-usage-statistics"
./.venv-win/Scripts/python.exe build/build_exe.py > build/build-0.1.18.log 2>&1
echo "BUILD_EXIT=$?"
```

（用 run_in_background 执行。）

- [ ] **步骤 4：验证构建产物**

```bash
grep -E "Successful compile|installer:|WARNING.*ISCC" build/build-0.1.18.log
ls dist/ai-token-usage/_internal/frontend/dist/widget.html
ls build/output/*.exe
```

预期：日志含 `Successful compile`；`widget.html` 在打包产物里；安装器 exe 存在。**若 ISCC 被跳过（无安装器），修 PATH 后重跑，不得当作成功。**

- [ ] **步骤 5：静态验证冻结模块（安装版运行时不打扰它）**

```bash
./.venv-win/Scripts/python.exe -c "
from PyInstaller.archive.readers import CArchiveReader
r = CArchiveReader('dist/ai-token-usage/ai-token-usage.exe')
names = list(r.toc)
for m in ('backend.widget_process', 'backend.widget_manager', 'backend.monitor.agent_status'):
    print(m, any(m in n for n in names))
"
```

预期：三个都 True（模块在 PYZ 内则用 ZlibArchiveReader 进一步确认；至少确认 webview/clr DLL 存在于 `dist/ai-token-usage/_internal/`：`ls dist/ai-token-usage/_internal | grep -i -E "webview|Python.Runtime|clr"`）。

- [ ] **步骤 6：Commit**

```bash
git add build/tray_app.spec
git commit -m "build: PyInstaller 收编 pywebview/pythonnet/psutil 与小组件模块"
```

---

### 任务 12：端到端验证 + 版本发布

**文件：**
- 校准：`backend/monitor/agent_status.py` 的 `PROCESS_PATTERNS`（按实测）
- （版本 bump 已在任务 11 步骤 0 完成）

- [ ] **步骤 2：开发态小组件冒烟（不需要退出安装版）**

前置：dev 后端在 8001 运行（若没有：`./.venv-win/Scripts/python.exe -m uvicorn backend.main:app --port 8001` 后台起）；写 dev instance.json：

```bash
./.venv-win/Scripts/python.exe -c "from backend.tray_app import write_instance_state; write_instance_state('127.0.0.1', 8001)"
./.venv-win/Scripts/python.exe -m backend.tray_app --widget
```

预期：右下角出现无边框置顶小组件；卡片有真实数据；agent 状态区列出有数据的 agent；⚙ 弹层勾选即时生效；拖动/缩放后关闭重开位置恢复；✕ 关闭后进程退出。
（注意：dev 库是仓库 `data/`，agent 构成与安装版不同——状态流转用安装版复核。）

- [ ] **步骤 3：前端 dev 冒烟（浏览器）**

```bash
cd frontend && npm run dev
```

打开 [http://localhost:5173/widget.html](http://localhost:5173/widget.html)：卡片渲染、设置勾选、SSE 连接指示为绿；主面板 [http://localhost:5173](http://localhost:5173) 切主题 → 小组件页跟随（同浏览器 SSE）。

- [ ] **步骤 4：进程匹配表校准**

在 ZCode/Codex 等真实运行时执行：

```bash
./.venv-win/Scripts/python.exe -c "
import psutil
keys = ('zcode','codex','qoder','hermes','mimo','opencode','openclaude','hanako')
for p in psutil.process_iter(['name','cmdline']):
    try:
        hay = ((p.info['name'] or '') + ' ' + ' '.join(p.info['cmdline'] or [])).lower()
    except Exception:
        continue
    if any(k in hay for k in keys):
        print(p.info['name'], '|', ' '.join(p.info['cmdline'] or [])[:140])
"
```

对照输出核实 `PROCESS_PATTERNS`：误匹配（如编辑器插件进程含关键词）→ 收紧模式；漏匹配 → 补充。有改动则补跑 `pytest tests/test_agent_status.py` 并 commit：

```bash
git add backend/monitor/agent_status.py
git commit -m "fix(monitor): 按真实进程校准 agent 匹配表"
```

- [ ] **步骤 5：重新构建（若步骤 4 校准改了代码）**

重复任务 11 步骤 3-4（日志 `build/build-0.1.18.log`），确认安装器生成。无代码改动则跳过。

- [ ] **步骤 6：更新安装版（需用户同意退出正在运行的托盘）**

征得用户同意后：退出托盘（右键→退出），然后：

```bash
export MSYS2_ARG_CONV_EXCL="*"
"build/output/AI-Token-Usage-Setup-0.1.18.exe" /VERYSILENT /SUPPRESSMSGBOXES /NORESTART /CLOSEAPPLICATIONS
"F:/ai-token-usage/ai-token-usage.exe" &
```

（安装目录以实际为准；`[Run] skipifsilent` 意味着静默安装不自动启动，需手动起。）

- [ ] **步骤 7：安装版实测清单（真实库 %APPDATA%\ai-token-usage）**

逐项确认：
1. 托盘右键出现「显示小组件」，点击开启/关闭，勾选态正确；
2. 点窗口 ✕ 关闭 → 菜单勾选自动取消；
3. 小组件卡片数据与主面板今日口径一致（费用 CNY、缓存率）；
4. 勾选/取消卡片与 agent → 重启小组件后保留；
5. 主面板切主题 → 小组件 1-2s 内跟随；
6. ZCode 正在运行本会话 → 状态「运行中」；结束一个会话后 ≤90s 变「已完成 · 刚刚」（completed→idle 的 30min 边界在开发态验证：dev 后端带 `TOKEN_STAT_STATUS_COMPLETED_TTL_SECONDS=60` 重启，观察 1min 后转空闲；安装版不做该等待）；
7. 拖动/缩放 → 关闭重开位置恢复；
8. 托盘退出 → 小组件进程一并退出（任务管理器确认无残留 ai-token-usage.exe --widget）；
9. 重复开启 → 无第二实例。

- [ ] **步骤 8：全量测试收尾 + 发布（按项目发布约定）**

```bash
./.venv-win/Scripts/python.exe -m pytest tests/ -q
```

预期：全部 PASS。合并到 main 后按发布约定：bump commit 上打 annotated tag `v0.1.18`，GitHub REST API（PAT 从 origin remote 提取）创建 release，唯一资产 `AI-Token-Usage-Setup-0.1.18.exe`，中文 notes。推送 main 触发 CI。

---

## 自检记录（计划作者）

**规格覆盖度：** §1 进程/窗口→任务 7、8；§2 前端→任务 9、10；§3 监控→任务 4、5、6；§4 设置/主题→任务 2、3、9；§5 打包→任务 0、11；§6 错误处理→任务 8（MessageBox/互斥体/wait_ready）、6（WSL/降级）、10（断线指示）、7（退出清理）；§7 测试→各任务 TDD + 任务 12；§8 实施注意→任务 5（独立只读查询）、1（签名兼容）、12 步骤 4（校准）。无遗漏。

**占位符扫描：** 无 TODO/待定；进程匹配表给出初始值 + 校准步骤（任务 12 步骤 4 有完整命令与判定规则）。

**类型一致性：** `AgentStatus.to_dict()` 字段（agent/state/last_activity/source）= 前端 `AgentStatusItem`；`derive_state` 签名在任务 4 定义、任务 6 调用一致；`notify_event` 任务 1 定义、任务 3/6 使用；`_sanitize_widget`/`_validate_widget_update` 任务 2 定义并自用；`applyRemoteTheme` 任务 9 定义、任务 10 使用；`paths.is_frozen()` 已存在（tests/test_tray_app.py 已 monkeypatch 过）。