// 动效工具：数字滚动 action（Svelte use:countUp）。
// 纯函数 action，不含 runes，可放在普通 .ts。
// 用法：<span use:countUp={{ value: n, format: fmt }}>0</span>
// value 变化时从旧值滚到新值；首次挂载从 0 滚入。

export interface CountUpOpts {
  value: number;
  format: (n: number) => string;
  duration?: number;
}

export function countUp(node: HTMLElement, opts: CountUpOpts) {
  let raf = 0;
  let target = opts.value;
  // 屏幕上正在显示的值：动画中途来新值时从这里接着滚，
  // 而不是从上一个目标值起跳（快速切筛选/SSE 密集刷新时数字会先倒跳）
  let displayed = 0;

  function animate(to: number) {
    cancelAnimationFrame(raf);
    const start = performance.now();
    const duration = opts.duration ?? 850;
    const a = displayed;
    function tick(now: number) {
      const t = Math.min(1, (now - start) / duration);
      const e = 1 - Math.pow(1 - t, 3);
      displayed = a + (to - a) * e;
      node.textContent = opts.format(displayed);
      if (t < 1) raf = requestAnimationFrame(tick);
    }
    raf = requestAnimationFrame(tick);
  }

  node.textContent = opts.format(0);
  animate(opts.value);

  return {
    update(next: CountUpOpts) {
      opts = next;
      if (next.value !== target) {
        target = next.value;
        // keep-alive 隐藏视图（display:none）不做滚动动画，直接落值——
        // 长期开着的托盘应用里，隐藏视图的动画是纯 CPU 浪费
        if (node.offsetParent === null) {
          cancelAnimationFrame(raf);
          displayed = next.value;
          node.textContent = opts.format(displayed);
        } else {
          animate(next.value);
        }
      }
    },
    destroy() {
      cancelAnimationFrame(raf);
    },
  };
}

/** 与 StatCard 一致的数值格式化 */
export function formatNumber(n: number): string {
  if (n >= 1_000_000) return (n / 1_000_000).toFixed(2) + "M";
  if (n >= 1_000) return (n / 1_000).toFixed(1) + "K";
  return Math.round(n).toLocaleString();
}

/** 鼠标跟随 3D 倾斜 + 光斑坐标。
 *  rAF 插值（lerp 0.14）保证平滑，离开时缓动归位；
 *  同时写入 --mx/--my（px）供卡片光斑伪元素以 transform 定位（compositor-only，v0.2.1 ④）。
 *  rect 缓存：pointerenter 读一次 getBoundingClientRect，onMove 复用缓存，
 *  避免每事件在 transform 动画中强制 layout；scroll/resize 时失效重读。
 *  嵌套实例（chart-card 嵌 tile，双层 tilt）例外：外层 lift/scale/rotate 会改
 *  内层真实 rect 且不触发 scroll/resize，缓存永不失效 → 每事件新读保精确
 *  （仅 4 张图表卡、事件率有限，repaint 主痛点已除，性能损失可忽略）。
 *  指针驱动的微交互由用户鼠标直接控制，不做 reduced-motion 门禁
 *  （该偏好仅约束无限循环/自主动画，见 CSS 侧）。 */
