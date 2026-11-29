import { describe, expect, it } from "vitest";

import { fileSize, isPartial, jobStatus, nextStage, stageIndex, stageOrder } from "./format";

describe("阶段顺序", () => {
  it("继续处理从停下的阶段之后开始，整理之后没有下一阶段", () => {
    expect(nextStage("download")).toBe("media");
    expect(nextStage("output")).toBe("organize");
    expect(nextStage("organize")).toBe("organize");
    expect(nextStage(undefined)).toBe("organize");
  });

  it("阶段下标与后端流水线顺序一致", () => {
    expect(stageOrder.map(stageIndex)).toEqual([0, 1, 2, 3, 4, 5]);
    expect(stageIndex("render")).toBe(-1);
  });
});

describe("课次状态", () => {
  it("只处理到中间阶段的已完成课次显示为停在哪一步", () => {
    expect(isPartial({ status: "done", until: "download" })).toBe(true);
    expect(jobStatus({ status: "done", until: "download" })).toBe("已下载");
    expect(jobStatus({ status: "done", until: "media" })).toBe("已转写");
  });

  it("跑完整条流水线、进行中或失败的课次沿用原状态", () => {
    expect(isPartial({ status: "done", until: "organize" })).toBe(false);
    expect(isPartial({ status: "running", until: "download" })).toBe(false);
    expect(jobStatus({ status: "done", until: "organize" })).toBe("已完成");
    expect(jobStatus({ status: "failed", until: "download" })).toBe("失败");
  });
});

describe("文件大小", () => {
  it("按 1024 进位并保留合适的精度", () => {
    expect(fileSize(0)).toBe("0 B");
    expect(fileSize(512)).toBe("512 B");
    expect(fileSize(1536)).toBe("1.5 KB");
    expect(fileSize(5 * 1024 * 1024)).toBe("5.0 MB");
    expect(fileSize(300 * 1024 * 1024)).toBe("300 MB");
  });
});
