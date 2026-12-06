import { describe, expect, it } from "vitest";

import { ariaLabel, arrowPath, CX, CY, labelSide, placeGroup, shorten } from "./meshLayout";

const node = (id: string, kind: "local" | "remote" | "external" = "remote") => ({
  id,
  kind,
  label: id,
  status: "on" as const,
});

describe("meshLayout", () => {
  it("spreads a group around its sector and appends the add entry", () => {
    const placed = placeGroup("remote", [node("a"), node("b")], "生成令牌");
    expect(placed.map((item) => item.key)).toEqual(["remote:a", "remote:b", "add:remote"]);
    // 连入的节点在 Hub 正下方，三个点左右对称
    expect(placed[1]!.home.x).toBeCloseTo(CX);
    expect(placed[1]!.home.y).toBeGreaterThan(CY);
    expect(placed[0]!.home.x + placed[2]!.home.x).toBeCloseTo(2 * CX);
  });

  it("puts a lone vertex in the middle of its sector", () => {
    const [only] = placeGroup("local", [node("x", "local")]);
    expect(only!.home.x).toBeLessThan(CX);
    expect(only!.home.y).toBeCloseTo(CY);
  });

  it("shortens long labels by approximate width", () => {
    expect(shorten("short")).toBe("short");
    expect(shorten("一二三四五六七八九十")).toBe("一二三四五六…");
  });

  it("draws arrows from the side that opened the connection, and none for local nodes", () => {
    const hub = { x: 400, y: 190 };
    const [remote] = placeGroup("remote", [node("r")]);
    const [external] = placeGroup("external", [node("e", "external")]);
    const [local] = placeGroup("local", [node("l", "local")]);
    // 连入的节点指向 Hub：箭头尖端落在 Hub 轮廓上（Hub 正下方 50px）
    expect(arrowPath(remote!, hub, remote!.home)).toMatch(/^M400 240L/);
    expect(arrowPath(external!, hub, external!.home)).toMatch(/^M\d/);
    expect(arrowPath(local!, hub, local!.home)).toBe("");
    // 挤在一起时不画
    expect(arrowPath(remote!, hub, { x: 400, y: 260 })).toBe("");
  });

  it("names the direction and status for screen readers", () => {
    const [remote, add] = placeGroup("remote", [node("lab")], "生成令牌");
    expect(ariaLabel(remote!)).toBe("连入节点 lab，由它连入本机 Hub，在线，点击查看详情，方向键推动");
    expect(ariaLabel(add!, "生成令牌")).toBe("生成令牌");
    expect(labelSide("local")).toBe("left");
    expect(labelSide("external")).toBe("right");
    expect(labelSide("remote")).toBe("below");
  });
});
