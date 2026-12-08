# v0.2.2 计划：状态语义精修 + 遮挡真因修复 + 状态卡动效对齐

日期：2026-12-09 ｜ 分支：feat/status-refinements ｜ 版本：0.2.2
用户五条意见：①标题圆角遮挡未解决；②agent 状态卡无 hover 动效；③状态卡每 agent 一行、运行中置顶（后启动者更上）；④zcode 任务结束仍显示运行中；⑤运行中/已完成带时长（秒/分钟/小时阶梯），完成超 2 小时回空闲；小组件同步。

## 0. 根因证据（调查已完成）

### ① 遮挡真因：内层 chart-card 自己的圆角，不是外层 tile
- 四个图表组件（TrendLine/AgentPie/ModelBar/ProjectBar）自身 scoped 样式 `.chart-card { border-radius:12px; padding:20px }`；BentoOverview 的 `.bento :global(.chart-card)` 覆盖只写了 `padding:0`，**没重置 border-radius**；app.css 又给 `.chart-card` 加了 `overflow:hidden`。
- 实测 DOM：chart-card `radius=12px / padding=0 / overflow=hidden`，标题相对内层卡偏移 `(0,0)`。角圆心 (12,12) r12，"T" 左上笔画点 (0,3) 距圆心 15>12 → 落在裁切区。v0.2.1 只加了外层 tile padding 22px，治错了层。
- 修复：共享覆盖加 `border-radius: 0`（外层 tile 14px 圆角负责外观；内层 overflow:hidden 保留矩形裁切以约束光斑）。tile padding 22 保留（hover 位移安全余量）。

### ② b-status 没有 use:tilt
- BentoOverview 中其余 tile 全部 `use:tilt`，唯独 `.tile.b-status` 没有 → 无 lift/rotate/光斑（`.tilting::before` 不亮）。补 `use:tilt` 即全对齐。
- 小组件侧：WidgetCard 本就无 hover 动效（拖拽窗口交互模型），"保持一致"指数据/行为一致；不给小组件加 tilt（与 easy_drag 冲突风险、且小组件内无同类动效可对齐）。

### ④ zcode 卡运行中：进程兜底窗是主因
- 实测安装版 API：任务结束 19 分钟后才 completed；结束后 0–600s 内 `source=process`（zcode CLI 进程常驻 + 活动≤600s → running）。进程活着 ≠ 任务在跑。
- 源库取证（只读快照）：`model_usage` 有 cancelled/error 终态、当前 0 条 stuck running；但 **part 表存在 19.7 天前中断子代理遗留的 state.status='running' 工具 part** → 新信号必须带新鲜度门控。
- 可用精确信号（实测存在且语义正确）：
  a. `model_usage status='running' AND completed_at IS NULL`（模型请求在途）；
  b. `message` 中 role=assistant 且 `data.time.completed` 缺失（step 在途/续跑）；
  c. `part` 中 type=tool 且 `state.status IN ('pending','running')`（工具执行中，覆盖长工具间隙）。
- 门控：b/c 限 `session.time_updated > now-600s`（复用 status_process_window_seconds；崩溃残留 fail-closed，与 hermes 租约同语义）；a 限 `started_at > now-1800s`（异常请求上限）。
- 性能：朴素 JOIN 全表 json_extract 602ms/次 → 改 `session_id IN (SELECT id FROM session WHERE time_updated>?)` 走 part_session 索引：part 24.8ms + message 3.5ms + model_usage 0.03ms ≈ 28ms/轮（5s 轮询可接受）。
- 语义：db 可用时 exact **双向权威**（False 即不再走 activity/process running 分支）→ 任务结束立即 completed，消除 90s/600s 尾巴；db 不可用降级回旧路径。

### ⑤ 时长语义
- completed 判定改为「运行→非运行」跳变时刻起 2h（config status_completed_ttl_seconds 1800→7200）；重启无历史时用 last_activity 作 completed_at 代理。
- running_since = 监控首次检测到 running 的时刻（状态持续期间不变）；排序用之。
- 前端阶梯格式：<60s→`X秒`；<60min→`X分钟`；否则→`X小时`（均 floor，负值 clamp 0）。
- 文案：running `运行中 · 已运行 X`；completed `已完成 X`；idle `空闲`。两面共用同一行组件 AgentStatusRow → 天然一致。
- 计时 tick：浏览器概览局部 1s；小组件现 30s → 1s。

