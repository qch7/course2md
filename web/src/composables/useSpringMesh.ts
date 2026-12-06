import { computed, onBeforeUnmount, type Ref, ref, watch } from "vue";

import { CX, CY, HEIGHT, MARGIN_X, MARGIN_Y, type Placed, type Point, WIDTH } from "@/utils/meshLayout";

// 指针移动超过这个距离才算拖动，否则仍是点击，避免轻微抖动吞掉点击
const DRAG_THRESHOLD = 4;

/**
 * 弹簧物理。做法参考 d3-force：拖动时固定被拖节点、让其余节点继续受力，松手后各力把图带回平衡。
 * 与 d3 不同的是这里用「力 → 速度 → 位置」且阻尼偏小，节点会来回弹几下再停，而不是慢慢滑到位。
 * 单位是画布像素与固定 60Hz 步长，不依赖屏幕刷新率。
 */
const STEP_MS = 1000 / 60;
const K_LINK = 0.05; // Hub 与节点之间的弹簧：拖一个节点会通过 Hub 带动其余节点
const K_HOME = 0.02; // 回到各自扇区位置的弱拉力，保证松手后布局恢复
const K_COLLIDE = 0.12; // 节点互相挤压时的推力
const REPEL = 500; // 节点之间的远距离斥力，让邻居主动让路
const DAMPING = 0.93; // 每步保留的速度比例，越大越弹
const DAMPING_CALM = 0.55; // 偏好减少动画时用重阻尼，几乎不回弹
const HUB_MASS = 2.5;
const MAX_SPEED = 28;
const REST_SPEED = 0.04;
const KICK = 7;

interface Body {
  key: string;
  x: number;
  y: number;
  vx: number;
  vy: number;
  /** 上一步的位置，被拖动时据此估算速度，松手后带着这个速度继续飞 */
  px: number;
  py: number;
  hx: number;
  hy: number;
  rest: number;
  radius: number;
  mass: number;
  pinned: boolean;
  isHub: boolean;
}

function makeBody(key: string, home: Point, isHub: boolean, start: Point): Body {
  return {
    key,
    x: start.x,
    y: start.y,
    vx: 0,
    vy: 0,
    px: start.x,
    py: start.y,
    hx: home.x,
    hy: home.y,
    rest: 0,
    radius: isHub ? 62 : 34,
    mass: isHub ? HUB_MASS : 1,
    pinned: false,
    isHub,
  };
}

const clamp = (value: number, low: number, high: number): number => Math.min(high, Math.max(low, value));

/** 计算一步里每个物理体受到的合力：回家的拉力、Hub 弹簧、碰撞与斥力。 */
function forces(list: Body[], hub: Body | undefined): Map<Body, Point> {
  const total = new Map<Body, Point>();
  for (const body of list)
    total.set(body, { x: (body.hx - body.x) * K_HOME, y: (body.hy - body.y) * K_HOME });
  const push = (body: Body, x: number, y: number): void => {
    const current = total.get(body)!;
    current.x += x;
    current.y += y;
  };

  if (hub) {
    for (const body of list) {
      if (body === hub) continue;
      const dx = body.x - hub.x;
      const dy = body.y - hub.y;
      const dist = Math.hypot(dx, dy) || 0.001;
      const force = K_LINK * (dist - body.rest);
      push(body, (-force * dx) / dist, (-force * dy) / dist);
      push(hub, (force * dx) / dist, (force * dy) / dist);
    }
  }

  for (let i = 0; i < list.length; i += 1) {
    for (let j = i + 1; j < list.length; j += 1) {
      const a = list[i]!;
      const b = list[j]!;
      const dx = b.x - a.x;
      const dy = b.y - a.y;
      const dist = Math.hypot(dx, dy) || 0.001;
      const nx = dx / dist;
      const ny = dy / dist;
      let force = 0;
      const touching = a.radius + b.radius;
      if (dist < touching) force += (touching - dist) * K_COLLIDE;
      // Hub 与节点之间已经有弹簧，斥力只在节点之间起作用
      if (!a.isHub && !b.isHub) force += REPEL / Math.max(dist * dist, 900);
      if (!force) continue;
      push(a, -force * nx, -force * ny);
      push(b, force * nx, force * ny);
    }
  }
  return total;
}

