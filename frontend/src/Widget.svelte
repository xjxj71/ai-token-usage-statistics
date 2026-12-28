<script lang="ts">
  import { onMount } from "svelte";
  import {
    fetchSummary, fetchCacheRatio, fetchQuota, fetchConfig, fetchAgents,
    fetchAgentStatus, fetchWidgetSettings, updateWidgetSettings,
    createEventSource,
    type AgentStatusItem, type WidgetSettings, type WidgetDockEdge,
  } from "./api/client";
  import { formatNumber } from "./motion";
  import { sortAgentStatuses } from "./utils/agentStatus";
  import { agentColor, syncThemeFromBackend } from "./theme.svelte.ts";
  import type { SummaryResponse, QuotaSnapshot } from "./types";
  import WidgetCard from "./components/widget/WidgetCard.svelte";
  import AgentStatusRow from "./components/widget/AgentStatusRow.svelte";
  import WidgetSettingsPanel from "./components/widget/WidgetSettings.svelte";
  import WidgetCapsule from "./components/widget/WidgetCapsule.svelte";
  import WidgetPreview from "./components/widget/WidgetPreview.svelte";

  type Mode = "collapsed" | "preview" | "full";
  type Anchor = "top" | "bottom";
  const EDGES: readonly string[] = ["left", "right", "top"];

  function clamp(v: number, lo: number, hi: number): number {
    return Math.max(lo, Math.min(hi, v));
  }

  // 启动参数由 Python 侧窗口层注入：?dock=left|right|top&mode=collapsed|preview|full&w=320
  const query = (() => {
    try {
      return new URLSearchParams(location.search);
    } catch {
      return new URLSearchParams();
    }
  })();
  const qDock = query.get("dock");
  const initialEdge: WidgetDockEdge | null =
    qDock && EDGES.includes(qDock) ? (qDock as WidgetDockEdge) : null;
  const qMode = query.get("mode");
  const initialMode: Mode = initialEdge
    ? qMode === "preview" || qMode === "full" ? qMode : "collapsed"
    : "full";
  const qW = Number(query.get("w"));

  let summary = $state<SummaryResponse | null>(null);
  let cacheRatio = $state<number | null>(null);
  let quotaItems = $state<QuotaSnapshot[]>([]);
  let rate = $state(7.25);
  let statuses = $state<AgentStatusItem[]>([]);
  let knownAgents = $state<string[]>([]);
  let settings = $state<WidgetSettings>({
    cards: ["today_tokens", "today_cost", "cache_ratio", "request_count"],
    agents: [],
    on_top: true,
    bounds: null,
    opacity: 1.0,
    auto_dock: true,
    dock: null,
    hotkey: "Ctrl+Alt+W",
  });
  let showSettings = $state(false);
  let connected = $state(false);
  let updatedAt = $state("");
  let now = $state(Date.now());

  // ── 三态窗口布局状态（由 Python 布局结果驱动；浏览器 dev 缺省可用 query 预览）──
  const initialFullW = Number.isFinite(qW) && qW > 0 ? clamp(Math.round(qW), 280, 480) : 320;
  let dockEdge = $state<WidgetDockEdge | null>(initialEdge);
  let anchor = $state<Anchor>("top");
  let mode = $state<Mode>(initialMode);
  let fullW = $state<number>(initialFullW);
  let previewW = $state<number>(Math.min(initialEdge === "top" ? 300 : 224, initialFullW));
  let stageH = $state<number>(480);

  let previewLayerEl = $state<HTMLDivElement>();
  let fullInnerEl = $state<HTMLDivElement>();

  function getApi(): any {
    return (window as any).pywebview?.api;
  }

  function applyLayout(layout: any) {
    if (!layout || typeof layout !== "object") return;
    if (layout.docked === false) {
      dockEdge = null;
    } else if (typeof layout.edge === "string" && EDGES.includes(layout.edge)) {
      dockEdge = layout.edge as WidgetDockEdge;
    }
    if (layout.anchor === "top" || layout.anchor === "bottom") anchor = layout.anchor;
    if (typeof layout.full_w === "number" && layout.full_w > 0) {
      fullW = clamp(Math.round(layout.full_w), 280, 480);
    }
    if (typeof layout.preview_w === "number" && layout.preview_w > 0) {
      previewW = Math.max(1, Math.round(layout.preview_w));
    }
    if (typeof layout.stage_h === "number" && layout.stage_h > 0) {
      stageH = Math.max(1, Math.round(layout.stage_h));
    }
    if (layout.mode === "collapsed" || layout.mode === "preview" || layout.mode === "full") {
      mode = layout.mode;
    }
  }

  // ── 数据 ──────────────────────────────────────────────────────
  // 后端 range=today 固定按 Asia/Shanghai 切日（resolve_range）；跨日重拉必须
  // 与之对齐，而不是跟随本机时区（跨时区机器会与后端零点错位）。
  const dayFmt = new Intl.DateTimeFormat("en-US", {
    timeZone: "Asia/Shanghai",
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
  });
  function dayKeyOf(ms: number): string {
    const parts = dayFmt.formatToParts(new Date(ms));
    const pick = (type: string) => parts.find((p) => p.type === type)?.value ?? "";
    return `${pick("year")}-${pick("month")}-${pick("day")}`;
  }
  // 最近一次成功拉取所对应的业务日（以请求发起时刻计），以及跨日重试退避
  let loadedDayKey = dayKeyOf(Date.now());
  let lastDayReloadAt = 0;

  const ALL_CARDS = [
    { id: "today_tokens", label: "今日 Token" },
    { id: "today_cost", label: "今日费用" },
    { id: "cache_ratio", label: "缓存命中率" },
    { id: "request_count", label: "请求次数" },
    { id: "quota_summary", label: "套餐余量" },
    { id: "agent_top", label: "Agent 用量 Top" },
  ];

  // agents=[] 语义为默认（有数据的全部 agent）；全部取消勾选会回到默认
  const monitoredAgents = $derived(settings.agents.length ? settings.agents : knownAgents);
  const visibleStatuses = $derived(sortAgentStatuses(statuses.filter((s) => monitoredAgents.includes(s.agent))));
  const allAgentIds = $derived(statuses.length ? statuses.map((s) => s.agent) : knownAgents);
  const agentTotals = $derived.by(() => {
    const m = new Map<string, number>();
    for (const b of summary?.breakdown ?? []) {
      m.set(b.agent, (m.get(b.agent) ?? 0) + b.input_tokens + b.output_tokens + b.cache_read_tokens + b.cache_write_tokens);
    }
    return [...m.entries()].sort((a, b) => b[1] - a[1]).slice(0, 5);
  });
  const maxAgentTokens = $derived(agentTotals.length ? agentTotals[0][1] : 1);
  const has = (id: string) => settings.cards.includes(id);
  const quotaPct = (q: QuotaSnapshot) => Math.max(0, Math.min(100, Math.round((1 - (q.main_window?.ratio ?? 0)) * 100)));

  function delta(key: "total_tokens" | "cost_usd"): string {
    const prev = summary?.previous;
    if (!summary || !prev || !prev[key]) return "";
    const d = ((summary[key] - prev[key]) / prev[key]) * 100;
    return `${d >= 0 ? "↑" : "↓"} ${Math.abs(d).toFixed(1)}% 较昨日`;
  }

  async function loadAll(): Promise<boolean> {
    // 以请求发起时刻的业务日记成功：若请求恰跨 0 点，返回的仍是前一日数据，
    // loadedDayKey 停在旧日 → 下一秒 tick 会再拉一次。
    const requestedDayKey = dayKeyOf(Date.now());
    try {
      const [s, c, q] = await Promise.all([
        fetchSummary({ range: "today", group_by: "agent", compare: "true" }),
        fetchCacheRatio({ range: "today" }),
        fetchQuota().catch(() => ({ items: [] as QuotaSnapshot[], total: 0 })),
      ]);
      summary = s;
      cacheRatio = c.overall_cache_ratio ?? 0;
      quotaItems = q.items ?? [];
      updatedAt = new Date().toLocaleTimeString("zh-CN", { hour12: false });
      loadedDayKey = requestedDayKey;
      // 长驻窗口期间新 agent 进入默认监控（agents=[] 语义）
      fetchAgents().then((a) => (knownAgents = a)).catch(() => {});
      return true;
    } catch (e) {
      console.warn("widget load failed", e);
      return false;
    }
  }

  function refreshStatuses() {
    fetchAgentStatus().then((r) => (statuses = r.agents)).catch(() => {});
  }

  // ── 内容尺寸 → 原生窗口布局 ─────────────────────────────────
  let initialLoaded = $state(false);
  let metricsTimer: ReturnType<typeof setTimeout> | null = null;
  let lastSentPreview = -1;
  let lastSentFull = -1;
  let metricsInFlight = false;

  function scheduleMetricsSync() {
    if (metricsTimer) clearTimeout(metricsTimer);
    metricsTimer = setTimeout(() => {
      metricsTimer = null;
      void syncMetrics();
    }, 140);
  }

  async function syncMetrics() {
    if (!initialLoaded || metricsInFlight) return;
    const ph = Math.round(previewLayerEl?.offsetHeight || 0);
    const fh = Math.round(fullInnerEl?.offsetHeight || 0);
    if (!fh) return;
    const api = getApi();
    if (!dockEdge) {
      // 自由浮动：沿用原 fit_height（只动高度），并把指标同步给 Python 控制器，
      // 这样之后拖到边缘贴边时立即用真实内容高度计算锚点/展开矩形。
      stageH = clamp(fh, 240, 900);
      if (api?.fit_height) api.fit_height(fh);
      if (api?.sync_metrics) {
        api.sync_metrics(ph, fh)
          .then((layout: any) => {
            if (layout && typeof layout === "object") applyLayout(layout);
          })
          .catch(() => {});
      }
      lastSentPreview = ph;
      lastSentFull = fh;
      return;
    }
    if (ph === lastSentPreview && fh === lastSentFull) return;
    lastSentPreview = ph;
    lastSentFull = fh;
    if (!api?.sync_metrics) {
      // 浏览器 dev 预览：无原生窗口，仅按内容更新舞台参数
      stageH = Math.max(240, Math.min(900, Math.max(ph, fh)));
      return;
    }
    metricsInFlight = true;
    try {
      const layout = await api.sync_metrics(ph, fh);
      if (layout && typeof layout === "object") {
        lastSentPreview = layout.preview_h ?? ph;
        applyLayout(layout);
        if (mode !== "collapsed" && api.set_mode) {
          const res = await api.set_mode(mode);
          if (res?.ok) applyLayout(res.layout);
        }
      }
    } catch (e) {
      console.warn("sync metrics failed", e);
    } finally {
      metricsInFlight = false;
    }
  }

  let resizeObserver: ResizeObserver | null = null;

  $effect(() => {
    // void 读取仅为建立依赖追踪（Svelte 5 runes），勿当死代码删除
    void visibleStatuses; void agentTotals; void quotaItems;
    void settings.cards; void showSettings; void allAgentIds;
    void summary; void cacheRatio; void mode; void dockEdge;
    if (!initialLoaded) return;
    scheduleMetricsSync();
  });

  // ── 三态交互：pointer / hover / drag ────────────────────────
  let hoverTimer: ReturnType<typeof setTimeout> | null = null;
  let leaveTimer: ReturnType<typeof setTimeout> | null = null;
  let pointerDown = false;
  let dragCandidate = false;
  let dragging = false;
  let dragMoved = false;
  let dragStartX = 0;
  let dragStartY = 0;

  function clearHoverTimer() {
    if (hoverTimer) { clearTimeout(hoverTimer); hoverTimer = null; }
  }
  function clearLeaveTimer() {
    if (leaveTimer) { clearTimeout(leaveTimer); leaveTimer = null; }
  }

  async function goMode(next: Mode) {
    if (next === mode) return;
    const api = getApi();
    if (!dockEdge || !api?.set_mode) {
      mode = next;
      return;
    }
    try {
      const res = await api.set_mode(next);
      if (res?.ok === false) return;
      if (res?.layout) applyLayout(res.layout);
      if (res?.mode === "collapsed" || res?.mode === "preview" || res?.mode === "full") {
        mode = res.mode;
      } else {
        mode = next;
      }
    } catch (e) {
      console.warn("set_mode failed", e);
    }
  }

  async function expandFull() {
    if (!dockEdge || mode !== "preview") return;
    clearHoverTimer();
    clearLeaveTimer();
    await goMode("full");
  }

  function onRootEnter() {
    clearLeaveTimer();
    if (!dockEdge || mode !== "collapsed" || dragging || pointerDown) return;
    clearHoverTimer();
    // 悬停意图延迟 120ms，避免鼠标掠过就弹出速览
    hoverTimer = setTimeout(() => {
      hoverTimer = null;
      if (mode === "collapsed" && dockEdge && !dragging && !pointerDown) void goMode("preview");
    }, 120);
  }

  function scheduleCollapse() {
    clearLeaveTimer();
    leaveTimer = setTimeout(() => {
      leaveTimer = null;
      if (!dockEdge || mode === "collapsed" || dragging || pointerDown || showSettings) return;
      void goMode("collapsed");
    }, 350);
  }

  function onRootLeave() {
    clearHoverTimer();
    if (!dockEdge || mode === "collapsed" || dragging) return;
    scheduleCollapse();
  }

  function isInteractive(target: EventTarget | null): boolean {
    const el = target as HTMLElement | null;
    return !!el?.closest?.("button, input, textarea, select, a, label, .w-settings, [data-no-drag]");
  }

  function onPointerDown(e: PointerEvent) {
    pointerDown = true;
    dragMoved = false;
    dragging = false;
    dragStartX = e.screenX;
    dragStartY = e.screenY;
    dragCandidate = !isInteractive(e.target);
    clearHoverTimer();
    clearLeaveTimer();
  }

  function onPointerMove(e: PointerEvent) {
    if (!pointerDown || !dragCandidate || dragMoved) return;
    const dx = e.screenX - dragStartX;
    const dy = e.screenY - dragStartY;
    if (dx * dx + dy * dy > 16) {
      dragMoved = true;
      dragging = true;
      clearHoverTimer();
      clearLeaveTimer();
    }
  }

  async function onPointerUp(_e: PointerEvent) {
    if (!pointerDown) return;
    pointerDown = false;
    if (!dragging) return;
    dragging = false;
    const api = getApi();
    if (!api?.end_drag) {
      // 浏览器 dev：无原生拖动，不处理
      return;
    }
    try {
      const res = await api.end_drag();
      if (res?.ok) {
        if (res.layout) applyLayout(res.layout);
        if (res.mode === "collapsed" || res.mode === "preview" || res.mode === "full") {
          mode = res.mode;
        }
        if (res.docked === false) mode = "full";
        clearHoverTimer();
        clearLeaveTimer();
      }
    } catch (e) {
      console.warn("end_drag failed", e);
    }
  }

  function onPointerCancel() {
    pointerDown = false;
    dragging = false;
  }

  function onPreviewClick(e: MouseEvent) {
    if (dragMoved || isInteractive(e.target)) return;
    void expandFull();
  }

  // ── 设置同步 ─────────────────────────────────────────────────
  async function undockNow() {
    const api = getApi();
    clearHoverTimer();
    clearLeaveTimer();
    if (api?.undock) {
      try {
        const res = await api.undock();
        if (res?.ok) {
          if (res.layout) applyLayout(res.layout);
          mode = "full";
        }
      } catch (e) {
        console.warn("undock failed", e);
      }
    } else {
      dockEdge = null;
      anchor = "top";
      mode = "full";
      previewW = Math.min(224, fullW);
    }
  }

  // 设置 PUT：500ms 防抖 + latest-wins 合并队列（规格 §2.4），失败重拉服务端真值
  let settingsPutTimer: ReturnType<typeof setTimeout> | null = null;
  let pendingPatch: Partial<WidgetSettings> = {};
  let settingsPutInFlight = false;

  function saveSettings(patch: Partial<WidgetSettings>) {
    settings = { ...settings, ...patch };          // 乐观 UI
    pendingPatch = { ...pendingPatch, ...patch };  // 合并最新意图（latest-wins）
    if (settingsPutTimer) clearTimeout(settingsPutTimer);
    settingsPutTimer = setTimeout(flushSettings, 500);
  }

  function flushSettings() {
    settingsPutTimer = null;
    if (settingsPutInFlight) return;  // 在途：pending 保留，完成后继续
    const patch = pendingPatch;
    pendingPatch = {};
    if (!Object.keys(patch).length) return;
    settingsPutInFlight = true;
    updateWidgetSettings(patch)
      .then((effective) => {
        // 无更新意图时用服务端生效值校正（含 native 侧写入的 bounds/dock）。
        // opacity/on_top 保留本地乐观值：native PUT 在途时 effective 可能带
        // 旧值，直接覆盖会回跳；两者只经各自 handler 变更，下次启动 fetch 对齐。
        if (!Object.keys(pendingPatch).length && settingsPutTimer === null) {
          settings = { ...effective, opacity: settings.opacity, on_top: settings.on_top };
        }
      })
      .catch(() => {
        // 失败重拉服务端真值，避免乐观 UI 与持久化静默分歧（opacity/on_top 同理保留本地值）
        fetchWidgetSettings()
          .then((s) => (settings = { ...s, opacity: settings.opacity, on_top: settings.on_top }))
          .catch(() => {});
      })
      .finally(() => {
        settingsPutInFlight = false;
        if (Object.keys(pendingPatch).length) flushSettings();
      });
  }
  function toggleCard(id: string) {
    const cards = settings.cards.includes(id)
      ? settings.cards.filter((c) => c !== id)
      : [...settings.cards, id];
    saveSettings({ cards });
  }
  function toggleAgent(id: string) {
    const base = monitoredAgents;
    const agents = base.includes(id) ? base.filter((a) => a !== id) : [...base, id];
    saveSettings({ agents });
  }
  function toggleOnTop() {
    const v = !settings.on_top;
    const api = getApi();
    if (api?.set_on_top) {
      // Python 侧 set_on_top 已持久化，避免双重 PUT
      settings = { ...settings, on_top: v };
      api.set_on_top(v);
    } else {
      saveSettings({ on_top: v });
    }
  }
  function setOpacity(v: number) {
    settings = { ...settings, opacity: v };
    const api = getApi();
    // Python 侧即时应用 + 0.5s 防抖持久化 + closing flush；浏览器 dev 走 PUT 回退
    if (api?.set_opacity) api.set_opacity(v);
    else saveSettings({ opacity: v });
  }
  function toggleAutoDock() {
    const v = !settings.auto_dock;
    saveSettings({ auto_dock: v });
    const api = getApi();
    if (api?.set_auto_dock) api.set_auto_dock(v);
    if (!v && dockEdge) void undockNow();
  }
  function setHotkey(v: string | null) {
    saveSettings({ hotkey: v });
  }
  function toggleSettings() {
    showSettings = !showSettings;
    if (showSettings) {
      clearHoverTimer();
      clearLeaveTimer();
    } else if (dockEdge && mode !== "collapsed") {
      // 关闭设置后若指针已离开，交由 350ms 延迟 + Python 原生光标校验决定是否收起
      scheduleCollapse();
    }
  }
  function closeWidget() {
    getApi()?.close_widget?.();
  }

  function applyRemoteSettings(s: WidgetSettings) {
    settings = { ...s, opacity: settings.opacity, on_top: settings.on_top };
    if (!s.auto_dock && dockEdge) void undockNow();
  }

  function onWindowBlur() {
    // 拖拽/滑杆期间若指针在窗口外释放（收不到 pointerup），避免 pointerDown 卡死
    pointerDown = false;
    dragging = false;
  }

  onMount(() => {
    window.addEventListener("blur", onWindowBlur);
    fetchConfig().then((c) => (rate = c.usd_to_cny_rate)).catch(() => {});
    fetchAgents().then((a) => (knownAgents = a)).catch(() => {});
    const p1 = fetchWidgetSettings()
      .then((s) => {
        applyRemoteSettings(s);
      })
      .catch(() => {});
    syncThemeFromBackend();
    const p2 = fetchAgentStatus().then((r) => (statuses = r.agents)).catch(() => {});
    const p3 = loadAll();
    // 首载门控：三路数据齐备后才允许 fit，避免加载中间态把窗口缩到空内容高
    Promise.allSettled([p1, p2, p3]).then(() => (initialLoaded = true));
    const es = createEventSource(
      () => loadAll(),
      () => (connected = false),
      () => {
        connected = true;
        // 重连补拉：断线/休眠期间可能错过 new_records（SSE 不补发历史事件），
        // 服务重启或隔夜恢复后据此立刻对齐最新数据。
        void loadAll();
        refreshStatuses();
      },
      (event: any) => {
        if (event?.type === "agent_status") {
          if (Array.isArray(event.agents)) statuses = event.agents;
        } else if (event?.type === "settings_changed" && event.keys?.includes("theme")) {
          syncThemeFromBackend();
        } else if (event?.type === "settings_changed" && event.keys?.includes("widget")) {
          // 跨面同步：浏览器概览改勾选 → 运行中的小组件实时跟进。
          // 自身写入在途/待发送时该事件是回声，忽略以避免回环；
          // 空闲时重拉服务端真值，opacity/on_top 保留本地值（同 reconcile 防护）
          if (!settingsPutInFlight && !Object.keys(pendingPatch).length && settingsPutTimer === null) {
            fetchWidgetSettings()
              .then((s) => applyRemoteSettings(s))
              .catch(() => {});
          }
        }
      },
    );
    // 1s tick：驱动秒级「已运行/已完成」时长文案（v0.2.2 ⑤），并检测跨日：
    // SSE 只在采集到新记录时推 new_records，隔夜/整天不用 agent 时 0 点后
    // 没有任何事件，小组件的「今日」数据会停在昨天 → 跨日后主动重拉（今日
    // 无用量即归 0）。失败按 10s 退避重试，直到成功对齐到新的一天。
    const tick = setInterval(() => {
      now = Date.now();
      if (dayKeyOf(now) === loadedDayKey) return;
      if (now - lastDayReloadAt < 10_000) return;
      lastDayReloadAt = now;
      void loadAll().then((ok) => {
        if (ok) refreshStatuses();
      });
    }, 1_000);

    if (typeof ResizeObserver !== "undefined") {
      resizeObserver = new ResizeObserver(() => scheduleMetricsSync());
      if (previewLayerEl) resizeObserver.observe(previewLayerEl);
      if (fullInnerEl) resizeObserver.observe(fullInnerEl);
    }

    return () => {
      window.removeEventListener("blur", onWindowBlur);
      es.close();
      clearInterval(tick);
      if (settingsPutTimer) clearTimeout(settingsPutTimer);
      if (metricsTimer) clearTimeout(metricsTimer);
      clearHoverTimer();
      clearLeaveTimer();
      resizeObserver?.disconnect();
    };
  });
