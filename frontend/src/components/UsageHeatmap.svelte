<script lang="ts">
  import { onMount } from "svelte";
  import * as echarts from "echarts";
  import { fetchWithTimeout } from "../api/client";
  import { chartPalette, themeState, type ChartPalette } from "../theme.svelte.ts";
  import { uiState } from "../ui.svelte.ts";
  import { tilt } from "../motion";

  interface DayCell {
    date: string;
    tokens: number;
    calls: number;
    cost_usd: number;
  }

  interface HeatmapResponse {
    from: string;
    to: string;
    timezone: string;
    days: DayCell[];
    /** [星期 0=周一 … 6=周日][小时 0–23] → token 数 */
    hours: number[][];
    summary: {
      total_tokens: number;
      active_days: number;
      avg_per_active_day: number;
      peak_date: string | null;
      peak_date_tokens: number;
      peak_weekday: number | null;
      peak_hour: number | null;
    };
  }

  const WINDOWS = [30, 90, 180, 365];
  // 行标签：下标 0 = 周一 … 6 = 周日（与后端 hours 矩阵一致）
  const WEEKDAYS = ["周一", "周二", "周三", "周四", "周五", "周六", "周日"];

  let mode = $state<"day" | "hour">("day");
  let windowDays = $state(90);
  let data = $state<HeatmapResponse | null>(null);
  let loading = $state(true);
  let error = $state("");

  let chartEl: HTMLDivElement | undefined = $state();
  let chart: any = null;
  let lastKey = "";

  function fmt(n: number): string {
    if (n >= 1e8) return (n / 1e8).toFixed(2) + " 亿";
    if (n >= 1e4) return (n / 1e4).toFixed(1) + " 万";
    return n.toLocaleString();
  }

  /** 2026-12-16 → 12 月 16 日 */
  function fmtDate(iso: string): string {
    const [, m, d] = iso.split("-");
    return `${Number(m)} 月 ${Number(d)} 日`;
  }

  function cssVar(name: string): string {
    return getComputedStyle(document.documentElement).getPropertyValue(name).trim();
  }

  /**
   * 按天矩阵：列 = 周（周一起始），行 = 星期。与「星期 × 小时」同一套坐标系，
   * 30 天到 365 天都保持 7 行高，不会像日历组件那样随周数变高。
   */
  function buildDayOption(d: HeatmapResponse, P: ChartPalette) {
    const MS_DAY = 86400_000;
    const start = new Date(d.from + "T00:00:00");
    // 对齐到 from 之前的周一（getDay: 0 = 周日）
    const shift = (start.getDay() + 6) % 7;
    const origin = new Date(start.getTime() - shift * MS_DAY);
    const last = new Date(d.to + "T00:00:00");
    const weeks = Math.ceil((last.getTime() - origin.getTime()) / MS_DAY / 7) + 1;

    const cells: [number, number, number][] = [];
    const monthAt: Record<number, string> = {};
    for (let w = 0; w < weeks; w++) {
      const monday = new Date(origin.getTime() + w * 7 * MS_DAY);
      // 该周的周一或之前的日期落在新月份时打一个月份标签
      if (w === 0 || monday.getDate() <= 7) monthAt[w] = `${monday.getMonth() + 1}月`;
    }
    let max = 1;
    for (const x of d.days) {
      const day = new Date(x.date + "T00:00:00");
      const idx = Math.round((day.getTime() - origin.getTime()) / MS_DAY);
      if (idx < 0) continue;
      const w = Math.floor(idx / 7);
      const wd = idx % 7; // 0 = 周一
      if (w >= weeks) continue;
      cells.push([w, wd, x.tokens]);
      if (x.tokens > max) max = x.tokens;
    }
    const faint = `rgba(${cssVar("--primary-rgb")}, .06)`;
    const dateOf = (w: number, wd: number) => {
      const dt = new Date(origin.getTime() + (w * 7 + wd) * MS_DAY);
      return `${dt.getFullYear()}-${String(dt.getMonth() + 1).padStart(2, "0")}-${String(dt.getDate()).padStart(2, "0")}`;
    };
    return {
      backgroundColor: "transparent",
      animationDuration: 700,
      animationEasing: "cubicOut",
      tooltip: {
        trigger: "item",
        backgroundColor: P.tooltipBg,
        borderColor: P.tooltipBorder,
        textStyle: { color: P.tooltipText, fontSize: 12 },
        formatter: (p: any) =>
          `${p.marker} ${dateOf(p.data[0], p.data[1])}（${WEEKDAYS[p.data[1]]}）<br/>Token: <b>${fmt(p.data[2])}</b>`,
      },
      grid: { left: 44, right: 10, top: 22, bottom: 36 },
      xAxis: {
        type: "category",
        data: Array.from({ length: weeks }, (_, i) => i),
        splitArea: { show: false },
        axisLine: { show: false },
        axisTick: { show: false },
        axisLabel: {
          color: P.text3,
          fontSize: 10,
          interval: 0,
          formatter: (w: number) => monthAt[w] ?? "",
        },
      },
      yAxis: {
        type: "category",
        data: WEEKDAYS,
        splitArea: { show: false },
        axisLine: { show: false },
        axisTick: { show: false },
        axisLabel: { color: P.text2, fontSize: 11 },
        inverse: true, // 周一在上
      },
      visualMap: {
        min: 0,
        max,
        orient: "horizontal",
        left: "center",
        bottom: -8,
        itemWidth: 10,
        itemHeight: 10,
        text: ["多", "少"],
        textStyle: { color: P.text3, fontSize: 10 },
        inRange: { color: [faint, P.barFrom, P.barTo] },
      },
      series: [
        {
          type: "heatmap",
          data: cells,
          itemStyle: { borderColor: P.card, borderWidth: 2, borderRadius: 3 },
          emphasis: { itemStyle: { shadowBlur: 6, shadowColor: "rgba(0,0,0,.25)" } },
        },
      ],
    };
  }

  function buildHourOption(d: HeatmapResponse, P: ChartPalette) {
    const cells: [number, number, number][] = [];
    let max = 1;
    d.hours.forEach((row, wd) =>
      row.forEach((value, hr) => {
        cells.push([hr, wd, value]);
        if (value > max) max = value;
      }),
    );
    const faint = `rgba(${cssVar("--primary-rgb")}, .06)`;
    return {
      backgroundColor: "transparent",
      animationDuration: 700,
      animationEasing: "cubicOut",
      tooltip: {
        trigger: "item",
        backgroundColor: P.tooltipBg,
        borderColor: P.tooltipBorder,
        textStyle: { color: P.tooltipText, fontSize: 12 },
        formatter: (p: any) =>
          `${WEEKDAYS[p.data[1]]} ${String(p.data[0]).padStart(2, "0")}:00–${String(p.data[0] + 1).padStart(2, "0")}:00<br/>${p.marker} Token: <b>${fmt(p.data[2])}</b>`,
      },
      grid: { left: 44, right: 10, top: 10, bottom: 36 },
      xAxis: {
        type: "category",
        data: Array.from({ length: 24 }, (_, i) => i),
        splitArea: { show: false },
        axisLine: { show: false },
        axisTick: { show: false },
        axisLabel: { color: P.text3, fontSize: 10, interval: 2, formatter: (h: number) => `${h}` },
      },
      yAxis: {
        type: "category",
        data: WEEKDAYS,
        splitArea: { show: false },
        axisLine: { show: false },
        axisTick: { show: false },
        axisLabel: { color: P.text2, fontSize: 11 },
        inverse: true, // 周一在上
      },
      visualMap: {
        min: 0,
        max,
        orient: "horizontal",
        left: "center",
        bottom: -8,
        itemWidth: 10,
        itemHeight: 10,
        text: ["多", "少"],
        textStyle: { color: P.text3, fontSize: 10 },
        inRange: { color: [faint, P.barFrom, P.barTo] },
      },
      series: [
        {
          type: "heatmap",
          data: cells,
          itemStyle: { borderColor: P.card, borderWidth: 2, borderRadius: 3 },
          emphasis: { itemStyle: { shadowBlur: 6, shadowColor: "rgba(0,0,0,.25)" } },
        },
      ],
    };
  }

  $effect(() => {
    if (!chartEl) return;
    void uiState.view; // keep-alive：趋势页显示时补初始化
    if (chartEl.clientWidth === 0) return;
    if (!data) return;
    if (!chart) {
      chart = echarts.init(chartEl);
      lastKey = "";
    }
    const key = `${mode}|${data.from}|${data.to}|${themeState.current}`;
    if (key !== lastKey) {
      const P = chartPalette();
      chart.setOption(mode === "day" ? buildDayOption(data, P) : buildHourOption(data, P), true);
      lastKey = key;
    } else {
      chart.resize();
    }
  });

  async function load() {
    loading = true;
    error = "";
    try {
      const res = await fetchWithTimeout(`/api/heatmap?days=${windowDays}`);
      if (!res.ok) throw new Error(`热力图请求失败: ${res.status}`);
      data = (await res.json()) as HeatmapResponse;
    } catch (e: any) {
      error = e.message || "热力图加载失败";
    } finally {
      loading = false;
    }
  }

  $effect(() => {
    // 回看窗口变化即重新拉取
    void windowDays;
    void load();
  });

  onMount(() => {
    const ro = new ResizeObserver(() => chart?.resize());
    if (chartEl) ro.observe(chartEl);
    // 长期视图不需要跟随每次 SSE 刷新，5 分钟一轮足够
    const tick = setInterval(load, 5 * 60_000);
    return () => {
      ro.disconnect();
      clearInterval(tick);
      chart?.dispose();
    };
  });

  const s = $derived(data?.summary);
  const hasData = $derived((data?.summary.total_tokens ?? 0) > 0);
