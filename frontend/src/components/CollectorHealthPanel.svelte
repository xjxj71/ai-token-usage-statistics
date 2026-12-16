<script lang="ts">
  import type { CollectorHealthItem, CollectorHealthResponse, CollectorStatus } from "../api/client";
  import { agentColor } from "../theme.svelte.ts";

  interface Props {
    health: CollectorHealthResponse | null;
  }

  let { health }: Props = $props();

  const STATUS_META: Record<CollectorStatus, { label: string; cls: string }> = {
    ok: { label: "正常", cls: "ok" },
    idle: { label: "空闲", cls: "idle" },
    error: { label: "异常", cls: "error" },
    pending: { label: "等待", cls: "pending" },
  };
  const RANK: Record<CollectorStatus, number> = { error: 0, pending: 1, idle: 2, ok: 3 };

  // 异常的排在最前，其余保持注册顺序（sort 是稳定的）
  const items = $derived([...(health?.items ?? [])].sort((a, b) => RANK[a.status] - RANK[b.status]));
  const summary = $derived(health?.summary);
  const errorCount = $derived(summary?.error ?? 0);

  let expanded = $state(true);

  /** 「3 秒前 / 5 分钟前 / 2 小时前 / 4 天前」 */
  function rel(iso: string | null): string {
    if (!iso) return "—";
    const t = new Date(iso).getTime();
    if (Number.isNaN(t)) return iso;
    const s = Math.max(0, (Date.now() - t) / 1000);
    if (s < 60) return `${Math.round(s)} 秒前`;
    if (s < 3600) return `${Math.round(s / 60)} 分钟前`;
    if (s < 86400) return `${Math.round(s / 3600)} 小时前`;
    return `${Math.round(s / 86400)} 天前`;
  }

  const fmtInt = (n: number) => n.toLocaleString("zh-CN");
</script>

