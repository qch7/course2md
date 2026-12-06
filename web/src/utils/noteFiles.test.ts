import { describe, expect, it } from "vitest";

import { isBriefNote } from "./noteFiles";

describe("笔记版本", () => {
  it("缩略版笔记认得出来", () => {
    expect(isBriefNote("编译原理_2026-11-09_缩略笔记.md")).toBe(true);
  });

  it("详细版和其他文件不算缩略版", () => {
    expect(isBriefNote("编译原理_2026-11-09_详细笔记.md")).toBe(false);
    expect(isBriefNote("缩略笔记.md")).toBe(false);
    expect(isBriefNote(undefined)).toBe(false);
    expect(isBriefNote("")).toBe(false);
  });
});
