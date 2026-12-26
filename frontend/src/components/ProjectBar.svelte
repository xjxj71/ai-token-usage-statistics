<script lang="ts">
  import { onMount } from "svelte";
  import * as echarts from "echarts";
  import type { BreakdownItem } from "../types";
  import { escapeHtml } from "../utils/escape";
  import { chartPalette, type ChartPalette } from "../theme.svelte.ts";
  import { themeState } from "../theme.svelte.ts";
  import { uiState } from "../ui.svelte.ts";
  import { tilt } from "../motion";

  interface Props {
    breakdown: BreakdownItem[];
  }

  let { breakdown }: Props = $props();

  let chartEl: HTMLDivElement | undefined = $state();
  let chart: any = null;

  function formatTokens(n: number): string {
    if (n >= 1e8) return (n / 1e8).toFixed(1) + "亿";
    if (n >= 1e4) return (n / 1e4).toFixed(1) + "万";
    return n.toLocaleString();
  }

  /** 长项目名保留首尾（尾段最能区分），避免「ai-token-usage-sta…」看不出是哪个项目；
   *  首尾都尽量在分隔符处断开，不把一个词切成两半 */
  function truncate(name: string, max = 24): string {
    if (name.length <= max) return name;
    const cut = (s: string, from: number): number => {
      for (let i = from; i > 2; i--) if ("-_./ ".includes(s[i])) return i;
      return from;
    };
    let head = cut(name, Math.floor(max * 0.4));
    let tailStart = name.length - (max - 1 - head);
    for (let i = tailStart; i < name.length - 3; i++) if ("-_./ ".includes(name[i])) { tailStart = i + 1; break; }
    // 两侧都收得太多时回退为固定比例，保证至少保留一半字符
    if (head + (name.length - tailStart) < max * 0.6) {
      head = Math.floor((max - 1) / 2);
      tailStart = name.length - (max - 1 - head);
    }
    return name.slice(0, head) + "…" + name.slice(tailStart);
  }

  /** 条目少时压缩图高，避免单根柱子显得空旷；containLabel 会自动容纳较长的类目标签 */
  function getChartHeight(): string {
    const rows = [...new Set((breakdown ?? []).map((d) => d.project || "未知"))].length;
    return `${Math.max(240, rows * 48 + 60)}px`;
  }

  function buildOption(data: BreakdownItem[], P: ChartPalette) {
    const sorted = [...data].sort((a, b) => {
      const totalA = a.input_tokens + a.output_tokens + a.cache_read_tokens + a.cache_write_tokens;
      const totalB = b.input_tokens + b.output_tokens + b.cache_read_tokens + b.cache_write_tokens;
      return totalB - totalA;
    });

    const projectNames = sorted.map((d) => d.project || "未知");
    const totals = sorted.map((d) => d.input_tokens + d.output_tokens + d.cache_read_tokens + d.cache_write_tokens);
    // Y 轴与柱数据都反转为升序（最大在顶部）；tooltip 的 dataIndex 指向
    // 升序类目，必须用同序的全名数组取名，否则名字和数值张冠李戴
    const axisNames = [...projectNames].reverse();

    return {
      backgroundColor: "transparent",
      animationDuration: 900,
      animationEasing: "cubicOut",
      animationDurationUpdate: 700,
      animationEasingUpdate: "cubicInOut",
      tooltip: {
        trigger: "axis",
        backgroundColor: P.tooltipBg,
        borderColor: P.tooltipBorder,
        textStyle: { color: P.tooltipText, fontSize: 12 },
        axisPointer: { type: "shadow" },
        formatter: (params: any[]) => {
          const fullName = axisNames[params[0].dataIndex] || params[0].axisValue;
          return `<b>${escapeHtml(fullName)}</b><br/>合计: <b>${formatTokens(params[0].value)}</b>`;
        },
      },
      grid: { left: "4%", right: "12%", bottom: "4%", top: "4%", containLabel: true },
      xAxis: {
        type: "value",
        splitNumber: 4,
        splitLine: { lineStyle: { color: P.split } },
        axisLabel: {
          color: P.text3,
          fontSize: 11,
          hideOverlap: true,
          formatter: (v: number) => {
            if (v >= 1e4) return (v / 1e4) + "万";
            return String(v);
          },
        },
      },
      yAxis: {
        type: "category",
        data: axisNames.map((n) => truncate(n)),
        axisLine: { show: false },
        axisTick: { show: false },
        axisLabel: { color: P.text2, fontSize: 12 },
      },
      series: [
        {
          type: "bar",
          data: totals.reverse(),
          barWidth: "50%",
          barMaxWidth: 28,
          itemStyle: {
            borderRadius: [0, 6, 6, 0],
            color: {
              type: "linear" as const,
              x: 0, y: 0, x2: 1, y2: 0,
              colorStops: [
                { offset: 0, color: P.projectFrom },
                { offset: 1, color: P.projectTo },
              ],
            },
          },
          label: {
            show: true,
            position: "right",
            color: P.text2,
            fontSize: 11,
            formatter: (p: any) => formatTokens(p.value),
          },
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
    // SSE 每次刷新都换新数组引用；内容相同时跳过重建，避免无谓的
    // notMerge 全量重绘 + 900ms 入场动画重放，也省掉一次 chartPalette()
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
  <h3 class="chart-title">项目消耗分布</h3>
  {#if !breakdown?.length}
    <div class="empty-hint">当前范围内没有带项目信息的记录（需要 Agent 在本地记录工作目录，如 claude-code / codex / zcode / cursor / qwen-code 等）</div>
  {/if}
  <div bind:this={chartEl} class="chart-body" style="height:{getChartHeight()}"></div>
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
  .empty-hint {
    font-size: 12px;
    color: var(--text-3);
    margin-bottom: 8px;
  }
</style>
