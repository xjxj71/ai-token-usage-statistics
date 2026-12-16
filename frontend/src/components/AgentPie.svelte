<script lang="ts">
  import { onMount } from "svelte";
  import * as echarts from "echarts";
  import type { BreakdownItem } from "../types";
  import { escapeHtml } from "../utils/escape";
  import { chartPalette, agentColor, type ChartPalette } from "../theme.svelte.ts";
  import { themeState } from "../theme.svelte.ts";
  import { uiState } from "../ui.svelte.ts";
  import { tilt } from "../motion";

  interface Props {
    breakdown: BreakdownItem[];
    /** 窄容器：隐藏外置标签（下方图例已足够），避免截断 */
    compact?: boolean;
  }

  let { breakdown, compact = false }: Props = $props();

  let chartEl: HTMLDivElement | undefined = $state();
  let chart: any = null;

  function fmt(n: number): string {
    if (n >= 1e8) return (n / 1e8).toFixed(2) + " 亿";
    if (n >= 1e4) return (n / 1e4).toFixed(1) + " 万";
    return n.toLocaleString();
  }

  function buildOption(data: BreakdownItem[], P: ChartPalette) {
    const pieData = data.map((d, i) => ({
      name: d.agent || "未知",
      value: d.input_tokens + d.output_tokens + d.cache_read_tokens + d.cache_write_tokens,
      itemStyle: { color: agentColor(d.agent || "") || P.series[i % P.series.length] },
    }));
    // 只有一个数据源时：整环 100%，外置标签与图例重复同一名字——改为环心信息块
    const single = data.length === 1;

    return {
      backgroundColor: "transparent",
      animationDuration: 900,
      animationEasing: "cubicOut",
      animationDurationUpdate: 700,
      animationEasingUpdate: "cubicInOut",
      tooltip: {
        trigger: "item",
        backgroundColor: P.tooltipBg,
        borderColor: P.tooltipBorder,
        textStyle: { color: P.tooltipText, fontSize: 12 },
        formatter: (params: any) => {
          const val = params.value as number;
          return `<b>${escapeHtml(params.name)}</b><br/>`
            + `总 Token: <b>${fmt(val)}</b><br/>`
            + `占比: <b>${params.percent}%</b>`;
        },
      },
      legend: {
        show: !single,
        orient: "horizontal",
        bottom: 0,
        textStyle: { color: P.text2, fontSize: 11 },
      },
      series: [
        {
          name: "Agent Token 总消耗",
          type: "pie",
          radius: ["45%", "72%"],
          center: single ? ["50%", "50%"] : ["50%", "45%"],
          avoidLabelOverlap: true,
          itemStyle: {
            borderRadius: 6,
            borderColor: P.card,
            borderWidth: 2,
          },
          label: {
            show: !compact && !single,
            color: P.text2,
            fontSize: 11,
            formatter: (params: any) => {
              return `${params.name}\n${fmt(params.value)} (${params.percent}%)`;
            },
          },
          emphasis: {
            label: { show: true, fontSize: 14, fontWeight: "bold" },
          },
          data: pieData,
          color: P.series,
        },
      ],
    };
  }

  let lastDataKey = "";
  let lastTheme = "";
  $effect(() => {
    if (!chartEl) return;
    void uiState.view; // keep-alive：视图显示时补初始化/重绘
    if (chartEl.clientWidth === 0) return; // 隐藏视图不初始化
    if (!chart) {
      chart = echarts.init(chartEl);
      lastDataKey = "";
    }
    if (!breakdown?.length) {
      chart.clear();
      lastDataKey = "";
      return;
    }
    // 内容相同的 SSE 刷新跳过重建（避免 notMerge 全量重绘 + 动画重放）
    const dataKey = JSON.stringify(breakdown);
    if (dataKey !== lastDataKey || lastTheme !== themeState.current) {
      chart.setOption(buildOption(breakdown, chartPalette()), true);
      lastDataKey = dataKey;
      lastTheme = themeState.current;
    } else {
      chart.resize();
    }
  });

  onMount(() => {
    const handleResize = () => chart?.resize();
    window.addEventListener("resize", handleResize);
    // 侧栏折叠/容器尺寸变化时自适应（window resize 不触发的场景）
    const ro = new ResizeObserver(() => chart?.resize());
    if (chartEl) ro.observe(chartEl);
    return () => {
      window.removeEventListener("resize", handleResize);
      ro.disconnect();
      chart?.dispose();
    };
  });
</script>

<div class="chart-card" use:tilt={{ max: 1.5 }}>
  <h3 class="chart-title">Agent 占比（环形图）</h3>
  <div class="pie-wrap">
    <div bind:this={chartEl} class="chart-body" style="height:320px;"></div>
    {#if breakdown.length === 1}
      {@const only = breakdown[0]}
      {@const total = only.input_tokens + only.output_tokens + only.cache_read_tokens + only.cache_write_tokens}
      <div class="pie-center">
        <span class="pc-name" style="color:{agentColor(only.agent)}">{only.agent}</span>
        <span class="pc-val">{fmt(total)}</span>
        <span class="pc-sub">唯一数据源 · 100%</span>
      </div>
    {/if}
  </div>
</div>

<style>
  .chart-card {
    background: var(--card);
    border: 1px solid var(--border);
    border-radius: 12px;
    padding: 20px;
  }
  .chart-title {
    font-size: 14px;
    font-weight: 600;
    margin-bottom: 12px;
  }
  .chart-body {
    width: 100%;
  }
  /* 环心信息块的定位参照：始终等于图表区域（不含标题） */
  .pie-wrap {
    position: relative;
    flex: 1;
    min-height: 0;
    display: flex;
    flex-direction: column;
  }
  .pie-center {
    position: absolute;
    left: 50%;
    top: 50%;
    transform: translate(-50%, -50%);
    display: flex;
    flex-direction: column;
    align-items: center;
    gap: 2px;
    pointer-events: none;
    white-space: nowrap;
    animation: pie-center-in .7s .45s cubic-bezier(.2, .7, .3, 1) backwards;
  }
  @keyframes pie-center-in { from { opacity: 0; transform: translate(-50%, calc(-50% + 6px)); } }
  .pc-name { font-size: 12px; font-weight: 600; }
  .pc-val { font-size: 20px; font-weight: 700; letter-spacing: -.3px; color: var(--text); }
  .pc-sub { font-size: 10px; color: var(--text-3); }
</style>
