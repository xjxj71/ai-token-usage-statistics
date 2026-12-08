# 小组件七项修改（v0.2.0）实现计划

> **面向 AI 代理的工作者：** 必需子技能：superpowers:subagent-driven-development 或 executing-plans。步骤用复选框跟踪。

**目标：** 用户七条修改意见——状态区高度自适应、透明度可调、hermes 状态误报修复、任务栏隐藏小组件、置顶按钮修复、概览页 Agent 状态条、托盘单击/双击行为。
**版本：** 0.2.0（用户指定）。分支 feat/widget-refinements（基于 main d0b14e4）。
**调查依据：** 两份源码级调查（pywebview 6.2.1 + pythonnet 3.2.1/.NET Framework 4.8.1 + pystray 0.19.5，含 IL 反汇编与线程复现实验；hermes 现场取证）。关键实证结论：
- js_api 方法运行在 **worker 线程**；直赋 WinForms Form.TopMost/Opacity 会静默丢失或整进程死锁（6 次复现 2/2/2）；**BeginInvoke(Action(...)) 100% 生效**
- `window.native` = BrowserForm；`window.gui` 是模块不是 Form
- `before_show` 处理器在 **GUI 线程**（Event should_lock=True）；`shown` 处理器在 worker 线程
- 任务栏：必须**清 WS_EX_APPWINDOW(0x40000) + 置 WS_EX_TOOLWINDOW(0x80)**（只加后者无效）；ShowInTaskbar=False 会 RecreateHandle 摧毁 WebView2（E_ABORT 实例在案），禁用
- pystray WM_LBUTTONUP(0x0202) 激活 default；无 DBLCLK 处理（窗口类无 CS_DBLCLKS）；用时间戳法判双击（GetDoubleClickTime），不改窗口类注册
- hermes `open_session_ids` 语义=会话未关闭（ended_at 仅 TUI 关闭时写）；`session_turn_leases` 空闲时为空（现场验证）；sessions.last_activity_at 是消息级活动时间；open 会话 token 行是小时桶（低报最多 59min）；WSL hermes 积压 66 个僵尸 open 会话

**环境约定：** Python 一律 `./.venv-win/Scripts/python.exe`；构建前 export PATH="/f/Tools/InnoSetup:/f/nvm/nodejs:$PATH"；MSYS2_ARG_CONV_EXCL="*" 用于 taskkill/安装器；不未经同意动 F:\ai-token-usage 运行实例；CI 是 ubuntu——Windows 专属测试加 skipif。

---

### 任务 R1：后端窗口层（opacity 设置 + marshaling 修复 + 任务栏隐藏）

**文件：**
- 修改：backend/maintenance.py（widget 节加 opacity）
- 修改：backend/api/widget.py（WidgetSettingsUpdate 加 opacity）
- 修改：backend/widget_process.py（set_on_top marshaling、set_opacity、before_show 任务栏/初始 opacity、_restore_size 加固）
- 测试：tests/test_widget_settings.py、tests/test_widget_process.py（追加）

**R1.1 maintenance.py**：
- `_DEFAULT_APP_SETTINGS["widget"]` 加 `"opacity": 1.0`
- `_sanitize_widget`：`o = raw.get("opacity"); if isinstance(o, (int, float)) and not isinstance(o, bool) and 0.3 <= o <= 1.0: w["opacity"] = float(o)`
- `_validate_widget_update`：known keys 加 "opacity"；`if "opacity" in incoming: o = incoming["opacity"]; if not isinstance(o, (int, float)) or isinstance(o, bool) or not (0.3 <= o <= 1.0): raise ValueError("opacity must be a number in [0.3, 1.0]"); out["opacity"] = float(o)`
- 测试：默认 1.0；PUT 0.6 往返；拒绝 0.1 / 1.5 / "x" / True；损坏文件回退 1.0

**R1.2 api/widget.py**：WidgetSettingsUpdate 加 `opacity: float | None = None`（exclude_unset 语义自动覆盖）。测试：PUT opacity 经 HTTP 往返 + 非法 400。

**R1.3 widget_process.py**（核心，全部 GUI 属性写经 BeginInvoke）：

