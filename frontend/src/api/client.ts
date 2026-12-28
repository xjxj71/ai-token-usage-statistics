import type { SummaryResponse, UsageResponse, ModelInfo, TrendResponse, CacheRatioResponse, QuotaResponse, ProviderInfo, SessionsResponse, ReportResponse } from "../types";

const BASE = "/api";
const FETCH_TIMEOUT_MS = 15_000;

export async function fetchWithTimeout(url: string, options: RequestInit = {}): Promise<Response> {
  const controller = new AbortController();
  const timeout = setTimeout(() => controller.abort(), FETCH_TIMEOUT_MS);
  try {
    return await fetch(url, { ...options, signal: controller.signal });
  } catch (error: unknown) {
    if (error instanceof DOMException && error.name === "AbortError") {
      throw new Error(`请求超时 (${FETCH_TIMEOUT_MS / 1000}s)`);
    }
    throw error;
  } finally {
    clearTimeout(timeout);
  }
}

export async function fetchSummary(params: Record<string, string>): Promise<SummaryResponse> {
  const qs = new URLSearchParams(params).toString();
  const res = await fetchWithTimeout(`${BASE}/summary${qs ? `?${qs}` : ""}`);
  if (!res.ok) throw new Error(`汇总数据请求失败: ${res.status}`);
  return (await res.json()) as SummaryResponse;
}

export async function fetchUsage(params: Record<string, string>): Promise<UsageResponse> {
  const qs = new URLSearchParams(params).toString();
  const res = await fetchWithTimeout(`${BASE}/usage${qs ? `?${qs}` : ""}`);
  if (!res.ok) throw new Error(`使用记录请求失败: ${res.status}`);
  return (await res.json()) as UsageResponse;
}

export async function fetchSessions(params: Record<string, string>): Promise<SessionsResponse> {
  const qs = new URLSearchParams(params).toString();
  const res = await fetchWithTimeout(`${BASE}/sessions${qs ? `?${qs}` : ""}`);
  if (!res.ok) throw new Error(`会话列表请求失败: ${res.status}`);
  return (await res.json()) as SessionsResponse;
}

export async function fetchReport(params: Record<string, string>): Promise<ReportResponse> {
  const qs = new URLSearchParams(params).toString();
  const res = await fetchWithTimeout(`${BASE}/report${qs ? `?${qs}` : ""}`);
  if (!res.ok) throw new Error(`报告请求失败: ${res.status}`);
  return (await res.json()) as ReportResponse;
}

export async function fetchModels(): Promise<string[]> {
  const res = await fetchWithTimeout(`${BASE}/models`);
  if (!res.ok) throw new Error(`模型列表请求失败: ${res.status}`);
  const data = (await res.json()) as ModelInfo[];
  return data.map(m => m.model);
}

export async function fetchAgents(): Promise<string[]> {
  const res = await fetchWithTimeout(`${BASE}/agents`);
  if (!res.ok) throw new Error(`Agent 列表请求失败: ${res.status}`);
  return (await res.json()) as string[];
}

export async function fetchProjects(): Promise<string[]> {
  const res = await fetchWithTimeout(`${BASE}/projects`);
  if (!res.ok) throw new Error(`项目列表请求失败: ${res.status}`);
  return (await res.json()) as string[];
}

export function createEventSource(
  onMessage: (data: unknown) => void,
  onError?: () => void,
  onOpen?: () => void,
  onEvent?: (data: any) => void,
): { close: () => void } {
  const DEBOUNCE_MS = 3000;
  // When the server closes the stream for good (polling disabled), probe
  // at low frequency instead of letting EventSource retry every ~3s forever.
  const PROBE_MS = 60_000;

  let es: EventSource | null = null;
  let debounceTimer: ReturnType<typeof setTimeout> | null = null;
  let probeTimer: ReturnType<typeof setTimeout> | null = null;
  let closed = false;

  const clearDebounce = () => {
    if (debounceTimer) {
      clearTimeout(debounceTimer);
      debounceTimer = null;
    }
  };

  const scheduleProbe = () => {
    if (closed || probeTimer) return;
    probeTimer = setTimeout(() => {
      probeTimer = null;
      if (!closed) connect();
    }, PROBE_MS);
  };

  function connect() {
    es = new EventSource(`${BASE}/stream`);

    es.addEventListener("open", () => {
      onOpen?.();
    });

    es.addEventListener("message", (event: MessageEvent) => {
      try {
        const parsed = JSON.parse(event.data);
        if (parsed?.type === "polling_disabled") {
          // Server ended the stream; EventSource would treat that as an
          // error and reconnect every ~3s indefinitely. Close and probe.
          es?.close();
          es = null;
          clearDebounce();
          onError?.();
          scheduleProbe();
          return;
        }
        // Typed events for the widget / theme sync (agent_status,
        // settings_changed). new_records keeps its debounced path below.
        // Isolated: a consumer throwing must not skip the new_records
        // debounce scheduling or be misreported as a parse error.
        try {
          onEvent?.(parsed);
        } catch (e) {
          console.warn("SSE event handler error:", e);
        }
        // Heartbeats (no new data) keep the connection alive — reloading the
        // whole dashboard on each of them burned CPU around the clock in the
        // packaged tray app, whose tab stays open for days.
        if (parsed?.type !== "new_records") return;
        clearDebounce();
        debounceTimer = setTimeout(() => {
          debounceTimer = null;
          onMessage(parsed);
        }, DEBOUNCE_MS);
      } catch (e: unknown) {
        console.warn("SSE parse error:", e);
      }
    });

    es.addEventListener("error", () => {
      // A drop inside the debounce window must not discard the pending
      // refresh: the server only sends new_records on the NEXT change, so
      // an idle user would stare at stale data indefinitely.
      if (debounceTimer) {
        clearDebounce();
        onMessage({ type: "new_records" });
      }
      onError?.();
      // CONNECTING → EventSource retries on its own; CLOSED (server sent a
      // non-retryable status, or we closed it) → probe at low frequency.
      if (es?.readyState === EventSource.CLOSED) scheduleProbe();
    });
  }

  connect();

  return {
    close: () => {
      closed = true;
      clearDebounce();
      if (probeTimer) {
        clearTimeout(probeTimer);
        probeTimer = null;
      }
      es?.close();
    },
  };
}

