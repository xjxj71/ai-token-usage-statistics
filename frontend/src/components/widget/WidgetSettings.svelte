<script lang="ts">
  import { tick, onDestroy } from "svelte";

  let {
    cards,
    selectedCards,
    agents,
    selectedAgents,
    onTop,
    opacity,
    autoDock,
    hotkey,
    onToggleCard,
    onToggleAgent,
    onToggleOnTop,
    onOpacity,
    onToggleAutoDock,
    onHotkey,
  }: {
    cards: { id: string; label: string }[];
    selectedCards: string[];
    agents: string[];
    selectedAgents: string[];
    onTop: boolean;
    opacity: number;
    autoDock: boolean;
    hotkey: string | null;
    onToggleCard: (id: string) => void;
    onToggleAgent: (id: string) => void;
    onToggleOnTop: () => void;
    onOpacity: (v: number) => void;
    onToggleAutoDock: () => void;
    onHotkey: (v: string | null) => void;
  } = $props();

  let rootEl: HTMLDivElement;

  // checkbox DOM 与状态强制对齐（修 stale-checked）：
  // 全部取消→agents=[] 回退默认全勾选时计算值 true→true 不变，Svelte 不回写
  // 被原生点击翻过的 DOM。不能用 onclick preventDefault 纯状态驱动——Chromium
  // 在 click 派发前就预翻 checked，preventDefault 会在派发后回滚预翻，真实点击
  // 下 DOM 永远停在前一态（合成 click 无原生预翻故不复现）。保留 onchange 原生
  // 翻转，另在状态变化后的 tick 把全部 checkbox 强制写回计算值兜底回退分支。
  function syncChecked() {
    if (!rootEl) return;
    for (const box of rootEl.querySelectorAll<HTMLInputElement>('input[type="checkbox"][data-kind]')) {
      const kind = box.dataset.kind;
      const id = box.dataset.id ?? "";
      if (kind === "card") box.checked = selectedCards.includes(id);
      else if (kind === "agent") box.checked = selectedAgents.includes(id);
      else if (kind === "ontop") box.checked = onTop;
      else if (kind === "autodock") box.checked = autoDock;
    }
  }
  $effect(() => {
    void selectedCards; void selectedAgents; void onTop; void autoDock;
    tick().then(syncChecked);
  });

  // ── 快捷键录制 ─────────────────────────────────────────────
  let recording = $state(false);
  let livePreview = $state("");
  let recordError = $state("");

  const NAMED_KEYS: Record<string, string> = {
    " ": "Space",
    Spacebar: "Space",
    Escape: "Esc",
    Enter: "Enter",
    Tab: "Tab",
    ArrowUp: "Up",
    ArrowDown: "Down",
    ArrowLeft: "Left",
    ArrowRight: "Right",
    PageUp: "PageUp",
    PageDown: "PageDown",
    Home: "Home",
    End: "End",
    Insert: "Insert",
    Delete: "Delete",
  };

  function keyName(e: KeyboardEvent): string | null {
    if (/^[a-zA-Z]$/.test(e.key)) return e.key.toUpperCase();
    if (/^[0-9]$/.test(e.key)) return e.key;
    if (/^F([1-9]|1[0-9]|2[0-4])$/.test(e.key)) return e.key.toUpperCase();
    return NAMED_KEYS[e.key] ?? null;
  }

  function modifiersOf(e: KeyboardEvent): string[] {
    const mods: string[] = [];
    if (e.ctrlKey) mods.push("Ctrl");
    if (e.altKey) mods.push("Alt");
    if (e.shiftKey) mods.push("Shift");
    if (e.metaKey) mods.push("Win");
    return mods;
  }

  function onRecordKey(e: KeyboardEvent) {
    e.preventDefault();
    e.stopPropagation();
    if (["Control", "Alt", "Shift", "Meta", "OS"].includes(e.key)) {
      livePreview = modifiersOf(e).join("+");
      return;
    }
    if (e.key === "Escape" && !e.ctrlKey && !e.altKey && !e.shiftKey && !e.metaKey) {
      stopRecord();
      return;
    }
    const key = keyName(e);
    if (!key) {
      recordError = "不支持的按键";
      return;
    }
    const mods = modifiersOf(e);
    if (!mods.length) {
      recordError = "至少包含 Ctrl / Alt / Shift / Win 中的一个";
      return;
    }
    const combo = [...mods, key].join("+");
    stopRecord();
    onHotkey(combo);
  }

  function startRecord() {
    if (recording) {
      stopRecord();
      return;
    }
    recording = true;
    livePreview = "";
    recordError = "";
    window.addEventListener("keydown", onRecordKey, true);
  }

  function stopRecord() {
    recording = false;
    livePreview = "";
    window.removeEventListener("keydown", onRecordKey, true);
  }

  onDestroy(() => window.removeEventListener("keydown", onRecordKey, true));