```python
    def set_on_top(self, on_top: bool) -> None:
        v = bool(on_top)
        native = self._window.native if self._window is not None else None
        if native is not None:
            from System import Action
            native.BeginInvoke(Action(lambda: setattr(native, "TopMost", v)))
        threading.Thread(target=_put_settings, args=(self._base_url, {"on_top": v}), daemon=True).start()

    def set_opacity(self, value: float) -> None:
        v = max(0.3, min(1.0, float(value)))
        native = self._window.native if self._window is not None else None
        if native is not None:
            from System import Action
            native.BeginInvoke(Action(lambda: setattr(native, "Opacity", v)))
        # 滑杆拖动高频：持久化防抖 0.5s（应用即时）
        with self._opacity_lock:
            if self._opacity_timer is not None:
                self._opacity_timer.cancel()
            self._opacity_timer = threading.Timer(0.5, _put_settings, args=(self._base_url, {"opacity": v}))
            self._opacity_timer.daemon = True
            self._opacity_timer.start()
```
（_WidgetApi.__init__ 加 `self._opacity_lock = threading.Lock(); self._opacity_timer = None`。**不再直赋 window.on_top**——那会再走 winforms 无 marshaling 危险路径；native 为准。）

before_show 处理器（GUI 线程，Show 之前，无任务栏闪烁）：

```python
def _before_show_setup(window, opacity: float):
    def handler(*args):
        try:
            native = window.native
            hwnd = native.Handle.ToInt32()
            u = ctypes.windll.user32
            u.GetWindowLongW.restype = ctypes.c_long
            ex = u.GetWindowLongW(hwnd, -20)
            u.SetWindowLongW(hwnd, -20, (ex & ~0x40000) | 0x80)  # 清 APPWINDOW + 置 TOOLWINDOW
            u.SetWindowPos(hwnd, None, 0, 0, 0, 0, 0x1 | 0x2 | 0x4 | 0x20 | 0x10)  # FRAMECHANGED
            native.Opacity = max(0.3, min(1.0, opacity))  # GUI 线程直设安全
        except Exception:
            logger.debug("before_show setup failed", exc_info=True)
    return handler
```
run_widget 接线：`window.events.before_show += _before_show_setup(window, float(resp.get("opacity", 1.0)))`（resp 已有）。

_restore_size 加固（shown 在 worker 线程，resize 内部 SetWindowPos 跨线程有同款竞态）：改为 `native.BeginInvoke(Action(lambda: window.resize(width, height)))`（shown 已 set，@_shown_call 立即放行；marshaling 后 GUI 线程执行）。保留 try/except 兜底与现有测试语义（WinFormsLikeWindow 测试需适配：fake native 提供 BeginInvoke 同步执行 Action）。

**测试**：set_on_top/set_opacity 经 fake native（BeginInvoke 收集 Action 并同步执行）断言 TopMost/Opacity 被设、PUT 走 _put_settings；opacity 防抖（多次调用恰 1 次 PUT）；before_show handler 用 fake user32 断言 exstyle 位运算（(ex & ~0x40000) | 0x80）与 Opacity 钳制。Windows 专属 ctypes 测试加 skipif。

**验证**：pytest 全量 + ruff；dev 原生冒烟（8002，不触碰安装版）：启动 → ctypes GetWindowLongW 验证 exstyle 含 0x80 不含 0x40000 → 任务栏无按钮（截图）→ js_api 路径经前端或直接 python 调 window 验证 TopMost 切换（GetWindowLongW GWL_EXSTYLE 0x8 位）→ Opacity 0.6（GetLayeredWindowAttributes alpha≈153）。

**Commit**：`feat(widget): opacity 设置 + GUI 属性 BeginInvoke marshaling + 任务栏隐藏（WS_EX_TOOLWINDOW）`

---

### 任务 R2：hermes 状态语义修复

**文件：**
- 修改：backend/collectors/hermes.py（_read_sessions 存 open_session_activity + turn_leases；last_activity_hint 钩子）
- 修改：backend/monitor/agent_status.py（_hermes_exact_sync 门控）
- 测试：tests/test_agent_status.py、tests/test_hermes_collector.py（追加）

**R2.1 hermes.py**：_read_sessions 中（数据已在 sessions 查询里，核实列名 last_activity_at）：
- open 会话收集 `open_session_activity: {sid: epoch_float}`（last_activity_at 解析为 epoch；解析失败跳过该 sid）
- 快照上额外小查询 `SELECT COUNT(*) FROM session_turn_leases`（表不存在/查询失败 → None，降级走活动门控）
- 状态文件新增两键（与 open_session_ids 并列写入，hermes-win 继承自动获得）
- HermesCollector 加 `last_activity_hint()`：读自身状态 open_session_activity 取 max（无则 None）——修小时桶低报；纯本地读，WSL 停止也安全（monitor 侧 wsl_ok 短路兜底）

