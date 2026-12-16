<script lang="ts">
  import { onMount } from "svelte";
  import type { QuotaForecast, QuotaSnapshot, ProviderInfo, QuotaWindow } from "../types";
  import { fetchQuota, refreshQuota, fetchProviders, updateProviderConfig } from "../api/client";

  let snapshots: QuotaSnapshot[] = $state([]);
  let providers: ProviderInfo[] = $state([]);
  let loading = $state(true);
  let refreshing = $state(false);
  let showSettings = $state(false);
  let savingProvider = $state<string | null>(null);
  let saveMsg = $state<{ provider: string; ok: boolean; text: string } | null>(null);

  // Settings form state per provider
  let settingsForms = $state<Record<string, {
    enabled: boolean; plan_type: string; session_token: string;
    access_key_id: string; access_key_secret: string;
  }>>({});

  function ratioColor(ratio: number): string {
    if (ratio >= 0.95) return "var(--red)";
    if (ratio >= 0.80) return "var(--amber)";
    return "var(--green)";
  }

  function formatNumber(n: number, unit: string): string {
    if (unit === "credits" && n >= 1e9) return (n / 1e9).toFixed(2) + "B";
    if (unit === "credits" && n >= 1e6) return (n / 1e6).toFixed(1) + "M";
    if (n >= 1e6) return (n / 1e6).toFixed(1) + "M";
    if (n >= 1e3) return (n / 1e3).toFixed(1) + "K";
    return Math.round(n).toString();
  }

  function formatResetTime(resetAt: string | null): string {
    if (!resetAt) return "";
    try {
      const dt = new Date(resetAt);
      const now = new Date();
      const diffMs = dt.getTime() - now.getTime();
      if (diffMs <= 0) return "已重置";
      const hours = Math.floor(diffMs / (1000 * 60 * 60));
      const minutes = Math.floor((diffMs % (1000 * 60 * 60)) / (1000 * 60));
      if (hours > 24) return `${Math.floor(hours / 24)}天${hours % 24}h后`;
      return `${hours}h${minutes}m后`;
    } catch {
      return "";
    }
  }

  function sourceLabel(source: string): { text: string; color: string } {
    switch (source) {
      case "api": return { text: "实时", color: "var(--green)" };
      case "estimate": return { text: "估算", color: "var(--amber)" };
      case "error": return { text: "异常", color: "var(--red)" };
      default: return { text: source, color: "var(--text-3)" };
    }
  }

  function windowLabel(snapshot: QuotaSnapshot, idx: number): string {
    if (snapshot.provider === "zhipu") {
      return idx === 0 ? "5小时窗口" : "周额度";
    }
    if (snapshot.provider === "bailian") {
      return idx === 0 ? "团队合计" : "席位额度";
    }
    return "本月额度";
  }

  function pad2(n: number): string {
    return n.toString().padStart(2, "0");
  }

  function formatLocalDate(iso: string): string {
    // 按本地时区显示日期（后端存 ISO 时间戳，直接切片会差一天）
    try {
      const d = new Date(iso);
      if (!isNaN(d.getTime())) {
        return `${d.getFullYear()}-${pad2(d.getMonth() + 1)}-${pad2(d.getDate())}`;
      }
    } catch { /* fall through */ }
    return iso.slice(0, 10);
  }

  function offPeakWindow(peakHours: string): string | null {
    // "HH-HH"（如 08-24）→ 非高峰时段的单段区间标签（如 00-08）；
    // 补集为两段（如 14-18 → 00-14 + 18-24）时无法用一个区间表达，返回 null。
    const m = /^(\d{1,2})-(\d{1,2})$/.exec(peakHours || "");
    if (!m) return null;
    const start = parseInt(m[1], 10);
    const end = parseInt(m[2], 10);
    if (!(start >= 0 && end <= 24 && start < end)) return null;
    if (end === 24 && start > 0) return `${pad2(0)}-${pad2(start)}`;
    if (start === 0 && end < 24) return `${pad2(end)}-${pad2(24)}`;
    return null;
  }

  /** 预测文案：把「已用 X%」补成「按这个速度够不够用到重置」 */
  function forecastText(f: QuotaForecast): string {
    if (f.verdict === "exhausted") return "本周期额度已用完，等待重置";
    if (f.verdict === "over") {
      const hours = (f.seconds_to_empty ?? 0) / 3600;
      const lead = hours < 24 ? `约 ${Math.max(1, Math.round(hours))} 小时后` : ` ${formatMonthDay(f.exhaust_at)}`;
      return `按当前速度${lead}用完，早于重置时间`;
    }
    if (f.verdict === "tight") return `按当前速度，重置前预计用到 ${Math.round((f.projected_ratio ?? 1) * 100)}% · 偏紧`;
    return `按当前速度，重置前预计用到 ${Math.round((f.projected_ratio ?? 0) * 100)}% · 进度正常`;
  }

  function formatMonthDay(iso: string | null): string {
    if (!iso) return "";
    try {
      const d = new Date(iso);
      return Number.isNaN(d.getTime()) ? "" : `${d.getMonth() + 1} 月 ${d.getDate()} 日`;
    } catch {
      return "";
    }
  }

  async function loadData() {
    loading = true;
    try {
      const [quotaData, provData] = await Promise.all([fetchQuota(), fetchProviders()]);
      snapshots = quotaData.items;
      providers = provData;
      // Sync settings forms
      for (const p of provData) {
        const prev = settingsForms[p.provider_id];
        settingsForms[p.provider_id] = {
          enabled: p.enabled,
          plan_type: p.plan_type || "pro",
          // Keep in-progress secret input so a background refresh doesn't wipe it.
          session_token: prev?.session_token ?? "",
          access_key_id: prev?.access_key_id ?? "",
          access_key_secret: prev?.access_key_secret ?? "",
        };
      }
    } catch (e: any) {
      console.warn("加载套餐余量失败:", e);
    } finally {
      loading = false;
    }
  }

  async function handleRefresh() {
    refreshing = true;
    saveMsg = null;
    try {
      const data = await refreshQuota();
      snapshots = data.items;
    } catch (e: any) {
      console.warn("刷新失败:", e);
    } finally {
      refreshing = false;
    }
  }

  async function saveSettings(providerId: string) {
    const form = settingsForms[providerId];
    if (!form) return;
    savingProvider = providerId;
    saveMsg = null;
    try {
      const updates: Partial<{
        enabled: boolean; plan_type: string; session_token: string;
        access_key_id: string; access_key_secret: string;
      }> = { enabled: form.enabled };
      if (providerId === "bailian") {
        // 百炼用 AK/SK 对，无套餐下拉（档位来自 API）；只在非空时发送，避免覆盖已存凭据
        if (form.access_key_id) updates.access_key_id = form.access_key_id;
        if (form.access_key_secret) updates.access_key_secret = form.access_key_secret;
      } else {
        updates.plan_type = form.plan_type;
        // Only send session_token if user typed something (non-empty)
        if (form.session_token) {
          updates.session_token = form.session_token;
        }
      }
      await updateProviderConfig(providerId, updates);
      saveMsg = { provider: providerId, ok: true, text: "已保存" };
      // Reload data
      await loadData();
    } catch (e: any) {
      saveMsg = { provider: providerId, ok: false, text: e.message || "保存失败" };
    } finally {
      savingProvider = null;
    }
  }

  onMount(() => {
    loadData();
  });