export async function fetchTrend(params: Record<string, string>): Promise<TrendResponse> {
  const qs = new URLSearchParams(params).toString();
  const res = await fetchWithTimeout(`${BASE}/trend${qs ? `?${qs}` : ""}`);
  if (!res.ok) throw new Error(`趋势数据请求失败: ${res.status}`);
  return (await res.json()) as TrendResponse;
}

export async function fetchCacheRatio(params: Record<string, string>): Promise<CacheRatioResponse> {
  const qs = new URLSearchParams(params).toString();
  const res = await fetchWithTimeout(`${BASE}/cache-ratio${qs ? `?${qs}` : ""}`);
  if (!res.ok) throw new Error(`缓存率数据请求失败: ${res.status}`);
  return (await res.json()) as CacheRatioResponse;
}

export async function fetchQuota(): Promise<QuotaResponse> {
  const res = await fetchWithTimeout(`${BASE}/quota`);
  if (!res.ok) throw new Error(`套餐余量请求失败: ${res.status}`);
  return (await res.json()) as QuotaResponse;
}

export async function refreshQuota(): Promise<QuotaResponse> {
  const res = await fetchWithTimeout(`${BASE}/quota/refresh`, { method: "POST" });
  if (!res.ok) throw new Error(`刷新套餐余量失败: ${res.status}`);
  return (await res.json()) as QuotaResponse;
}

export async function fetchProviders(): Promise<ProviderInfo[]> {
  const res = await fetchWithTimeout(`${BASE}/quota/providers`);
  if (!res.ok) throw new Error(`Provider 列表请求失败: ${res.status}`);
  return (await res.json()) as ProviderInfo[];
}

export interface ConfigResponse {
  usd_to_cny_rate: number;
  rate_source: string;
  rate_updated_at: string | null;
}

export async function fetchConfig(): Promise<ConfigResponse> {
  const res = await fetchWithTimeout(`${BASE}/config`);
  if (!res.ok) throw new Error(`配置请求失败: ${res.status}`);
  return (await res.json()) as ConfigResponse;
}

export async function refreshExchangeRate(): Promise<ConfigResponse> {
  const res = await fetchWithTimeout(`${BASE}/config/exchange-rate/refresh`, { method: "POST" });
  if (!res.ok) {
    const err = await res.json().catch(() => ({ detail: res.statusText }));
    throw new Error(err.detail || "刷新汇率失败");
  }
  return (await res.json()) as ConfigResponse;
}

export async function updateProviderConfig(
  provider: string,
  config: Partial<{
    enabled: boolean;
    plan_type: string;
    session_token: string;
    access_key_id: string;
    access_key_secret: string;
  }>,
): Promise<{ status: string }> {
  const res = await fetchWithTimeout(`${BASE}/quota/config`, {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ provider, ...config }),
  });
  if (!res.ok) {
    const err = await res.json().catch(() => ({ detail: res.statusText }));
    throw new Error(err.detail || "更新配置失败");
  }
  return (await res.json()) as { status: string };
}

// ── Data management (retention / backups) ────────────────────

export interface DataSettings {
  retention_days: number;
  backup_keep: number;
  auto_backup: boolean;
}

export interface BackupInfo {
  name: string;
  size_bytes: number;
  created_at: string;
}

async function parseErr(res: Response, fallback: string): Promise<Error> {
  const err = await res.json().catch(() => ({ detail: res.statusText }));
  return new Error(err.detail || fallback);
}

export async function fetchDataSettings(): Promise<DataSettings> {
  const res = await fetchWithTimeout(`${BASE}/config/data`);
  if (!res.ok) throw await parseErr(res, "数据管理配置请求失败");
  return (await res.json()) as DataSettings;
}

export async function updateDataSettings(
  settings: Partial<DataSettings>,
): Promise<{ status: string; settings: DataSettings }> {
  const res = await fetchWithTimeout(`${BASE}/config/data`, {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(settings),
  });
  if (!res.ok) throw await parseErr(res, "保存设置失败");
  return (await res.json()) as { status: string; settings: DataSettings };
}

