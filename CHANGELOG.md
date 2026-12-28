# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/),
and this project adheres to [Semantic Versioning](https://semver.org/).

## [Unreleased]

### Fixed
- **OpenClaw 重复计数**：`sessions.json` 的 `inputTokens` 等是会话累计计数器，旧采集器每次 `updatedAt` 前进就插一行全量，活跃会话被按更新次数倍数计入。现改为按会话状态推导增量（与 Hermes 同口径）；配套 `user_version=3` 一次性迁移，存量行按会话保留最新快照（真实库副本演练逐 agent 总量零偏差，迁移前自动备份）
- **Hermes 漏采**：快速路径只 stat 主库 mtime/size，WAL 模式下两次 checkpoint 之间的写入全部被跳过。签名纳入 `-wal`（与 zcode 一致），hermes / hermes-win 同修
- **保留期双重计数**：归档会删掉 Hermes 开放会话的旧小时行，而采集器每轮从 `session_marks` 重写全部小时行 → 同一用量同时存在于两表被 UNION 重复计入。归档/删除现跳过未结束（`raw_data` 无 `"ended": true`）的 hermes 行；归档成本对上报实际花费的 agent（hanako/hermes/openclaw）保留存储值，不再一律按目录价重算
- **JSONL 采集器永久停摆**：一条无时区时间戳导致 naive/aware 比较抛 TypeError，水位不前进、每轮重读同一条毒行。`parse_timestamp` 统一返回 aware（naive 按 UTC）
- **定价回填覆盖真实 0 花费**：刷新补齐 `cost_usd=0` 记录时无 agent 过滤，hanako 的供应商真实 0（免费额度）被改成目录价估算。现与迁移一致排除 hanako
- **CSV 导出完全失效**：`limit=99999` 超后端上限必 422，且错误只 `console.warn`，按钮点了没反应。改为分页拉取（每页 500）并在 UI 显示错误
- **概览实时动态渲染崩溃**：keyed each 用 `timestamp+agent+model` 作键，Hermes 整点时间戳下同小时同模型的两会话键重复，Svelte 5 生产模式直接抛 `each_key_duplicate`。改按记录 `id`
- **Model/项目分布 tooltip 张冠李戴**：Y 轴类目反转为升序但 tooltip 仍按降序数组取名，悬停显示错误的模型/项目名。改用与 Y 轴同序的全名数组
- **定价编辑静默改价**：CNY↔USD 往返换算（2 位小数）打开编辑直接保存就篡改价格，低价项损失 >1%、极低价归零；编辑期间汇率刷新还会加剧偏差。现锁定编辑开始时汇率、CNY 保留 6 位、未改动不提交
- **自定义范围报告标题差一天**：标题切 UTC 日期而上海零点 = 前一日 16:00Z。按上海时区格式化（结束边界为排他次日零点，回退一天）
- **非法日期 500**：`from=2026-13-45` 通过正则但 `strptime` 抛 ValueError 泄漏为 500。现返回 400
- **SSE 重连风暴**：后端关闭轮询时前端 EventSource 每 ~3s 无限重连。识别 `polling_disabled` 后关闭流并 60s 低频探测；断线时保留防抖窗口内待执行的刷新，避免数据长期陈旧
- **报告卡片竞态**：快速切换范围时旧响应覆盖新响应。加序号守卫
- **会话明细错误缓存**：加载失败被缓存成空结果永久显示"暂无明细"且无法重试；切换筛选后旧范围明细不失效。失败不缓存、缓存 scope 计入筛选签名、按行记录 loading
- **高亮残留/误报**：概览与实时监控的新记录高亮复位定时器挂在 effect cleanup 上，被翻页/切筛选提前清除；概览 `lastTopKey` 在 fresh 分支不更新导致每次刷新误报新记录。定时器移出 effect 并修正状态更新
- **套餐配置写坏**：`write_text` 直写生产 YAML，崩溃半写即丢全部凭据。改临时文件 + `os.replace` 原子写
- **小米套餐 planCode 笔误**：`get("planCode") or get("planCode")` 重复键，下划线风格响应永远取不到。第二处改 `plan_code`

### Changed
- **性能（后端）**：upsert 同值不再重写（Hermes 每轮重发的旧小时行），SSE 通知改按 `db.total_changes` 真实变更驱动；JSONL 扫描跳过未增长文件（数百空闲会话文件 × 5s 轮询的跨 VM open 归零）；汇率刷新单飞、锁不再横跨 15s 网络请求；WSL 全树 `chown -R` 从每 5s 降频到 10min；`wsl.exe --list --running` 缓存 TTL 2s→10s（不再每轮每采集器各 spawn 一次）
- **性能（前端）**：6 个 ECharts 组件内容相同的 SSE 刷新跳过 notMerge 重建与 900ms 动画重放；调色板/Agent 徽章按主题缓存（每图表 effect ~20 次 getComputedStyle → 0）；tilt 插值收敛即停帧（悬停不动不再 60fps 写 transform）；keep-alive 隐藏视图数字滚动直接落值；countUp 动画中断从当前显示值续滚（不再倒跳）；消息复位定时器句柄化避免互相提前清除
- **定价页**：刷新/搜索后页码越界自动钳回末页

### Added
- **每日定价自动更新**：OpenRouter 目录多键匹配（全名 / 去供应商前缀 / 去 `:variant` 后缀），修复此前精确匹配几乎全部落空的问题；刷新范围含「使用过但尚未定价」的模型；每天自动刷新一次，**当天手动刷新后不再自动**；手动编辑过的价格（`price_source='manual'`）不被自动覆盖；定价页展示刷新状态与补齐数量
- **未计价记录补齐**：模型刚获得真实价格时，其历史 `cost_usd=0` 记录按新价补齐（含 `usage_daily` 归档）；**已有非零成本锁定**，不随后续 API 价格变动重算

### Changed
- **默认主题改为暖砂 Warm Sand**；模型定价 / 数据管理面板默认展开
- **动效加强**：鼠标跟随倾斜/光斑/环境光不再受 `prefers-reduced-motion` 门禁（指针驱动的微交互由用户直接控制；此前该开关在部分 WebView 环境恒为 true，导致动效几乎全被禁用）；倾斜幅度加大并叠加 scale 微放大；概览 hero 新增旋转光束边框；视图过渡加入 blur→清晰；ECharts 数据更新改为 700ms cubicInOut 平滑 morph

### Fixed
- **视图切换卡顿**：改为 keep-alive——所有视图常驻 DOM，切换只改显隐，ECharts 不再每次重建（首次显示才初始化，之后仅 resize）；图表加 ResizeObserver，侧栏折叠 / 容器尺寸变化时自适应
- **自定义日期范围**：点击输入框直接弹出原生日期选择器（`showPicker()`），`color-scheme` 随主题明暗渲染，深色下日历图标不再隐形

### Changed
- **概览 hero 改为总 Token**（核心指标），总费用降为普通 tile
- **卡片鼠标跟随动效**：3D 倾斜（rAF 插值平滑）+ 光标光斑 + 页面级环境光，取代原简单悬停位移；`prefers-reduced-motion` 降级保留
- **侧栏手动折叠**：底部按钮切换仅图标模式（状态持久化），右侧内容随宽度自适应；视图选择同样持久化
- **布局重构：侧边导航 + Bento 概览 + 实时监控**（设计原型见 `design/prototypes/layouts.html`）
  - 长单页拆为 7 个侧边导航视图：概览 / 趋势分析 / 会话明细 / 使用记录 / 实时监控 / 模型定价 / 数据管理；视图切换滑入过渡，导航滑动指示器，窄屏侧栏折叠为图标
  - 概览改为 Bento 网格一屏全览：费用 hero（数字滚动 + 迷你走势）、缓存命中率环、指标 tiles、趋势大图、实时动态 tile、分布三图；卡片交错入场 / 悬停浮起
  - 新增**实时监控**视图：SSE 新记录滑入高亮渐隐、可暂停冻结画面、右侧摘要轨（费用 / 命中率 / Agent 占比 / 模型 Top）
  - 动效统一克制：数字滚动 / 交错入场 / 悬停微交互 / 视图过渡，`prefers-reduced-motion` 全局降级
  - AgentPie / ModelBar 新增 `compact` 模式供窄容器使用（隐藏外置标签 / 数值轴刻度）

### Added
- **多主题切换**：经典深色 / 曜石 Obsidian / 晨雾 Daylight / 暖砂 Warm Sand / 霓虹 Neon 五套主题，头部调色板按钮切换，选择持久化到 localStorage 并在首帧前应用（无闪烁）。全部颜色收敛为 `app.css` CSS 变量（`[data-theme=...]` 覆盖），ECharts 通过 `theme.svelte.ts` 从同一组变量取运行时调色板，主题切换时图表自动重绘；Agent 身份色、表格徽章、筛选圆点跨主题保持一致（徽章文字色按主题文字色自动混合保证对比度）。设计原型见 `design/prototypes/`
- **套餐倍率自动同步**：模型消耗倍率（抵扣系数/消耗倍率）不再硬编码，改为定时从官方文档中心抓取解析（`backend/quota/multipliers.py`：启动即拉取 + 每 6h 刷新 + `POST /api/quota/multipliers/refresh` 手动刷新，`data/model_multipliers.json` 持久化缓存，失败自动回退内置快照，卡片标注数据更新时间）
  - 解析前先规范化官方改价用的编辑标记（`~~旧值~~ 新值` 删除线、`<del>`、加粗、脚注），取当前生效值；官方标注的限时活动（如 GLM-5.3-Flash 11-24 至 12-24 半价）在角标上显示「限时」并在说明里给出区间
  - 若某次解析比上次少了模型，更新照常生效（官方下线/改名需如实反映），同时写 WARNING 日志便于发现页面格式变化
  - 智谱：解析 `docs.bigmodel.cn/cn/coding-plan/overview.md`（积分抵扣系数 + 积分额度），历史 V2 prompt 制倍率取自套餐改版公告 `usage-revision.md`；`docs.z.ai` 同构英文页作备用源。用量接口返回 `CREDIT_LIMIT` / `TOKENS_LIMIT` 时自动识别套餐制式并匹配对应倍率与额度表
  - 小米：解析 `mimo.mi.com` Token Plan 订阅文档（语言模型 Credits 折算表 + 夜间 0.8x + 月度额度）
  - 卡片展示随官方数据变化：智谱 GLM-5.4 / GLM-5.3 / GLM-5.3-Flash（输入/缓存/输出抵扣系数，非高峰 5 折，高峰周一至五 14-18）、小米 mimo-v2.6-pro / flash / pro-ultraspeed（Credits/Token，夜间 00-08 0.8x）
- 智谱本地估算按套餐制式区分：积分制按 Token × 抵扣系数 ÷ 10000 折算积分（新积分制额度 2000/12000/28000 credits），历史 V2 prompt 制保留调用次数估算；`quota_providers.yaml` 新增 `plan_mode`（auto/credits/prompts）供手动覆盖
- **Qoder 采集器（国际版）**：监控 Qoder 桌面客户端（国际版）的 Token 用量。读取 `~/.qoder/` 下两类本地文件，零侵入、无需配置
  - 运行日志 `logs/runs/*/qodercli.log`：`[permission-check]` 权限检查的上下文转储中 assistant 消息携带每次模型请求的 `message.usage`，按消息 uuid 去重（同一响应会被后续工具调用反复转储）
  - 会话转录 `projects/**/*.jsonl`：压缩（compact）事件的 `compactUsage`（compaction 也是真实计费请求）；转录同时提供 会话→工作目录 映射，用于项目归属
  - token 口径转换：Qoder 的 `input_tokens` 为含缓存的提示词总量（OpenAI 口径），入库时拆为「未缓存输入 + 缓存读取 + 缓存写入」
  - 已知盲区（有意不计）：转录落盘时剥离 `message.usage`；`turn.finished` 事件 token 字段当前恒为 0，且语义上是逐请求记录的聚合，计入会重复计数
  - 前端 FilterBar / 会话明细 / 使用记录新增 qoder 标签色（天蓝）
- **Codex 采集器**：监控 OpenAI Codex CLI 的 Token 用量。读取 `~/.codex/sessions/YYYY/MM/DD/rollout-*.jsonl` 中的 `token_usage_record` 事件（旧版 CLI 兜底解析 `token_count`），零侵入、无需配置
  - token 口径转换：Codex 的 `input_tokens` 含缓存命中，入库时拆为「未缓存输入 + 缓存读取」；`reasoning_output_tokens` 计入思考 Token
  - 按文件字节偏移水位增量读取；session_id / cwd / 模型上下文按文件缓存，续读时仍可正确归属项目与模型
  - 前端 FilterBar / 会话明细 / 使用记录新增 codex 标签色（石板灰）
  - 定价 YAML 新增 gpt-5 / gpt-5-mini / gpt-5-nano / gpt-5-pro / gpt-5.1 系列 / gpt-5-codex / gpt-5.1-codex(-max) / codex-mini-latest 条目
- **项目维度分析**：新增 `token_usage.project` 列（取会话工作目录最后一段），`/api/summary?group_by=project` 聚合 + 前端"项目消耗分布"条形图 + FilterBar 项目多选筛选 + `/api/projects` 端点（数据来自 claude-code / openclaude / zcode / codex）
- **思考 Token 统计**：新增 `token_usage.reasoning_tokens` 列（zcode / opencode / mimocode / codex 采集），第 8 张统计卡、使用记录"思考"列、CSV 导出、会话与摘要中的思考 Token 汇总
- **会话明细钻取**：新增 `GET /api/sessions`（按 Agent×会话聚合，含项目/模型/Token/费用）与 `/api/usage?session_id=` 过滤；前端"会话明细"表点击行内展开查看该会话每条请求
- **环比对比**：`range_utils.previous_window()` 计算等长上一周期；`/api/summary?compare=true` 返回 `previous` 总量；统计卡显示"较上期"涨跌角标（费用卡下降=绿色）
- **汇率自动获取**：新增 `backend/exchange_rate.py`（open.er-api.com，12h 缓存 + `data/exchange_rate.json` 持久化 + 静态值回退）；`/api/config` 返回生效汇率与来源，`POST /api/config/exchange-rate/refresh` 强制刷新；页眉展示汇率 + 刷新按钮
- **用量报告**：新增 `GET /api/report`（消耗概览 + 环比 + Top Agent/模型/项目 + 套餐余量 + Markdown 文本）；前端 ReportCard 折叠面板，支持一键复制
- **数据保留与备份**：新增 `backend/maintenance.py` 与 `usage_daily` 归档表
  - 保留策略：超期明细先按 天×Agent×模型×项目 聚合进 `usage_daily` 再删除；summary/trend/cache-ratio/distinct 查询自动 UNION 归档数据，历史趋势与汇总不丢失
  - 备份：SQLite 在线备份到 `data/backups/`（每日自动 + 手动），保留最新 N 个，支持列表/下载/删除
  - 新端点：`GET/PUT /api/config/data`、`POST /api/maintenance/cleanup`、`POST /api/backup`、`GET /api/backups`、`GET/DELETE /api/backups/{name}`
  - 前端"数据管理"面板：保留天数/备份策略设置、立即清理、立即备份、备份列表
  - 环境变量：`TOKEN_STAT_RETENTION_DAYS` / `TOKEN_STAT_BACKUP_KEEP` / `TOKEN_STAT_AUTO_BACKUP`
- **数据库迁移机制**：`init_db` 内置 `PRAGMA user_version` 迁移——自动补列（project / reasoning_tokens）、建 `usage_daily` 与会话索引，并为历史记录从 `raw_data` 一次性回填
- 共享守卫提取到 `backend/api/deps.py`（`require_local_or_key`），quota 配置、汇率刷新、备份/清理接口共用
- ZCode 采集器：监控 ZCode CLI 的 Token 用量。读取 `~/.zcode/cli/db/db.sqlite` 的 `model_usage` 表（每次模型请求一行），零侵入、无需配置
  - WAL 快照读取：复制主库 + WAL 副本后查询，不干扰正在写入的 ZCode 进程
  - 以 `completed_at` 为水位，进行中的请求在完成后自动补收；子代理（Explore 等）与后台请求计入 `zcode` 名下
  - 新增 `glm-5.3` 定价条目（估算值，可在前端定价表中调整）
- 新增共享工具 `sqlite_utils.copy_sqlite_with_wal()`（从 Hermes 采集器提取）

### Changed
- 前端图表库 echarts 5.6.0 → 6.1.0（修复中危 XSS 公告 GHSA-fgmj-fm8m-jvvx）。仅改动本项目的 `frontend/package.json` 与 lock 文件（连带其渲染引擎 zrender），未做全局安装。官方列出的三处不兼容（默认主题、坐标轴标签默认防溢出、富文本样式继承）均不涉及本项目用法——六个图表都显式使用内置 `dark` 主题且未用富文本

### Security
- 凭据配置 `config/quota_providers.yaml` 移出 git 跟踪，提供 `quota_providers.example.yaml` 模板
- `PUT /api/quota/config` 仅允许本机调用（或携带有效 `X-API-Key`），响应不再回显 session token
- CORS 默认来源收紧为本地开发服务器

### Fixed
- 修复 zcode 的费用、总 Token 与缓存命中率失真：zcode 采集器直接沿用了 ZCode 源库的 `input_tokens`，而那是**含缓存读取**的完整提示词长度（供应商原始返回 `totalTokens = inputTokens + outputTokens`），入库前未换算，费用把缓存部分又按全价算了一遍。现与其余采集器统一为「未命中输入」口径。真实数据（近 30 天）：输入 13.2 亿 → 3556 万，费用 $844.61 → $342.39（token 口径修正后按官方价），缓存命中率由显示的 49% 回到 97.8%
- 修复 Hermes（WSL / Windows）用量与费用虚高：旧采集器对进行中的会话每小时写一行**累计值**，而统计是按行求和的，一个会话开着几小时就被重复计入几次。真实数据（近 30 天）：输入 3330 万 → 924 万，费用 $259.28 → $17.48。现改为「每小时写增量、会话结束时合并成一行总量」，仍保持写入绝对值的幂等性——状态文件损坏后重写也是同一个数，不会重复计数
- 修复定价导致费用为 0 或与定价表对不上：
  - 入库计费原先只读 YAML，而定价表（前端可编辑、可从 OpenRouter 刷新）只用于展示，改了价格不生效。现定价表就是运行时计价的依据
  - 模型首次出现而当时没有价格时，定价表会被自动插入一行全 0 的占位行，之后永远停在 0 价。现全 0 行视为占位，YAML 有价即自动跟进（用户设过的非 0 价格不动）
  - GLM、MiMo 条目原为「TBD 估算值」且偏差很大（glm-5.3 估算 $0.5/$2.0，官方 $1.4/$4.4；mimo-v2.6-pro 缓存价估算 $0.2，官方 $0.0036）。现换成 z.ai / mimo.mi.com 官方美元价，并补齐 glm-5.4、glm-5.3-Flash(X)、glm-5.2、glm-4.6/4.7、mimo-v2.6-flash / pro-ultraspeed 及 MiMo Code 的「供应商/模型」写法。glm-5.4 官方尚未公布标准 API 价格，暂按 GLM-5.3 官方价代估
- 以上三项配套一次性数据迁移（`user_version` 1 → 2，`backend/db/data_migrations.py`）：启动时自动把历史行归一到新口径、升级未被改动的默认价、补算此前为 0 的费用，**只重算能证明是按价目表算出来的费用**（hanako / openclaw / Hermes 记录的供应商实际花费原样保留）。迁移前在 `data/backups/` 留一份 `*_pre-v2.db` 副本，升级后统计数字会变化属预期
- 套餐余量本地估算改为直接按行求和：历史数据与采集器统一口径后不再需要特判（此前按采集器分别处理的逻辑已随之移除）
- 修复套餐卡片模型倍率过期：原展示的 glm-5.2 / glm-5-turbo / glm-4.7 与 mimo-v2.5 系列均已被官方套餐下线（mimo-v2.5 系列 2026-10-21 下线），倍率数值也不再适用；现展示当前官方模型与倍率并自动保持最新
- 修复官方文档调价标记导致模型被静默丢弃：官网给 GLM-5.3-Flash 挂限时半价时用「~~旧值~~ 新值」标记、名称单元格内加反斜杠换行，原解析器不识别，实测积分制/历史 V2 两套倍率表都丢了整个 Flash 模型（并连带让本地估算对其套用别的模型系数）
- 修复解析出的高峰/夜间时段只写进说明文字、未回写模型字段的问题（历史 V2 套餐角标直接渲染该字段，官方调整时段后会与说明不一致）
- 修复 OpenClaude 采集器被误改为 `openclaw` 导致的采集中断与数据混淆
- custom 时间范围 `to` 日期整天纳入统计；非法 range 返回 400 而非静默回退
- SSE 改为每客户端队列，消除多客户端通知丢失
- 采集器状态文件损坏时自动重置而非每轮崩溃
- 采集循环中的阻塞 IO（wsl.exe、UNC 复制、JSONL 扫描、SQLite、YAML）全部移入线程池
- 筛选栏 agent/模型列表改为随 SSE 实时刷新——页面打开期间新出现的 agent 自动进入筛选栏，无需手动刷新页面
- 修复新模型自动入库时一律以 0 价插入、挡住 YAML 已配置定价的问题（`glm-5.3` 费用显示为 0 的根因）；已有 0 价行可通过定价表或 API 修正
- 修复套餐卡片模型消耗倍数展示不全：旧条件 `off_peak < 1` 导致智谱 glm-5.2 / glm-5-turbo 的「夜间 2x」加成倍数被隐藏；现在高峰/夜间倍数完整展示、标注生效时段（智谱 高峰 14-18、小米 夜间 00-08），1x 模型（glm-4.7）也以「1x」角标显示
- 修复 qoder 记录已入库但筛选栏不显示 qoder 选项：`/api/agents` 的 `SUPPORTED_AGENTS` 白名单漏加 qoder；新增回归测试保证已注册采集器必然在白名单内

## [0.2.13] - 2026-12-29

### Fixed
- **贴边胶囊圆角浅色描边**：Win11 默认 DWM 窗口边框会在圆角边缘绘制 1px 浅色弧线，深色主题下四个角出现浅色像素。现通过 `DWMWA_BORDER_COLOR = DWMWA_COLOR_NONE` 去掉窗口边框（不影响阴影与圆角裁剪），浅色/深色主题下均无浅色角边

## [0.2.12] - 2026-12-29

### Added
- **桌面小组件贴边三态与全局快捷键**：支持左/右/上屏幕边缘自动贴边——拖到边缘 24px 内松手吸附为胶囊（左右 52×160，顶部 168×44），悬停 120ms 展开速览（今日 Token/费用/缓存命中率/请求次数卡片 + 最近 Agent 状态），点击速览卡或“展开详情”展开完整面板；移出 350ms 收起，设置弹层/拖动透明度滑杆/拖拽窗口期间保持展开。胶囊显示状态点与运行中数量、今日 Token、次指标（今日费用 → 套餐最低余量 → 缓存命中率），圆角窗口区域，拖离边缘恢复自由浮动并保存位置，首次浮动默认边距 32px
- **全局快捷键**：默认 `Ctrl+Alt+W` 显示/隐藏小组件（托盘主进程 `RegisterHotKey`，隐藏时保持进程存活，未启动时按下自动启动）；小组件设置面板支持录制自定义组合键或清除，快捷键冲突时返回 400 并回退原值
- **小组件设置扩展**：新增 `widget.auto_dock`（贴边自动收起，默认开启）、`widget.dock`（贴边锚点：边缘/显示器/比例偏移）与 `widget.hotkey`，后端校验/容错与 API 往返测试同步补齐

### Changed
- 托盘“显示小组件”菜单改为显示/隐藏切换（不再结束小组件进程）；窗口右上角 ✕ 仍关闭小组件
- 自由浮动小组件仍按内容高度自适应；贴边状态下由窗口层统一计算三态布局并用 `SetWindowPos` 做 180ms 缓动动画，固定舞台裁剪避免 WebView 动画期间重排

### Fixed
- **贴边胶囊内容布局**：收起态改为 3 个等距圆形徽标（状态/运行中数量、今日 Token、次指标），左右竖排 / 顶部横排自适应；中间圆圈仅显示今日 Token 数字，去掉“今日”文字
- **Agent 状态时长精度**：运行中 / 已完成超过 1 小时后不再只显示整小时（1 小时 → 2 小时跳变），改为 `X小时Y分钟`（如 `1小时5分钟`），分钟取整不受秒级抖动影响

## [0.2.10] - 2026-12-28

### Fixed
- **Qoder 新版（1.2.x）不采集 token、不显示运行中**：桌面端 0.6.12 / CLI 1.2.x 不再在 `qodercli.log` 转储 `[permission-check]` 请求上下文，旧采集器只拿到 0 条记录却把转录水位推进到文件尾，界面里 Qoder 永远 idle 且无 token。现改为解析转录 `assistant` 事件的 `message.usage`（按 requestId 去重）；对客户端默认清零 token 字段的新版按 `context_usage_ratio × 200000` 还原含缓存输入总量并按响应内容估算输出（`raw_data.estimated=true`），设置 `QODER_EXPOSE_TOKEN_USAGE=1` 后自动使用精确的输入/输出/缓存拆分；状态版本升级触发一次转录重扫；新增 `last_activity_hint`（转录/运行日志 mtime），任务执行中即使尚未产出 token 记录也能显示运行中

## [0.2.9] - 2026-12-27

### Added
- **常用 Agent 统计补全**：新增 15 个采集器 —— Qwen Code、Gemini CLI、GitHub Copilot CLI、Cline、Roo Code、Kilo Code、Continue、Aider、Cursor、Windsurf、Trae、Qoder 国内版、WorkBuddy、豆包（trajectory 估算，标注 estimated）、百度搭子 DuMate；采集器按各自本地落盘格式增量读取，统一未缓存输入/输出/缓存读/缓存写/推理 token/费用口径；前端补齐各主题 Agent 配色。Aider 仅在启用 `--analytics-log` 时本地有用量；Trae tokenUsage 为零或云端时跳过；豆包本地无精确输出账本，输入/输出为轨迹估算
- **统一文件扫描工具**：`file_scan.py` 提供 JSONL 字节水位增量扫描（截断/半行/毒行容错）与 JSON 快照签名扫描，供新采集器共用

## [0.2.8] - 2026-12-26

### Fixed
- **范围边界漏计**：库内时间戳混用 `Z`、`+00:00` 与小数秒，字符串比较会误排正好落在范围边界那一秒的行——`16:00:00+00:00` / `16:00:00.500Z` 排在 `16:00:00Z` 之前，导致本地 00:00–01:00 的 Hermes 整点行从「今日」等范围中丢失（且终点边界同理）。汇总/趋势/会话/明细/热力图等全部范围过滤统一按 `YYYY-MM-DDTHH:MM:SS` 前缀比较，起点秒内各种格式都计入、终点秒全部排除

## [0.2.7] - 2026-12-26

### Fixed
- **Hermes 跨天会话用量归属错误**：会话结束（含关闭后再打开）时旧逻辑删掉全部小时行、合并成一条记在会话开始时间的行，跨天长会话会把后一天的全部用量挪到开始那天——今天用了一整天却显示 0、昨天虚高。现改为按 `session_marks` 的小时增量重写该会话各行（`replace_session` 先删后写）并保留标记供重开续算；升级前已关闭的会话重开只追加新小时行、不覆盖历史；无标记的旧会话仍回退为一行总量自愈

## [0.2.6] - 2026-12-22

### Fixed
- **桌面小组件跨 0 点不刷新**：小组件只在收到「有新采集记录」的 SSE 事件时重拉数据，隔夜或整天不用 agent 时 0 点后没有任何事件，「今日」Token / 费用 / 缓存率 / 请求次数会一直停在昨天。现每秒 tick 检测与后端一致的上海时区跨日（休眠唤醒同样生效），跨日后主动重拉（今日无用量即归 0，失败 10s 退避重试）；SSE 重连时也补拉数据与 Agent 状态

## [0.2.5] - 2026-12-17

### Added
- **数据源状态面板**：数据管理页顶部逐个显示每个采集器的运行情况（正常 / 空闲 N 天 / 报错原因 / 累计入库条数），采集循环未运行或停滞时明确提示；侧栏底部原先与顶栏重复的「实时连接」换成一行摘要，有异常时变红，点击可跳转。采集器出错或恢复的瞬间通过 SSE 推送（`collector_status`），新接口 `GET /api/collectors/health`。此前采集器静默失败（源文件挪位、磁盘格式变化、Cookie 过期）只能靠总量不对才被发现
- **套餐额度预测与预警**：每个额度窗口按「已用比例 ÷ 已过时间」推算到重置时的用量，卡片上给出「重置前预计用到 X%」或「按当前速度约 N 小时后用完」。额度达到 80% / 95%、或预测会提前用完时发托盘通知；每个周期每档只提醒一次（提醒记录落盘，重启不重复），同一轮检查只发一条通知，预测信息并入阈值提醒。为此后端改为每 15 分钟在后台刷新一次套餐余量（此前只在面板打开时查询，面板不开就无法预警）。智谱 5 小时 / 周额度与小米月度额度标明了周期长度；百炼席位窗口的周期未知，暂不预测
- **定价页「只看已使用」**：默认只显示有过用量记录的模型并按累计费用排序，新增用量列；有用量但四项价格全为 0 的行标红「未定价」——这些记录的费用一直按 0 计算。开关状态会记住。新接口 `GET /api/pricing/usage`
- **会话明细增强**：新增状态（进行中 / 刚活动）、首末请求时长、缓存命中率；「最近活动 / 请求数 / Token / 费用」列头可点击排序（服务端排序，覆盖整个范围）
- **用量热力图**：趋势分析页底部长期视图，「按天」与「星期 × 小时」两种排法，可回看 30 / 90 / 180 / 365 天，不受上方筛选影响，按上海时间分桶并包含归档数据。新接口 `GET /api/heatmap`

### Changed
- **使用记录**：单日范围只显示时分秒（悬停看完整时间）；搜索改为覆盖整个范围而不是只过滤当前页；输入 / 输出 / 思考 / 缓存列加比例条；滚动时表头固定在顶栏下方
- **筛选栏**：只常驻当前范围内有用量的 Agent，其余收进「更多」下拉，不再把「项目」挤到第二行；模型 / 项目两个下拉作为整体换行
- **顶栏**：模型定价、数据管理页不再显示时间范围切换，数据管理页也不再显示汇率
- **单一数据源时的布局**：只有一个 Agent 有用量时，环形图改为环心显示 Agent 与总量，Agent 对比改为一条输入 / 输出 / 缓存构成条，缓存率卡片随条目数收紧
- **柱状图**：Model / 项目分布的横轴刻度自动隐藏重叠项；长项目名在分隔符处断开并保留首尾
- **桌面小组件**：Agent 状态列表最大高度 280 → 440px，十个 Agent 不再被截断

### Fixed
- **顶栏发虚**：滚动后侧栏与顶栏文字发虚。根因是顶栏的 `backdrop-filter`——Chromium 会把毛玻璃所在的中间合成表面按较低分辨率栅格化；改为同色的不透明底色加一层极淡投影，静止时观感一致
- **使用记录按模型筛选报错**：`/api/usage?model=` 关联定价表后列名有歧义，直接返回 500，使用记录页空白。筛选列统一加表别名
- **筛选标签的点击逻辑**：全部生效时点某个 Agent，原先是「只剩它」而不是「去掉它」；现在至少保留一个生效的 Agent
- **总 Token 卡片的迷你走势图**贴着卡片底边被圆角裁切；现上下留白，线宽不再随卡片宽度变形
- **智谱 Coding Plan 接口报错文案**：接口返回 `success:false` 时显示真实的 msg 与 code，鉴权失败（code 1000）附带 API Key 失效提示，不再笼统显示「响应无法解析」

## [0.2.4] - 2026-12-16

### Fixed
- **小米 Token Plan 始终 404**：平台从 `platform.xiaomimimo.com` 迁到 `mimo.mi.com/platform`，旧域名对所有请求回 302 且跳转地址丢掉 `/tokenPlan/…` 后缀，程序跟随跳转后落到 404——更新 Cookie 也无效，卡片上只显示「HTTP Error 404」。接口改指向新域名，且不再自动跟随跳转；接口失败时卡片直接显示可读原因（401 → 提示重新登录 `mimo.mi.com` 取 Cookie，3xx → 提示平台地址变更），HTTP 200 但业务 `code` 非零的响应不再被解析成「Unknown 套餐、已用 0」

## [0.2.3] - 2026-12-10

### Fixed
- **Hermes 任务结束后仍显示运行中（TUI 常驻）**：状态判定原为「会话开着 且（任务租约持有 **或** 最近 10 分钟有消息）」。Hermes 在任务结束时立即释放 turn 租约，但只要 TUI / 会话还开着，「最近 600s 有消息」会让状态再多撑 10 分钟「运行中」；关掉 TUI 才当场转「已完成」——看起来是在看 TUI 而不是任务。现改为租约表可读时**双向权威**（与 zcode 同构）：有有效租约 = 运行中，无租约 = 任务已结束、立即 completed；活动门控仅作为无租约表的旧版 Hermes 的降级路径。hermes / hermes-win 同修。实测（真实 state.db 副本 + 真实采集器回放）：任务结束 5 / 9 分钟后 TUI 开着，修复前 running、修复后 completed；运行中、TUI 关闭、崩溃残留三种场景前后一致

## [0.2.2] - 2026-12-09

### Fixed
- **① 标题圆角遮挡真因**：裁切真因是内层 `.chart-card` 自己的 12px 圆角 + `overflow:hidden`（v0.2.1 只加外层 tile padding，治错了层）。共享覆盖补 `border-radius: 0`（外层 tile 14px 圆角负责外观，内层保留矩形裁切约束光斑），实时监控页两卡同修。实测四张 bento 图表卡 + 监控两卡静置与 hover（lift -4px / scale 1.015）标题 dy=0 无裁切
- **④ zcode 任务结束仍显示运行中**：主因是进程兜底窗（CLI 进程常驻 + 活动 ≤600s → running，进程活着 ≠ 任务在跑）。新增 `running_signal_sync` 只读快照三信号（model_usage 请求在途 / assistant 消息未完结 / 工具 part 运行中），带新鲜度门控（session 窗复用 600s、model 窗 1800s，崩溃残留 fail-closed）；db 可用时 exact **双向权威**——任务结束立即 completed，消除 90s/600s 尾巴；db 不可用降级旧路径。查询走 part_session 索引 ≈28ms/轮
- **审查 F1 快照拷贝失败止漏**：zcode 只读快照拷贝失败时 temp 残留不清理（WinError 33 锁定累积，实测积 32GB）；现失败即清理 temp
- **审查 F2 WSL 强制 idle 清跳变表**：WSL 停止短路时 prev=running 不得设 ca=now（否则误显示 completed 2h）；forced_idle 无条件清 rs/ca 落 idle
- **审查 F3 旧快照乱序拒绝落写**：跳变表条目记录 last-applied now，旧 REST 快照（now < prev.now）迟到时拒绝落写、原样返回 prev，防 completed_at 漂移

### Changed
- **② 状态卡 hover 动效对齐**：b-status 补 `use:tilt`（此前唯独该卡缺失），lift / 光斑 / 边框 / 阴影与兄弟卡全对齐（实测 hover 参数逐项一致）；小组件侧不加 tilt（拖拽窗口交互模型，"一致"指数据/行为一致）
- **③ 状态卡每 agent 一行、运行中置顶**：chips 换竖排行复用共享 `AgentStatusRow`；共享排序 running→completed→idle，running 按 running_since 降序（后启动者更上）、completed 按 completed_at 降序；max-height 240 内滚，齿轮弹层 / 空态保留
- **⑤ 运行中 / 已完成带时长**：文案 running「运行中 · 已运行 X」、completed「已完成 X」、idle「空闲」；阶梯 <60s 秒 / <60min 分钟 / 否则小时（floor、负值 clamp 0）；completed 判定改为运行→非运行跳变时刻起 2h（TTL 1800→7200），重启无历史用 last_activity 代理；浏览器与小组件共用同一行组件 + 1s tick（小组件 30s→1s），文案 / 排序 / 秒级递增两面天然一致
- **审查 F4/F5 注释修正**：EQP 实际索引名 / 耗时伸缩 / last 代理稳态语义注释与实现对齐，无行为变化

## [0.2.1] - 2026-12-09

### Changed
- **概览中部重构**：状态卡从整行移到趋势图右列，与请求次数/实时动态组成 `.b-mid`「左趋势右列三卡」布局；趋势卡高度 = 右列三卡之和 + 2×12px 间隔（grid stretch 天然成立，chart-body min-height 240 兜底）；响应式 ≤1400px 单列、≤760px 全竖排
- **状态卡可配置勾选**：标题行新增齿轮按钮 → AgentPickPopover 勾选弹层，写 `widget.settings.agents`（与小组件共享，默认 [] = 有数据的全部 agent）；SSE `settings_changed` 跨面实时同步——概览改勾选运行中的小组件即时跟进，反之亦然；少勾选贴合内容、多勾选 max-height 240px 内滚
- **小组件窗口高度随内容自适应**：前端同步 height:auto 切换测量自然高（同一 JS task 还原，无闪烁）→ 200ms 防抖 → `fit_height`；Python 侧 BeginInvoke marshaling 到 GUI 线程 + SetWindowPos（物理宽度原值，NOACTIVATE|NOZORDER 不抢焦点不抬 z-order），2px deadband 防抖、clamp 240–900；高度记忆语义改为内容驱动（x/y/宽度记忆保留，重启首载后 fit 收敛）
- **动画性能 compositor-only 改造**（视觉等价，不减效果）：环境光/卡片光斑改固定尺寸预渲染层 + transform 跟随（每帧零重绘）；非 hero 悬停阴影改 ::after 预渲染终值 opacity 过渡；hero 光束从 @property 角度动画改居中正方形静态 conic 旋转层（边长 max(2W,2H) 保证任意宽高比恒全覆盖）；tilt rect pointerenter 缓存 + scroll/resize 失效，嵌套双层 tilt 图表卡每事件新读（修光斑 ~7-10px 持续偏移）。CDP devtools.timeline paint 取证（1600×900 amber）：beam 空转 131→4、静止悬停 162→24、扫无图表 tile 762→338，97.5ms 级严重掉帧尖峰消除

### Fixed
- **图表卡标题圆角遮挡**：双层 tilt（tile + chart-card）内层 lift -4px + scale 1.015 使标题落入 14px 圆角裁切区；图表卡 padding 15px 17px → 22px，最大位移后仍 ≥14px 安全距离，悬停标题完整无裁切
- **设置面板/勾选弹层 checkbox stale-checked**：全部取消 agent 回退默认（有数据的全部）时计算值 true→true 不变，Svelte 不回写被原生点击翻过的 DOM，勾选态与服务端语义分歧。保留 onchange 原生翻转 + 状态变化后 tick 把全部 checkbox 强制写回计算值兜底（WidgetSettings 三处 + AgentPickPopover）。**不采用 onclick preventDefault 纯状态驱动**：Chromium 在 click 派发前预翻 checked，preventDefault 会在派发后回滚预翻，真实点击下 DOM 永远停在前一态（合成 click 无原生预翻故不复现，10ms 时间线取证）
- **echarts 高度棘轮**：chart-body `contain:size` 切断 echarts 内层 div 像素高度对 grid 行内在尺寸的反馈，趋势卡不再被图表撑高破坏高度等式

### Added
- **跨面同步回声防护**：小组件收到 `settings_changed(widget)` 时仅在链式 PUT 队列（500ms 防抖 + latest-wins 合并 + 在途完成后继续 flush）完全空闲时重拉服务端真值；自身写入在途/待发送视为回声忽略，防同步回环

## [0.2.0] - 2026-12-08

### Fixed
- **Hermes 状态语义**：精确信号改为「open 会话 AND（未过期 turn 租约 OR 会话活动 ≤600s）」，消除会话级误报；租约计数过滤过期行 + `expires_max` 存入 collector_state 并在 monitor 时刻重估，封死采集器崩溃后残留租约导致的恒 running 冻结窗口；`last_activity_hint` 修复小时桶低报
- **置顶按钮无响应/死锁**：`set_on_top` / `set_opacity` / `_restore_size` 等 GUI 属性修改统一走 `BeginInvoke` marshaling 到 GUI 线程（此前跨线程直调 WebView 属性导致无响应或死锁），回调异常兜底；关闭时 flush 未落盘的 opacity
- **托盘点击行为**：单击无动作、双击打开主面板、右击菜单保留（时间戳判双击，替代原单击即打开）

### Changed
- **状态区高度自适应**：状态卡 `flex: 0 1 auto` + `max-height: 280px`，少量 agent 时贴合内容不再大留白，超出时内部滚动，底栏恒驻
- **任务栏隐藏小组件**：`before_show` 清除 `WS_EX_APPWINDOW`、置 `WS_EX_TOOLWINDOW`（先设 Opacity 后改 exstyle），小组件不再占用任务栏按钮/缩略图，仅保留托盘图标
- **SSE onOpen 补拉**：EventSource 打开时补拉一次 agent 状态，治愈首拉失败永驻与重连后状态陈旧
- **reconcile 防护**：设置对账保留本地 opacity / on_top 值，防止远端旧设置覆盖

### Added
- **小组件透明度可调（30–100%）**：设置面板新增透明度滑杆，`opacity` 设置项（[0.3, 1.0]）贯通后端 API → 持久化 → 子进程启动参数 → 窗口 layered 属性
- **概览页 Agent 状态条**：实时动态与分布图之间新增整行 `b-status` 状态条，chips 按运行中/已完成/空闲着色，SSE 实时刷新，不影响现有卡片布局

## [0.1.18] - 2026-12-08

### Added
- **桌面小组件**：托盘右键菜单一键开关的无边框置顶小窗（pywebview / WebView2，独立子进程，不占用主面板）
  - 6 种可选统计卡片实时数据：今日 Token / 今日费用 / 缓存命中率 / 请求次数 / 套餐余量 / Agent 用量 Top，勾选自由组合，SSE 推送刷新
  - 勾选 agent 的会话状态监控：运行中 / 已完成 / 空闲 实时徽标（5s 状态循环 + SSE 推送；ZCode/Hermes 精确信号、进程扫描、会话 mtime 多源推导）
  - 主题跟随主应用（五套主题同步切换）；窗口位置记忆（拖动后持久化，下次打开还原）

### Changed
- **设置并发安全**：设置写路径加锁 + 原子替换，消除并发 PUT 丢失更新；前端设置 PUT 防抖合并队列 + 失败校正，主题同步 latest-wins
- **覆盖索引**：新增 `token_usage(agent, timestamp)` 覆盖索引，加速状态监控的按 agent 最新时间戳查询
- **SSE 事件泛化**：事件队列改为 typed dict 并新增 `notify_event`，支撑 `agent_status` / `settings_changed` 等小组件推送

## [0.4.0] - 2026-07-08

### Added
- **套餐余量监控**：新增 `backend/quota/` 模块，支持查询大模型套餐剩余用量
  - **智谱 GLM Coding Plan**：通过 `open.bigmodel.cn/api/biz/user/subscription/*` 接口查询 5 小时窗口 + 周额度
  - **小米 MiMo Token Plan**：通过 `platform.xiaomimimo.com/api/v1/tokenPlan/*` 接口查询 Credits 用量
  - Provider 模式架构，后续扩展新 Provider 只需实现 `QuotaProvider` 基类
  - 无凭证时自动回退到本地估算（从 `token_usage` 表按模型聚合反推消耗）
- **前端 PlanQuotaCard 组件**：顶部卡片区域展示套餐等级、进度条、到期时间、模型消耗系数
  - 可折叠设置面板，支持在线配置启用/停用、切换套餐等级、填写 Session Token
- **新增 API 端点**：`GET /api/quota`、`POST /api/quota/refresh`、`GET /api/quota/providers`、`PUT /api/quota/config`
- **新增测试**：`tests/test_quota.py`（13 个单元/集成测试）
- **配置文件**：`config/quota_providers.yaml`（含 Cookie 获取说明注释）

### Notes
- 智谱和小米均无公开 API Key 查询余量接口，需从浏览器 Network 面板复制完整 Cookie（含 HttpOnly 的 serviceToken）

## [0.3.0] - 2026-06-08

### Added
- **Hermes Windows 采集器**：新增 `hermes-win` agent，采集 Windows 本地 `%LOCALAPPDATA%\hermes\state.db`，与 WSL 版 `hermes` 采集器独立运行、互不干扰
- **缓存率分析图表**：新增缓存命中率分析模块，支持按 Agent / 按模型 / Agent×模型 三种维度查看

### Fixed
- **WSL Hermes stat 路径**：在 Windows 上 stat `/root/.hermes/state.db`（Linux 路径）失败导致采集器直接退出，改为使用 UNC 路径 stat 并降级到 `wsl_copy_to_tmp`
- **缓存率图表 tooltip 错位**：`buildAgentOption` / `buildModelOption` 中 `reverse()` 原地翻转数组导致 tooltip 显示的名称与 Y 轴不匹配
- **Agent×模型柱状图叠压**：多模型 series 的 `barWidth` 过大导致柱子叠在一起，改为堆叠柱状图 + 动态高度
- **Agent 白名单遗漏**：`SUPPORTED_AGENTS` 和 FilterBar 颜色映射缺少 `hermes-win`

## [0.2.0] - 2026-05-28

### Added
- **人民币显示**: 所有费用从美元改为人民币（汇率 7.25），编辑定价时直接输入人民币
- **一键更新定价**: 模型定价页面新增"一键更新定价"按钮，从 OpenRouter API 获取最新价格
- **分页与搜索**: 使用记录和模型定价表支持分页（10/20/50 条/页）和搜索
- **POST /api/pricing/refresh**: 新增后端 API 端点，批量更新模型定价

### Fixed
- **Hermes 采集器 WAL 修复**: 复制 state.db 时同步复制 WAL/SHM 文件，解决数据陈旧问题
- **时间戳修正**: Open session 使用当前时间作为 timestamp，不再归到 session 创建时间
- **表头对齐**: 修复使用记录和模型定价表的表头与数据列不对齐问题
- **UNIQUE INDEX**: 从 `(timestamp, agent, session_id, model)` 改为 `(agent, session_id, model)`，避免重复记录

### Changed
- 模型定价 upsert key 不再包含 timestamp，每次更新覆盖同一条记录

## [0.1.0] - 2026-05-01

### Added
- 初始版本发布
- 多 Agent 支持：Claude Code、Hermes、OpenClaw、OpenClaude
- 实时仪表盘（SSE 推送）
- ECharts 图表：趋势图、饼图、条形图
- 时间范围筛选：今日 / 7 天 / 30 天 / 自定义
- 模型定价管理（YAML 配置 + 热更新）
- CSV 导出
- FastAPI + Svelte 5 + SQLite 架构
