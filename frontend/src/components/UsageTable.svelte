<script lang="ts">
  import type { TokenRecord } from "../types";
  import { agentBadge } from "../theme.svelte.ts";

  interface Props {
    items: TokenRecord[];
    total: number;
    page: number;
    pageSize: number;
    usdToCnyRate?: number;
    /** 当前范围是否为单日（今日 / 自定义同一天）：时间列只显示时分秒 */
    sameDay?: boolean;
    /** 服务端全范围搜索（由父组件持有并请求）；缺省时退回仅过滤当前页 */
    onSearch?: (q: string) => void;
    onPageChange: (page: number) => void;
    onPageSizeChange?: (size: number) => void;
    onExport?: () => void;
  }

  let {
    items, total, page, pageSize, usdToCnyRate = 7.25, sameDay = false, onSearch,
    onPageChange, onPageSizeChange, onExport,
  }: Props = $props();

  const PAGE_SIZES = [10, 20, 50];

  // keep-alive 下组件常驻，搜索词由本输入框独占持有，无需父组件回填
  let searchQuery = $state("");

  function fmt(n: number): string {
    if (n >= 1_000_000) return (n / 1_000_000).toFixed(2) + "M";
    if (n >= 1_000) return (n / 1_000).toFixed(1) + "K";
    return n.toLocaleString();
  }

  const pad = (n: number) => String(n).padStart(2, "0");

  function fmtTime(ts: string): string {
    try {
      const t = new Date(ts);
      if (Number.isNaN(t.getTime())) return ts;
      const hms = `${pad(t.getHours())}:${pad(t.getMinutes())}:${pad(t.getSeconds())}`;
      if (sameDay) return hms;
      const md = `${pad(t.getMonth() + 1)}-${pad(t.getDate())}`;
      return t.getFullYear() === new Date().getFullYear() ? `${md} ${hms}` : `${t.getFullYear()}-${md} ${hms}`;
    } catch {
      return ts;
    }
  }

  function fullTime(ts: string): string {
    try {
      return new Date(ts).toLocaleString();
    } catch {
      return ts;
    }
  }

  // 搜索防抖后交给父组件做服务端查询（覆盖整个范围，而不只是当前页）
  let searchTimer: ReturnType<typeof setTimeout> | null = null;
  function handleSearchInput() {
    if (searchTimer) clearTimeout(searchTimer);
    searchTimer = setTimeout(() => onSearch?.(searchQuery), 300);
  }

  // 无服务端搜索时保留原有的当前页过滤
  let filteredItems = $derived(
    !onSearch && searchQuery
      ? items.filter(
          (i) =>
            i.agent.toLowerCase().includes(searchQuery.toLowerCase()) ||
            i.model.toLowerCase().includes(searchQuery.toLowerCase()) ||
            (i.project ?? "").toLowerCase().includes(searchQuery.toLowerCase())
        )
      : items
  );

  // 数字列比例条：以本页同列最大值为满格
  const maxOf = (pick: (i: TokenRecord) => number) =>
    Math.max(1, ...items.map(pick));
  const maxInput = $derived(maxOf((i) => i.input_tokens));
  const maxOutput = $derived(maxOf((i) => i.output_tokens));
  const maxReasoning = $derived(maxOf((i) => i.reasoning_tokens ?? 0));
  const maxCache = $derived(maxOf((i) => i.cache_read_tokens + i.cache_write_tokens));
  const pct = (v: number, max: number) => `${Math.max(v > 0 ? 2 : 0, (v / max) * 100)}%`;

  let totalPages = $derived(Math.max(1, Math.ceil(total / pageSize)));
  let jumpPage = $state("");

  function getAgentColor(agent: string) {
    return agentBadge(agent);
  }

  function pageNumbers(): number[] {
    const pages: number[] = [];
    const start = Math.max(1, page - 2);
    const end = Math.min(totalPages, page + 2);
    for (let i = start; i <= end; i++) pages.push(i);
    return pages;
  }

  function handleJump() {
    const p = parseInt(jumpPage, 10);
    if (!isNaN(p) && p >= 1 && p <= totalPages) {
      onPageChange(p);
      jumpPage = "";
    }
  }

  function handleJumpKeydown(e: KeyboardEvent) {
    if (e.key === "Enter") handleJump();
  }
</script>