/** 按合力推进一个物理体；被拖动的节点由指针决定位置，只记录速度供松手时使用。 */
function advance(body: Body, force: Point, damping: number): void {
  if (body.pinned) {
    body.vx = body.x - body.px;
    body.vy = body.y - body.py;
    body.px = body.x;
    body.py = body.y;
    return;
  }
  body.vx = clamp((body.vx + force.x / body.mass) * damping, -MAX_SPEED, MAX_SPEED);
  body.vy = clamp((body.vy + force.y / body.mass) * damping, -MAX_SPEED, MAX_SPEED);
  body.x += body.vx;
  body.y += body.vy;
  body.px = body.x;
  body.py = body.y;
  // 撞到画布边缘时反弹并损失一半速度，不会飞出视野
  if (body.x < MARGIN_X || body.x > WIDTH - MARGIN_X) {
    body.x = clamp(body.x, MARGIN_X, WIDTH - MARGIN_X);
    body.vx *= -0.5;
  }
  if (body.y < MARGIN_Y || body.y > HEIGHT - MARGIN_Y) {
    body.y = clamp(body.y, MARGIN_Y, HEIGHT - MARGIN_Y);
    body.vy *= -0.5;
  }
}

/**
 * 拓扑图的弹簧模拟与拖动交互。placed 是各节点的停靠位置，hubKey 是 Hub 的键；
 * 返回每帧更新的坐标，以及挂到 SVG 元素上的指针、点击与键盘处理函数。
 */