**R2.2 agent_status.py** `_hermes_exact_sync` 重写：

```python
def _hermes_exact_sync(agent: str) -> bool:
    from backend.collectors.base import _read_state_file

    state = _read_state_file().get(agent, {})
    if not isinstance(state, dict) or not state.get("open_session_ids"):
        return False
    leases = state.get("turn_leases")
    if isinstance(leases, int) and leases > 0:
        return True  # turn 租约持有 = 任务在执行（含工具调用间隙）
    activity = state.get("open_session_activity") or {}
    newest = max((v for v in activity.values() if isinstance(v, (int, float))), default=None)
    if newest is None:
        return False  # 无活动信息（旧状态文件过渡期）→ 不声称 running
    return (time.time() - newest) <= settings.status_process_window_seconds
```
语义：open 会话 AND（租约持有 OR 会话级活动 ≤600s）。僵尸 open 会话（WSL 66 个）自动不再误报。

**测试**：_hermes_exact_sync 门控矩阵（无 open→False；leases>0→True 无视活动；leases 0+新鲜活动→True；leases 0+陈旧→False；leases None+新鲜→True；缺键→False；非 dict→False）；collector 状态新键（fixture 库造 last_activity_at/leases 表）；hint 取 max；**租约语义验证**：实现时对真实 hermes state.db 副本核实 session_turn_leases 在任务运行中非空（若用户 hermes 空闲无法验证，记录为待现场验证项，门控兜底已保证正确性）。

**验证**：pytest 全量 + ruff；GET 安装版 /api/agent-status 对照（修复前 hermes-win running/exact 误报在案）——修复后 dev 后端（8002，读安装版同款 %APPDATA% 状态？注意 dev 读仓库 data/，用副本状态文件注入测试）验证 hermes-win 翻转为 completed/idle。

**Commit**：`fix(monitor): hermes 精确信号改 turn 租约+会话活动门控，修会话级误报与小时桶低报`

---

### 任务 R3：托盘单击/双击行为

**文件：**
- 修改：backend/tray_app.py（show_tray 用 Icon 子类）
- 测试：tests/test_tray_app.py（追加）

```python
class _TrayIcon(pystray.Icon):
    """单击无动作；双击（≤系统双击间隔）激活 default「打开面板」；右击菜单不变。

    pystray 0.19.5 的 WM_LBUTTONUP 直接激活 default（单击开浏览器），
    且窗口类无 CS_DBLCLKS——用时间戳法判双击，不改窗口类注册。
    """

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._last_lbutton_up = 0.0

    def _on_notify(self, wparam, lparam):
        if sys.platform == "win32" and lparam == 0x0202:  # WM_LBUTTONUP
            now = time.monotonic()
            interval = ctypes.windll.user32.GetDoubleClickTime() / 1000.0
            if self._last_lbutton_up and now - self._last_lbutton_up <= interval:
                self._last_lbutton_up = 0.0
                self()  # default 菜单项
            else:
                self._last_lbutton_up = now
            return
        super()._on_notify(wparam, lparam)
```
show_tray 里 `icon = _TrayIcon(...)` 替换 pystray.Icon(...)；「打开面板」保留 default=True（self() 依赖）。非 win32 走 super 原行为。

**测试**：不实例化真实 Icon（__init__ 建 hwnd）——用 `object.__new__(_TrayIcon)` + 手设 `_last_lbutton_up`/`_menu`（fake callable 记录调用），monkeypatch time.monotonic 序列与 GetDoubleClickTime：单击→0 次调用；间隔内两击→恰 1 次；超间隔两击→0 次；第三击开启新序列。右击路径代码审查确认走 super（lparam 0x0205 不匹配 0x0202）。

**Commit**：`fix(tray): 单击无动作、双击打开面板、右击菜单保留（时间戳判双击）`

---

### 任务 R4：前端（状态区自适应 + 透明度滑杆 + 概览状态条）

**文件：**
- 修改：frontend/src/Widget.svelte、frontend/src/components/widget/WidgetSettings.svelte
- 修改：frontend/src/App.svelte、frontend/src/components/BentoOverview.svelte
- 修改：frontend/src/api/client.ts（WidgetSettings 加 opacity）

