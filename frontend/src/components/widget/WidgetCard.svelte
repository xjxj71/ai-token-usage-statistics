<script lang="ts">
  let { label, value, sub = "" }: { label: string; value: string; sub?: string } = $props();
</script>

<div class="w-card">
  <div class="c-label">{label}</div>
  <div class="c-value">{value}</div>
  {#if sub}<div class="c-sub">{sub}</div>{/if}
</div>

<style>
  .w-card {
    background: var(--card);
    border: 1px solid var(--border);
    border-radius: 10px;
    padding: 8px 10px;
    min-width: 0;
  }
  .c-label { font-size: 11px; color: var(--text-2); }
  .c-value {
    font-size: 18px;
    font-weight: 700;
    color: var(--text);
    font-variant-numeric: tabular-nums;
    white-space: nowrap;
  }
  .c-sub { font-size: 10px; color: var(--text-3); white-space: nowrap; }
</style>
