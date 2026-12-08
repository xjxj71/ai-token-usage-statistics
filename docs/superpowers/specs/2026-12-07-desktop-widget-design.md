# 桌面小组件（Desktop Widget）设计规格

日期：2026-12-07 · 状态：已获用户批准的设计，待规格审查
分支依赖：基于 `feat/ui-themes`（依赖其 CSS 变量主题系统）；开发分支 `feat/desktop-widget`，发布走 main（CI 仅 main 触发）。

## 背景与目标

主面板是系统浏览器打开的 localhost 页面（`backend/tray_app.py:287-288`），用户需要一个**常驻置顶的桌面小组件**：

1. 托盘右键菜单可开关小组件；
2. 展示一个或多个统计卡片的实时数据（用户勾选）；
3. 监控 agent 状态，**只监控勾选的 agent**，状态语义为「会话活跃状态」：
   - **运行中**：该 agent 有活跃会话（精确运行信号 / 近期 token 活动 / 进程存活且近期有活动）；
   - **已完成**：最近一个会话刚结束（30 分钟内有过活动，当前不活跃）；
   - **空闲（待执行）**：当前无会话、近期无活动。

状态由进程检测 + 会话活跃时间推断，零侵入（不需要各 agent 装 hooks），覆盖全部 11 个已注册采集器对应的 agent。

## 范围

**做**：Windows 专属小组件子进程（pywebview 无边框置顶窗口）、托盘开关菜单项、widget.html 前端入口、agent 状态监控后端 + SSE 推送、小组件设置持久化、主题后端同步、打包适配。

**不做（v1 明确排除）**：任务队列级状态语义、窗口透明度/点击穿透、小组件内图表（纯数字 + 进度条）、小组件崩溃自动重启、跨平台（非 Windows 隐藏菜单项）、小组件内改主题（只跟随主面板）。

## 总体架构

```
┌─ 主进程 ai-token-usage.exe ────────────────────────────┐
│  主线程: pystray 消息循环                               │
│    └─ 菜单「显示小组件」(checked) ── Popen/terminate ──┼──┐
│  后台线程: uvicorn (FastAPI)                           │  │
│    ├─ 采集循环 5s ── notify_new_records()              │  │
│    ├─ 状态监控循环 5s ── agent_status 事件（仅变化时）  │  │
│    └─ SSE /api/stream（泛化为 typed 事件）             │  │
└───────────────────────────────────────────────────────┘  │
                                                           ▼
┌─ 小组件子进程 ai-token-usage.exe --widget ───────────────┐
│  读 data/instance.json → base_url → wait_ready           │
│  互斥体 Local\AiTokenUsageWidget（防重复开启）            │
│  pywebview 窗口: frameless + on_top + easy_drag          │
│    └─ WebView2 加载 {base_url}/widget.html               │
│         ├─ GET /api/summary?range=today&group_by=agent   │
│         ├─ GET /api/agent-status                         │
│         ├─ GET /api/widget/settings                      │
│         └─ SSE /api/stream（new_records / agent_status / │
│             settings_changed）                           │
└──────────────────────────────────────────────────────────┘
```

窗口层方案选型（已确认）：**A. 独立子进程 + pywebview**。理由：崩溃隔离；避开 pystray 主线程消息循环与 WebView2 COM 套间同进程共存的风险；完整复用 Svelte/主题/SSE；打包仍是同一个 exe。备选 B（同进程线程）冲突风险高、C（纯 Win32 GDI 自绘）无法复用前端，均否决。

## 1. 进程与窗口生命周期

### 1.1 `--widget` 启动分支（`backend/tray_app.py`）

在 `main()`（329 行）解析 `--minimized` 之后、`acquire_single_instance()`（337 行）**之前**插入分支：

```python
if "--widget" in sys.argv[1:]:
    from backend.widget_process import run_widget
    return run_widget()
```

新模块 `backend/widget_process.py`，职责：