</script>

<!-- onmousedown 仅阻止 easy_drag 整窗拖动劫持，非交互语义，无需 ARIA role -->
<!-- svelte-ignore a11y_no_static_element_interactions -->
<div class="w-settings" bind:this={rootEl} onmousedown={(e) => e.stopPropagation()}>
  <div class="g-title">统计卡片</div>
  {#each cards as c (c.id)}
    <label class="g-item">
      <input type="checkbox" data-kind="card" data-id={c.id} checked={selectedCards.includes(c.id)} onchange={() => onToggleCard(c.id)} />
      {c.label}
    </label>
  {/each}
  <div class="g-title">监控 Agent</div>
  {#each agents as a (a)}
    <label class="g-item">
      <input type="checkbox" data-kind="agent" data-id={a} checked={selectedAgents.includes(a)} onchange={() => onToggleAgent(a)} />
      {a}
    </label>
  {/each}
  <div class="g-title">窗口</div>
  <label class="g-item">
    <input type="checkbox" data-kind="ontop" checked={onTop} onchange={onToggleOnTop} />
    窗口置顶
  </label>
  <label class="g-item">
    <input type="checkbox" data-kind="autodock" checked={autoDock} onchange={onToggleAutoDock} />
    贴边自动收起
  </label>
  <label class="g-item g-slider">
    透明度
    <input type="range" min="30" max="100" step="5" value={Math.round(opacity * 100)}
      oninput={(e) => onOpacity(Number(e.currentTarget.value) / 100)} />
    <span class="g-val">{Math.round(opacity * 100)}%</span>
  </label>
  <div class="g-title">全局快捷键（显示 / 隐藏小组件）</div>
  <div class="g-hotkey">
    <span class="g-key" class:recording>{recording ? (livePreview || "请按下组合键…") : (hotkey || "未设置")}</span>
    <button type="button" class="g-btn" onclick={startRecord}>{recording ? "取消" : "录制"}</button>
    {#if hotkey && !recording}
      <button type="button" class="g-btn" onclick={() => onHotkey(null)}>清除</button>
    {/if}
  </div>
  {#if recordError}
    <div class="g-err">{recordError}</div>
  {/if}
  {#if recording}
    <div class="g-hint">按 Esc 取消；需包含 Ctrl / Alt / Shift / Win 修饰键</div>
  {/if}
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
  .g-hotkey {
    display: flex;
    align-items: center;
    gap: 5px;
    font-size: 12px;
    color: var(--text-2);
    padding: 2px 0;
  }
  .g-key {
    flex: 1;
    min-width: 0;
    font-size: 11px;
    color: var(--text);
    background: rgba(var(--border-rgb), 0.35);
    border: 1px solid var(--border);
    border-radius: 6px;
    padding: 3px 6px;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
    font-variant-numeric: tabular-nums;
  }
  .g-key.recording {
    color: var(--primary);
    border-color: rgba(var(--primary-rgb), 0.5);
  }
  .g-btn {
    flex: none;
    background: rgba(var(--primary-rgb), 0.12);
    border: 1px solid rgba(var(--primary-rgb), 0.4);
    color: var(--primary);
    border-radius: 6px;
    padding: 3px 7px;
    font-size: 11px;
    cursor: pointer;
  }
  .g-btn:hover { background: rgba(var(--primary-rgb), 0.2); }
  .g-err { font-size: 10px; color: var(--red); padding: 1px 0 2px; }
  .g-hint { font-size: 10px; color: var(--text-3); padding: 1px 0 2px; }
</style>
