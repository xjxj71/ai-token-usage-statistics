<script lang="ts">
  import { tick } from "svelte";

  let {
    cards,
    selectedCards,
    agents,
    selectedAgents,
    onTop,
    opacity,
    onToggleCard,
    onToggleAgent,
    onToggleOnTop,
    onOpacity,
  }: {
    cards: { id: string; label: string }[];
    selectedCards: string[];
    agents: string[];
    selectedAgents: string[];
    onTop: boolean;
    opacity: number;
    onToggleCard: (id: string) => void;
    onToggleAgent: (id: string) => void;
    onToggleOnTop: () => void;
    onOpacity: (v: number) => void;
  } = $props();

  let rootEl: HTMLDivElement;

  // checkbox DOM 与状态强制对齐（修 stale-checked）：
  // 全部取消→agents=[] 回退默认全勾选时计算值 true→true 不变，Svelte 不回写
  // 被原生点击翻过的 DOM。不能用 onclick preventDefault 纯状态驱动——Chromium
  // 在 click 派发前就预翻 checked，preventDefault 会在派发后回滚预翻，真实点击
  // 下 DOM 永远停在前一态（合成 click 无原生预翻故不复现）。保留 onchange 原生
  // 翻转，另在状态变化后的 tick 把全部 checkbox 强制写回计算值兜底回退分支。
  function syncChecked() {
    const boxes = rootEl?.querySelectorAll<HTMLInputElement>('input[type="checkbox"]');
    if (!boxes) return;
    let i = 0;
    for (const c of cards) boxes[i++].checked = selectedCards.includes(c.id);
    for (const a of agents) boxes[i++].checked = selectedAgents.includes(a);
    if (boxes[i]) boxes[i].checked = onTop;
  }
  $effect(() => {
    void selectedCards; void selectedAgents; void onTop;
    tick().then(syncChecked);
  });
</script>

<!-- onmousedown 仅阻止 easy_drag 整窗拖动劫持，非交互语义，无需 ARIA role -->
<!-- svelte-ignore a11y_no_static_element_interactions -->
<div class="w-settings" bind:this={rootEl} onmousedown={(e) => e.stopPropagation()}>
  <div class="g-title">统计卡片</div>
  {#each cards as c (c.id)}
    <label class="g-item">
      <input type="checkbox" checked={selectedCards.includes(c.id)} onchange={() => onToggleCard(c.id)} />
      {c.label}
    </label>
  {/each}
  <div class="g-title">监控 Agent</div>
  {#each agents as a (a)}
    <label class="g-item">
      <input type="checkbox" checked={selectedAgents.includes(a)} onchange={() => onToggleAgent(a)} />
      {a}
    </label>
  {/each}
  <div class="g-title">窗口</div>
  <label class="g-item">
    <input type="checkbox" checked={onTop} onchange={onToggleOnTop} />
    窗口置顶
  </label>
  <label class="g-item g-slider">
    透明度
    <input type="range" min="30" max="100" step="5" value={Math.round(opacity * 100)}
      oninput={(e) => onOpacity(Number(e.currentTarget.value) / 100)} />
    <span class="g-val">{Math.round(opacity * 100)}%</span>
  </label>
</div>

<style>
  .w-settings {
    background: var(--card);
    border: 1px solid var(--border);
    border-radius: 10px;
    padding: 8px 10px;
    margin-bottom: 8px;
    max-height: 260px;
    overflow-y: auto;
  }
  .g-title {
    font-size: 10px;
    color: var(--text-3);
    margin: 6px 0 2px;
    text-transform: uppercase;
    letter-spacing: 0.05em;
  }
  .g-title:first-child { margin-top: 0; }
  .g-item {
    display: flex;
    align-items: center;
    gap: 6px;
    font-size: 12px;
    color: var(--text-2);
    padding: 2px 0;
    cursor: pointer;
  }
  .g-item input { accent-color: var(--primary); }
  .g-slider input { flex: 1; accent-color: var(--primary); }
  .g-val { font-size: 10px; color: var(--text-3); width: 32px; flex: none; text-align: right; font-variant-numeric: tabular-nums; }
</style>
