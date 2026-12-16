<script lang="ts">
  import { onMount } from "svelte";
  import type { SummaryResponse, SummaryTotals, BreakdownItem, TrendResponse, TokenRecord } from "../types";
  import type { AgentStatusItem } from "../api/client";
  import { countUp, formatNumber, tilt } from "../motion";
  import { agentColor } from "../theme.svelte.ts";
  import TrendLine from "./TrendLine.svelte";
  import AgentPie from "./AgentPie.svelte";
  import ModelBar from "./ModelBar.svelte";
  import ProjectBar from "./ProjectBar.svelte";
  import AgentPickPopover from "./AgentPickPopover.svelte";
  import AgentStatusRow from "./widget/AgentStatusRow.svelte";
  import { sortAgentStatuses } from "../utils/agentStatus";

  interface Props {
    summary: SummaryResponse;
    cacheRatio: number;
    agentBreakdown: BreakdownItem[];
    modelBreakdown: BreakdownItem[];
    projectBreakdown: BreakdownItem[];
    trendByAgent: TrendResponse | null;
    usageItems: TokenRecord[];
    usdToCnyRate: number;
    agentStatuses: AgentStatusItem[];
    monitoredAgents: string[];
    allAgentIds: string[];
    onToggleAgent: (id: string) => void;
  }

  let { summary, cacheRatio, agentBreakdown, modelBreakdown, projectBreakdown, trendByAgent, usageItems, usdToCnyRate, agentStatuses, monitoredAgents, allAgentIds, onToggleAgent }: Props = $props();

  // Agent 状态卡：按共享 widget 设置过滤（agents=[] 语义为全部，已在 App 解析），
  // 套共享排序（运行中置顶、后启动者更上），与小组件天然一致（v0.2.2 ③⑤）
  const visibleStatuses = $derived(sortAgentStatuses(agentStatuses.filter((s) => monitoredAgents.includes(s.agent))));
  // 局部秒级 tick：驱动行内「已运行/已完成」时长文案，卸载时清理
  let now = $state(Date.now());
  let pickOpen = $state(false);
  let statusEl: HTMLDivElement;
  let gearEl: HTMLButtonElement;
  // 关闭弹层统一归还焦点到齿轮，键盘用户不丢焦点位置
  function closePick() {
    pickOpen = false;
    gearEl?.focus();
  }
  // 点击外部关闭弹层：contains 判定整个状态卡（齿轮与弹层都在卡内），
  // 点齿轮/复选框不会误关；Escape 同样关闭
  function onWindowClick(e: MouseEvent) {
    if (pickOpen && statusEl && !statusEl.contains(e.target as Node)) closePick();
  }
  function onWindowKeydown(e: KeyboardEvent) {
    if (e.key === "Escape" && pickOpen) closePick();
  }

  function delta(cur: number, prev: number | undefined | null): number | undefined {
    if (prev === undefined || prev === null || prev === 0) return undefined;
    return Math.round(((cur - prev) / prev) * 1000) / 10;
  }
  function d(key: keyof SummaryTotals): number | undefined {
    return delta(summary[key], summary.previous?.[key]);
  }

  const cost = $derived(summary.cost_usd * usdToCnyRate);
  const ringC = 2 * Math.PI * 27;
  const ringOffset = $derived(ringC * (1 - Math.min(1, Math.max(0, cacheRatio))));

  // hero 迷你走势：按日汇总各 agent 的 token 趋势
  const sparkValues = $derived.by(() => {
    if (!trendByAgent?.series?.length) return [];
    const n = trendByAgent.dates.length;
    const out = new Array(n).fill(0);
    for (const s of trendByAgent.series) {
      if (s.name === "总计") continue;
      s.data.forEach((v, i) => (out[i] += v));
    }
    return out;
  });
  const sparkPath = $derived.by(() => {
    const v = sparkValues;
    if (v.length < 2) return { line: "", area: "" };
    const max = Math.max(...v), min = Math.min(...v);
    const X = (i: number) => 2 + (i / (v.length - 1)) * 296;
    // 上下各留 8 个单位：面积图不再贴着卡片底边被圆角裁切
    const Y = (x: number) => 44 - ((x - min) / (max - min || 1)) * 38;
    let line = "";
    v.forEach((x, i) => (line += (i ? " L" : "M") + X(i).toFixed(1) + "," + Y(x).toFixed(1)));
    return { line, area: line + ` L298,48 L2,48 Z` };
  });

  // 实时动态 tile：新记录高亮
  const feedItems = $derived((usageItems ?? []).slice(0, 5));
  let freshKey = $state("");
  let lastTopKey = "";
  // 复位定时器放在 effect 之外：effect cleanup 在每次重跑前都会执行，
  // 若把定时器挂在 cleanup 上，翻页/切筛选会提前清掉它，高亮永久残留。
  let freshTimer: ReturnType<typeof setTimeout> | null = null;
  $effect(() => {
    const top = feedItems[0];
    if (!top) return;
    const key = String(top.id);
    if (lastTopKey && key !== lastTopKey) {
      freshKey = key;
      if (freshTimer) clearTimeout(freshTimer);
      freshTimer = setTimeout(() => {
        freshKey = "";
        freshTimer = null;
      }, 1800);
    }
    // fresh 分支也要更新，否则 lastTopKey 停在旧值，之后每次刷新都误报"新记录"
    lastTopKey = key;
  });
  onMount(() => {
    const statusTick = setInterval(() => (now = Date.now()), 1_000);
    return () => {
      clearInterval(statusTick);
      if (freshTimer) clearTimeout(freshTimer);
    };
  });

  function fmtTime(ts: string): string {
    try {
      const t = new Date(ts);
      return [t.getHours(), t.getMinutes(), t.getSeconds()].map((x) => String(x).padStart(2, "0")).join(":");
    } catch {
      return ts;
    }
  }