</script>

<div class="quota-section">
  <div class="quota-header">
    <div class="flex items-center gap-2">
      <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="var(--primary)" stroke-width="2">
        <path d="M21 16V8a2 2 0 00-1-1.73l-7-4a2 2 0 00-2 0l-7 4A2 2 0 003 8v8a2 2 0 001 1.73l7 4a2 2 0 002 0l7-4A2 2 0 0021 16z"/>
        <path d="M3.27 6.96L12 12.01l8.73-5.05M12 22.08V12"/>
      </svg>
      <h3 class="section-title">套餐余量监控</h3>
      {#if snapshots.length > 0}
        <span class="text-[11px] text-[var(--text-3)]">({snapshots.length}个套餐)</span>
      {/if}
    </div>
    <div class="flex items-center gap-2">
      <button class="refresh-btn" onclick={handleRefresh} disabled={refreshing || loading}>
        <svg class="spin-icon {refreshing ? 'spinning' : ''}" width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
          <path d="M21 2v6h-6M3 12a9 9 0 0 1 15-6.7L21 8M3 22v-6h6M21 12a9 9 0 0 1-15 6.7L3 16"/>
        </svg>
        {refreshing ? "刷新中..." : "刷新"}
      </button>
      <button class="settings-btn" onclick={() => (showSettings = !showSettings)}>
        <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
          <circle cx="12" cy="12" r="3"/>
          <path d="M19.4 15a1.65 1.65 0 00.33 1.82l.06.06a2 2 0 11-2.83 2.83l-.06-.06a1.65 1.65 0 00-1.82-.33 1.65 1.65 0 00-1 1.51V21a2 2 0 11-4 0v-.09a1.65 1.65 0 00-1-1.51 1.65 1.65 0 00-1.82.33l-.06.06a2 2 0 11-2.83-2.83l.06-.06a1.65 1.65 0 00.33-1.82 1.65 1.65 0 00-1.51-1H3a2 2 0 110-4h.09a1.65 1.65 0 001.51-1 1.65 1.65 0 00-.33-1.82l-.06-.06a2 2 0 112.83-2.83l.06.06a1.65 1.65 0 001.82.33H9a1.65 1.65 0 001-1.51V3a2 2 0 114 0v.09a1.65 1.65 0 001 1.51 1.65 1.65 0 001.82-.33l.06-.06a2 2 0 112.83 2.83l-.06.06a1.65 1.65 0 00-.33 1.82V9a1.65 1.65 0 001.51 1H21a2 2 0 110 4h-.09a1.65 1.65 0 00-1.51 1z"/>
        </svg>
        设置
      </button>
    </div>
  </div>

  {#if showSettings}
    <div class="settings-panel">
      {#each providers as p (p.provider_id)}
        {@const form = settingsForms[p.provider_id]}
        {#if form}
          <div class="settings-row">
            <div class="settings-info">
              <span class="font-semibold text-sm">{p.display_name}</span>
              <span class="text-[11px] {p.enabled ? 'text-[var(--green)]' : 'text-[var(--text-3)]'}">
                {p.enabled
                  ? (p.has_credential
                      ? "已启用 · 实时查询"
                      : (p.provider_id === "bailian" ? "已启用 · 待配置 AccessKey" : "已启用 · 估算模式"))
                  : "未启用"}
              </span>
            </div>
            <div class="settings-controls">
              <label class="toggle-label">
                <input type="checkbox" bind:checked={form.enabled} />
                <span class="text-xs">启用</span>
              </label>
              {#if p.provider_id === "bailian"}
                <input
                  type="password"
                  placeholder="AccessKey ID"
                  bind:value={form.access_key_id}
                  class="token-input ak-input"
                />
                <input
                  type="password"
                  placeholder="AccessKey Secret"
                  bind:value={form.access_key_secret}
                  class="token-input ak-input"
                />
              {:else}
                <select bind:value={form.plan_type} class="plan-select">
                  {#if p.provider_id === "zhipu"}
                    <option value="lite">Lite</option>
                    <option value="pro">Pro</option>
                    <option value="max">Max</option>
                  {:else if p.provider_id === "xiaomi"}
                    <option value="lite">Lite</option>
                    <option value="standard">Standard</option>
                    <option value="pro">Pro</option>
                    <option value="max">Max</option>
                  {/if}
                </select>
                <input
                  type="password"
                  placeholder={p.provider_id === "zhipu" ? "API Key / Session Token" : "Cookie"}
                  bind:value={form.session_token}
                  class="token-input"
                />
              {/if}
              <button class="save-btn" disabled={savingProvider === p.provider_id} onclick={() => saveSettings(p.provider_id)}>
                {savingProvider === p.provider_id ? "保存中..." : "保存"}
              </button>
            </div>
            {#if saveMsg && saveMsg.provider === p.provider_id}
              <span class="text-xs {saveMsg.ok ? 'text-[var(--green)]' : 'text-[var(--red)]'}">{saveMsg.text}</span>
            {/if}
          </div>
        {/if}
      {/each}
      <div class="settings-hint">
        <span class="text-[11px] text-[var(--text-3)]">
          <strong>智谱：</strong>填 API Key 可实时查询套餐使用率（Coding Plan 官方接口，推荐）；填 bigmodel.cn 浏览器 Session Token 还能获取现金余额与到期时间。凭据由你手动填写，仅保存在本地 config。<br />
          <strong>小米：</strong>必须从 Network 面板复制完整 Cookie（包含 HttpOnly 的 serviceToken），document.cookie 拿不到。<br />
          <strong>百炼：</strong>查询团队版各席位额度与重置时间。AccessKey 需由管理员在阿里云主账号下创建 RAM 子用户生成（建议仅授百炼只读权限），一次填写长期可用；凭据仅保存在本地 config。
        </span>
      </div>
    </div>
  {/if}

  {#if loading}
    <div class="loading-area">
      <span class="text-xs text-[var(--text-3)]">加载套餐数据...</span>
    </div>
  {:else if snapshots.length === 0}
    <div class="empty-area">
      <span class="text-xs text-[var(--text-3)]">未启用任何套餐监控，请点击"设置"启用</span>
    </div>
  {:else}
    <div class="cards-grid">
      {#each snapshots as snap (snap.provider)}
        {@const sl = sourceLabel(snap.source)}
        {@const allWindows = [snap.main_window, ...snap.extra_windows].filter((w) => w !== null) as QuotaWindow[]}
        <div class="quota-card">
          <div class="card-top">
            <div>
              <span class="card-title">{snap.display_name}</span>
              <span class="plan-badge plan-{snap.plan_type}">{snap.plan_name}</span>
            </div>
            <span class="source-badge" style="color: {sl.color}; border-color: {sl.color};">{sl.text}</span>
          </div>

          {#if snap.error}
            <div class="error-box">
              <span class="text-[11px] text-[var(--red)]">{snap.error}</span>
            </div>
          {/if}

          <div class="windows-area">
            {#each allWindows as win, idx (idx)}
              {@const pct = Math.min(100, win.ratio * 100)}
              {@const color = ratioColor(win.ratio)}
              <div class="window-item">
                <div class="window-header">
                  <span class="window-label">{win.label || windowLabel(snap, idx)}</span>
                  <span class="window-value">
                    {formatNumber(win.used, win.unit)} / {formatNumber(win.total, win.unit)}
                    <span class="text-[var(--text-3)] text-[10px] ml-1">{win.unit}</span>
                  </span>
                </div>
                <div class="progress-bar">
                  <div class="progress-fill" style="width: {pct}%; background: {color};"></div>
                </div>
                <div class="window-footer">
                  <span class="text-[10px] text-[var(--text-3)]">{pct.toFixed(1)}% 已用</span>
                  {#if win.reset_at}
                    <span class="text-[10px] text-[var(--text-3)]">重置: {formatResetTime(win.reset_at)}</span>
                  {/if}
                </div>
                {#if win.forecast && win.forecast.verdict !== "unknown"}
                  <div class="forecast fc-{win.forecast.verdict}">
                    <span class="fc-dot"></span>
                    {forecastText(win.forecast)}
                  </div>
                {/if}
              </div>
            {/each}
          </div>

          <div class="card-bottom">
            {#if snap.balance !== null}
              <span class="text-[10px] text-[var(--text-3)]">余额: ¥{snap.balance.toFixed(2)}</span>
            {/if}
            {#if snap.free_balance !== null}
              <span class="text-[10px] text-[var(--text-3)]">赠金: ¥{snap.free_balance.toFixed(2)}</span>
            {/if}
            {#if snap.expires_at}
              <span class="text-[10px] text-[var(--text-3)]">到期: {snap.expires_at.slice(0, 10)}</span>
            {/if}
          </div>

          {#if snap.model_multipliers.length > 0}
            <div class="multipliers-area">
              {#if snap.multiplier_note}
                <div class="mult-note">{snap.multiplier_note}</div>
              {/if}
              {#each snap.model_multipliers as mult (mult.model)}
                {@const offWindow = mult.off_peak < 1 ? offPeakWindow(mult.peak_hours) : null}
                <span class="mult-badge" title={mult.rate_unit ? `输入/缓存/输出（${mult.rate_unit}）` : ""}>
                  {mult.model}
                  {#if mult.tag}
                    <span class="mult-coeff green">{mult.tag}</span>
                  {/if}
                  {#if mult.input_rate !== null}
                    <span class="mult-coeff">{mult.input_rate}/{mult.cached_rate}/{mult.output_rate}</span>
                  {:else}
                    {#if mult.peak !== 1}
                      <span class="mult-coeff">{mult.peak_hours ? `高峰(${mult.peak_hours})` : "高峰"}{mult.peak}x</span>
                    {/if}
                    {#if mult.off_peak !== 1}
                      {#if mult.off_peak < 1 && offWindow}
                        <span class="mult-coeff green">{mult.off_peak_label || "夜间"}({offWindow}){mult.off_peak}x</span>
                      {:else}
                        <span class="mult-coeff">{mult.off_peak_label || "夜间"}{mult.off_peak}x</span>
                      {/if}
                    {/if}
                    {#if mult.peak === 1 && mult.off_peak === 1}
                      <span class="mult-coeff">1x</span>
                    {/if}
                  {/if}
                </span>
              {/each}
              {#if snap.multiplier_updated_at}
                <div class="mult-updated">倍率数据更新于 {formatLocalDate(snap.multiplier_updated_at)}</div>
              {/if}
            </div>
          {/if}
        </div>
      {/each}
    </div>
  {/if}
</div>

<style>
  .quota-section {
    background: var(--card);
    border: 1px solid var(--border);
    border-radius: 12px;
    padding: 16px 20px;
  }
  .quota-header {
    display: flex;
    align-items: center;
    justify-content: space-between;
    margin-bottom: 14px;
    flex-wrap: wrap;
    gap: 8px;
  }
  .section-title {
    font-size: 14px;
    font-weight: 600;
  }
  .refresh-btn, .settings-btn {
    display: inline-flex;
    align-items: center;
    gap: 5px;
    padding: 5px 12px;
    border-radius: 6px;
    font-size: 12px;
    cursor: pointer;
    transition: all 0.15s;
    border: 1px solid var(--border);
    background: transparent;
    color: var(--text-2);
  }
  .refresh-btn:hover:not(:disabled), .settings-btn:hover {
    border-color: var(--primary);
    color: var(--primary);
  }
  .refresh-btn:disabled {
    opacity: 0.5;
    cursor: not-allowed;
  }
  .spin-icon.spinning {
    animation: spin 0.8s linear infinite;
  }
  @keyframes spin {
    from { transform: rotate(0deg); }
    to { transform: rotate(360deg); }
  }

  /* Settings panel */
  .settings-panel {
    border-top: 1px solid var(--border);
    padding-top: 14px;
    margin-bottom: 14px;
    display: flex;
    flex-direction: column;
    gap: 12px;
  }
  .settings-row {
    display: flex;
    align-items: center;
    gap: 12px;
    flex-wrap: wrap;
  }
  .settings-info {
    display: flex;
    flex-direction: column;
    min-width: 160px;
  }
  .settings-controls {
    display: flex;
    align-items: center;
    gap: 8px;
    flex-wrap: wrap;
  }
  .toggle-label {
    display: flex;
    align-items: center;
    gap: 4px;
    cursor: pointer;
    color: var(--text-2);
  }
  .plan-select {
    background: var(--bg);
    border: 1px solid var(--border);
    border-radius: 4px;
    padding: 4px 8px;
    font-size: 12px;
    color: var(--text);
    outline: none;
  }
  .token-input {
    background: var(--bg);
    border: 1px solid var(--border);
    border-radius: 4px;
    padding: 4px 10px;
    font-size: 12px;
    color: var(--text);
    outline: none;
    width: 200px;
  }
  .token-input:focus {
    border-color: var(--primary);
  }
  .ak-input {
    width: 160px;
  }
  .settings-hint {
    padding-top: 4px;
    font-size: 11px;
  }

  /* Cards */
  .cards-grid {
    display: grid;
    /* auto-fit: 套餐少时卡片伸展填充可用宽度，不留空轨道 */
    grid-template-columns: repeat(auto-fit, minmax(320px, 1fr));
    gap: 14px;
  }
  .quota-card {
    background: var(--bg);
    border: 1px solid var(--border);
    border-radius: 10px;
    padding: 14px 16px;
    display: flex;
    flex-direction: column;
    gap: 10px;
  }
  .card-top {
    display: flex;
    align-items: center;
    justify-content: space-between;
  }
  .card-title {
    font-size: 13px;
    font-weight: 600;
    margin-right: 8px;
  }
  .plan-badge {
    display: inline-block;
    padding: 1px 8px;
    border-radius: 4px;
    font-size: 11px;
    font-weight: 500;
  }
  .plan-lite { background: rgba(148, 163, 184, 0.2); color: var(--text-2); }
  .plan-standard { background: rgba(59, 130, 246, 0.2); color: var(--blue); }
  .plan-pro { background: rgba(var(--primary-rgb), 0.2); color: var(--primary-hover); }
  .plan-max { background: rgba(139, 92, 246, 0.2); color: var(--purple); }
  .plan-team { background: rgba(249, 115, 22, 0.18); color: var(--amber); }
  .source-badge {
    font-size: 10px;
    font-weight: 500;
    padding: 1px 7px;
    border-radius: 3px;
    border: 1px solid;
  }

  .error-box {
    background: rgba(var(--red-rgb), 0.1);
    border: 1px solid rgba(var(--red-rgb), 0.3);
    border-radius: 4px;
    padding: 5px 8px;
  }

  .windows-area {
    display: flex;
    flex-direction: column;
    gap: 8px;
  }
  .window-item {
    display: flex;
    flex-direction: column;
    gap: 3px;
  }
  .window-header {
    display: flex;
    align-items: center;
    justify-content: space-between;
  }
  .window-label {
    font-size: 11px;
    color: var(--text-2);
  }
  .window-value {
    font-size: 12px;
    font-weight: 500;
    color: var(--text);
  }
  .progress-bar {
    height: 6px;
    background: rgba(var(--border-rgb), 0.4);
    border-radius: 3px;
    overflow: hidden;
  }
  .progress-fill {
    height: 100%;
    border-radius: 3px;
    transition: width 0.5s ease;
  }
  .window-footer {
    display: flex;
    justify-content: space-between;
  }
  .card-bottom {
    display: flex;
    gap: 12px;
    flex-wrap: wrap;
    padding-top: 4px;
    border-top: 1px solid rgba(var(--border-rgb), 0.3);
  }
  .multipliers-area {
    display: flex;
    gap: 6px;
    flex-wrap: wrap;
  }
  .mult-note, .mult-updated {
    flex-basis: 100%;
    font-size: 10px;
    color: var(--text-3);
    line-height: 1.5;
  }
  .mult-badge {
    font-size: 10px;
    padding: 2px 6px;
    background: rgba(var(--amber-rgb), 0.1);
    border: 1px solid rgba(var(--amber-rgb), 0.3);
    border-radius: 3px;
    color: var(--amber);
    display: flex;
    align-items: center;
    gap: 3px;
  }
  .mult-coeff {
    font-weight: 600;
  }
  .mult-coeff.green {
    color: var(--green);
  }

  .loading-area, .empty-area {
    padding: 20px 0;
    text-align: center;
  }
  .save-btn {
    padding: 4px 14px;
    border-radius: 4px;
    font-size: 12px;
    cursor: pointer;
    border: none;
    background: var(--primary);
    color: var(--on-primary);
    transition: opacity 0.2s;
  }
  .save-btn:hover:not(:disabled) {
    opacity: 0.85;
  }
  .save-btn:disabled {
    opacity: 0.5;
    cursor: not-allowed;
  }
  /* 用量预测行：按当前速度够不够用到重置 */
  .forecast {
    margin-top: 7px;
    display: flex;
    align-items: center;
    gap: 6px;
    font-size: 11px;
    color: var(--text-2);
    animation: forecast-in .4s cubic-bezier(.2, .7, .3, 1) backwards;
  }
  @keyframes forecast-in { from { opacity: 0; transform: translateY(3px); } }
  .fc-dot { width: 6px; height: 6px; border-radius: 50%; background: var(--green); flex: none; }
  .fc-tight { color: var(--amber); }
  .fc-tight .fc-dot { background: var(--amber); }
  .fc-over, .fc-exhausted { color: var(--red); font-weight: 600; }
  .fc-over .fc-dot, .fc-exhausted .fc-dot { background: var(--red); animation: fc-pulse 1.6s ease-in-out infinite; }
  @keyframes fc-pulse { 50% { opacity: .4; } }
</style>
