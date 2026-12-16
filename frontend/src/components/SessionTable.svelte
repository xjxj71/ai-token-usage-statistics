<script lang="ts">
  import type { SessionItem, SessionSort, TokenRecord } from "../types";
  import { agentBadge } from "../theme.svelte.ts";

  interface Props {
    items: SessionItem[];
    total: number;
    page: number;
    pageSize: number;
    usdToCnyRate?: number;
    /** 服务端排序键：点击列头切换，覆盖整个范围而不只是当前页 */
    sort?: SessionSort;
    onSortChange?: (sort: SessionSort) => void;
    loadDetail: (agent: string, sessionId: string) => Promise<TokenRecord[]>;
    onPageChange: (page: number) => void;
    onPageSizeChange?: (size: number) => void;
    /** 当前筛选签名：范围/筛选变化时明细缓存必须失效（loadDetail 用的是新范围） */
    filterKey?: string;
  }

  let {
    items,
    total,
    page,
    pageSize,
    usdToCnyRate = 7.25,
    sort = "last_activity",
    onSortChange,
    loadDetail,
    onPageChange,
    onPageSizeChange,
    filterKey = "",
  }: Props = $props();

  // 排序在服务端完成（覆盖整个范围）；列头点击即切换
  function toggleSort(key: SessionSort) {
    onSortChange?.(key);
  }

  const PAGE_SIZES = [10, 20, 50];
  const DETAIL_LIMIT = 200;

  let expandedKey: string | null = $state(null);
  let loadingKeys: Record<string, boolean> = $state({});
  let detailErrors: Record<string, string> = $state({});
  let details: Record<string, TokenRecord[]> = $state({});
  let detailScope = "";

  // Drill-down rows are scoped to the current page AND filter; drop caches
  // when either changes, or a session expanded under the old range would
  // keep showing stale detail under the new one.
  $effect(() => {
    const scope = `${page}|${pageSize}|${filterKey}`;
    if (scope !== detailScope) {
      detailScope = scope;
      details = {};
      detailErrors = {};
      expandedKey = null;
    }
  });

  function sessionKey(s: SessionItem): string {
    return `${s.agent}|${s.session_id}`;
  }

  function fmt(n: number): string {
    if (n >= 1_000_000) return (n / 1_000_000).toFixed(2) + "M";
    if (n >= 1_000) return (n / 1_000).toFixed(1) + "K";
    return n.toLocaleString();
  }

  function fmtTime(ts: string): string {
    try {
      return new Date(ts).toLocaleString();
    } catch {
      return ts;
    }
  }

  function totalTokens(s: SessionItem): number {
    return s.total_tokens ?? (s.input_tokens + s.output_tokens + s.cache_read_tokens + s.cache_write_tokens);
  }

  /** 首末请求间隔：45 分钟 / 2 小时 13 分 / 3 天 4 小时 */
  function fmtDuration(seconds: number | undefined): string {
    const s = seconds ?? 0;
    if (s < 60) return "<1 分钟";
    const mins = Math.round(s / 60);
    if (mins < 60) return `${mins} 分钟`;
    const h = Math.floor(mins / 60);
    if (h < 24) return mins % 60 ? `${h} 小时 ${mins % 60} 分` : `${h} 小时`;
    return `${Math.floor(h / 24)} 天 ${h % 24} 小时`;
  }

  const ACTIVITY_META: Record<string, { label: string; cls: string }> = {
    running: { label: "进行中", cls: "running" },
    recent: { label: "刚活动", cls: "recent" },
    ended: { label: "", cls: "" },
  };

  async function toggleExpand(s: SessionItem) {
    const key = sessionKey(s);
    if (expandedKey === key) {
      expandedKey = null;
      return;
    }
    expandedKey = key;
    if (!details[key] && !loadingKeys[key]) {
      loadingKeys[key] = true;
      delete detailErrors[key];
      try {
        details[key] = await loadDetail(s.agent, s.session_id);
      } catch (e: any) {
        // 失败不缓存成空结果——否则永久显示"暂无明细"且无法重试
        detailErrors[key] = e?.message || "加载失败";
      } finally {
        delete loadingKeys[key];
      }
    }
  }

  let totalPages = $derived(Math.max(1, Math.ceil(total / pageSize)));

  function pageNumbers(): number[] {
    const pages: number[] = [];
    const start = Math.max(1, page - 2);
    const end = Math.min(totalPages, page + 2);
    for (let i = start; i <= end; i++) pages.push(i);
    return pages;
  }

  function getAgentColor(agent: string) {
    return agentBadge(agent);
  }
