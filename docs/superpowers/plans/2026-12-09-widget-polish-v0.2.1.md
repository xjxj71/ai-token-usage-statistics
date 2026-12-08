# v0.2.1 四条修改实现计划

> 必需子技能：superpowers:subagent-driven-development。分支 feat/widget-polish（基于 main 02f3642）。

**目标：** ①概览状态卡移到实时动态下方同宽、可配置勾选（与小组件共享 widget.settings.agents）、max-height 超限滚动少则自适应、趋势卡高度=右列三卡+间隔之和；②小组件窗口高度随内容自适应；③图表卡标题圆角遮挡修复；④悬停动画性能 compositor-only 改造（视觉等价，不减效果）。

**调查依据（2026-12-08/09）：**
- 窗口自适应设计稿（agent_0822c7f2）：无边框窗口无手动 resize 通道（FormBorderStyle.None）；测量用同步 height:auto 切换（同 task 无闪烁、内容基免疫反馈循环）；**window.resize 两实证缺陷**（分数 DPI 宽度 int 往返累积漂移；winforms resize flags=64 无 NOACTIVATE/NOZORDER 抢焦点抬 z-order）→ fit_height 用物理宽度原值 SetWindowPos + 0x2|0x4|0x10，deadband 2px，BeginInvoke marshaling，内层 try/except；_restore_size 保留（首帧记忆初值，首载后 fit 收敛）；高度记忆语义改为内容驱动（x/y/宽度记忆保留）
- 遮挡根因（几何锁定）：4 个图表卡双层 tilt（tile + chart-card），内层 lift -4px + scale 1.015 使标题 (17,15)→≈(10.5,8.5) 落入 14px 圆角裁切区；单层 tilt 卡内容与裁切框同步移动不受影响。修复：图表卡 padding 22px（位移后仍 ≥14px 安全）
- 性能 paint-heavy 路径：shell::before 全屏 fixed radial-gradient 随 --gx/--gy 每帧重绘视口（App.svelte:445-451）；tile/chart-card::before 光斑随 --mx/--my 每 pointermove 重绘（app.css:334-351）；tilt onMove 每事件 getBoundingClientRect（motion.ts:111）；.tile:hover box-shadow transition 每帧重栅格化；b-hero::after @property --beam conic 角度动画每帧重绘
- 布局事实：b-trend span8 row2 + 右列请求次数(b-4)/b-feed(b-4)；b-status 现 span12；:global(.chart-card) padding:0；响应式 ≤1400px 4 列 / ≤760px 2 列

**环境约定：** ./.venv-win/Scripts/python.exe；npm PATH=/f/nvm/nodejs；构建 PATH 加 /f/Tools/InnoSetup；MSYS2_ARG_CONV_EXCL="*"（taskkill/安装器）；不未经同意动 F:\ai-token-usage；CI ubuntu skipif；本机 prefers-reduced-motion 为真——不得 gate 任何现有效果。

---

### 任务 S1：概览布局重构 + 状态卡可配置 + 遮挡修复（①③）

**文件：** frontend/src/components/BentoOverview.svelte、frontend/src/App.svelte、（新）frontend/src/components/AgentPickPopover.svelte

- 中部重构：b-trend/请求次数/b-feed/b-status 四 tile 包进 `.b-mid`（grid-column: span 12; display:grid; grid-template-columns: 2fr 1fr; gap:12px; align-items:stretch），左 b-trend（去 span8/row2，min-height 由 chart-body 240 兜底），右 `.b-right`（flex column gap 12px）竖排请求次数/实时动态/状态卡。趋势高度=右列三卡+2×12px 间隔（grid stretch 天然成立；右列自然高 > chart 最小高时右列主导）
- b-status：去 span12；flex:0 1 auto + max-height:240px + overflow-y:auto（chips 容器内滚）；t-label 行加小齿轮按钮 → AgentPickPopover（checkbox 列表全部 11 agent，勾选写 /api/widget/settings agents，与小组件共享；默认 []=有数据的全部，语义同 Widget）
- App.svelte：fetchWidgetSettings + knownAgents（loadMeta 已有 fetchAgents）→ 传 monitoredAgents 解析结果给 BentoOverview；onEvent settings_changed 含 widget keys → 重拉 widget settings（勾选跨面同步）；agentStatuses 过滤在 BentoOverview 内按 prop
- 遮挡修复：.b-trend/.b-tall padding 22px（原 15px 17px）；逐卡截图复核标题在悬停 tilt 最大位移下不被裁
- 响应式：≤1400px b-mid 单列（趋势全宽）、b-right 横排 wrap（三卡 flex:1 1 200px）；≤760px 全竖排；nth-child 动画序号按新嵌套结构重排（b-mid 内单独计）
- 验证：check 0 errors + build + dev 浏览器冒烟（8002）：趋势高=右列和（JS 实测 offsetHeight）、状态卡少勾选贴合/多勾选 240 内滚、齿轮勾选持久化且小组件同步、悬停截图标题无遮挡、断点布局

