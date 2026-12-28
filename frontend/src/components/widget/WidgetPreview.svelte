<script lang="ts">
  import type { SummaryResponse } from "../../types";
  import type { AgentStatusItem } from "../../api/client";
  import { formatNumber } from "../../motion";
  import AgentStatusRow from "./AgentStatusRow.svelte";

  let {
    selectedCards,
    summary,
    cacheRatio,
    rate,
    statuses,
    now,
    onExpand,
  }: {
    selectedCards: string[];
    summary: SummaryResponse | null;
    cacheRatio: number | null;
    rate: number;
    statuses: AgentStatusItem[];
    now: number;
    onExpand: () => void;
  } = $props();

  const numericCards = $derived.by(() => {
    const defs = [
      {
        id: "today_tokens",
        label: "今日 Token",
        value: summary ? formatNumber(summary.total_tokens) : "—",
      },
      {
        id: "today_cost",
        label: "今日费用",
        value: summary ? `¥ ${(summary.cost_usd * rate).toFixed(2)}` : "—",
      },
      {
        id: "cache_ratio",
        label: "缓存命中率",
        value: cacheRatio === null ? "—" : `${(cacheRatio * 100).toFixed(1)}%`,
      },
      {
        id: "request_count",
        label: "请求次数",
        value: summary ? formatNumber(summary.call_count) : "—",
      },
    ];
    const picked = defs.filter((d) => selectedCards.includes(d.id));
    return picked.length ? picked : defs.slice(0, 2);
  });

  const topStatuses = $derived(statuses.slice(0, 3));
  const moreCount = $derived(Math.max(0, statuses.length - topStatuses.length));
</script>

<!-- 展开按钮自己阻止 mousedown 触发 easy_drag；整张速览卡由父层处理点击与拖拽区分 -->
<div class="preview">
  <div class="p-cards">
    {#each numericCards as c (c.id)}
      <div class="p-card">
        <div class="p-label">{c.label}</div>
        <div class="p-value">{c.value}</div>
      </div>
    {/each}
  </div>

  <div class="p-status">
    <div class="p-title">Agent 状态</div>
    {#each topStatuses as s (s.agent)}
      <AgentStatusRow status={s} {now} />
    {:else}
      <div class="p-empty">暂无 Agent 状态</div>
    {/each}
    {#if moreCount > 0}
      <div class="p-more">还有 {moreCount} 个 Agent</div>
    {/if}
  </div>

  <div class="p-foot">
    <span class="p-hint">悬停速览 · 点击展开完整面板</span>
    <button
      class="p-expand"
      onmousedown={(e) => e.stopPropagation()}
      onclick={(e) => {
        e.stopPropagation();
        onExpand();
      }}
    >展开详情 ›</button>
  </div>
</div>

<style>
  .preview {
    width: 100%;
    box-sizing: border-box;
    padding: 10px;
    display: flex;
    flex-direction: column;
    gap: 7px;
    background: var(--bg);
    color: var(--text);
    font-size: 12px;
    user-select: none;
  }
  .p-cards {
    display: grid;
    grid-template-columns: 1fr 1fr;
    gap: 6px;
  }
  .p-card {
    background: var(--card);
    border: 1px solid var(--border);
    border-radius: 9px;
    padding: 7px 8px;
    min-width: 0;
  }
  .p-label {
    font-size: 10px;
    color: var(--text-2);
    white-space: nowrap;
  }
  .p-value {
    font-size: 15px;
    font-weight: 700;
    color: var(--text);
    font-variant-numeric: tabular-nums;
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
  }
  .p-status {
    background: var(--card);
    border: 1px solid var(--border);
    border-radius: 9px;
    padding: 7px 9px;
  }
  .p-title {
    font-size: 10px;
    color: var(--text-3);
    letter-spacing: 0.05em;
    margin-bottom: 3px;
  }
  .p-empty,
  .p-more {
    font-size: 11px;
    color: var(--text-3);
    padding: 2px 0;
  }
  .p-foot {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 6px;
    padding-top: 1px;
  }
  .p-hint {
    font-size: 10px;
    color: var(--text-3);
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
  }
  .p-expand {
    flex: none;
    border: 1px solid rgba(var(--primary-rgb), 0.45);
    background: rgba(var(--primary-rgb), 0.12);
    color: var(--primary);
    border-radius: 7px;
    padding: 3px 8px;
    font-size: 11px;
    font-weight: 600;
    cursor: pointer;
  }
  .p-expand:hover {
    background: rgba(var(--primary-rgb), 0.2);
  }
</style>