</script>

<div class="table-card">
  <div class="table-header">
    <h3 class="chart-title">会话明细</h3>
    <div class="flex items-center gap-3">
      <span class="text-xs text-[var(--text-3)]">共 {total} 个会话 · 点击行展开请求明细</span>
      {#if onPageSizeChange}
        <div class="page-size-group">
          {#each PAGE_SIZES as size}
            <button class="size-btn {pageSize === size ? 'active' : ''}" onclick={() => onPageSizeChange(size)}>{size}</button>
          {/each}
        </div>
      {/if}
    </div>
  </div>

  <div class="overflow-x-auto">
    <table>
      <thead>
        <tr>
          <th class="w-8"></th>
          <th><button class="th-sort" class:on={sort === "last_activity"} onclick={() => toggleSort("last_activity")}>最近活动<span class="sort-arrow">{sort === "last_activity" ? "↓" : ""}</span></button></th>
          <th>Agent</th>
          <th>项目</th>
          <th>模型</th>
          <th class="text-right"><button class="th-sort" class:on={sort === "requests"} onclick={() => toggleSort("requests")}>请求数<span class="sort-arrow">{sort === "requests" ? "↓" : ""}</span></button></th>
          <th class="text-right"><button class="th-sort" class:on={sort === "tokens"} onclick={() => toggleSort("tokens")}>Token<span class="sort-arrow">{sort === "tokens" ? "↓" : ""}</span></button></th>
          <th class="text-right">时长</th>
          <th class="text-right">缓存命中</th>
          <th class="text-right">思考</th>
          <th class="text-right"><button class="th-sort" class:on={sort === "cost"} onclick={() => toggleSort("cost")}>费用<span class="sort-arrow">{sort === "cost" ? "↓" : ""}</span></button></th>
        </tr>
      </thead>
      <tbody>
        {#each items as s (sessionKey(s))}
          {@const key = sessionKey(s)}
          {@const c = getAgentColor(s.agent)}
          {@const act = ACTIVITY_META[s.activity ?? "ended"]}
          <tr
            class="session-row {expandedKey === key ? 'expanded' : ''}"
            role="button"
            tabindex="0"
            aria-expanded={expandedKey === key}
            onclick={() => toggleExpand(s)}
            onkeydown={(e) => {
              if (e.key === "Enter" || e.key === " ") {
                e.preventDefault();
                toggleExpand(s);
              }
            }}
          >
            <td>
              <svg
                class="chevron {expandedKey === key ? 'open' : ''}"
                width="14" height="14" viewBox="0 0 24 24" fill="none"
                stroke="var(--text-3)" stroke-width="2"
              ><path d="M9 18l6-6-6-6"/></svg>
            </td>
            <td class="text-[var(--text-2)] whitespace-nowrap">
              <span class="act-dot {act.cls}" title={act.label}></span>
              {fmtTime(s.last_ts)}
              {#if act.label}<span class="act-label {act.cls}">{act.label}</span>{/if}
            </td>
            <td>
              <span class="agent-badge" style="background:{c.bg};color:{c.text}">{s.agent}</span>
            </td>
            <td class="text-[var(--text-2)]">{s.project || "—"}</td>
            <td class="text-[var(--text-2)] truncate max-w-[200px]" title={s.models.join(", ")}>
              {s.models.join(", ") || "—"}
            </td>
            <td class="text-right text-[var(--text-2)]">{s.call_count}</td>
            <td class="text-right text-[var(--text-2)]">{fmt(totalTokens(s))}</td>
            <td class="text-right text-[var(--text-2)]" title="首末请求间隔">{fmtDuration(s.duration_seconds)}</td>
            <td class="text-right">
              <span class="cache-cell" title="缓存读取 / (输入 + 缓存)">
                <span class="cache-mini"><i style="width:{Math.round((s.cache_ratio ?? 0) * 100)}%"></i></span>
                <span class="text-[var(--text-2)]">{((s.cache_ratio ?? 0) * 100).toFixed(0)}%</span>
              </span>
            </td>
            <td class="text-right text-[var(--text-2)]">{fmt(s.reasoning_tokens)}</td>
            <td class="text-right text-[var(--amber)]">¥{(s.cost_usd * usdToCnyRate).toFixed(2)}</td>
          </tr>
          {#if expandedKey === key}
            <tr class="detail-row">
              <td></td>
              <td colspan="10">
                {#if loadingKeys[key]}
                  <div class="detail-loading">加载请求明细...</div>
                {:else if detailErrors[key]}
                  <div class="detail-loading">明细加载失败：{detailErrors[key]}（收起后重新展开可重试）</div>
                {:else if (details[key] ?? []).length === 0}
                  <div class="detail-loading">该会话暂无明细记录</div>
                {:else}
                  <div class="detail-scroll">
                    <table class="detail-table">
                      <thead>
                        <tr>
                          <th>时间</th>
                          <th>模型</th>
                          <th class="text-right">输入</th>
                          <th class="text-right">输出</th>
                          <th class="text-right">思考</th>
                          <th class="text-right">缓存</th>
                          <th class="text-right">费用</th>
                        </tr>
                      </thead>
                      <tbody>
                        {#each details[key] as r (r.id)}
                          <tr>
                            <td class="whitespace-nowrap">{fmtTime(r.timestamp)}</td>
                            <td class="truncate max-w-[220px]" title={r.model}>{r.model}</td>
                            <td class="text-right">{fmt(r.input_tokens)}</td>
                            <td class="text-right">{fmt(r.output_tokens)}</td>
                            <td class="text-right">{fmt(r.reasoning_tokens ?? 0)}</td>
                            <td class="text-right">{fmt(r.cache_read_tokens + r.cache_write_tokens)}</td>
                            <td class="text-right text-[var(--amber)]">¥{(r.cost_usd * usdToCnyRate).toFixed(3)}</td>
                          </tr>
                        {/each}
                      </tbody>
                    </table>
                  </div>
                  {#if (details[key] ?? []).length >= DETAIL_LIMIT}
                    <div class="detail-loading">仅显示最近 {DETAIL_LIMIT} 条请求</div>
                  {/if}
                {/if}
              </td>
            </tr>
          {/if}
        {:else}
          <tr>
            <td colspan="11" class="empty-row">
              <span>当前范围内没有会话记录</span>
            </td>
          </tr>
        {/each}
      </tbody>
    </table>
  </div>

  {#if totalPages > 1}
    <div class="pagination">
      <span class="text-xs text-[var(--text-3)]">
        第 {(page - 1) * pageSize + 1}–{Math.min(page * pageSize, total)} 个 / 共 {total} 个
      </span>
      <div class="flex items-center gap-1">
        <button class="page-btn" disabled={page <= 1} onclick={() => onPageChange(1)} title="首页">&laquo;</button>
        <button class="page-btn" disabled={page <= 1} onclick={() => onPageChange(page - 1)}>&lsaquo;</button>
        {#each pageNumbers() as p}
          <button class="page-btn {p === page ? 'active' : ''}" onclick={() => onPageChange(p)}>{p}</button>
        {/each}
        <button class="page-btn" disabled={page >= totalPages} onclick={() => onPageChange(page + 1)}>&rsaquo;</button>
        <button class="page-btn" disabled={page >= totalPages} onclick={() => onPageChange(totalPages)} title="末页">&raquo;</button>
      </div>
    </div>
  {/if}
</div>

<style>
  .table-card {
    background: var(--card);
    border: 1px solid var(--border);
    border-radius: 12px;
    overflow: hidden;
  }
  .table-header {
    padding: 16px 20px;
    border-bottom: 1px solid var(--border);
    display: flex;
    justify-content: space-between;
    align-items: center;
    flex-wrap: wrap;
    gap: 12px;
  }
  .chart-title {
    font-size: 14px;
    font-weight: 600;
  }
  .page-size-group {
    display: flex;
    border: 1px solid var(--border);
    border-radius: 6px;
    overflow: hidden;
  }
  .size-btn {
    padding: 3px 10px;
    font-size: 12px;
    border: none;
    background: transparent;
    color: var(--text-3);
    cursor: pointer;
    transition: all 0.15s;
    border-right: 1px solid var(--border);
  }
  .size-btn:last-child {
    border-right: none;
  }
  .size-btn.active {
    background: var(--primary);
    color: var(--on-primary);
  }
  .size-btn:hover:not(.active) {
    background: rgba(var(--primary-rgb), 0.08);
    color: var(--text);
  }
  table {
    width: 100%;
    border-collapse: collapse;
    /* 窄屏下保证列不逐字换行：容器 overflow-x-auto 负责横向滚动 */
    min-width: 880px;
  }
  th {
    padding: 10px 16px;
    font-size: 12px;
    font-weight: 500;
    color: var(--text-3);
    border-bottom: 1px solid var(--border);
    text-transform: uppercase;
    letter-spacing: 0.5px;
  }
  th.text-right {
    text-align: right;
  }
  th:not(.text-right) {
    text-align: left;
  }
  /* 可排序的列头 */
  .th-sort {
    display: inline-flex;
    align-items: center;
    gap: 3px;
    padding: 0;
    border: none;
    background: transparent;
    font: inherit;
    color: inherit;
    text-transform: inherit;
    letter-spacing: inherit;
    cursor: pointer;
    transition: color .2s;
  }
  .th-sort:hover { color: var(--text); }
  .th-sort.on { color: var(--primary); font-weight: 600; }
  .sort-arrow { font-size: 10px; }
  /* 会话状态：运行中的 Agent 的最新会话 / 刚有活动 */
  .act-dot {
    display: inline-block;
    width: 7px;
    height: 7px;
    margin-right: 7px;
    border-radius: 50%;
    background: var(--border);
    vertical-align: 1px;
  }
  .act-dot.running { background: var(--green); box-shadow: 0 0 0 3px rgba(var(--green-rgb), .18); animation: act-pulse 1.8s ease-in-out infinite; }
  .act-dot.recent { background: var(--amber); }
  @keyframes act-pulse { 50% { opacity: .45; } }
  .act-label { margin-left: 6px; font-size: 10.5px; }
  .act-label.running { color: var(--green); font-weight: 600; }
  .act-label.recent { color: var(--amber); }
  /* 缓存命中率：迷你条 + 百分比 */
  .cache-cell { display: inline-flex; align-items: center; gap: 6px; }
  .cache-mini {
    width: 44px;
    height: 5px;
    border-radius: 3px;
    background: rgba(var(--border-rgb), .6);
    overflow: hidden;
  }
  .cache-mini i { display: block; height: 100%; border-radius: 3px; background: var(--green); }
  td {
    padding: 10px 16px;
    font-size: 13px;
    border-bottom: 1px solid rgba(var(--border-rgb), 0.4);
    white-space: nowrap;
  }
  .session-row {
    cursor: pointer;
  }
  .session-row:hover td {
    background: rgba(var(--primary-rgb), 0.06);
  }
  .session-row.expanded td {
    background: rgba(var(--primary-rgb), 0.08);
  }
  .chevron {
    transition: transform 0.15s;
  }
  .chevron.open {
    transform: rotate(90deg);
  }
  .agent-badge {
    display: inline-block;
    padding: 2px 10px;
    border-radius: 9999px;
    font-size: 11px;
    font-weight: 600;
  }
  .detail-row td {
    background: rgba(var(--bg-rgb), 0.5);
    border-bottom: 1px solid var(--border);
  }
  .detail-table {
    width: 100%;
    min-width: 0;
  }
  /* 明细可能多达 200 条：限高内部滚动，不把整页拉长 */
  .detail-scroll {
    max-height: 360px;
    overflow-y: auto;
    border: 1px solid rgba(var(--border-rgb), 0.35);
    border-radius: 8px;
  }
  .detail-table th {
    padding: 6px 12px;
    font-size: 11px;
  }
  .detail-table td {
    padding: 5px 12px;
    font-size: 12px;
    color: var(--text-2);
    border-bottom: 1px solid rgba(var(--border-rgb), 0.25);
  }
  .detail-loading {
    padding: 12px;
    font-size: 12px;
    color: var(--text-3);
  }
  .empty-row {
    text-align: center;
    padding: 32px 16px;
    color: var(--text-3);
  }
  .pagination {
    padding: 12px 20px;
    border-top: 1px solid var(--border);
    display: flex;
    align-items: center;
    justify-content: space-between;
    flex-wrap: wrap;
    gap: 8px;
  }
  .page-btn {
    width: 32px;
    height: 32px;
    display: inline-flex;
    align-items: center;
    justify-content: center;
    border-radius: 6px;
    font-size: 13px;
    cursor: pointer;
    transition: all 0.2s;
    border: 1px solid var(--border);
    background: transparent;
    color: var(--text-2);
  }
  .page-btn:hover:not(:disabled) {
    border-color: var(--primary);
    color: var(--text);
  }
  .page-btn.active {
    background: var(--primary);
    border-color: var(--primary);
    color: var(--on-primary);
  }
  .page-btn:disabled {
    opacity: 0.3;
    cursor: not-allowed;
  }
</style>