### 任务 S2：小组件窗口高度自适应（②，按设计稿实施）

**文件：** frontend/src/Widget.svelte、backend/widget_process.py、tests/test_widget_process.py

- 前端：bind:this widgetEl；measureNaturalHeight（style.height="auto"→offsetHeight→还原，同 task）；scheduleFit/runFit（200ms 防抖、api?.fit_height 守卫）；$effect 追踪 visibleStatuses/agentTotals/quotaItems/settings.cards/showSettings/allAgentIds + initialLoaded 门控（Promise.allSettled settings/status/loadAll）；cleanup 清 fitTimer；CSS 零改动
- Python：_WidgetApi.fit_height（设计稿 §3 代码）：int(round(float)) 容错、clamp 240-900、BeginInvoke(_action(apply))、apply 内层 try/except、scale=native._scale、deadband |int(native.Height/scale)-h|<=2 return、SetWindowPos(hwnd,None,0,0,native.Width,int(h*scale),0x2|0x4|0x10)；_BoundsSaver/_restore_size/run_widget 零改动（resized→bounds PUT 复用既有链路）
- 测试：clamp（100→240/5000→900/坏值不调）、deadband（401/402 不触发 403 触发）、marshaling（BeginInvoke 计数、flags==0x16、宽=物理原值、高=int(h*scale)）、native=None 不抛、GUI 回调异常吞掉
- 原生冒烟（dev 8002）：少 agent 窗口缩到内容高、勾选随动、弹层开合长高缩回、多 agent ≤900 内滚、**前台焦点不被 SSE fit 抢走**、重启 x/y/width 精确恢复 height 首载收敛、ctypes 读回差 ≤2px

### 任务 S3：动画性能 compositor-only 改造（④，视觉等价）

**文件：** frontend/src/App.svelte、frontend/src/app.css、frontend/src/components/BentoOverview.svelte、frontend/src/motion.ts

- shell 环境光：.shell::before 改 width/height:1200px、left/top:0、background radial-gradient(600px circle at 50% 50%,...)、transform:translate3d(calc(var(--gx,50vw) - 600px), calc(var(--gy,30vh) - 600px),0)、will-change:transform（--gx/--gy 仍由 cursorGlow 写 px；合成器跟随，零重绘）
- 卡片光斑：.tile::before/.chart-card::before 改 520×520 固定尺寸 + radial at 50% 50% + transform:translate3d(calc(var(--mx) - 260px), calc(var(--my) - 260px),0)；tilt onMove 改写 --mx/--my 为 px（相对 node）；**rect 缓存**（pointerenter 时读一次 + scroll/resize 失效重读，onMove 不再 getBoundingClientRect）
- hover 阴影：.tile:hover box-shadow transition → 非 hero tile 用 ::after 预渲染最终阴影（inset:0 border-radius:inherit box-shadow 终值 opacity:0 transition:opacity .25s）hover opacity:1；b-hero 保留 beam ::after 与原 hover 阴影（不减效果）；border-color transition 保留
- hero 光束：@property --beam 角度动画 → .b-hero 内加 .beam-mask（absolute inset:0 border-radius:inherit 现 mask 不变 overflow:hidden pointer-events:none）包 .beam-spin（超大正方形 conic-gradient 静态、animation: transform rotate 5s linear infinite）；视觉等价旋转光束、合成器完成；@property --beam 与旧 keyframes 删除
- 约束：所有时长/缓动/幅度/颜色不变；不 gate 任何效果；countUp/tilt lerp 参数不动
- 验证：check/build；dev 浏览器帧间隔采样对比（合成 mousemove 扫过 tiles + 静止 beam）：改造前后 rAF 帧间隔分布/长任务对比取证；截图视觉对比（光晕/光斑/阴影/光束位置形态一致）

**S3 性能取证归档（CDP devtools.timeline，1600×900 amber，前=改造前 build/后=新 build，同机同法）**：
| 场景 | 指标 | 前 | 后 |
|---|---|---|---|
| beam 空转 2s | Paint 次数 / paintMs | 131 / 60.6 | 4 / 5.7 |
| 静止悬停单 tile 2s | Paint 次数 / paintMs | 162 / 56.7 | 24 / 12.4 |
| 扫无图表 tile 3s | Paint / paintMs / Layout | 762 / 339.4 / 17 | 338 / 153.0 / 17 |
| 全 sweep 3s（含图表） | Paint / paintMs | 766 / 402.9 | 390 / 152.3 |