<div class="table-card">
  <div class="table-header">
    <h3 class="chart-title">使用记录</h3>
    <div class="flex items-center gap-3">
      <span class="text-xs text-[var(--text-3)]">共 {total} 条</span>
      {#if onPageSizeChange}
        <div class="page-size-group">
          {#each PAGE_SIZES as size}
            <button class="size-btn {pageSize === size ? 'active' : ''}" onclick={() => onPageSizeChange(size)}>{size}</button>
          {/each}
        </div>
      {/if}
      <div class="search-box">
        <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="var(--text-3)" stroke-width="2"><circle cx="11" cy="11" r="8"/><path d="M21 21l-4.35-4.35"/></svg>
        <input
          type="text"
          placeholder={onSearch ? "搜索整个范围：Agent / 模型 / 项目 / 会话…" : "搜索当前页 Agent / 模型 / 项目..."}
          aria-label={onSearch ? "搜索整个范围" : "搜索当前页"}
          bind:value={searchQuery}
          oninput={handleSearchInput}
          class="search-input"
        />
        {#if searchQuery}
          <button class="search-clear" title="清除搜索" onclick={() => { searchQuery = ""; onSearch?.(""); }}>✕</button>
        {/if}
      </div>
      {#if onExport}
        <button class="export-btn" onclick={onExport}>
          <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M21 15v4a2 2 0 01-2 2H5a2 2 0 01-2-2v-4M7 10l5 5 5-5M12 15V3"/></svg>
          导出 CSV
        </button>
      {/if}
    </div>
  </div>

  <div class="table-scroll">
    <table>
      <thead>
        <tr>
          <th>时间</th>
          <th>Agent</th>
          <th>模型</th>
          <th>项目</th>
          <th class="text-right">输入</th>
          <th class="text-right">输出</th>
          <th class="text-right">思考</th>
          <th class="text-right">缓存</th>
          <th class="text-right">费用</th>
        </tr>
      </thead>
      <tbody>
        {#each filteredItems as item}
          {@const c = getAgentColor(item.agent)}
          {@const cache = item.cache_read_tokens + item.cache_write_tokens}
          <tr>
            <td class="text-[var(--text-2)]" title={fullTime(item.timestamp)}>{fmtTime(item.timestamp)}</td>
            <td>
              <span class="agent-badge" style="background:{c.bg};color:{c.text}">
                {item.agent}
              </span>
            </td>
            <td class="text-[var(--text-2)]">{item.model}</td>
            <td class="text-[var(--text-2)]">{item.project || "—"}</td>
            <td class="text-right text-[var(--text-2)] num-cell">
              <span class="num-bar" style="width:{pct(item.input_tokens, maxInput)}"></span>
              <span class="num-val">{fmt(item.input_tokens)}</span>
            </td>
            <td class="text-right text-[var(--text-2)] num-cell">
              <span class="num-bar" style="width:{pct(item.output_tokens, maxOutput)}"></span>
              <span class="num-val">{fmt(item.output_tokens)}</span>
            </td>
            <td class="text-right text-[var(--text-2)] num-cell">
              <span class="num-bar" style="width:{pct(item.reasoning_tokens ?? 0, maxReasoning)}"></span>
              <span class="num-val">{fmt(item.reasoning_tokens ?? 0)}</span>
            </td>
            <td class="text-right text-[var(--text-2)] num-cell">
              <span class="num-bar cache" style="width:{pct(cache, maxCache)}"></span>
              <span class="num-val">{fmt(cache)}</span>
            </td>
            <td class="text-right text-[var(--amber)]">¥{(item.cost_usd * usdToCnyRate).toFixed(2)}</td>
          </tr>
        {:else}
          <tr>
            <td colspan="9" class="empty-row">
              <svg width="32" height="32" viewBox="0 0 24 24" fill="none" stroke="var(--text-3)" stroke-width="1.5"><path d="M14 2H6a2 2 0 00-2 2v16a2 2 0 002 2h12a2 2 0 002-2V8z"/><polyline points="14 2 14 8 20 8"/><line x1="16" y1="13" x2="8" y2="13"/><line x1="16" y1="17" x2="8" y2="17"/></svg>
              <span>暂无使用记录</span>
            </td>
          </tr>
        {/each}
      </tbody>
    </table>
  </div>

  {#if totalPages > 1}
    <div class="pagination">
      <span class="text-xs text-[var(--text-3)]">
        第 {(page - 1) * pageSize + 1}–{Math.min(page * pageSize, total)} 条 / 共 {total} 条
      </span>
      <div class="flex items-center gap-1">
        <button class="page-btn" disabled={page <= 1} onclick={() => onPageChange(1)} title="首页">&laquo;</button>
        <button class="page-btn" disabled={page <= 1} onclick={() => onPageChange(page - 1)}>&lsaquo;</button>
        {#each pageNumbers() as p}
          <button class="page-btn {p === page ? 'active' : ''}" onclick={() => onPageChange(p)}>
            {p}
          </button>
        {/each}
        <button class="page-btn" disabled={page >= totalPages} onclick={() => onPageChange(page + 1)}>&rsaquo;</button>
        <button class="page-btn" disabled={page >= totalPages} onclick={() => onPageChange(totalPages)} title="末页">&raquo;</button>
        <span class="text-xs text-[var(--text-3)] ml-2">跳至</span>
        <input
          type="number"
          bind:value={jumpPage}
          onkeydown={handleJumpKeydown}
          min="1"
          max={totalPages}
          class="jump-input"
          placeholder=""
        />
        <button class="page-btn" onclick={handleJump}>Go</button>
      </div>
    </div>
  {/if}
</div>

<style>
  .table-card {
    background: var(--card);
    border: 1px solid var(--border);
    border-radius: 12px;
    /* clip 而非 hidden：hidden 会让卡片成为滚动容器，表头就无法相对视口固定 */
    overflow: clip;
  }
  /* 宽屏下不做横向滚动容器，表头得以吸附在顶栏下方；窄屏恢复横向滚动 */
  .table-scroll { overflow: visible; }
  thead th {
    position: sticky;
    top: calc(var(--topbar-h, 75px) - 1px);
    z-index: 2;
    background: var(--card);
  }
  @media (max-width: 1100px) {
    .table-scroll { overflow-x: auto; }
    thead th { position: static; }
  }
  .search-clear {
    display: inline-flex;
    align-items: center;
    justify-content: center;
    width: 16px;
    height: 16px;
    padding: 0;
    border: none;
    border-radius: 50%;
    background: var(--border);
    color: var(--text-2);
    font-size: 9px;
    line-height: 1;
    cursor: pointer;
  }
  .search-clear:hover { background: var(--text-3); color: var(--text); }
  /* 数字列比例条：贴右缘、垫在数字下方 */
  .num-cell { position: relative; }
  .num-bar {
    position: absolute;
    right: 0;
    top: 5px;
    bottom: 5px;
    border-radius: 3px 0 0 3px;
    background: rgba(var(--primary-rgb), .13);
    pointer-events: none;
  }
  .num-bar.cache { background: rgba(var(--cyan-rgb), .18); }
  .num-val { position: relative; }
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
  .search-box {
    display: flex;
    align-items: center;
    gap: 8px;
    background: var(--bg);
    border: 1px solid var(--border);
    border-radius: 8px;
    padding: 6px 12px;
  }
  .search-box:focus-within {
    border-color: var(--primary);
  }
  .search-input {
    background: transparent;
    border: none;
    outline: none;
    color: var(--text);
    font-size: 13px;
    width: 180px;
  }
  .search-input::placeholder {
    color: var(--text-3);
  }
  .export-btn {
    display: inline-flex;
    align-items: center;
    gap: 6px;
    padding: 7px 14px;
    border-radius: 8px;
    font-size: 13px;
    cursor: pointer;
    transition: all 0.2s;
    border: 1px solid var(--border);
    background: transparent;
    color: var(--text-2);
  }
  .export-btn:hover {
    border-color: var(--primary);
    color: var(--text);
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
  td {
    padding: 10px 16px;
    font-size: 13px;
    border-bottom: 1px solid rgba(var(--border-rgb), 0.4);
    white-space: nowrap;
  }
  tr:hover td {
    background: rgba(var(--primary-rgb), 0.06);
  }
  .agent-badge {
    display: inline-block;
    padding: 2px 10px;
    border-radius: 9999px;
    font-size: 11px;
    font-weight: 600;
  }
  .empty-row {
    text-align: center;
    padding: 32px 16px;
    color: var(--text-3);
    display: flex;
    flex-direction: column;
    align-items: center;
    gap: 8px;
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
  .jump-input {
    width: 48px;
    padding: 4px 8px;
    font-size: 13px;
    text-align: center;
    background: var(--bg);
    border: 1px solid var(--border);
    border-radius: 6px;
    color: var(--text);
    outline: none;
  }
  .jump-input:focus {
    border-color: var(--primary);
  }
</style>
