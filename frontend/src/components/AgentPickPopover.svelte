<script lang="ts">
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
</script>

<div class="ap-pop" role="group" aria-label="选择展示的 Agent">
  <div class="ap-title">展示的 Agent</div>
  {#each agents as a (a)}
    <label class="ap-item">
      <!-- preventDefault 抑制原生 checked 翻转：全部取消→agents=[] 回退默认时
           计算值 true→true 不变，Svelte 不会回写被原生点击翻过的 DOM，
           勾选态会与服务端语义分歧；改为纯状态驱动 -->
      <input type="checkbox" checked={selected.includes(a)}
        onclick={(e) => { e.preventDefault(); onToggle(a); }} />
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