export async function createBackup(): Promise<BackupInfo> {
  const res = await fetchWithTimeout(`${BASE}/backup`, { method: "POST" });
  if (!res.ok) throw await parseErr(res, "备份失败");
  return (await res.json()).backup;
}

export async function fetchBackups(): Promise<BackupInfo[]> {
  const res = await fetchWithTimeout(`${BASE}/backups`);
  if (!res.ok) throw await parseErr(res, "备份列表请求失败");
  return (await res.json()).items;
}

export async function deleteBackup(name: string): Promise<void> {
  const res = await fetchWithTimeout(`${BASE}/backups/${encodeURIComponent(name)}`, {
    method: "DELETE",
  });
  if (!res.ok) throw await parseErr(res, "删除备份失败");
}

export interface CleanupResult {
  retention_days?: number;
  cutoff?: string;
  archived_rows?: number;
  deleted_rows?: number;
  disabled?: boolean;
}

export async function runCleanup(days?: number): Promise<CleanupResult> {
  const qs = days ? `?days=${days}` : "";
  const res = await fetchWithTimeout(`${BASE}/maintenance/cleanup${qs}`, { method: "POST" });
  if (!res.ok) throw await parseErr(res, "清理失败");
  return (await res.json()).result;
}

// ── Desktop widget ─────────────────────────────────────────

export interface AgentStatusItem {
  agent: string;
  state: "running" | "completed" | "idle";
  last_activity: string | null;
  source: string;
  /** 监控首次检测到 running 的时刻（ISO8601 UTC）；状态持续期间不变，null=未知 */
  running_since: string | null;
  /** 运行→非运行跳变时刻（ISO8601 UTC）；null=未知（completed 可回退 last_activity） */
  completed_at: string | null;
}

export interface AgentStatusResponse {
  generated_at: string;
  agents: AgentStatusItem[];
}

// ── Data-source (collector) health ─────────────────────────

export type CollectorStatus = "ok" | "idle" | "error" | "pending";

export interface CollectorHealthItem {
  agent: string;
  status: CollectorStatus;
  /** 人类可读说明：错误信息 / 「N 天无新数据」；正常时为 null */
  detail: string | null;
  consecutive_failures: number;
  last_attempt_at: string | null;
  last_success_at: string | null;
  last_error: string | null;
  last_error_at: string | null;
  records_last_cycle: number;
  rows_changed_last_cycle: number;
  total_records: number;
  newest_record_at: string | null;
}

export interface CollectorHealthResponse {
  generated_at: string;
  polling_active: boolean;
  poll_interval_seconds: number;
  last_cycle_at: string | null;
  cycle_stalled: boolean;
  summary: Record<CollectorStatus, number>;
  items: CollectorHealthItem[];
}

export async function fetchCollectorHealth(): Promise<CollectorHealthResponse> {
  const res = await fetchWithTimeout(`${BASE}/collectors/health`);
  if (!res.ok) throw new Error(`数据源状态请求失败: ${res.status}`);
  return (await res.json()) as CollectorHealthResponse;
}

export interface WidgetBounds {
  x: number;
  y: number;
  width: number;
  height: number;
}

export type WidgetDockEdge = "left" | "right" | "top";

export interface WidgetDock {
  edge: WidgetDockEdge;
  monitor: string;
  offset: number;
}

export interface WidgetSettings {
  cards: string[];
  agents: string[];
  on_top: boolean;
  bounds: WidgetBounds | null;
  opacity: number;
  auto_dock: boolean;
  dock: WidgetDock | null;
  hotkey: string | null;
}

export async function fetchAgentStatus(): Promise<AgentStatusResponse> {
  const res = await fetchWithTimeout(`${BASE}/agent-status`);
  if (!res.ok) throw new Error(`Agent 状态请求失败: ${res.status}`);
  return (await res.json()) as AgentStatusResponse;
}

export async function fetchWidgetSettings(): Promise<WidgetSettings> {
  const res = await fetchWithTimeout(`${BASE}/widget/settings`);
  if (!res.ok) throw new Error(`小组件设置请求失败: ${res.status}`);
  return (await res.json()) as WidgetSettings;
}

export async function updateWidgetSettings(patch: Partial<WidgetSettings>): Promise<WidgetSettings> {
  const res = await fetchWithTimeout(`${BASE}/widget/settings`, {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(patch),
  });
  if (!res.ok) throw await parseErr(res, "保存小组件设置失败");
  return (await res.json()).settings as WidgetSettings;
}

export async function fetchTheme(): Promise<string> {
  const res = await fetchWithTimeout(`${BASE}/theme`);
  if (!res.ok) throw new Error(`主题请求失败: ${res.status}`);
  return (await res.json()).theme as string;
}

export async function updateTheme(theme: string): Promise<void> {
  const res = await fetchWithTimeout(`${BASE}/theme`, {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ theme }),
  });
  if (!res.ok) {
    const err = await res.json().catch(() => ({ detail: res.statusText }));
    console.warn("主题同步失败:", err.detail || res.status);
  }
}