</script>

<div class="chart-card" use:tilt={{ max: 1.5 }}>
  <div class="head">
    <div>
      <h3 class="chart-title">用量热力图</h3>
      <span class="sub">近 {windowDays} 天 · 按上海时间 · 不受上方筛选影响</span>
    </div>
    <div class="controls">
      <div class="tab-group">
        <button class="tab-btn" class:active={mode === "day"} onclick={() => (mode = "day")}>按天</button>
        <button class="tab-btn" class:active={mode === "hour"} onclick={() => (mode = "hour")}>星期 × 小时</button>
      </div>
      <div class="tab-group">
        {#each WINDOWS as w (w)}
          <button class="tab-btn" class:active={windowDays === w} onclick={() => (windowDays = w)}>{w}天</button>
        {/each}
      </div>
    </div>
  </div>

  {#if loading && !data}
    <div class="state">加载中…</div>
  {:else if error}
    <div class="state err">{error}</div>
  {:else if !hasData}
    <div class="state">近 {windowDays} 天没有用量记录</div>
  {:else}
    {#if s}
      <div class="facts">
        <span class="fact"><b>{s.active_days}</b> 个活跃日</span>
        <span class="fact">活跃日平均 <b>{fmt(s.avg_per_active_day)}</b></span>
        {#if s.peak_date}<span class="fact">单日峰值 <b>{fmt(s.peak_date_tokens)}</b>（{fmtDate(s.peak_date)}）</span>{/if}
        {#if s.peak_weekday !== null && s.peak_hour !== null}
          <span class="fact">最活跃时段 <b>{WEEKDAYS[s.peak_weekday]} {s.peak_hour}:00</b></span>
        {/if}
      </div>
    {/if}
    <div bind:this={chartEl} class="chart-body" style="height:{mode === 'day' ? 220 : 250}px"></div>
  {/if}
</div>

<style>
  .chart-card {
    background: var(--card);
    border: 1px solid var(--border);
    border-radius: 12px;
    padding: 20px;
  }
  .head {
    display: flex;
    align-items: flex-start;
    justify-content: space-between;
    gap: 12px;
    flex-wrap: wrap;
    margin-bottom: 12px;
  }
  .chart-title {
    font-size: 14px;
    font-weight: 600;
    margin-bottom: 3px;
  }
  .sub { font-size: 11px; color: var(--text-3); }
  .controls { display: flex; gap: 8px; flex-wrap: wrap; }
  .tab-group {
    display: flex;
    gap: 2px;
    background: rgba(var(--border-rgb), 0.3);
    border-radius: 8px;
    padding: 2px;
  }
  .tab-btn {
    padding: 5px 12px;
    font-size: 12px;
    color: var(--text-3);
    background: transparent;
    border: none;
    border-radius: 6px;
    cursor: pointer;
    transition: all 0.2s;
    white-space: nowrap;
  }
  .tab-btn:hover { color: var(--text); background: rgba(var(--primary-rgb), 0.1); }
  .tab-btn.active { color: var(--on-primary); background: var(--primary); font-weight: 500; }
  .facts {
    display: flex;
    flex-wrap: wrap;
    gap: 6px 18px;
    font-size: 11.5px;
    color: var(--text-3);
    margin-bottom: 10px;
  }
  .fact b { color: var(--text); font-weight: 600; }
  .chart-body { width: 100%; }
  .state { padding: 40px 0; text-align: center; font-size: 12px; color: var(--text-3); }
  .state.err { color: var(--red); }
</style>