1. 仅 Windows（`sys.platform == "win32"`，否则记日志返回 1）；
2. 获取互斥体 `Local\AiTokenUsageWidget`（复用 `acquire_single_instance` 的 CreateMutexW 模式，独立函数）；已存在 → 静默返回 0；
3. 读 `data/instance.json`（复用 `read_instance_state`，163-173 行）拿 `base_url`；读不到 → 弹错误提示返回 1；
4. 复用 `wait_ready(base_url)`（247-259 行）探测服务；随后 HTTP `GET /api/widget/settings` 取 `on_top` 与 `bounds`（失败用默认值，记日志）；
5. `webview.create_window("Token 小组件", base_url + "/widget.html", width=320, height=480, min_size=(280, 240), frameless=True, on_top=<settings.on_top>, resizable=True, easy_drag=True, x/y=<恢复的 bounds 或默认>)`；
6. 默认位置：主屏工作区右下角，距边缘 16px；有保存的 bounds 则恢复，并夹取到当前虚拟屏幕范围内（防多显示器/分辨率变化后窗口丢失）；
7. 窗口事件：`moved`/`resized` → 1s 防抖 `PUT /api/widget/settings {bounds}`；`closed` → 释放互斥体、进程退出；
8. 暴露 `pywebview.api`（js_api）：`set_on_top(bool)`（写 `window.on_top` + 持久化）、`close_widget()`（`window.destroy()`）；（勘误：原稿的 `get_bounds()` 前端无消费方，实现时裁掉）；另订阅 `closing` 事件同步 flush 最终 bounds（防抖窗口内关闭不丢位置）；
9. WebView2 运行时缺失（pywebview 抛异常）→ `ctypes.MessageBoxW` 友好提示「需要 Microsoft Edge WebView2 运行时」+ 日志，返回 1。不做 MSHTML 降级（渲染效果不可接受）。

### 1.2 托盘菜单（`show_tray()`，280-310 行）

```python
menu = Menu(
    MenuItem("打开面板", on_open, default=True),
    MenuItem("显示小组件", on_toggle_widget, checked=lambda item: widget_running()),
    MenuItem("退出", on_exit),
)
```

- 新增 `backend/widget_manager.py`（主进程侧）：`start_widget()` / `stop_widget()` / `widget_running()`，持有 `subprocess.Popen` 句柄；
- 启动命令：冻结态（`getattr(sys, "frozen", False)`）`[sys.executable, "--widget"]`；开发态 `[sys.executable, "-m", "backend.tray_app", "--widget"]`（与现有入口方式保持一致）；
- 守护线程每 1s `poll()` 子进程：退出 → 清句柄 + `icon.update_menu()`（用户点窗口 × 关闭时菜单勾选态同步取消）；
- `on_exit`（290 行）与 `main()` 的 finally（379-382 行）：先 `stop_widget()`（`terminate()` → `wait(3)` → 仍存活则 `kill()`）再走原退出流程；
- 非 Windows：菜单不含该项。

## 2. 前端设计

### 2.1 入口与文件

- `frontend/vite.config.ts`：`build.rollupOptions.input = { main: "index.html", widget: "widget.html" }`（多入口，dist 自动被 `tray_app.spec` datas 收编）；
- 新文件：`frontend/widget.html`、`frontend/src/widget-main.ts`、`frontend/src/Widget.svelte`、`frontend/src/components/widget/WidgetCard.svelte`、`AgentStatusRow.svelte`、`WidgetSettings.svelte`；
- 复用：`app.css`（全部主题 CSS 变量）、`theme.svelte.ts`、`api/client.ts`（SSE 客户端 + 请求封装）、token/费用格式化与 agent 配色工具、`types/`。

### 2.2 布局（默认 320×480，可缩放 280×240 起）

```
┌──────────────────────────────┐
│ ≡ Token 统计        ⚙ 📌 ✕ │  头部=拖动区(easy_drag)；⚙设置 📌置顶切换 ✕关闭
├──────────────────────────────┤
│ 今日 Token    今日费用        │  统计卡区：2 列网格，卡片可勾选
│  1.24M         ¥ 8.32        │
│ 缓存命中率    请求次数        │
│   87.2%        342           │
│ 套餐余量  智谱 ▓▓▓░ 62%      │  （quota_summary 为整行宽卡）
├──────────────────────────────┤
│ Agent 状态                    │  只列勾选的 agent
│ ● ZCode       运行中          │  绿=running
│ ● Claude Code 已完成 · 3分钟前│  蓝=completed（相对时间由 last_activity 计算）
│ ○ Codex       空闲            │  灰=idle
├──────────────────────────────┤
│ 🟢 实时连接      14:32:05    │  SSE 连接指示 + 最近数据更新时间
└──────────────────────────────┘
```