</script>

<!-- 指针事件用于三态悬停/拖拽识别；根层覆盖整个原生窗口视口 -->
<!-- svelte-ignore a11y_no_static_element_interactions -->
<div
  class="widget-root"
  class:docked={!!dockEdge}
  class:floating={!dockEdge}
  data-edge={dockEdge ?? "none"}
  data-anchor={anchor}
  data-mode={mode}
  onpointerenter={onRootEnter}
  onpointerleave={onRootLeave}
  onpointerdown={onPointerDown}
  onpointermove={onPointerMove}
  onpointerup={onPointerUp}
  onpointercancel={onPointerCancel}
  style="--full-w:{fullW}px; --preview-w:{previewW}px; --stage-h:{stageH}px;"
>
  <div class="stage">
    {#if dockEdge}
      <div class="layer layer-capsule" class:active={mode === "collapsed"}>
        <WidgetCapsule
          edge={dockEdge}
          cards={settings.cards}
          {summary}
          {cacheRatio}
          {quotaItems}
          statuses={visibleStatuses}
          {rate}
          {connected}
        />
      </div>
      <!-- svelte-ignore a11y_click_events_have_key_events -->
      <div
        class="layer layer-preview"
        class:active={mode === "preview"}
        bind:this={previewLayerEl}
        onclick={onPreviewClick}
      >
        <WidgetPreview
          selectedCards={settings.cards}
          {summary}
          {cacheRatio}
          {rate}
          statuses={visibleStatuses}
          {now}
          onExpand={expandFull}
        />
      </div>
    {/if}

    <div class="layer layer-panel" class:active={mode === "full"}>
      <div class="widget panel-inner" bind:this={fullInnerEl}>
        <header class="w-head">
          <span class="w-title">≡ Token 统计</span>
          <span class="w-actions">
            <button class="w-btn" title="设置" onmousedown={(e) => e.stopPropagation()} onclick={toggleSettings}>⚙</button>
            <button class="w-btn" class:active={settings.on_top} title="置顶" onmousedown={(e) => e.stopPropagation()} onclick={toggleOnTop}>📌</button>
            <button class="w-btn" title="关闭" onmousedown={(e) => e.stopPropagation()} onclick={closeWidget}>✕</button>
          </span>
        </header>

        {#if showSettings}
          <WidgetSettingsPanel
            cards={ALL_CARDS}
            selectedCards={settings.cards}
            agents={allAgentIds}
            selectedAgents={monitoredAgents}
            onTop={settings.on_top}
            opacity={settings.opacity}
            autoDock={settings.auto_dock}
            hotkey={settings.hotkey}
            onToggleCard={toggleCard}
            onToggleAgent={toggleAgent}
            onToggleOnTop={toggleOnTop}
            onOpacity={setOpacity}
            onToggleAutoDock={toggleAutoDock}
            onHotkey={setHotkey}
          />
        {/if}

        <section class="w-cards">
          {#if has("today_tokens")}
            <WidgetCard label="今日 Token" value={summary ? formatNumber(summary.total_tokens) : "—"} sub={delta("total_tokens")} />
          {/if}
          {#if has("today_cost")}
            <WidgetCard label="今日费用" value={summary ? `¥ ${(summary.cost_usd * rate).toFixed(2)}` : "—"} sub={delta("cost_usd")} />
          {/if}
          {#if has("cache_ratio")}
            <WidgetCard label="缓存命中率" value={cacheRatio === null ? "—" : `${(cacheRatio * 100).toFixed(1)}%`} />
          {/if}
          {#if has("request_count")}
            <WidgetCard label="请求次数" value={summary ? formatNumber(summary.call_count) : "—"} />
          {/if}
        </section>

        {#if has("quota_summary") && quotaItems.length}
          <section class="w-quota">
            {#each quotaItems as q (q.provider)}
              <div class="q-row">
                <span class="q-name">{q.display_name}</span>
                {#if q.source === "error"}
                  <span class="q-err">获取失败</span>
                {:else if q.main_window}
                  <span class="q-bar"><i style="width:{quotaPct(q)}%"></i></span>
                  <span class="q-pct">{quotaPct(q)}%</span>
                {/if}
              </div>
            {/each}
          </section>
        {/if}

        {#if has("agent_top") && agentTotals.length}
          <section class="w-top">
            {#each agentTotals as [agent, tokens] (agent)}
              <div class="t-row">
                <span class="t-name" style="color:{agentColor(agent)}">{agent}</span>
                <span class="t-bar"><i style="width:{(tokens / maxAgentTokens) * 100}%;background:{agentColor(agent)}"></i></span>
                <span class="t-val">{formatNumber(tokens)}</span>
              </div>
            {/each}
          </section>
        {/if}

        <section class="w-status">
          <div class="w-sec-title">Agent 状态</div>
          {#each visibleStatuses as s (s.agent)}
            <AgentStatusRow status={s} {now} />
          {:else}
            {#if !statuses.length}<div class="w-empty">加载中 / 暂无数据</div>{:else}<div class="w-empty">暂无勾选的 agent</div>{/if}
          {/each}
        </section>

        <footer class="w-foot">
          <span class="w-conn" class:ok={connected}>{connected ? "🟢 实时连接" : "⚪ 连接断开"}</span>
          <span>{updatedAt}</span>
        </footer>
      </div>
    </div>
  </div>
</div>

<style>
  :global(html),
  :global(body),
  :global(#app) {
    width: 100%;
    height: 100%;
    margin: 0;
    overflow: hidden;
    background: var(--bg);
  }
  .widget-root {
    position: relative;
    width: 100vw;
    height: 100vh;
    overflow: hidden;
    background: var(--bg);
    color: var(--text);
    user-select: none;
  }
  .stage {
    position: absolute;
    width: var(--full-w);
    height: var(--stage-h);
  }
  .widget-root.docked[data-edge="left"] .stage { left: 0; }
  .widget-root.docked[data-edge="right"] .stage { right: 0; }
  .widget-root.docked[data-edge="top"] .stage { left: 0; }
  .widget-root.docked[data-anchor="top"] .stage { top: 0; }
  .widget-root.docked[data-anchor="bottom"] .stage { bottom: 0; }
  .widget-root.floating .stage { left: 0; top: 0; }

  .layer {
    position: absolute;
    background: var(--bg);
    opacity: 0;
    visibility: hidden;
    pointer-events: none;
    transition: opacity 140ms ease, visibility 0s linear 140ms;
  }
  .layer.active {
    opacity: 1;
    visibility: visible;
    pointer-events: auto;
    transition: opacity 140ms ease, visibility 0s;
  }
  .widget-root.docked[data-edge="left"] .layer { left: 0; }
  .widget-root.docked[data-edge="right"] .layer { right: 0; }
  .widget-root.docked[data-edge="top"] .layer { left: 0; }
  .widget-root.docked[data-anchor="top"] .layer { top: 0; }
  .widget-root.docked[data-anchor="bottom"] .layer { bottom: 0; }
  .widget-root.floating .layer { left: 0; top: 0; }

  .layer-capsule { width: 52px; height: 160px; }
  .widget-root[data-edge="top"] .layer-capsule { width: 168px; height: 44px; }
  .layer-preview { width: var(--preview-w); }
  .layer-panel { width: var(--full-w); }
  .widget-root.docked .layer-preview,
  .widget-root.docked .layer-panel {
    max-height: var(--stage-h);
    overflow-y: auto;
    scrollbar-width: thin;
  }
  .widget-root.floating .layer-panel {
    max-height: none;
    overflow: visible;
  }

  .widget {
    display: flex;
    flex-direction: column;
    gap: 8px;
    padding: 8px 10px 6px;
    width: 100%;
    box-sizing: border-box;
    background: var(--bg);
    color: var(--text);
    font-size: 13px;
    user-select: none;
  }
  .w-head {
    display: flex;
    align-items: center;
    justify-content: space-between;
    cursor: grab;
  }
  .w-title { font-weight: 700; font-size: 13px; color: var(--text-2); }
  .w-actions { display: flex; gap: 2px; }
  .w-btn {
    background: none;
    border: none;
    color: var(--text-3);
    font-size: 12px;
    padding: 2px 5px;
    border-radius: 6px;
    cursor: pointer;
  }
  .w-btn:hover { background: var(--card-hover); color: var(--text); }
  .w-btn.active { color: var(--primary); }
  .w-cards { display: grid; grid-template-columns: 1fr 1fr; gap: 6px; }
  .w-quota, .w-top, .w-status {
    background: var(--card);
    border: 1px solid var(--border);
    border-radius: 10px;
    padding: 7px 10px;
  }
  .w-quota, .w-top { min-height: 0; overflow-y: auto; }
  /* 高度自适应：agent 少时贴合内容；>440px 内滚（原 280px 会让十个 Agent 的列表被拦腰截断）；
     空间不足时 flex-shrink 压缩内滚 */
  .w-status { flex: 0 1 auto; min-height: 0; max-height: 440px; overflow-y: auto; scrollbar-width: thin; }
  .q-row { display: flex; align-items: center; gap: 6px; padding: 2px 0; font-size: 11px; }
  .q-name { color: var(--text-2); flex: none; max-width: 45%; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .q-bar { flex: 1; height: 5px; border-radius: 3px; background: rgba(var(--border-rgb), 0.6); overflow: hidden; }
  .q-bar i { display: block; height: 100%; background: var(--primary); border-radius: 3px; }
  .q-pct { color: var(--text); font-variant-numeric: tabular-nums; flex: none; }
  .q-err { color: var(--red); font-size: 10px; }
  .t-row { display: flex; align-items: center; gap: 6px; padding: 2px 0; font-size: 11px; }
  .t-name { flex: none; width: 74px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; font-weight: 600; }
  .t-bar { flex: 1; height: 5px; border-radius: 3px; background: rgba(var(--border-rgb), 0.6); overflow: hidden; }
  .t-bar i { display: block; height: 100%; border-radius: 3px; }
  .t-val { flex: none; color: var(--text-2); font-variant-numeric: tabular-nums; }
  .w-sec-title { font-size: 10px; color: var(--text-3); margin-bottom: 3px; letter-spacing: 0.05em; }
  .w-empty { font-size: 11px; color: var(--text-3); padding: 4px 0; }
  .w-foot {
    display: flex;
    justify-content: space-between;
    font-size: 10px;
    color: var(--text-3);
    padding-top: 2px;
    margin-top: auto; /* 状态区不再撑满时，底栏恒驻窗口底部 */
  }
  .w-conn.ok { color: var(--green); }
</style>
