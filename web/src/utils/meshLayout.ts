// 拓扑图的类型、静态排布与几何计算。都是纯函数，物理模拟见 composables/useSpringMesh.ts。

export type MeshKind = "hub" | "local" | "remote" | "external";
export type MeshStatus = "on" | "busy" | "warn" | "err" | "off";
/** 围绕 Hub 的三个分组 */
export type MeshGroup = Exclude<MeshKind, "hub">;

export interface MeshNode {
  id: string;
  kind: MeshKind;
  label: string;
  /** 图中节点下方的小字，例如能力数量 */
  sub?: string;
  status: MeshStatus;
}

export type Point = { x: number; y: number };

export interface Placed {
  key: string;
  /** null 表示分组末尾的「＋」入口 */
  node: MeshNode | null;
  kind: MeshGroup;
  /** 没有外力时停靠的位置 */
  home: Point;
}

// 版心约 800px，画布尺寸贴近它，文字缩放后才不会过小
export const WIDTH = 800;
export const HEIGHT = 400;
export const CX = WIDTH / 2;
export const CY = 190;
const RX = 262;
const RY = 128;
export const MARGIN_X = 30;
export const MARGIN_Y = 28;

/** 三个分组各占一个扇区：本机节点在左，连入的节点在下，外部 Hub 在右。 */
const SECTORS: Record<MeshGroup, { center: number; maxSpan: number; step: number }> = {
  local: { center: 180, maxSpan: 150, step: 36 },
  remote: { center: 90, maxSpan: 130, step: 40 },
  external: { center: 0, maxSpan: 150, step: 36 },
};

/** 把一个分组的节点沿椭圆均匀排开；addLabel 非空时在末尾追加「＋」入口。 */
export function placeGroup(kind: MeshGroup, nodes: MeshNode[], addLabel?: string): Placed[] {
  const items: (MeshNode | null)[] = addLabel ? [...nodes, null] : [...nodes];
  const sector = SECTORS[kind];
  const span = Math.min(sector.maxSpan, sector.step * Math.max(0, items.length - 1));
  return items.map((node, index) => {
    const offset = items.length === 1 ? 0 : -span / 2 + (span * index) / (items.length - 1);
    const angle = ((sector.center + offset) * Math.PI) / 180;
    return {
      key: node ? `${node.kind}:${node.id}` : `add:${kind}`,
      node,
      kind,
      home: { x: CX + RX * Math.cos(angle), y: CY + RY * Math.sin(angle) },
    };
  });
}

/** 按近似宽度截断：中文约 13px，西文约 7px，避免两侧标签压到相邻节点。 */
export function shorten(text: string, maxWidth = 100): string {
  let width = 0;
  for (let index = 0; index < text.length; index += 1) {
    width += text.charCodeAt(index) > 255 ? 13 : 7;
    if (width > maxWidth) return `${text.slice(0, Math.max(1, index - 1))}…`;
  }
  return text;
}

// 箭头尖端离轮廓的留白，以及箭头本身的大小（画布像素）
const ARROW_LENGTH = 11;
const ARROW_HALF_WIDTH = 5.5;
// 轮廓半径取形状半径加描边；菱形按朝向取最远处（18√2），保证尖端不被形状盖住
const HUB_OUTLINE = 50;
const OUTLINE: Partial<Record<MeshGroup, number>> = { remote: 26, external: 29 };

/**
 * 连线箭头：由主动发起连接的一方指向被连接的一方。
 * 连入的节点主动连本机 Hub（箭头落在 Hub 一侧），本机 Hub 主动连外部 Hub（箭头落在外部 Hub 一侧）；
 * 本机节点与 Hub 在同一进程里，没有「连接」可言，不画箭头。
 * 任务下发方向与它相反，所以不用箭头表示数据流向，流动的虚线才表示正在执行。
 */
export function arrowPath(item: Placed, hub: Point, node: Point): string {
  const outline = OUTLINE[item.kind];
  if (!item.node || outline === undefined) return "";
  const toHub = item.kind === "remote";
  const from = toHub ? node : hub;
  const to = toHub ? hub : node;
  const dx = to.x - from.x;
  const dy = to.y - from.y;
  const dist = Math.hypot(dx, dy);
  // 两个形状挤在一起时没有空间画箭头，隐藏比画在形状里面更好
  if (dist < HUB_OUTLINE + outline + ARROW_LENGTH) return "";
  const ux = dx / dist;
  const uy = dy / dist;
  const reach = toHub ? HUB_OUTLINE : outline;
  const tipX = to.x - ux * reach;
  const tipY = to.y - uy * reach;
  const baseX = tipX - ux * ARROW_LENGTH;
  const baseY = tipY - uy * ARROW_LENGTH;
  const wx = -uy * ARROW_HALF_WIDTH;
  const wy = ux * ARROW_HALF_WIDTH;
  const round = (value: number): number => Math.round(value * 100) / 100;
  return `M${round(tipX)} ${round(tipY)}L${round(baseX + wx)} ${round(baseY + wy)}L${round(baseX - wx)} ${round(baseY - wy)}Z`;
}

export function labelSide(kind: MeshGroup): "left" | "right" | "below" {
  return kind === "local" ? "left" : kind === "external" ? "right" : "below";
}

export const KIND_NAMES: Record<MeshKind, string> = {
  hub: "本机 Hub",
  local: "本机节点",
  remote: "连入节点",
  external: "外部 Hub",
};

/** 读屏用：箭头只靠视觉表达，方向在名称里再说一遍。 */
const DIRECTION_NAMES: Partial<Record<MeshKind, string>> = {
  remote: "由它连入本机 Hub",
  external: "由本机连出",
};

const STATUS_NAMES: Record<MeshStatus, string> = {
  on: "在线",
  busy: "执行中",
  warn: "连接中",
  err: "异常",
  off: "离线",
};

export function ariaLabel(item: Placed, addLabel = ""): string {
  if (!item.node) return addLabel;
  const direction = DIRECTION_NAMES[item.node.kind] ? `，${DIRECTION_NAMES[item.node.kind]}` : "";
  return `${KIND_NAMES[item.node.kind]} ${item.node.label}${direction}，${STATUS_NAMES[item.node.status]}，点击查看详情，方向键推动`;
}