max 帧尖峰：beamIdle 97.5→33.6ms、干净 sweep 65.4→34.1ms（严重掉帧消除）。环境为 RDP 32Hz（基线帧间隔 31-33ms），17ms 目标物理不可达——paint 计数为环境无关决定性证据；60fps p95 达标数据需本机 60Hz 会话复测（留 S4/后续）。hover 阴影保留原 transition（依据：一次性 250ms 小区域、overflow:hidden 裁预渲染层→不等价）。
**规格审查返工记录**：beam inset:-50% 为 2W×2H 相似矩形，宽高比>√3 旋转覆盖不足（真实 hero 5.70/2.32/2.46 档光束弧周期性消失，控相渲染证伪等价声称）→ 改居中正方形边长 max(2W,2H)（aspect-ratio+双 min），复验矩阵 5.70/2.32 × 0°/45°/75°/90°/270°。
**层内存事实（质量审查归档）**：常驻纹理仅 shell 1200²（~5.8MB@dpr1）+ beam-spin max(2W,2H)²（1366 档 ~20MB@dpr1）；**14 个光斑 520² 层按需提升非常驻**（will-change 仅 .tilting，单光标稳态 1 层、离开缓动期最多 2 层）。总常驻 ~26MB@dpr1 / ~58MB@dpr1.5，桌面可接受；对角线边长优化（省 ~30% 纹理）留后续。
**质量审查修复记录**：双层 tilt 图表卡内层 rect 缓存永不失效（外层 transform 不触发 scroll/resize）→ 光斑持续偏移 ~7-10px；修复=嵌套实例（data-tilt 标记检测）每事件新读 rect，单层卡缓存路径不变；环境光默认位 vw 含滚动条宽 → cursorGlow attach 初始化 px。

### 任务 S4：bump 0.2.1 + 构建 + 重装实测 + 发布

- **前置修复（S1 审查遗留，必做）**：WidgetSettings.svelte:33/40/46 三处 checkbox 的 stale-checked 回退隐患——改 AgentPickPopover 同款 `onclick preventDefault` 纯状态驱动（全取消回退默认时计算值 true→true，Svelte 不回写被原生翻过的 DOM）；check/build 验证
- pyproject 0.2.0→0.2.1 + CHANGELOG；构建（Successful compile/0 ERROR）；重装（授权流程）；实测：①布局高度等式+勾选共享+滚动 ②窗口随内容+焦点不抢+重启恢复 ③悬停截图无遮挡 ④性能前后帧数据对比+视觉等价截图；回归抽查（透明度/置顶/任务栏/hermes/主题）；发布由控制者执行（合并 main/tag v0.2.1/Release）

## 自检

- 四条全覆盖：①S1 ②S2 ③S1 ④S3；文件冲突：S1/S3 都触 BentoOverview/App.svelte → 顺序执行 S2→S1→S3
- 类型一致：fit_height 前后端同名；agents 共享走既有 WidgetSettings.agents（无新后端键）
- 已知坑内置：SetWindowPos flags/物理宽度/deadband（S2）、双层 tilt 遮挡几何（S1）、compositor 改造视觉等价论证（S3）、CI skipif

## 执行状态（2026-12-09 补记，全部完成）

- **S2** 71e1ee2+ed51fe9：窗口高度自适应（双审查闭环；原生 oracle 差 0、焦点不抢实证）。
- **S1** 191d5aa+ab3f37e：概览重构/可配置/遮挡（双审查闭环；高度等式 529=117+210+178+24 双向、跨面同步 live、5 处等价修改核验）。
- **S3** ebea693+354c2f4+a952d87：compositor 改造（规格审查揪出 beam 相似矩形宽高比>√3 缺弧→正方形返工，控相矩阵 10 组逐像素等价；质量审查揪出嵌套 tilt 缓存偏移→每事件新读修复，12.44px→0.02px）。
- **S4** eae1138+d73974c+b04034d：**trusted-click 取证推翻 S1 preventDefault pattern**（Chromium 预翻回滚致真实点击 DOM 停前态，合成 click 测试盲区）→ onchange+tick 全量回写，两组件同修双通道验证。安装版实测全 PASS：性能前后对照 beam 131→2（-98%）/hover 163→22（-87%）/sweep 724→338（-53%）、高度等式三态、窗口 oracle 差 0px、焦点 62 采样零抢占、16 组悬停态零裁切、六项回归全过。用户原偏好（cards 2/agents 3/on_top false/bounds 1588,542,320,480）收尾误恢复默认后已完整恢复。
- **发布**：main 合并（b04034d）+ tag v0.2.1（d73974c）+ GitHub Release（资产 21,614,598B）；354 测试绿。
- **流程教训**：①合成 click 无 Chromium 原生预翻——checkbox 类交互必须 trusted 通道验证；②视觉等价声称必须覆盖真实尺寸/宽高比（beam 控相矩阵教训）；③审查者给的修复 snippet 也需实现者核验（height:200% 非正方形缺陷被实现者纠正）。