### 2.3 统计卡候选（设置勾选，默认前 4 个）

| id | 内容 | 数据来源 |
|---|---|---|
| `today_tokens` | 今日总 Token + 环比昨日 | `/api/summary?range=today&group_by=agent&compare=true` → `totals.total_tokens` / `previous` |
| `today_cost` | 今日费用 CNY | 同上 `totals.cost_usd` × 汇率（`/api/config`，与主面板一致） |
| `cache_ratio` | 缓存命中率 | 复用主面板命中率计算口径（summary totals 推导） |
| `request_count` | 今日请求次数 | `totals.call_count` |
| `quota_summary` | 各已配置套餐：名称 + 剩余百分比进度条（钳制 0-100，超额显示 0%）；error 快照显示「获取失败」，未配置不显示。（勘误：原稿的「重置标签」v1 省略，留 v1.1） | `/api/quota`（缓存快照，随 SSE 防抖刷新） |
| `agent_top` | 今日各 agent Token 横向条（前 5） | summary `breakdown` 按 agent 聚合 |

### 2.4 Agent 状态区与设置弹层

- 状态行：agent 徽标色点（复用 `agentBadge`/`agentColor`）+ 显示名 + 状态文案；`completed` 附「N 分钟前」（前端由 `last_activity` 计算，每分钟重算）；
- 默认勾选：库中出现过数据的全部 agent（`GET /api/agents`）；设置弹层里可勾选全部 11 个注册 agent（含从未有数据的，显示灰色空闲）；
- 设置弹层（⚙，页内 popover）：统计卡复选框、agent 复选框、置顶开关；改动即 `PUT /api/widget/settings`（防抖 500ms）；
- 📌 按钮：切换置顶（调 `pywebview.api.set_on_top`），与设置弹层里的开关联动；
- ✕ 按钮：调 `pywebview.api.close_widget()` → 子进程退出 → 托盘菜单取消勾选。

### 2.5 数据流与刷新

- 初始：`Promise.all` 拉 summary / agent-status / widget-settings / theme / config（汇率）/ agents；
- SSE `new_records` → 3s 防抖 → 重拉 summary + quota（与主面板 `client.ts:73` 同节奏）；
- SSE `agent_status` → 直接替换状态列表（事件携带全量状态，前端按勾选过滤）；
- SSE `settings_changed`（keys 含 `theme`）→ 重读主题并应用 `document.documentElement.dataset.theme`；keys 仅含 `widget` 的事件忽略（那是小组件自身写入触发的，避免回环）；
- SSE 断线：底栏「连接断开」灰点，沿用 `client.ts` 现有重连/降级逻辑；窗口不关闭。

## 3. 后端：agent 状态监控

### 3.1 模块与 API

- 新模块 `backend/monitor/agent_status.py`：状态推导 + 5s 轮询任务（FastAPI lifespan 启动，与采集循环同生命周期；`polling_disabled` 时不运行）；
- 新路由 `backend/api/agent_status.py`：

```
GET /api/agent-status →
{
  "generated_at": "ISO8601",
  "agents": [
    {"agent": "zcode", "state": "running|completed|idle",
     "last_activity": "ISO8601|null", "source": "exact|activity|process|none"}
  ]
}
```

全部 11 个注册 agent 都返回（前端按勾选过滤）；`last_activity` 为该 agent 最近一次活动（token 行时间戳 / 会话文件 mtime / 精确信号时间）的最大值。

### 3.2 信号源（按优先级）

| 信号 | 实现 | 覆盖 |
|---|---|---|
| 精确运行信号 | ZCode：只读查询源库 `~/.zcode/cli/db/db.sqlite` 的 `model_usage WHERE status='running' AND completed_at IS NULL`（现有采集器 `zcode.py:71` 过滤掉的行，这里单独查询，不动采集口径）；Hermes/Hermes-Win：采集器状态里的 `open_session_ids` 非空 | zcode、hermes、hermes-win |
| 活跃时间 | ① 主库单条 `SELECT agent, MAX(timestamp) FROM token_usage GROUP BY agent`；② 采集器可选钩子 `last_activity_hint() -> float|None`（`backend/collectors/base.py` 新增默认实现返回 None；v1 给 claude-code 实现：会话 JSONL 最新文件 mtime，经 UNC 路径 stat，失败静默返回 None） | 全部 |
| 进程存活 | psutil `process_iter(["name","cmdline"])` 单次扫描共享结果，`asyncio.to_thread` 执行避免阻塞事件循环；按 agent 匹配表（name/cmdline 子串，初始表实现时对真实进程核实，无可靠模式的 agent 跳过）；WSL 内 agent（claude-code、openclaw、hermes 等）不做进程检测，结合现有 `is_wsl_running()`（`config.py:151-196`，TTL 缓存）：WSL 未运行 → 直接 idle | Windows 原生 agent |

