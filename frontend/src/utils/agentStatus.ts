// Agent 状态共享纯函数（v0.2.2 ⑤）：浏览器概览与小组件共用，保证文案/排序一致。
// 普通 .ts、无 runes：可在 node --experimental-strip-types 下直接单元断言。
import type { AgentStatusItem } from "../api/client";

/** 时长阶梯（均 floor，负值 clamp 0）：<60s→X秒；<60min→X分钟；否则→X小时Y分钟。 */
export function formatDuration(ms: number): string {
  const s = Math.floor(Math.max(0, ms) / 1000);
  if (s < 60) return `${s}秒`;
  const m = Math.floor(s / 60);
  if (m < 60) return `${m}分钟`;
  const h = Math.floor(m / 60);
  const rem = m % 60;
  return `${h}小时${rem}分钟`;
}

/** ISO8601 → epoch ms；null/无效（Date.parse NaN）视为缺失，返回 NaN。 */
function parseMs(iso: string | null): number {
  return iso ? Date.parse(iso) : NaN;
}

/** 缺失时间戳排序时沉底（-Infinity）。 */
function tsOrNegInf(iso: string | null): number {
  const t = parseMs(iso);
  return Number.isNaN(t) ? -Infinity : t;
}

/**
 * 状态文案：running 仅用 running_since（缺失→裸「运行中」）；
 * completed 用 completed_at、缺失回退 last_activity、再缺→裸「已完成」；idle→「空闲」。
 */
export function statusLabel(s: AgentStatusItem, nowMs: number): string {
  if (s.state === "running") {
    const rs = parseMs(s.running_since);
    return Number.isNaN(rs) ? "运行中" : `运行中 · 已运行 ${formatDuration(nowMs - rs)}`;
  }
  if (s.state === "completed") {
    let ca = parseMs(s.completed_at);
    if (Number.isNaN(ca)) ca = parseMs(s.last_activity);
    return Number.isNaN(ca) ? "已完成" : `已完成 ${formatDuration(nowMs - ca)}`;
  }
  return "空闲";
}

const STATE_RANK: Record<AgentStatusItem["state"], number> = {
  running: 0,
  completed: 1,
  idle: 2,
};

/**
 * 排序（返回新数组，不改输入）：组序 running→completed→idle；
 * running 组内 running_since desc（后启动者更上），completed 组内 completed_at desc；
 * null/无效→-Infinity 沉底，同值按 last_activity desc；idle 组保持输入原序（稳定排序）。
 */
export function sortAgentStatuses(list: AgentStatusItem[]): AgentStatusItem[] {
  return [...list].sort((a, b) => {
    if (STATE_RANK[a.state] !== STATE_RANK[b.state]) {
      return STATE_RANK[a.state] - STATE_RANK[b.state];
    }
    if (a.state === "idle") return 0; // 同组 idle：稳定排序保持原序
    // 注意用 !== 比较而非差值：-Infinity - -Infinity = NaN 会吞掉 last_activity 决胜
    const pa = tsOrNegInf(a.state === "running" ? a.running_since : a.completed_at);
    const pb = tsOrNegInf(b.state === "running" ? b.running_since : b.completed_at);
    if (pa !== pb) return pb - pa;
    const la = tsOrNegInf(a.last_activity);
    const lb = tsOrNegInf(b.last_activity);
    return la !== lb ? lb - la : 0;
  });
}