// 主题系统：所有颜色定义在 app.css 的 CSS 变量里（:root = classic，
// [data-theme=...] 覆盖），这里只负责切换、持久化，以及给 ECharts 提供
// 运行时调色板（ECharts 不认识 var(--x)，需要从 computed style 取值）。
// chartPalette()/agentColor() 内部读取 themeState.current，因此在 $effect
// 或模板中调用它们会随主题切换自动重算。

import { fetchTheme, updateTheme } from "./api/client";

export type ThemeId = "classic" | "obsidian" | "daylight" | "amber" | "neon";

export const THEME_LIST: { id: ThemeId; label: string; hint: string; dot: string }[] = [
  { id: "classic", label: "经典深色", hint: "原默认 · 靛蓝石板", dot: "#6366F1" },
  { id: "obsidian", label: "曜石 Obsidian", hint: "石墨玻璃 · 青紫点缀", dot: "#22D3EE" },
  { id: "daylight", label: "晨雾 Daylight", hint: "浅色清爽 · 柔和阴影", dot: "#5B5BD6" },
  { id: "amber", label: "暖砂 Warm Sand", hint: "默认 · 暖纸莫兰迪", dot: "#C2571B" },
  { id: "neon", label: "霓虹 Neon", hint: "赛博光效 · 等宽数字", dot: "#FF2E97" },
];

const STORAGE_KEY = "token-stat-theme";
const VALID = new Set(THEME_LIST.map((t) => t.id));

function initialTheme(): ThemeId {
  try {
    const saved = localStorage.getItem(STORAGE_KEY);
    if (saved && VALID.has(saved as ThemeId)) return saved as ThemeId;
  } catch {
    // localStorage 不可用时退回默认
  }
  return "amber";
}

export const themeState = $state({ current: initialTheme() });

/** 应用远端（SSE）主题：只写本地，不再 PUT，避免回环 */
export function applyRemoteTheme(id: string) {
  if (!VALID.has(id as ThemeId) || id === themeState.current) return;
  document.documentElement.dataset.theme = id;
  try {
    localStorage.setItem(STORAGE_KEY, id);
  } catch {
    // 忽略持久化失败
  }
  themeState.current = id as ThemeId;
}

// PUT latest-wins 串行队列：快速连续切主题时只保留最新意图，
// 避免多个 PUT 乱序到达后端导致最终值不是用户最后选的主题。
let themePutInFlight = false;
let pendingTheme: ThemeId | null = null;

function putThemeLatestWins(id: ThemeId) {
  if (themePutInFlight) {
    pendingTheme = id; // 只保留最新意图
    return;
  }
  themePutInFlight = true;
  updateTheme(id)
    .catch(() => {})
    .finally(() => {
      themePutInFlight = false;
      if (pendingTheme !== null) {
        const next = pendingTheme;
        pendingTheme = null;
        putThemeLatestWins(next);
      }
    });
}

export function setTheme(id: ThemeId) {
  applyRemoteTheme(id);
  // 同步到后端：小组件（WebView2 独立 profile，localStorage 不共享）靠 SSE 跟随
  putThemeLatestWins(id);
}

// GET 单调序号防护：并发 sync 时旧响应后到不得覆盖新值。
let themeFetchSeq = 0;

/** SSE settings_changed(theme) 或启动时调用：重读后端主题，仅应用最新一次请求的结果 */
export function syncThemeFromBackend() {
  // 自身 PUT 在途/待发送时跳过回声同步，避免发起端被瞬态回改（任务 9 审查建议）
  if (themePutInFlight || pendingTheme !== null) return;
  const seq = ++themeFetchSeq;
  fetchTheme()
    .then((t) => {
      if (seq === themeFetchSeq) applyRemoteTheme(t);
    })
    .catch(() => {});
}

function cssVar(name: string): string {
  return getComputedStyle(document.documentElement).getPropertyValue(name).trim();
}

export interface ChartPalette {
  series: string[];
  text: string;
  text2: string;
  text3: string;
  axis: string;
  split: string;
  card: string;
  tooltipBg: string;
  tooltipBorder: string;
  tooltipText: string;
  barFrom: string;
  barTo: string;
  projectFrom: string;
  projectTo: string;
  stackInput: string;
  stackOutput: string;
  stackCache: string;
}

// 调色板按主题缓存：chartPalette() 一次约 20 次 getComputedStyle，
// 每个图表 effect / 每行徽章都调用，SSE 刷新时是持续的样式计算开销。
// 读取 themeState.current 保持响应性——主题切换即失效。
let paletteCache: { theme: ThemeId; value: ChartPalette } | null = null;
const colorCache = new Map<string, { theme: ThemeId; color: string }>();
const badgeCache = new Map<string, { theme: ThemeId; bg: string; text: string }>();

/** 在 $effect / 模板中调用，主题切换时自动触发重算 */
export function chartPalette(): ChartPalette {
  const theme = themeState.current;
  if (paletteCache && paletteCache.theme === theme) return paletteCache.value;
  const value: ChartPalette = {
    series: [1, 2, 3, 4, 5, 6, 7, 8].map((i) => cssVar(`--chart-${i}`)),
    text: cssVar("--text"),
    text2: cssVar("--text-2"),
    text3: cssVar("--text-3"),
    axis: cssVar("--border"),
    split: `rgba(${cssVar("--border-rgb")},.5)`,
    card: cssVar("--card"),
    tooltipBg: cssVar("--card"),
    tooltipBorder: cssVar("--border"),
    tooltipText: cssVar("--text"),
    barFrom: cssVar("--bar-from"),
    barTo: cssVar("--bar-to"),
    projectFrom: cssVar("--project-from"),
    projectTo: cssVar("--project-to"),
    stackInput: cssVar("--chart-1"),
    stackOutput: cssVar("--chart-2"),
    stackCache: cssVar("--chart-4"),
  };
  paletteCache = { theme, value };
  return value;
}

/** Agent 身份色（FilterBar 圆点、表格徽章、环形图共用） */
export function agentColor(agent: string): string {
  const theme = themeState.current;
  const hit = colorCache.get(agent);
  if (hit && hit.theme === theme) return hit.color;
  const color = cssVar(`--agent-${agent}`) || cssVar("--chart-1");
  colorCache.set(agent, { theme, color });
  return color;
}

/** 表格徽章：底色取身份色 16% 透明，文字色向当前主题文字色混合 28%
 * （深色主题自动提亮、浅色主题自动加深，保证对比度） */
export function agentBadge(agent: string): { bg: string; text: string } {
  const theme = themeState.current;
  const hit = badgeCache.get(agent);
  if (hit && hit.theme === theme) return hit;
  const c = agentColor(agent);
  const value = {
    bg: `color-mix(in srgb, ${c} 16%, transparent)`,
    text: `color-mix(in srgb, ${c} 72%, ${cssVar("--text")})`,
  };
  badgeCache.set(agent, { theme, ...value });
  return value;
}