</script>

<svelte:window onclick={onWindowClick} onkeydown={onWindowKeydown} />

<div class="bento">
  <!-- 总 Token hero（核心指标） -->
  <div class="tile b-hero" use:tilt={{ max: 5 }}>
    <div class="t-label">总 TOKEN · 当前范围 <span>核心指标</span></div>
    <div class="t-hero" use:countUp={{ value: summary.total_tokens, format: formatNumber, duration: 1000 }}></div>
    {#if d("total_tokens") !== undefined}
      {@const up = (d("total_tokens") ?? 0) > 0}
      <div class="delta" class:good={up} class:bad={!up}>{up ? "↑" : "↓"} {Math.abs(d("total_tokens") ?? 0).toFixed(1)}% <span>较上期</span></div>
    {/if}
    {#if sparkPath.line}
      <!-- non-scaling-stroke：viewBox 非等比拉伸到卡宽时线宽保持 1.8px，不随卡片宽度变形 -->
      <svg class="hero-spark" viewBox="0 0 300 56" preserveAspectRatio="none" aria-hidden="true">
        <path d={sparkPath.area} fill="var(--primary)" opacity=".12"/>
        <path d={sparkPath.line} fill="none" stroke="var(--primary)" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" vector-effect="non-scaling-stroke"/>
      </svg>
    {/if}
    <!-- 旋转光束边框：静态遮罩 + transform 旋转（compositor-only，v0.2.1 ④） -->
    <div class="beam-mask" aria-hidden="true"><div class="beam-spin"></div></div>
  </div>

  <!-- 总费用 -->
  <div class="tile b-4" use:tilt>
    <div class="t-label">总费用 <span>CNY</span></div>
    <div class="t-mid" use:countUp={{ value: cost, format: (n) => "¥" + n.toLocaleString("zh-CN", { minimumFractionDigits: 2, maximumFractionDigits: 2 }) }}></div>
    {#if d("cost_usd") !== undefined}
      {@const up = (d("cost_usd") ?? 0) > 0}
      <div class="delta" class:good={!up} class:bad={up}>{up ? "↑" : "↓"} {Math.abs(d("cost_usd") ?? 0).toFixed(1)}% <span>较上期 · 下降为好</span></div>
    {/if}
  </div>

  <!-- 缓存命中率环 -->
  <div class="tile b-4 b-ring" use:tilt>
    <div class="cache-ring">
      <svg width="64" height="64" viewBox="0 0 64 64">
        <circle cx="32" cy="32" r="27" fill="none" stroke="rgba(var(--border-rgb), .6)" stroke-width="6"/>
        <circle cx="32" cy="32" r="27" fill="none" stroke="var(--green)" stroke-width="6" stroke-linecap="round"
          stroke-dasharray={ringC} stroke-dashoffset={ringOffset} transform="rotate(-90 32 32)"/>
      </svg>
      <div class="ring-val" use:countUp={{ value: cacheRatio * 100, format: (n) => n.toFixed(1) + "%" }}></div>
    </div>
    <div>
      <div class="t-label">缓存命中率</div>
      <div class="t-sub">缓存 {formatNumber(summary.cache_tokens)} / 输入 {formatNumber(summary.input_tokens + summary.cache_tokens)}</div>
    </div>
  </div>

  <!-- 四个小指标 -->
  <div class="tile b-2" use:tilt={{ max: 5 }}>
    <div class="t-label">输入</div>
    <div class="t-sm" use:countUp={{ value: summary.input_tokens, format: formatNumber }}></div>
    {#if d("input_tokens") !== undefined}<div class="delta mini" class:good={(d("input_tokens") ?? 0) > 0} class:bad={(d("input_tokens") ?? 0) <= 0}>{(d("input_tokens") ?? 0) > 0 ? "↑" : "↓"} {Math.abs(d("input_tokens") ?? 0).toFixed(1)}%</div>{/if}
  </div>
  <div class="tile b-2" use:tilt={{ max: 5 }}>
    <div class="t-label">输出</div>
    <div class="t-sm" use:countUp={{ value: summary.output_tokens, format: formatNumber }}></div>
    {#if d("output_tokens") !== undefined}<div class="delta mini" class:good={(d("output_tokens") ?? 0) > 0} class:bad={(d("output_tokens") ?? 0) <= 0}>{(d("output_tokens") ?? 0) > 0 ? "↑" : "↓"} {Math.abs(d("output_tokens") ?? 0).toFixed(1)}%</div>{/if}
  </div>
  <div class="tile b-2" use:tilt={{ max: 5 }}>
    <div class="t-label">思考</div>
    <div class="t-sm" use:countUp={{ value: summary.reasoning_tokens, format: formatNumber }}></div>
    {#if d("reasoning_tokens") !== undefined}<div class="delta mini" class:good={(d("reasoning_tokens") ?? 0) > 0} class:bad={(d("reasoning_tokens") ?? 0) <= 0}>{(d("reasoning_tokens") ?? 0) > 0 ? "↑" : "↓"} {Math.abs(d("reasoning_tokens") ?? 0).toFixed(1)}%</div>{/if}
  </div>
  <div class="tile b-2" use:tilt={{ max: 5 }}>
    <div class="t-label">缓存</div>
    <div class="t-sm" use:countUp={{ value: summary.cache_tokens, format: formatNumber }}></div>
    {#if d("cache_tokens") !== undefined}<div class="delta mini" class:good={(d("cache_tokens") ?? 0) > 0} class:bad={(d("cache_tokens") ?? 0) <= 0}>{(d("cache_tokens") ?? 0) > 0 ? "↑" : "↓"} {Math.abs(d("cache_tokens") ?? 0).toFixed(1)}%</div>{/if}
  </div>

  <!-- 中部：左趋势大图 + 右列（请求次数 / 实时动态 / Agent 状态）。
       grid stretch 使趋势卡高度 = 右列三卡高度 + 2×12px 间隔之和 -->
  <div class="b-mid">
    <div class="tile b-trend" use:tilt={{ max: 2.5 }}>
      <TrendLine data={trendByAgent} title="Token 用量趋势 · 按 Agent" />
    </div>

    <div class="b-right">
      <!-- 请求次数 -->
      <div class="tile" use:tilt>
        <div class="t-label">请求次数</div>
        <div class="t-mid" use:countUp={{ value: summary.call_count, format: (n) => Math.round(n).toLocaleString() + " 次" }}></div>
        {#if d("call_count") !== undefined}
          {@const up = (d("call_count") ?? 0) > 0}
          <div class="delta" class:good={up} class:bad={!up}>{up ? "↑" : "↓"} {Math.abs(d("call_count") ?? 0).toFixed(1)}% <span>较上期</span></div>
        {/if}
      </div>

      <!-- 实时动态 -->
      <div class="tile b-feed" use:tilt>
        <div class="t-label">实时动态 <span>最新 {feedItems.length} 条</span></div>
        <div class="feed-list">
          {#each feedItems as r (r.id)}
            {@const key = String(r.id)}
            <div class="feed-item" class:fresh={freshKey === key}>
              <span class="feed-dot" style="background:{agentColor(r.agent)}"></span>
              <span class="feed-agent">{r.agent}</span>
              <span class="feed-model">{r.model}</span>
              <span class="feed-time">{fmtTime(r.timestamp)}</span>
              <span class="feed-cost">¥{(r.cost_usd * usdToCnyRate).toFixed(2)}</span>
            </div>
          {/each}
        </div>
      </div>

      <!-- Agent 状态：与实时动态同宽；少勾选贴合内容，超 max-height 时行容器内滚。
           齿轮弹层勾选写共享 widget settings（与小组件同一份 agents）。
           use:tilt 与兄弟卡对齐（v0.2.2 ②：此前唯独本卡缺失，无 lift/光斑） -->
      <div class="tile b-status" use:tilt class:picking={pickOpen} bind:this={statusEl}>
        <div class="t-label">Agent 状态
          <span class="b-label-right">实时
            <button class="b-gear" bind:this={gearEl} aria-label="选择展示的 Agent" title="选择展示的 Agent"
              aria-expanded={pickOpen} onclick={() => (pickOpen ? closePick() : (pickOpen = true))}>⚙</button>
          </span>
        </div>
        {#if pickOpen}
          <AgentPickPopover agents={allAgentIds} selected={monitoredAgents} onToggle={onToggleAgent} />
        {/if}
        <div class="status-rows">
          {#each visibleStatuses as s (s.agent)}
            <AgentStatusRow status={s} {now} />
          {:else}
            <!-- monitored 空 = 默认解析源（fetchAgents）未就绪，属首载而非"无勾选" -->
            {#if !agentStatuses.length || !monitoredAgents.length}<span class="a-empty">加载中…</span>{:else}<span class="a-empty">暂无勾选的 agent</span>{/if}
          {/each}
        </div>
      </div>
    </div>
  </div>

  <!-- 分布三图 -->
  <div class="tile b-tall" use:tilt={{ max: 2.5 }}><AgentPie breakdown={agentBreakdown} /></div>
  <div class="tile b-tall" use:tilt={{ max: 2.5 }}><ModelBar breakdown={modelBreakdown} /></div>
  <div class="tile b-tall" use:tilt={{ max: 2.5 }}><ProjectBar breakdown={projectBreakdown} /></div>
</div>

<style>
  .bento {
    display: grid;
    grid-template-columns: repeat(12, 1fr);
    gap: 12px;
  }
  .tile {
    background: var(--card);
    border: 1px solid var(--border);
    border-radius: 14px;
    padding: 15px 17px;
    position: relative;
    overflow: hidden;
    transition: border-color .25s, box-shadow .25s;
    animation: tile-in .55s cubic-bezier(.2, .7, .3, 1) backwards;
  }
  /* stagger 按新嵌套结构重排：bento 直接子 tile 1-7 不变；b-mid 是第 8 个
     子元素（非 tile），三个 b-tall 顺延为 9-11；b-mid 内 tile 单独计数，
     保持原视觉顺序 趋势→请求→动态→状态→三分布图 */
  .bento > .tile:nth-child(1) { animation-delay: 0ms; }
  .bento > .tile:nth-child(2) { animation-delay: 50ms; }
  .bento > .tile:nth-child(3) { animation-delay: 100ms; }
  .bento > .tile:nth-child(4) { animation-delay: 150ms; }
  .bento > .tile:nth-child(5) { animation-delay: 200ms; }
  .bento > .tile:nth-child(6) { animation-delay: 250ms; }
  .bento > .tile:nth-child(7) { animation-delay: 300ms; }
  .bento > .tile:nth-child(9) { animation-delay: 550ms; }
  .bento > .tile:nth-child(10) { animation-delay: 600ms; }
  .bento > .tile:nth-child(11) { animation-delay: 650ms; }
  .b-mid > .b-trend { animation-delay: 350ms; }
  .b-right > .tile:nth-child(1) { animation-delay: 400ms; }
  .b-right > .tile:nth-child(2) { animation-delay: 450ms; }
  .b-right > .tile:nth-child(3) { animation-delay: 500ms; }
  @keyframes tile-in { from { opacity: 0; transform: translateY(18px) scale(.97); } }

  /* hero 旋转光束边框（compositor-only，v0.2.1 ④）：
     原 ::after 用 @property --beam 动画 conic 角度 → 每帧重绘 masked border。
     改为静态遮罩 .beam-mask（保留原 inset/radius/padding/双层 mask exclude）
     + 内层 .beam-spin 以 transform 旋转，零重绘。
     旋转层必须是「居中正方形、边长 ≥ hero 对角线」才能恒全覆盖：
     inset:-50% 只生成 2W×2H 相似矩形，宽高比 >√3 时 45°/75° 等相位光束弧缺失。
     这里 aspect-ratio:1 + min-width/min-height:200% 使边长 = max(2W,2H)
     ≥ √2·max(W,H) ≥ 对角线，任意旋转角全覆盖；left/top:50% +
     translate(-50%,-50%)（进 keyframes 每帧）保证 conic 中心恒 = hero 中心。 */
  .beam-mask {
    position: absolute;
    inset: 0;
    border-radius: inherit;
    padding: 1.5px;
    -webkit-mask: linear-gradient(#000 0 0) content-box, linear-gradient(#000 0 0);
    -webkit-mask-composite: xor;
    mask: linear-gradient(#000 0 0) content-box, linear-gradient(#000 0 0);
    mask-composite: exclude;
    pointer-events: none;
    overflow: hidden;
  }
  .beam-spin {
    position: absolute;
    left: 50%;
    top: 50%;
    width: auto;
    height: auto;
    aspect-ratio: 1 / 1;
    min-width: 200%;
    min-height: 200%;
    background: conic-gradient(from 0deg, transparent 0%, rgba(var(--primary-rgb), .9) 10%, transparent 22%);
    animation: beam-rotate 5s linear infinite;
    will-change: transform;
  }
  @keyframes beam-rotate {
    from { transform: translate(-50%, -50%) rotate(0deg); }
    to { transform: translate(-50%, -50%) rotate(360deg); }
  }
  /* box-shadow transition 保留：一次性 250ms 小区域重绘（实测 hover paintMs≈12.4/2s）；
     ::after 预渲染层会被 .tile overflow:hidden 裁掉外溢阴影→视觉不等价，故不改造 */
  .tile:hover {
    border-color: rgba(var(--primary-rgb), .35);
    box-shadow: 0 8px 24px rgba(var(--bg-rgb), .5);
  }
  /* tilting 由 tilt action 运行时 classList.add 写入，模板中不可见：
     用 :global 豁免未用检测（匹配结果/特异性与 .tile.tilting 完全一致）。
     此前靠 chips 的动态 class 插值让编译器整体放弃检测，chips 删除后显式化 */
  .tile:global(.tilting) { will-change: transform; }
  .b-hero { grid-column: span 4; grid-row: span 2; display: flex; flex-direction: column; }
  .b-4 { grid-column: span 4; }
  .b-2 { grid-column: span 2; }
  .b-tall { grid-column: span 4; grid-row: span 2; min-height: 340px; }
  .b-ring { display: flex; align-items: center; gap: 14px; }

  /* 中部块：左趋势 + 右列三卡。align-items:stretch 使趋势卡高度 = 右列
     自然高（三卡 + 2×12 gap）；趋势最小高由 chart-body min-height:240 兜底 */
  .b-mid {
    /* 1 / -1 而非 span 12：≤1400 显式 grid 变 4 列时 span 12 会撑出
       8 条 implicit auto 轨道，把分布卡挤成细条 */
    grid-column: 1 / -1;
    display: grid;
    grid-template-columns: 2fr 1fr;
    gap: 12px;
    align-items: stretch;
  }
  .b-trend { min-width: 0; }
  .b-right { display: flex; flex-direction: column; gap: 12px; min-width: 0; }

  /* 遮挡修复（v0.2.1 ③）：图表卡为双层 tilt（tile + chart-card），悬停时
     内层 lift(-4px)+scale(1.015) 把标题推入 14px 圆角裁切区；padding 增至
     22px 后位移态标题仍在安全区。动画参数分毫不减 */
  .b-trend, .b-tall { padding: 22px; }

  /* Agent 状态卡：少勾选贴合内容；超 max-height 时行容器内滚，
     标题行（含齿轮）保持固定。弹层打开时临时解除圆角裁切，
     避免矮卡片把 200px 弹层剪掉 */
  .b-status {
    flex: 0 1 auto;
    min-height: 0;
    max-height: 240px;
    display: flex;
    flex-direction: column;
    /* clip 而非 hidden：视觉裁切等价，但 hidden 仍是可编程滚动容器——
       scrollIntoView/焦点滚动会把整卡内容横移且无 scrollbar 可复位
       （实测 scrollLeft=77 致行名字被裁）；clip 根本不可滚动。
       弹层打开时由 .picking 覆盖为 visible 解除裁切 */
    overflow: clip;
  }
  /* 弹层打开时除解除圆角裁切外还需抬升整卡层叠序：use:tilt 悬停变换使
     b-status 成为堆叠上下文，弹层 z-index:30 被关在卡内，低于 DOM 序更后
     的分布图卡（canvas 盖住弹层下半 → 点击落 canvas 触发外部点击关闭）。
     picking 期间整卡 z-index 抬到正层，弹层恢复全局悬浮 */
  .b-status.picking { overflow: visible; z-index: 40; }
  .b-label-right { display: inline-flex; align-items: center; gap: 6px; }
  .b-gear {
    display: inline-flex;
    align-items: center;
    justify-content: center;
    width: 18px;
    height: 18px;
    padding: 0;
    border: 1px solid var(--border);
    border-radius: 5px;
    background: transparent;
    color: var(--text-3);
    font-size: 10px;
    line-height: 1;
    cursor: pointer;
    transition: color .2s, border-color .2s;
  }
  .b-gear:hover { color: var(--primary); border-color: rgba(var(--primary-rgb), .5); }

  /* 每 agent 一行的竖排容器（v0.2.2 ③）：行样式在共享 AgentStatusRow 内，
     此处只负责排列与超高内滚；min-height:0 允许在 max-height 240 的卡内收缩 */
  .status-rows { display: flex; flex-direction: column; overflow-y: auto; min-height: 0; }
  .a-empty { font-size: 12px; color: var(--text-3); }

  .t-label {
    font-size: 10px;
    letter-spacing: 1px;
    color: var(--text-3);
    margin-bottom: 8px;
    display: flex;
    justify-content: space-between;
  }
  .t-hero { font-size: 38px; font-weight: 800; letter-spacing: -1px; line-height: 1.1; }
  .t-mid { font-size: 24px; font-weight: 700; letter-spacing: -.5px; }
  .t-sm { font-size: 18px; font-weight: 700; }
  .t-sub { font-size: 10.5px; color: var(--text-2); }
  .delta {
    font-size: 10px;
    margin-top: 7px;
    display: inline-flex;
    gap: 4px;
    align-items: center;
    padding: 2px 8px;
    border-radius: 99px;
    width: fit-content;
  }
  .delta.mini { padding: 1px 6px; font-size: 9px; }
  .delta.good { color: var(--green); background: rgba(var(--green-rgb, 16, 185, 129), .1); }
  .delta.bad { color: var(--red); background: rgba(var(--red-rgb), .1); }
  .delta span { color: var(--text-3); }
  .hero-spark { margin-top: auto; width: 100%; height: 56px; flex-shrink: 0; }

  .cache-ring { position: relative; width: 64px; height: 64px; flex-shrink: 0; }
  .cache-ring circle { transition: stroke-dashoffset 1.1s cubic-bezier(.4, 0, .2, 1); }
  .ring-val { position: absolute; inset: 0; display: flex; align-items: center; justify-content: center; font-size: 12.5px; font-weight: 700; }

  .feed-list { display: flex; flex-direction: column; gap: 5px; }
  .feed-item {
    display: flex;
    align-items: center;
    gap: 7px;
    font-size: 10px;
    padding: 5px 8px;
    border-radius: 7px;
    background: rgba(var(--border-rgb), .25);
    border: 1px solid transparent;
    transition: background .4s, border-color .4s;
  }
  .feed-item.fresh {
    background: rgba(var(--green-rgb, 16, 185, 129), .08);
    border-color: rgba(var(--green-rgb, 16, 185, 129), .35);
    animation: feed-in .45s cubic-bezier(.2, .8, .3, 1);
  }
  @keyframes feed-in { from { opacity: 0; transform: translateY(-9px); } }
  .feed-dot { width: 6px; height: 6px; border-radius: 50%; flex-shrink: 0; }
  .feed-agent { font-weight: 600; max-width: 70px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .feed-model { color: var(--text-3); flex: 1; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .feed-time { color: var(--text-3); font-size: 9px; }
  .feed-cost { color: var(--text-2); }

  /* 图表组件去卡片化，融入 bento tile */
  .bento :global(.chart-card) {
    background: transparent;
    border: 0;
    padding: 0;
    /* 遮挡真因修复（v0.2.2 ①）：真因在内层圆角——四个图表组件自身
       scoped 样式带 border-radius:12px，此前覆盖只重置 padding 未重置
       圆角；app.css 又给 .chart-card 加 overflow:hidden，位于 (0,0) 的
       标题左上笔画落入 12px 圆角裁切区被剪（v0.2.1 加外层 tile padding
       治错了层）。内层圆角归零后裁切区变回完整矩形，标题不再被剪；
       外观圆角由外层 tile 14px 负责，overflow:hidden 保留矩形裁切
       以约束 hover 光斑（::before）不外溢 */
    border-radius: 0;
    height: 100%;
    display: flex;
    flex-direction: column;
  }
  .bento :global(.chart-title) { font-size: 12px; margin-bottom: 8px; }
  /* contain:size 切断 echarts 内层 div 的 px 高度反馈回 grid 行内在尺寸：
     否则右列变矮时趋势卡被上一次 resize 的旧高度顶住（只涨不缩），
     高度等式失效。尺寸containment 后内在贡献=min-height 240 兜底，
     实际高度仍由 flex stretch + ResizeObserver resize 驱动。
     仅 size 不含 layout：layout 会产生堆叠上下文，把 echarts tooltip
     压到卡片光斑（::before z-index:1）之下 */
  .bento :global(.chart-body) { flex: 1; min-height: 240px; height: auto !important; contain: size; }

  @media (max-width: 1400px) {
    .bento { grid-template-columns: repeat(4, 1fr); }
    .b-hero { grid-column: span 4; grid-row: span 1; }
    .b-4 { grid-column: span 2; }
    .b-2 { grid-column: span 1; }
    /* 趋势全宽；右列三卡横排 wrap，等分剩余宽度 */
    .b-mid { grid-template-columns: 1fr; }
    .b-right { flex-direction: row; flex-wrap: wrap; }
    .b-right > .tile { flex: 1 1 200px; }
    .b-tall { grid-column: span 2; grid-row: span 1; }
  }
  @media (max-width: 760px) {
    .bento { grid-template-columns: 1fr 1fr; }
    .b-hero, .b-4, .b-tall { grid-column: span 2; }
    .b-2 { grid-column: span 1; }
    /* 回竖排；重置横排 flex 基准，避免 column 方向 basis 撑出固定高 */
    .b-right { flex-direction: column; }
    .b-right > .tile { flex: 0 1 auto; }
  }
  /* 光束为低幅度周边动效，应用户要求不做 reduced-motion 门禁 */
</style>