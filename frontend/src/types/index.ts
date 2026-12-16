export interface TokenRecord {
  id: number;
  timestamp: string;
  agent: string;
  model: string;
  session_id: string;
  project: string;
  input_tokens: number;
  output_tokens: number;
  cache_read_tokens: number;
  cache_write_tokens: number;
  reasoning_tokens: number;
  cost_usd: number;
}

export interface SummaryTotals {
  total_tokens: number;
  input_tokens: number;
  output_tokens: number;
  cache_read_tokens: number;
  cache_write_tokens: number;
  cache_tokens: number;
  reasoning_tokens: number;
  cost_usd: number;
  call_count: number;
}

export interface SummaryResponse extends SummaryTotals {
  /** Totals of the equal-length previous period (only with compare=true). */
  previous?: SummaryTotals | null;
  breakdown: BreakdownItem[];
}

export interface BreakdownItem {
  agent: string;
  model: string;
  project: string;
  input_tokens: number;
  output_tokens: number;
  cache_read_tokens: number;
  cache_write_tokens: number;
  cost_usd: number;
  call_count: number;
}

export interface UsageResponse {
  items: TokenRecord[];
  total: number;
  page: number;
}

/** 会话列表的服务端排序键 */
export type SessionSort = "last_activity" | "tokens" | "cost" | "requests";

export interface SessionItem {
  agent: string;
  session_id: string;
  project: string;
  models: string[];
  first_ts: string;
  last_ts: string;
  input_tokens: number;
  output_tokens: number;
  cache_read_tokens: number;
  cache_write_tokens: number;
  reasoning_tokens: number;
  cost_usd: number;
  call_count: number;
  /** 四类 token 合计 */
  total_tokens?: number;
  /** 首末请求间隔（秒） */
  duration_seconds?: number;
  /** 缓存读取 / (输入 + 缓存)，与缓存率图表同一口径 */
  cache_ratio?: number;
  /** running = 所属 Agent 正在运行且这是它最新的会话；recent = 10 分钟内有活动 */
  activity?: "running" | "recent" | "ended";
}

export interface SessionsResponse {
  items: SessionItem[];
  total: number;
  page: number;
}

export interface ModelInfo {
  model: string;
  input_price: number;
  output_price: number;
  cache_read_price: number;
  cache_write_price: number;
}

export type TimeRange = "today" | "7d" | "30d" | "custom";

export interface FilterState {
  range: TimeRange;
  from?: string;
  to?: string;
  agents: string[];
  models: string[];
  projects: string[];
}

export interface TrendPoint {
  date: string;
  name: string;
  total_tokens: number;
}

export interface TrendSeries {
  name: string;
  data: number[];
}

export interface TrendResponse {
  dates: string[];
  series: TrendSeries[];
}

export interface CacheRatioItem {
  agent: string;
  model: string;
  total_tokens: number;
  cache_read_tokens: number;
  cache_ratio: number;
}

export interface CacheRatioResponse {
  overall_cache_ratio: number;
  items: CacheRatioItem[];
}

// ── Quota Monitoring ──────────────────────────────────────

export interface QuotaForecast {
  /** unknown = 周期刚开始，数据不足 */
  verdict: "on_track" | "tight" | "over" | "exhausted" | "unknown";
  period_hours: number;
  /** 本周期已过去的比例 0–1 */
  elapsed_ratio: number;
  /** 按当前速度推算到重置时的用量比例 0–1 */
  projected_ratio: number | null;
  /** 距离用完的秒数（仅 verdict=over 时有值） */
  seconds_to_empty: number | null;
  exhaust_at: string | null;
}

export interface QuotaWindow {
  used: number;
  total: number;
  remaining: number;
  ratio: number;
  unit: string;
  reset_at: string | null;
  label?: string | null; // 自定义窗口标签（如百炼席位名），缺省时按 provider 推断
  /** 按当前消耗速度的预测；窗口缺少周期长度或数据不足时为 null */
  forecast?: QuotaForecast | null;
}

export interface ModelMultiplier {
  model: string;
  peak: number;
  off_peak: number;
  peak_hours: string;
  off_peak_label: string;
  input_rate: number | null;
  cached_rate: number | null;
  output_rate: number | null;
  rate_unit: string;
  tag: string; // e.g. "限时" when the vendor marks the rate as a limited-time offer
}

export interface QuotaSnapshot {
  provider: string;
  display_name: string;
  plan_name: string;
  plan_type: string;
  main_window: QuotaWindow | null;
  extra_windows: QuotaWindow[];
  balance: number | null;
  free_balance: number | null;
  model_multipliers: ModelMultiplier[];
  multiplier_note: string;
  multiplier_source: string; // "live" | "cache" | "defaults"
  multiplier_updated_at: string;
  expires_at: string | null;
  auto_renew: boolean | null;
  fetched_at: string;
  source: string; // "api" | "estimate" | "error"
  error: string | null;
}

export interface QuotaResponse {
  items: QuotaSnapshot[];
  total: number;
}

export interface ProviderInfo {
  provider_id: string;
  display_name: string;
  enabled: boolean;
  has_credential: boolean;
  plan_type: string;
}

// ── Report ────────────────────────────────────────────────

export interface ReportTopItem {
  name: string;
  total_tokens: number;
  cost_usd: number;
  call_count: number;
}

export interface ReportQuotaItem {
  provider: string;
  display_name: string;
  plan_name: string;
  source: string;
  used: number | null;
  total: number | null;
  remaining: number | null;
  unit: string;
  reset_at: string | null;
}

export interface ReportResponse {
  range: string;
  label: string;
  from: string;
  to: string;
  totals: SummaryTotals;
  previous: SummaryTotals;
  top_agents: ReportTopItem[];
  top_models: ReportTopItem[];
  top_projects: ReportTopItem[];
  quota: ReportQuotaItem[];
  markdown: string;
}