**R4.1 状态区自适应**（Widget.svelte 样式）：
```css
.w-status { flex: 0 1 auto; min-height: 0; max-height: 280px; overflow-y: auto; /* 其余保留 */ }
.w-foot { margin-top: auto; /* 其余保留 */ }
```
agent 少→卡片贴合内容；>280px→内滚；空间不足→flex-shrink 压缩内滚；底栏恒驻。

**R4.2 透明度滑杆**：
- client.ts WidgetSettings 加 `opacity: number`
- Widget.svelte 本地默认 settings 加 opacity: 1.0；handler：
```typescript
  function setOpacity(v: number) {
    settings = { ...settings, opacity: v };
    const api = (window as any).pywebview?.api;
    if (api?.set_opacity) api.set_opacity(v);   // Python 侧即时应用+防抖持久化
    else saveSettings({ opacity: v });          // 浏览器 dev 回退
  }
```
- **R1 质量审查提示（必做）**：flushSettings 成功 reconcile（settings = effective）时，若 native opacity PUT 在途（Python 侧 0.5s 防抖未落盘），effective.opacity 是旧值 → 滑杆乐观值回跳。防护：reconcile 合并时**保留本地 opacity**（`settings = { ...effective, opacity: settings.opacity }`）——opacity 只经 setOpacity 路径变更，服务端值下次启动 fetch 时自然对齐；on_top 同款既有模式一并保留本地值。
- WidgetSettings.svelte 加 props opacity/onOpacity；「窗口」组加：
```svelte
  <label class="g-item g-slider">
    透明度
    <input type="range" min="30" max="100" step="5" value={Math.round(opacity * 100)}
      oninput={(e) => onOpacity(Number(e.currentTarget.value) / 100)} />
    <span class="g-val">{Math.round(opacity * 100)}%</span>
  </label>
```
（g-slider/g-val 新类名避 Tailwind 冲突；range 在 easy_drag 下需 onmousedown stopPropagation——根 div 已有，核实 input range 拖动不被劫持，必要时给 input 加。）

**R4.3 概览 Agent 状态条**：
- App.svelte：`let agentStatuses = $state<AgentStatusItem[]>([])`；onMount fetchAgentStatus().then(r => agentStatuses = r.agents).catch(()=>{})；onEvent 加 `if (event?.type === "agent_status" && Array.isArray(event.agents)) agentStatuses = event.agents;`；BentoOverview 传 prop
- BentoOverview.svelte：props 加 `agentStatuses: AgentStatusItem[]`（import type from ../api/client）；**b-feed tile 之后、三个 b-tall 之前**插入：
```svelte
  <div class="tile b-status">
    <div class="t-label">Agent 状态 <span>实时</span></div>
    <div class="status-chips">
      {#each agentStatuses as s (s.agent)}
        <span class="a-chip">
          <span class="a-dot {s.state}"></span>
          <span class="a-name" style="color:{agentColor(s.agent)}">{s.agent}</span>
          <span class="a-state {s.state}">{s.state === "running" ? "运行中" : s.state === "completed" ? "已完成" : "空闲"}</span>
        </span>
      {:else}
        <span class="a-empty">加载中…</span>
      {/each}
    </div>
  </div>
```
样式：`.b-status { grid-column: span 12; }`；chips flex wrap gap 8px；dot 8px 圆点绿/蓝/灰（同小组件语义色 var(--green)/var(--blue)/var(--text-3)）；chip 字号 12px；`.tile:nth-child(14) { animation-delay: 650ms; }`。不挤占现有卡片（整行新增）。

**验证**：npm run check（0 errors）+ build；dev 浏览器冒烟（8002 后端 + vite）：状态区少 agent 贴合/多 agent 280px 滚动、滑杆拖动、概览状态条渲染与 SSE 更新。

**Commit**：`feat(frontend): 状态区高度自适应 + 透明度滑杆 + 概览页 Agent 状态条`

---

### 任务 R5：bump 0.2.0 + 构建 + 重装实测 + 发布

