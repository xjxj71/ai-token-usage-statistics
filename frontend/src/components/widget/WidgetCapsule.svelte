<script lang="ts">
  import type { QuotaSnapshot, SummaryResponse } from "../../types";
  import type { AgentStatusItem } from "../../api/client";
  import { formatNumber } from "../../motion";

  let {
    edge,
    cards,
    summary,
    cacheRatio,
    quotaItems,
    statuses,
    rate,
    connected,
  }: {
    edge: "left" | "right" | "top";
    cards: string[];
    summary: SummaryResponse | null;
    cacheRatio: number | null;
    quotaItems: QuotaSnapshot[];
    statuses: AgentStatusItem[];
    rate: number;
    connected: boolean;
  } = $props();

  const quotaPct = (q: QuotaSnapshot) =>
    Math.max(0, Math.min(100, Math.round((1 - (q.main_window?.ratio ?? 0)) * 100)));

  const runningCount = $derived(statuses.filter((s) => s.state === "running").length);
  const hasCompleted = $derived(statuses.some((s) => s.state === "completed"));
  const stateClass = $derived(runningCount > 0 ? "running" : hasCompleted ? "completed" : "idle");
  const primary = $derived(summary ? formatNumber(summary.total_tokens) : "—");

  // 次指标优先级（已确认）：今日费用 > 套餐最低余量 > 缓存命中率
  const secondary = $derived.by((): { text: string; label: string } => {
    const has = (id: string) => cards.includes(id);
    if (has("today_cost") && summary) {
      return { text: `¥${(summary.cost_usd * rate).toFixed(2)}`, label: "今日费用" };
    }
    if (has("quota_summary")) {
      const pcts = quotaItems
        .filter((q) => q.source !== "error" && q.main_window)
        .map(quotaPct);
      if (pcts.length) return { text: `${Math.min(...pcts)}%`, label: "套餐最低余量" };
    }
    if (has("cache_ratio") && cacheRatio !== null) {
      return { text: `${(cacheRatio * 100).toFixed(1)}%`, label: "缓存命中率" };
    }
    return { text: "—", label: "次指标" };
  });
</script>

<div class="capsule" class:top={edge === "top"} data-state={stateClass}>
  <div class="c-circle c-status" title={`运行中 ${runningCount} 个 Agent`}>
    <span class="dot"></span>
    <span class="count">{runningCount}</span>
    {#if !connected}<span class="c-off" title="连接断开">!</span>{/if}
  </div>
  <div class="c-circle c-token" title="今日 Token">
    <span class="c-value" class:tight={primary.length > 5}>{primary}</span>
  </div>
  <div class="c-circle c-sub" title={secondary.label}>
    <span class="c-sub-value" class:tight={secondary.text.length > 5}>{secondary.text}</span>
  </div>
</div>

<style>
  .capsule {
    width: 52px;
    height: 160px;
    box-sizing: border-box;
    padding: 4px 2px;
    display: flex;
    flex-direction: column;
    align-items: center;
    justify-content: space-evenly;
    background: var(--bg);
    color: var(--text);
    user-select: none;
    overflow: hidden;
  }
  .capsule.top {
    width: 168px;
    height: 44px;
    padding: 4px 2px;
    flex-direction: row;
    justify-content: space-evenly;
  }
  .c-circle {
    flex: none;
    box-sizing: border-box;
    width: 42px;
    height: 42px;
    border-radius: 50%;
    background: var(--card);
    border: 1px solid var(--border);
    display: flex;
    align-items: center;
    justify-content: center;
    overflow: hidden;
    position: relative;
  }
  .capsule.top .c-circle {
    width: 34px;
    height: 34px;
  }
  .c-status {
    gap: 3px;
  }
  .dot {
    width: 6px;
    height: 6px;
    border-radius: 50%;
    flex: none;
    background: var(--text-3);
    opacity: 0.6;
  }
  .capsule[data-state="running"] .dot {
    background: var(--green);
    opacity: 1;
    box-shadow: 0 0 6px rgba(var(--green-rgb), 0.65);
  }
  .capsule[data-state="completed"] .dot {
    background: var(--blue);
    opacity: 1;
  }
  .count {
    font-size: 10px;
    font-weight: 700;
    line-height: 1;
    color: var(--text-2);
    font-variant-numeric: tabular-nums;
  }
  .capsule.top .dot {
    width: 5px;
    height: 5px;
  }
  .capsule.top .count {
    font-size: 9px;
  }
  .c-value,
  .c-sub-value {
    white-space: nowrap;
    font-variant-numeric: tabular-nums;
    line-height: 1;
    max-width: 100%;
    overflow: hidden;
    text-overflow: ellipsis;
  }
  .c-value {
    font-size: 10px;
    font-weight: 800;
    letter-spacing: -0.03em;
    color: var(--text);
    padding: 0 2px;
  }
  .c-sub-value {
    font-size: 9px;
    font-weight: 600;
    color: var(--text-2);
    padding: 0 2px;
  }
  .c-value.tight {
    font-size: 8.5px;
  }
  .c-sub-value.tight {
    font-size: 8px;
  }
  .capsule.top .c-value {
    font-size: 9px;
  }
  .capsule.top .c-sub-value {
    font-size: 8px;
  }
  .capsule.top .c-value.tight {
    font-size: 7.5px;
  }
  .capsule.top .c-sub-value.tight {
    font-size: 7.5px;
  }
  .c-off {
    position: absolute;
    right: 0;
    top: 0;
    width: 10px;
    height: 10px;
    border-radius: 50%;
    background: var(--red);
    color: var(--on-primary);
    font-size: 7px;
    font-weight: 800;
    line-height: 10px;
    text-align: center;
  }
</style>