### 3.3 判定规则（无状态推导，重启不丢语义）

阈值进 `backend/config.py`（pydantic-settings，可 env 覆盖）：

```
status_active_window_seconds: int = 90      # 活动窗口
status_process_window_seconds: int = 600    # 进程存活时的放宽活动窗口
status_completed_ttl_seconds: int = 1800    # 「已完成」保留时长
status_poll_seconds: int = 5                # 轮询间隔（与采集一致）
```

对每个 agent（now = 当前时间，last = last_activity）：

- **running**：精确运行信号为真 OR `now - last ≤ 90s` OR（进程存活 AND `now - last ≤ 600s`）——第三项覆盖「长时间工具调用、暂无 token 产出」的间隙；
- **completed**：非 running AND `last` 非空 AND `now - last ≤ 1800s`；
- **idle**：其余（含从未有数据、WSL 未运行）。

### 3.4 SSE 推送

`backend/api/stream.py` 泛化：`_subscribers` 队列载荷 `bool` → `dict`；新增 `notify_event(payload: dict)`，`notify_new_records()` 改为 `notify_event({"type": "new_records"})` 的薄封装（调用方 `registry.py` 不变）；生成器直接 yield 载荷 JSON，heartbeat/timeout 逻辑不变。

监控循环每轮计算全量状态，与上一轮比较（内存缓存），**有变化才** `notify_event({"type":"agent_status","agents":[...]})`。新客户端初始状态走 REST，不依赖 SSE 补发。

## 4. 设置持久化与主题同步

### 4.1 存储（扩展现有 `data/app_settings.json` 机制）

`backend/maintenance.py`：`_DEFAULT_APP_SETTINGS`（39-43 行）新增两个键：

```python
"theme": "amber",
"widget": {
    "cards": ["today_tokens", "today_cost", "cache_ratio", "request_count"],
    "agents": [],            # 空 = 默认「库里有数据的全部 agent」，由前端解析
    "on_top": True,
    "bounds": None,          # {x, y, width, height}，整数
},
```

`_read_app_settings_file` 的键过滤（68 行）随之放行这两个键；`update_app_settings`（90-111 行）新增校验：theme ∈ {classic, obsidian, daylight, amber, neon}；widget.cards ⊆ 六个卡片 id；widget.agents ⊆ 注册表 id；on_top 为 bool；bounds 为四整数 dict 或 None。`_ENV_OVERRIDES` 不加新项（widget 设置不走 env）。

### 4.2 API

- `GET /api/widget/settings` → 生效的 widget 节（defaults ← 文件）；
- `PUT /api/widget/settings` → 部分更新合并（只改传入字段），返回生效值；成功后 `notify_event({"type":"settings_changed","keys":["widget"]})`；
- `GET /api/theme` / `PUT /api/theme` → `{"theme": "<id>"}`；PUT 成功后 `notify_event({"type":"settings_changed","keys":["theme"]})`。

### 4.3 主题同步（必须走后端）

WebView2 与系统浏览器是不同 profile，**localStorage 不跨进程共享**，因此：

- 主面板 `theme.svelte.ts` 的 `setTheme()`：写 localStorage（保持现有快速缓存）+ fire-and-forget `PUT /api/theme`（失败仅记日志，不影响本地切换）；
- 主面板与小组件都监听 SSE `settings_changed`（keys 含 theme）→ 重读 `GET /api/theme` 并应用；
- 小组件初始主题：`GET /api/theme`（localStorage 在 WebView2 profile 里不可靠，不作为来源）。

### 4.4 窗口 bounds

