import { describe, expect, it } from "vitest";

import { compareText, isSortMode, nextSortMode, sortItems } from "./courseSort";

interface Item {
  name: string;
  at: number;
}

const label = (item: Item) => item.name;
const modified = (item: Item) => item.at;

describe("sortItems", () => {
  const items: Item[] = [
    { name: "编译原理", at: 30 },
    { name: "Algorithms", at: 10 },
    { name: "操作系统", at: 20 },
  ];

  it("puts the most recently modified first", () => {
    expect(sortItems(items, "recent", label, modified).map(label)).toEqual([
      "编译原理",
      "操作系统",
      "Algorithms",
    ]);
  });

  it("puts the oldest first in ascending time order", () => {
    expect(sortItems(items, "recent-asc", label, modified).map(label)).toEqual([
      "Algorithms",
      "操作系统",
      "编译原理",
    ]);
  });

  it("sorts by name, with latin before pinyin", () => {
    expect(sortItems(items, "alpha", label, modified).map(label)).toEqual([
      "Algorithms",
      "编译原理",
      "操作系统",
    ]);
  });

  it("reverses the name order for descending alphabetical", () => {
    expect(sortItems(items, "alpha-desc", label, modified).map(label)).toEqual([
      "操作系统",
      "编译原理",
      "Algorithms",
    ]);
  });

  it("breaks ties with the other dimension and leaves the input untouched", () => {
    const tied: Item[] = [
      { name: "b", at: 1 },
      { name: "a", at: 1 },
      { name: "c", at: 2 },
    ];
    expect(sortItems(tied, "recent", label, modified).map(label)).toEqual(["c", "a", "b"]);
    // 倒序只翻转主维度：时间相同的 a、b 仍按名称升序
    expect(sortItems(tied, "recent-asc", label, modified).map(label)).toEqual(["a", "b", "c"]);
    const sameName = [...tied, { name: "a", at: 5 }];
    expect(sortItems(sameName, "alpha", label, modified).map((item) => item.at)).toEqual([5, 1, 1, 2]);
    // 名称相同的两个 a 在两个方向上都是最新在前
    expect(sortItems(sameName, "alpha-desc", label, modified).map((item) => item.at)).toEqual([2, 1, 5, 1]);
    expect(tied.map(label)).toEqual(["b", "a", "c"]);
  });
});

describe("compareText", () => {
  it("puts latin names before Chinese ones and orders Chinese by pinyin", () => {
    expect(["操作系统", "Zebra", "编译原理", "algorithms"].sort(compareText)).toEqual([
      "algorithms",
      "Zebra",
      "编译原理",
      "操作系统",
    ]);
  });

  it("compares numbers by value so week 2 comes before week 10", () => {
    expect(["第 10 周", "第 2 周"].sort(compareText)).toEqual(["第 2 周", "第 10 周"]);
  });
});

describe("sort mode helpers", () => {
  it("cycles through all four modes and comes back to the start", () => {
    expect(nextSortMode("recent")).toBe("recent-asc");
    expect(nextSortMode("recent-asc")).toBe("alpha");
    expect(nextSortMode("alpha")).toBe("alpha-desc");
    expect(nextSortMode("alpha-desc")).toBe("recent");
  });

  it("keeps accepting the values stored by the two-mode version", () => {
    expect(isSortMode("recent")).toBe(true);
    expect(isSortMode("alpha")).toBe(true);
  });

  it("rejects unknown stored values", () => {
    expect(isSortMode("alpha-desc")).toBe(true);
    expect(isSortMode("oldest")).toBe(false);
    expect(isSortMode(null)).toBe(false);
  });
});
