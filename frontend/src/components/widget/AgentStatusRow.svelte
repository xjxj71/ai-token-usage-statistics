<script lang="ts">
  import type { AgentStatusItem } from "../../api/client";
  import { agentColor } from "../../theme.svelte.ts";

  let { status, now }: { status: AgentStatusItem; now: number } = $props();

  const STATE_TEXT: Record<AgentStatusItem["state"], string> = {
    running: "运行中",
    completed: "已完成",
    idle: "空闲",
  };

  const ago = $derived.by(() => {
    if (status.state !== "completed" || !status.last_activity) return "";
    const mins = Math.max(0, Math.floor((now - new Date(status.last_activity).getTime()) / 60000));
    return mins < 1 ? "刚刚" : `${mins} 分钟前`;
  });
</script>

<div class="s-row">
  <span class="s-dot {status.state}"></span>
  <span class="s-name" style="color:{agentColor(status.agent)}">{status.agent}</span>
  <span class="s-state {status.state}">
    {STATE_TEXT[status.state]}{#if ago} · {ago}{/if}
  </span>
</div>

<style>
  .s-row {
    display: flex;
    align-items: center;
    gap: 7px;
    padding: 3px 0;
    font-size: 12px;
  }
  .s-dot { width: 8px; height: 8px; border-radius: 50%; flex: none; }
  .s-dot.running { background: var(--green); box-shadow: 0 0 6px rgba(var(--green-rgb), 0.6); }
  .s-dot.completed { background: var(--blue); }
  .s-dot.idle { background: var(--text-3); opacity: 0.5; }
  .s-name {
    flex: 1;
    min-width: 0;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
    font-weight: 600;
  }
  .s-state { color: var(--text-2); white-space: nowrap; font-size: 11px; }
  .s-state.running { color: var(--green); }
  .s-state.idle { color: var(--text-3); }
</style>