<div class="health-card">
  <button class="health-head" aria-expanded={expanded} onclick={() => (expanded = !expanded)}>
    <span class="health-icon" class:bad={errorCount > 0 || !!health?.cycle_stalled}>
      <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M3 12h4l3-8 4 16 3-8h4"/></svg>
    </span>
    <span class="health-title">数据源状态</span>
    {#if summary}
      <span class="health-chips">
        {#if errorCount}<span class="chip error">{errorCount} 异常</span>{/if}
        {#if summary.pending}<span class="chip pending">{summary.pending} 等待</span>{/if}
        <span class="chip ok">{summary.ok} 正常</span>
        <span class="chip idle">{summary.idle} 空闲</span>
      </span>
    {/if}
    <svg class="health-caret" class:open={expanded} width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M6 9l6 6 6-6"/></svg>
  </button>

  {#if expanded}
    <div class="health-loop" class:bad={!health?.polling_active || !!health?.cycle_stalled}>
      {#if !health}
        加载中…
      {:else if !health.polling_active}
        采集循环未运行——不会从任何 Agent 读取新数据
      {:else if health.cycle_stalled}
        采集循环已停滞：上一轮完成于 {rel(health.last_cycle_at)}（正常应每 {health.poll_interval_seconds} 秒一轮）
      {:else}
        采集循环运行中 · 每 {health.poll_interval_seconds} 秒一轮 · 上一轮 {rel(health.last_cycle_at)}
      {/if}
    </div>

    <div class="health-grid">
      {#each items as it (it.agent)}
        {@const meta = STATUS_META[it.status]}
        <div class="ds-row" class:error={it.status === "error"} title={it.last_error ?? ""}>
          <span class="ds-dot {meta.cls}"></span>
          <span class="ds-name" style="color:{agentColor(it.agent)}">{it.agent}</span>
          <span class="ds-status {meta.cls}">{meta.label}{it.status === "error" && it.consecutive_failures > 1 ? ` ×${it.consecutive_failures}` : ""}</span>
          <span class="ds-detail">{it.detail ?? (it.status === "ok" ? `最近数据 ${rel(it.newest_record_at)}` : "尚未完成首轮采集")}</span>
          <span class="ds-count" title="累计入库记录数">{fmtInt(it.total_records)} 条</span>
        </div>
      {:else}
        <span class="ds-empty">暂无已注册的采集器</span>
      {/each}
    </div>
  {/if}
</div>

<style>
  .health-card {
    background: var(--card);
    border: 1px solid var(--border);
    border-radius: 12px;
    overflow: hidden;
  }
  .health-head {
    width: 100%;
    display: flex;
    align-items: center;
    gap: 10px;
    padding: 14px 20px;
    border: none;
    background: transparent;
    color: var(--text);
    font-family: inherit;
    cursor: pointer;
    text-align: left;
  }
  .health-head:hover .health-title { color: var(--primary); }
  .health-title { font-size: 14px; font-weight: 600; transition: color .2s; }
  .health-icon {
    display: inline-flex;
    align-items: center;
    justify-content: center;
    width: 26px;
    height: 26px;
    border-radius: 7px;
    background: rgba(var(--green-rgb), .14);
    color: var(--green);
    flex: none;
    transition: background .25s, color .25s;
  }
  .health-icon.bad { background: rgba(var(--red-rgb), .14); color: var(--red); animation: health-pulse 2s ease-in-out infinite; }
  @keyframes health-pulse { 50% { opacity: .55; } }
  .health-chips { display: inline-flex; gap: 6px; margin-left: 4px; }
  .chip {
    font-size: 10.5px;
    padding: 1px 8px;
    border-radius: 999px;
    border: 1px solid var(--border);
    color: var(--text-2);
    white-space: nowrap;
  }
  .chip.error { color: var(--red); border-color: rgba(var(--red-rgb), .45); background: rgba(var(--red-rgb), .08); }
  .chip.ok { color: var(--green); border-color: rgba(var(--green-rgb), .4); }
  .chip.idle, .chip.pending { color: var(--text-3); }
  .health-caret { margin-left: auto; color: var(--text-3); transition: transform .25s cubic-bezier(.2, .7, .3, 1); flex: none; }
  .health-caret.open { transform: rotate(180deg); }
  .health-loop {
    padding: 0 20px 10px 56px;
    font-size: 11.5px;
    color: var(--text-3);
  }
  .health-loop.bad { color: var(--red); }
  .health-grid {
    display: grid;
    grid-template-columns: repeat(auto-fill, minmax(330px, 1fr));
    gap: 6px 14px;
    padding: 2px 20px 16px;
  }
  .ds-row {
    display: grid;
    grid-template-columns: 8px 88px 52px 1fr auto;
    align-items: center;
    gap: 8px;
    font-size: 12px;
    padding: 6px 8px;
    border-radius: 8px;
    background: rgba(var(--border-rgb), .18);
    animation: ds-in .4s cubic-bezier(.2, .7, .3, 1) backwards;
  }
  @keyframes ds-in { from { opacity: 0; transform: translateY(4px); } }
  .ds-row.error { background: rgba(var(--red-rgb), .07); }
  .ds-dot { width: 7px; height: 7px; border-radius: 50%; background: var(--text-3); flex: none; }
  .ds-dot.ok { background: var(--green); box-shadow: 0 0 0 3px rgba(var(--green-rgb), .15); }
  .ds-dot.idle { background: var(--text-3); }
  .ds-dot.error { background: var(--red); box-shadow: 0 0 0 3px rgba(var(--red-rgb), .18); animation: health-pulse 1.6s ease-in-out infinite; }
  .ds-dot.pending { background: var(--amber); }
  .ds-name { font-weight: 600; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .ds-status { font-size: 10.5px; color: var(--text-3); white-space: nowrap; }
  .ds-status.ok { color: var(--green); }
  .ds-status.error { color: var(--red); font-weight: 600; }
  .ds-status.pending { color: var(--amber); }
  .ds-detail {
    color: var(--text-3);
    font-size: 11px;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
    min-width: 0;
  }
  .ds-row.error .ds-detail { color: var(--red); }
  .ds-count { color: var(--text-3); font-size: 10.5px; font-variant-numeric: tabular-nums; white-space: nowrap; }
  .ds-empty { font-size: 12px; color: var(--text-3); }
</style>
