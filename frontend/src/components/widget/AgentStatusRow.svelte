<script lang="ts">
  import type { AgentStatusItem } from "../../api/client";
  import { agentColor } from "../../theme.svelte.ts";
  import { statusLabel } from "../../utils/agentStatus";

  let { status, now }: { status: AgentStatusItem; now: number } = $props();
</script>

<div class="s-row">
  <span class="s-dot {status.state}"></span>
  <span class="s-name" style="color:{agentColor(status.agent)}">{status.agent}</span>
  <span class="s-state {status.state}">{statusLabel(status, now)}</span>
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