export function useSpringMesh(placed: Ref<Placed[]>, hubKey: Ref<string>) {
  const bodies = new Map<string, Body>();
  /** 每帧写回的渲染坐标；对象整体替换，Vue 只在帧间更新一次 */
  const positions = ref<Record<string, Point>>({});
  const dragKey = ref("");
  let frame = 0;
  let lastTime = 0;
  let carry = 0;
  let primed = false;

  const canAnimate = typeof requestAnimationFrame === "function";
  const calm = typeof matchMedia === "function" && matchMedia("(prefers-reduced-motion: reduce)").matches;

  function pointOf(key: string, fallback: Point): Point {
    return positions.value[key] ?? fallback;
  }

  const hubPoint = computed<Point>(() => pointOf(hubKey.value, { x: CX, y: CY }));

  /** 节点增减或排布变化时对齐物理体：新节点从 Hub 弹出，已有节点保留当前位置与速度。 */
  function syncBodies(): void {
    const hubHome = { x: CX, y: CY };
    const wanted = new Map<string, { home: Point; isHub: boolean }>([
      [hubKey.value, { home: hubHome, isHub: true }],
    ]);
    for (const item of placed.value) wanted.set(item.key, { home: item.home, isHub: false });

    for (const key of [...bodies.keys()]) if (!wanted.has(key)) bodies.delete(key);
    for (const [key, spec] of wanted) {
      let body = bodies.get(key);
      if (!body) {
        // 首次渲染直接放在原位，之后新增的才从 Hub 弹出，避免每次进页面都满屏乱飞
        body = makeBody(key, spec.home, spec.isHub, primed && !spec.isHub ? hubHome : spec.home);
        bodies.set(key, body);
      }
      body.hx = spec.home.x;
      body.hy = spec.home.y;
      body.rest = spec.isHub ? 0 : Math.hypot(spec.home.x - hubHome.x, spec.home.y - hubHome.y);
    }
    primed = true;
    publish();
    wake();
  }

  function publish(): void {
    const next: Record<string, Point> = {};
    for (const body of bodies.values()) next[body.key] = { x: body.x, y: body.y };
    positions.value = next;
  }

  function tick(): void {
    const list = [...bodies.values()];
    const total = forces(list, bodies.get(hubKey.value));
    const damping = calm ? DAMPING_CALM : DAMPING;
    for (const body of list) advance(body, total.get(body)!, damping);
  }

  function settled(): boolean {
    for (const body of bodies.values()) {
      if (body.pinned) return false;
      if (Math.hypot(body.vx, body.vy) > REST_SPEED) return false;
    }
    return true;
  }

  function loop(time: number): void {
    frame = 0;
    carry += Math.min(time - lastTime, 50);
    lastTime = time;
    let steps = 0;
    while (carry >= STEP_MS && steps < 4) {
      tick();
      carry -= STEP_MS;
      steps += 1;
    }
    publish();
    // 这一帧没凑够一个步长（高刷新率屏，或首帧的浮点误差）时速度还是初始值 0，不能据此判定已静止
    if (steps === 0 || !settled() || dragKey.value) wake();
    else lastTime = 0;
  }

  function wake(): void {
    if (!canAnimate || frame) return;
    frame = requestAnimationFrame((time) => {
      if (!lastTime) lastTime = time - STEP_MS;
      loop(time);
    });
  }

  watch([placed, hubKey], syncBodies, { immediate: true });

  onBeforeUnmount(() => {
    if (frame && typeof cancelAnimationFrame === "function") cancelAnimationFrame(frame);
    frame = 0;
  });

  // ------------------------------------------------------------ 拖动
  const svg = ref<SVGSVGElement | null>(null);
  let drag: {
    key: string;
    start: Point;
    origin: Point;
    scale: number;
    moved: boolean;
    pointerId: number;
  } | null = null;
  let suppressClick = "";

  /** 屏幕像素换算到画布坐标的比例；SVG 按 meet 缩放，横纵比例相同，jsdom 里取不到尺寸时按 1 处理。 */
  function pixelScale(): number {
    const rect = svg.value?.getBoundingClientRect();
    if (!rect || !rect.width || !rect.height) return 1;
    return Math.max(WIDTH / rect.width, HEIGHT / rect.height);
  }

  function startDrag(event: PointerEvent, key: string): void {
    const body = bodies.get(key);
    if (event.button !== 0 || !body) return;
    drag = {
      key,
      start: { x: event.clientX, y: event.clientY },
      origin: { x: body.x, y: body.y },
      scale: pixelScale(),
      moved: false,
      pointerId: event.pointerId,
    };
    (event.currentTarget as Element).setPointerCapture?.(event.pointerId);
  }

  function moveDrag(event: PointerEvent): void {
    if (!drag || event.pointerId !== drag.pointerId) return;
    const body = bodies.get(drag.key);
    if (!body) return;
    const dx = event.clientX - drag.start.x;
    const dy = event.clientY - drag.start.y;
    if (!drag.moved && Math.hypot(dx, dy) < DRAG_THRESHOLD) return;
    if (!drag.moved) {
      drag.moved = true;
      dragKey.value = drag.key;
      body.pinned = true;
      body.px = body.x;
      body.py = body.y;
    }
    body.x = clamp(drag.origin.x + dx * drag.scale, MARGIN_X, WIDTH - MARGIN_X);
    body.y = clamp(drag.origin.y + dy * drag.scale, MARGIN_Y, HEIGHT - MARGIN_Y);
    publish();
    wake();
  }

  function endDrag(event: PointerEvent): void {
    if (!drag || event.pointerId !== drag.pointerId) return;
    (event.currentTarget as Element).releasePointerCapture?.(event.pointerId);
    const body = bodies.get(drag.key);
    if (drag.moved) {
      // 拖动结束后浏览器仍会触发一次 click，需要吞掉，免得每次拖完都弹出详情
      suppressClick = drag.key;
      if (body) {
        body.pinned = false; // 松手后带着最后的速度，被弹簧拉回去
      }
    }
    drag = null;
    dragKey.value = "";
    wake();
  }

  function click(key: string, action: () => void): void {
    if (suppressClick === key) {
      suppressClick = "";
      return;
    }
    suppressClick = "";
    action();
  }

  function keydown(event: KeyboardEvent, key: string, action: () => void): void {
    const direction: Record<string, Point> = {
      ArrowLeft: { x: -KICK, y: 0 },
      ArrowRight: { x: KICK, y: 0 },
      ArrowUp: { x: 0, y: -KICK },
      ArrowDown: { x: 0, y: KICK },
    };
    const kick = direction[event.key];
    const body = bodies.get(key);
    if (kick && body) {
      // 键盘没有拖动手势，用一次推力代替：节点被推开后会弹回，并带动邻居
      event.preventDefault();
      body.vx += kick.x;
      body.vy += kick.y;
      wake();
    } else if (event.key === "Enter" || event.key === " ") {
      event.preventDefault();
      action();
    }
  }

  return { svg, positions, dragKey, pointOf, hubPoint, startDrag, moveDrag, endDrag, click, keydown };
}
