/**
 * 侧边栏课程列表的排序方式。取值同时写进浏览器本地存储，旧版本只有 recent / alpha，
 * 它们保持原来的含义（最近修改在前、A→Z），所以升级后无需迁移。
 */
export type SortMode = "recent" | "recent-asc" | "alpha" | "alpha-desc";

/** 点击排序按钮时的循环顺序。 */
export const SORT_MODES: readonly SortMode[] = ["recent", "recent-asc", "alpha", "alpha-desc"];

export const SORT_LABELS: Record<SortMode, string> = {
  recent: "最近修改在前",
  "recent-asc": "最早修改在前",
  alpha: "字母顺序 A→Z",
  "alpha-desc": "字母倒序 Z→A",
};

export function isSortMode(value: unknown): value is SortMode {
  return SORT_MODES.includes(value as SortMode);
}

export function nextSortMode(mode: SortMode): SortMode {
  return SORT_MODES[(SORT_MODES.indexOf(mode) + 1) % SORT_MODES.length];
}

/**
 * 以英文字母或数字开头的名称排在中文前面，其余按拼音；数字按数值比较（“第 2 周”排在“第 10 周”前），忽略大小写。
 * zh-CN 排序规则本身把汉字排在拉丁字母之前，中英文混排时不符合文件管理器的习惯，所以这里单独处理。
 */
export function compareText(a: string, b: string): number {
  const latin = (text: string) => /^[\x21-\x7e]/.test(text.trimStart());
  if (latin(a) !== latin(b)) return latin(a) ? -1 : 1;
  return a.localeCompare(b, "zh-CN", { numeric: true, sensitivity: "base" });
}

/**
 * 返回排好序的新数组。倒序只翻转主排序维度；主维度相同时固定用另一个维度打破平局
 * （时间相同按名称升序，名称相同按最新在前），这样翻转方向不会让并列项来回跳动。
 */
export function sortItems<T>(
  items: readonly T[],
  mode: SortMode,
  label: (item: T) => string,
  modified: (item: T) => number,
): T[] {
  const byName = (a: T, b: T) => compareText(label(a), label(b));
  const byTime = (a: T, b: T) => modified(a) - modified(b);
  const newestFirst = (a: T, b: T) => byTime(b, a);
  const comparators: Record<SortMode, (a: T, b: T) => number> = {
    recent: (a, b) => newestFirst(a, b) || byName(a, b),
    "recent-asc": (a, b) => byTime(a, b) || byName(a, b),
    alpha: (a, b) => byName(a, b) || newestFirst(a, b),
    "alpha-desc": (a, b) => byName(b, a) || newestFirst(a, b),
  };
  return [...items].sort(comparators[mode]);
}
