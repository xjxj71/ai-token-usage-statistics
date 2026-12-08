<script lang="ts">
  import { tick } from "svelte";
  import { agentColor } from "../theme.svelte.ts";

  // 概览状态卡的 agent 勾选弹层：与小组件共享 widget settings.agents。
  // 点击外部关闭由父组件（BentoOverview）用 svelte:window onclick +
  // contains(状态卡) 判定——齿轮按钮也在卡内，避免开弹层即被误关。
  interface Props {
    agents: string[];
    selected: string[];
    onToggle: (id: string) => void;
  }
  let { agents, selected, onToggle }: Props = $props();

  let rootEl: HTMLDivElement;

  // checkbox DOM 与状态强制对齐（修 stale-checked，同 WidgetSettings）：
  // 全部取消→agents=[] 回退默认全勾选时计算值 true→true 不变，Svelte 不回写
  // 被原生点击翻过的 DOM。不能用 onclick preventDefault——Chromium 在 click
  // 派发前预翻 checked，preventDefault 派发后回滚预翻，真实点击下 DOM 停在
  // 前一态。保留 onchange 原生翻转 + 状态变化后 tick 强制写回计算值兜底。
  function syncChecked() {
    const boxes = rootEl?.querySelectorAll<HTMLInputElement>('input[type="checkbox"]');
    if (!boxes) return;
    let i = 0;
    for (const a of agents) boxes[i++].checked = selected.includes(a);
  }
  $effect(() => {
    void selected;
    tick().then(syncChecked);
  });
</script>

<div class="ap-pop" bind:this={rootEl} role="group" aria-label="选择展示的 Agent">
  <div class="ap-title">展示的 Agent</div>
  {#each agents as a (a)}
    <label class="ap-item">
      <input type="checkbox" checked={selected.includes(a)} onchange={() => onToggle(a)} />
      <span class="ap-name" style="color:{agentColor(a)}">{a}</span>
    </label>
  {:else}
    <div class="ap-empty">加载中…</div>
  {/each}
  <div class="ap-hint">全部取消 = 展示全部</div>
</div>

<style>
  .ap-pop {
    position: absolute;
    top: 40px;
    right: 12px;
    z-index: 30;
    width: 190px;
    max-height: 200px;
    overflow-y: auto;
    background: var(--card);
    border: 1px solid var(--border);
    border-radius: 10px;
    box-shadow: 0 8px 24px rgba(var(--bg-rgb), .5);
    padding: 8px 10px;
  }
  .ap-title {
    font-size: 10px;
    color: var(--text-3);
    letter-spacing: .05em;
    margin-bottom: 4px;
  }
  .ap-item {
    display: flex;
    align-items: center;
    gap: 6px;
    font-size: 12px;
    color: var(--text-2);
    padding: 2px 0;
    cursor: pointer;
  }
  .ap-item input { accent-color: var(--primary); flex-shrink: 0; }
  .ap-name { font-weight: 600; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .ap-empty { font-size: 12px; color: var(--text-3); padding: 2px 0; }
  .ap-hint {
    font-size: 10px;
    color: var(--text-3);
    margin-top: 5px;
    padding-top: 5px;
    border-top: 1px solid var(--border);
  }
</style>