pywebview `moved`/`resized` → 1s 防抖 PUT bounds；启动恢复 + 夹取到虚拟屏幕（`webview.screens`）。bounds 只由小组件进程写，设置弹层不暴露。

## 5. 打包与依赖

- `pyproject.toml` dependencies：+ `pywebview>=5`、`psutil>=5.9`；
- `build/tray_app.spec`：hiddenimports += `webview`、`webview.platforms.edgechromium`、`clr`（pythonnet）、`psutil`；binaries 收集 WebView2Loader.dll 与 Python.Runtime 相关 DLL——**优先验证 pyinstaller-hooks-contrib 是否已带 webview/clr hook**，不足再手动 `collect_dynamic_libs`；
- 前端多入口产物在 `frontend/dist`，spec datas（8-14 行）自动收编；`build/installer.iss` **无需改动**；
- 开发环境安装依赖走项目内 conda 环境（不全局安装）；
- 发布：版本 bump + `build/build_exe.py`（需 ISCC、npm 在 PATH），安装版实测通过后交付。

## 6. 错误处理与边界

| 场景 | 行为 |
|---|---|
| 服务未就绪时开小组件 | `wait_ready` 探测（复用现有超时），失败弹提示退出 |
| 服务中途挂掉 | SSE 断线重连（client.ts 现有逻辑），底栏「连接断开」，窗口保持 |
| 重复开启小组件 | 互斥体命中 → 第二个实例静默退出 |
| 用户点窗口 ✕ / 系统关闭窗 | 子进程退出 → 守护线程同步托盘菜单取消勾选 |
| 主程序退出 | 先 terminate 小组件（3s 宽限后 kill），再走原退出流程 |
| WebView2 运行时缺失 | MessageBox 提示安装 Edge WebView2 Runtime，小组件退出，主程序不受影响 |
| 从未有数据的 agent | idle，灰色显示 |
| WSL 未运行 | WSL 内 agent 直接 idle（is_wsl_running TTL 缓存） |
| ZCode 源库被锁/查询失败 | 精确信号降级为 false，走活跃时间判定，记 WARNING |
| 非 Windows | 托盘无该菜单项；`--widget` 分支返回 1 |
| bounds 越界（换显示器） | 夹取到当前虚拟屏幕工作区 |

## 7. 测试计划

**pytest（新增 `tests/test_agent_status.py`、`tests/test_widget_settings.py`）**：
- 状态推导：固定 now/last_activity/进程/精确信号组合，覆盖 running 三分支、completed 边界（1800s）、idle、WSL 未运行、从未有数据；
- ZCode running 查询：临时 sqlite fixture 造 `status='running'`/`completed_at` 行，验证只读查询与锁失败降级；
- 设置：GET 默认值、PUT 部分合并、非法 card/agent/theme/bounds 拒绝、文件损坏回退默认；
- SSE：`notify_event` 泛化后 new_records 行为不变（回归）、状态变化才推 agent_status、settings_changed 触发。

**前端**：`npm run build` 通过；dev server 下用浏览器自动化对 widget.html 做 GUI 冒烟（卡片渲染、设置勾选、SSE 更新、主题切换）。

**打包后安装版实测**（真实库 `%APPDATA%\ai-token-usage\data\token_statistic.db`）：
- 托盘开关小组件、菜单勾选态同步（含点 ✕ 关闭路径）；
- 拖拽/缩放 → 重启恢复位置；
- 主面板切主题 → 小组件跟随；
- 真实 agent 状态流转：ZCode 自身即运行中被监控对象；结束会话后观察 已完成 → 空闲；
- 主程序退出 → 小组件进程一并退出；
- 重复开启 → 无第二实例。

## 8. 实施注意

- 不动采集器入库口径（CLAUDE.md 数据口径约定）：ZCode running 查询是**独立只读路径**，不修改 `zcode.py` 的过滤逻辑，无需数据迁移；
- `stream.py` 泛化是服务于本功能的定向改进，保持 `notify_new_records()` 签名兼容，调用方零改动；
- 进程匹配表初始为 best-effort，实现时对真实进程核实；无可靠模式的 agent 依赖活跃时间 + 精确信号，不猜匹配；
- 性能：psutil 扫描在 executor 线程、每轮最多一次、结果共享给全部 agent；状态查询为单条 GROUP BY，避免加重既有轮询负担（参考 deferred-perf 审查教训）。