1. pyproject 0.1.18→**0.2.0**；CHANGELOG 0.2.0 条目（七项修改）；commit `chore(release): bump installer version to 0.2.0 (小组件七项修改)`
2. 构建（PATH 约定 + 日志 Successful compile + 0 ERROR）
3. 重装（用户已授权流程）：退出托盘（MSYS2_ARG_CONV_EXCL）→ 静默安装 → 启动
4. 实测专项：
   - 置顶：点 📌 → ctypes GetWindowLongW GWL_EXSTYLE 验证 0x8（TOPMOST）位翻转；设置取消勾选同样生效；**不再无响应/死锁**
   - 透明度：滑杆 60% → GetLayeredWindowAttributes alpha≈153；重启恢复
   - 任务栏：无小组件按钮/缩略图（截图+exstyle 0x80 在位、0x40000 清除）；托盘图标仍在
   - 托盘：单击不开浏览器、双击开、右击菜单（程序化触发受限则留用户随手验证+单测覆盖）
   - hermes：任务完成后状态翻转 completed→idle（现场数据对照）；zcode 运行中仍正确
   - 状态区：少 agent 无大留白、多 agent 280px 内滚
   - 概览页：状态条渲染、SSE 实时更新、现有卡片零影响（截图对比）
   - 回归：位置/尺寸记忆、主题跟随、设置持久化抽查
5. 发布：合并 main → 合并态全量测试 → push（CI ubuntu 绿确认）→ annotated tag **v0.2.0** 打在 bump commit → GitHub Release（唯一资产 AI-Token-Usage-Setup-0.2.0.exe，中文 notes）

---

## 自检记录

- 七条意见全覆盖：①R4.1 ②R1.1/1.2/1.3+R4.2 ③R2 ④R1.3 ⑤R1.3 ⑥R4.3 ⑦R3
- 类型一致性：opacity 三方（maintenance 默认/校验 ↔ API 模型 ↔ 前端 WidgetSettings）均 [0.3,1.0] float；_put_settings 复用现有 helper；Action 延迟 import（clr 加载后）
- 已知坑内置：BeginInvoke marshaling（实证死锁）、before_show GUI 线程 vs shown worker 线程、APPWINDOW 必须清、ShowInTaskbar 禁用、租约表缺失降级、CI ubuntu skipif

## 执行状态（2026-12-08 补记，全部完成）

- **R1** c2fc4f0+102a057：opacity 链路 + BeginInvoke marshaling + 任务栏隐藏。实现期发现并修复计划顺序 bug（Opacity 跨 1.0 触发 CreateParams exstyle 重设 → 必须先 Opacity 后 exstyle + set_opacity 后幂等重施加，隐藏 Form probe 实证）；审查修复：GUI 回调异常兜底、opacity closing flush、顺序回归测试（对调必红）。
- **R2** b67aa11+ef2acbe+fedffd0：租约+活动门控、过期过滤、expires_max monitor 时刻重估（封死崩溃冻结恒 running 窗口，红绿重放+端到端探针实证）。**租约语义经 hermes 自身源码查证闭环**：整 turn 持有含工具执行、TTL 300s/60s 续租、fail-closed（过期=可靠 not-running）、conversation_id=压缩链根（全局 COUNT 不 join 正确）；R5 实测期间用户真实会话活跃 → running/exact 现场双向实证。
- **R3** cb21b2c：时间戳判双击；工厂惰性 import 规避 pystray xorg 后端 headless CI 崩溃（DisplayConnectionError 非 ImportError，源码实证）。
- **R4** 5b3d5a9+d38a1df：状态区自适应/滑杆/概览状态条 + reconcile 防护 + onOpen 补拉；响应式 span4/span2 为必需等价修改；check 0 errors 0 warnings（存量 warning 因动态 class 插值消失，编译器对照实证非误删）。
- **R5** 297df11：bump 0.2.0 + 构建（Successful compile，0 ERROR）+ 重装 + 七项专项实测全 PASS（任务栏 exstyle 0x10088/透明度 alpha153/置顶 TOPMOST 位翻转无死锁/hermes 双向门控/状态区贴合与内滚/概览 SSE 实时刷新零位移/回归不缩水）；托盘点击与滑杆/📌 运行时手感留用户随手验证（消息级单测+调查实验背书，用户测试期间随手操作附带实证无死锁）。349 测试绿。
- 遗留备查：CHANGELOG 旧特性线 [0.2.0]-2026-05-28 与本次重号（历史遗留不改写）；R2 Minor 1（leases==0 短路）不做——_persist_disabled 盲区需活动兜底（源码依据）；R4 Minor 2/3 dev-only/外观级。