export function tilt(node: HTMLElement, opts?: { max?: number }) {
  const max = opts?.max ?? 4.5;
  let tx = 0, ty = 0, cx = 0, cy = 0;
  let lift = 0, liftT = 0;
  let scale = 1, scaleT = 1;
  let raf = 0, hovering = false;
  // 缓存 border-box；null 表示需重读（enter / scroll / resize 后）
  let rect: DOMRect | null = null;
  function invalidate() { rect = null; }

  function loop() {
    cx += (tx - cx) * 0.14;
    cy += (ty - cy) * 0.14;
    lift += (liftT - lift) * 0.14;
    scale += (scaleT - scale) * 0.14;
    // 收敛到目标即停帧——悬停不动时不再以 60fps 持续写 transform，
    // pointermove 改变目标后 kick() 重新驱动插值
    const settled =
      Math.abs(cx - tx) < 0.02 && Math.abs(cy - ty) < 0.02 &&
      Math.abs(lift - liftT) < 0.05 && Math.abs(scale - scaleT) < 0.001;
    if (settled) {
      cx = tx; cy = ty; lift = liftT; scale = scaleT;
      node.style.transform = hovering
        ? `perspective(900px) rotateX(${cx.toFixed(2)}deg) rotateY(${cy.toFixed(2)}deg) translateY(${lift.toFixed(2)}px) scale(${scale.toFixed(3)})`
        : "";
      raf = 0;
    } else {
      node.style.transform =
        `perspective(900px) rotateX(${cx.toFixed(2)}deg) rotateY(${cy.toFixed(2)}deg) translateY(${lift.toFixed(2)}px) scale(${scale.toFixed(3)})`;
      raf = requestAnimationFrame(loop);
    }
  }
  function kick() {
    if (!raf) raf = requestAnimationFrame(loop);
  }
  // 写光斑坐标（px，相对缓存 rect 左上），返回归一化分数供 tilt 角度用。
  // rect 缺失时惰性重读一次（enter / scroll / resize 后的首事件）。
  function writeSpot(clientX: number, clientY: number): { px: number; py: number } | null {
    const r = rect ?? (rect = node.getBoundingClientRect());
    if (r.width === 0 || r.height === 0) return null;
    const ox = clientX - r.left;
    const oy = clientY - r.top;
    node.style.setProperty("--mx", ox.toFixed(1) + "px");
    node.style.setProperty("--my", oy.toFixed(1) + "px");
    return { px: ox / r.width, py: oy / r.height };
  }
  function onEnter(e: PointerEvent) {
    hovering = true;
    liftT = -4;
    scaleT = 1.015;
    rect = null; // enter 时重读一次（单层卡此刻 transform 近恒等；双层卡外层可能仍在离开缓动中，故嵌套走每事件新读）
    // 立即用 enter 坐标写光斑：防 .tilting opacity 1 时光斑停在默认位
    writeSpot(e.clientX, e.clientY);
    node.classList.add("tilting");
    kick();
  }
  function onMove(e: PointerEvent) {
    // 双层 tilt：祖先带 data-tilt 说明本实例嵌在另一 tilt 内，外层变换持续改
    // 内层 rect 且无 scroll/resize 事件 → 失效缓存、每事件新读（保光斑精确跟随）
    if (node.parentElement?.closest("[data-tilt]")) rect = null;
    const f = writeSpot(e.clientX, e.clientY);
    if (!f) return;
    tx = (0.5 - f.py) * max * 2;
    ty = (f.px - 0.5) * max * 2;
    kick();
  }
  function onLeave() {
    hovering = false;
    liftT = 0;
    scaleT = 1;
    tx = 0;
    ty = 0;
    node.classList.remove("tilting");
    kick();
  }

  // 标记 tilt 实例，供嵌套检测（onMove 里 closest("[data-tilt]")）
  node.dataset.tilt = "1";
  node.addEventListener("pointerenter", onEnter);
  node.addEventListener("pointermove", onMove);
  node.addEventListener("pointerleave", onLeave);
  // scroll 用 capture 捕获任意祖先容器（含 chips 内滚）的滚动；resize 同理失效缓存
  window.addEventListener("scroll", invalidate, { passive: true, capture: true });
  window.addEventListener("resize", invalidate, { passive: true });
  return {
    destroy() {
      cancelAnimationFrame(raf);
      delete node.dataset.tilt;
      node.removeEventListener("pointerenter", onEnter);
      node.removeEventListener("pointermove", onMove);
      node.removeEventListener("pointerleave", onLeave);
      window.removeEventListener("scroll", invalidate, { capture: true });
      window.removeEventListener("resize", invalidate);
    },
  };
}

/** 页面级环境光：跟随鼠标的柔和 radial 光晕（写入 --gx/--gy）。
 *  指针驱动，不做 reduced-motion 门禁。 */
export function cursorGlow(node: HTMLElement) {
  let raf = 0;
  let ev: PointerEvent | null = null;
  // 首帧默认位即精确：CSS 的 50vw/30vh 回退含滚动条宽会右偏，attach 时直接写 px；
  // 首次 pointermove 后行为不变（仍写 clientX/clientY）
  node.style.setProperty("--gx", window.innerWidth / 2 + "px");
  node.style.setProperty("--gy", window.innerHeight * 0.3 + "px");
  function onMove(e: PointerEvent) {
    ev = e;
    if (raf) return;
    raf = requestAnimationFrame(() => {
      raf = 0;
      if (ev) {
        node.style.setProperty("--gx", ev.clientX + "px");
        node.style.setProperty("--gy", ev.clientY + "px");
      }
    });
  }
  node.addEventListener("pointermove", onMove, { passive: true });
  return {
    destroy() {
      cancelAnimationFrame(raf);
      node.removeEventListener("pointermove", onMove);
    },
  };
}