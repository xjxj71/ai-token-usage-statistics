<script lang="ts">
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
</script>

<!-- onmousedown 仅阻止 easy_drag 整窗拖动劫持，非交互语义，无需 ARIA role -->
<!-- svelte-ignore a11y_no_static_element_interactions -->
<div class="w-settings" onmousedown={(e) => e.stopPropagation()}>
  <!-- checkbox 一律 onclick preventDefault 纯状态驱动（同 AgentPickPopover）：
       全部取消→agents=[] 回退默认全勾选时计算值 true→true 不变，Svelte 不会
       回写被原生点击翻过的 DOM，onchange 方案会留下 stale-checked 分歧 -->
  <div class="g-title">统计卡片</div>
  {#each cards as c (c.id)}
    <label class="g-item">
      <input type="checkbox" checked={selectedCards.includes(c.id)}
        onclick={(e) => { e.preventDefault(); onToggleCard(c.id); }} />
      {c.label}
    </label>
  {/each}
  <div class="g-title">监控 Agent</div>
  {#each agents as a (a)}
    <label class="g-item">
      <input type="checkbox" checked={selectedAgents.includes(a)}
        onclick={(e) => { e.preventDefault(); onToggleAgent(a); }} />
      {a}
    </label>
  {/each}
  <div class="g-title">窗口</div>
  <label class="g-item">
    <input type="checkbox" checked={onTop}
      onclick={(e) => { e.preventDefault(); onToggleOnTop(); }} />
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