## T1 后端状态核心（backend）
1. `config.py`：status_completed_ttl_seconds 默认 7200。
2. `collectors/zcode.py`：新增 `running_signal_sync(db_path) -> bool|None`（快照只读，三查询任一命中 True；源缺失/拷贝失败/sqlite 错误 None；now_ms 单次取值；session 窗=settings.status_process_window_seconds*1000，model 窗 1800s 常量带注释）。删除 agent_status 内旧 `_zcode_running_sync`（测试同步改写）。
3. `monitor/agent_status.py`：
   - `_zcode_exact() -> bool|None`；缓存仅非 None 更新。
   - `derive_state(..., exact_authoritative=False)`：True 且非 exact_running 时跳过 activity/process 的 running 分支（completed TTL 分支保留）。
   - `AgentStatus` + `running_since/completed_at`（epoch，to_dict 转 ISO/null）。
   - 模块级 `_transitions` + 纯同步 `_apply_transitions(name, derived, last, now)`：running→rs 延续或 now、ca=None；非 running→prev running 则 ca=now；prev completed 且未超 TTL 延续 ca；否则 last≤TTL 用 last 代理；否则 ca=None；display=ca 未超 TTL ? completed : idle。同步块无 await → 事件循环内原子，REST/loop 并发无需锁（重复检测同跳变幂等）。
   - compute_status：zcode authoritative=(exact is not None)；其余 agent 不变（exact 仅声称 running）。
4. 测试（TDD）：derive_state 权威矩阵；跳变表（rs 延续/重置、ca=now、7200 边界、重启代理、completed→running 清 ca）；running_signal_sync 合成库六例（请求在途/未完结消息/运行工具 part/陈旧 session 残留排除/陈旧 model 行排除/缺库 None）；旧 1800 边界测试改 7200；API to_dict 形状。
验收：pytest 全绿 + ruff 0；安装版语义预演（合成库）任务结束即 completed。

## T2 前端共享 + 小组件同步
1. `api/client.ts` AgentStatusItem + running_since/completed_at: string|null。
2. 新 `frontend/src/utils/agentStatus.ts`（纯函数普通 .ts）：formatDuration(ms)、statusLabel(s, nowMs)（running 仅用 rs，缺失→裸「运行中」；completed 用 ca、缺失回退 last_activity、再缺→裸「已完成」；idle→「空闲」）、sortAgentStatuses（running→completed→idle；running 按 rs desc、completed 按 ca desc、null→-Inf、同值按 last_activity desc、idle 稳定原序）。
3. `AgentStatusRow.svelte`：改用 statusLabel，删旧 ago 逻辑；点/名配色不变。
4. `Widget.svelte`：visibleStatuses 套 sortAgentStatuses；tick 30s→1s。
验收：svelte-check 0；node --experimental-strip-types 跑 util 单元断言（阶梯边界 59/60/3599/3600、排序多运行 rs desc）；小组件 dev 冒烟行序/文案。

## T3 浏览器概览状态卡重构
1. BentoOverview：b-status 补 `use:tilt`；chips 换竖排行（复用 AgentStatusRow，容器 .status-rows flex-column、max-height 240 内滚、.picking 解除裁切保留）；齿轮/弹层/空态保留；局部 now 1s tick（onMount 清理）；visibleStatuses 套共享排序；删 .a-chip 等死样式。
2. 高度等式复验：右列三卡+2×12 gap = 趋势卡高（行变高后 stretch 仍成立）；≤1400/≤760 断言不回归。
3. 真实点击冒烟：齿轮弹层勾选（trusted click，沿用 onchange+tick 模式不回归）、hover b-status 与兄弟卡动效一致（lift/光斑/边框）。
验收：svelte-check 0；浏览器实测截图 + 高度等式 0px 差。

## T4 遮挡真因修复
1. `.bento :global(.chart-card)` 加 `border-radius: 0` + 注释（真因在内层圆角）。
2. 四张图表卡标题静置+hover 截图复验（趋势/Agent 占比/Model 分布/项目分布），几何断言 radius=0。
验收：截图无裁切；其余 tile 标题不受影响。

## T5 门禁 + 发布 + 安装
ruff/pytest/svelte-check/build 全绿 → 浏览器+小组件集成冒烟 → bump 0.2.2 → build_exe（PATH export、确认 Successful compile）→ main 合并 + tag v0.2.2 + Release（唯一资产安装包）→ CI 绿 → 静默安装（MSYS2_ARG_CONV_EXCL）+ 手动拉起 → 用户偏好保留校验。

## 流程
每 T 一个新子代理实施 → 规格审查 → 质量审查 → 修复闭环；同文件任务串行（T3→T4）；审查结论须附实测证据；合成点击不算 checkbox 验证（v0.2.1 教训）。