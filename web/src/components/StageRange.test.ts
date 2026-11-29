import { mount } from "@vue/test-utils";
import { describe, expect, it } from "vitest";

import StageRange from "./StageRange.vue";

function mountRange(props: Record<string, unknown>) {
  return mount(StageRange, { props: { until: "organize", ...props } });
}

const thumbs = (wrapper: ReturnType<typeof mountRange>) => ({
  from: wrapper.find(".thumb-from"),
  until: wrapper.find(".thumb-until"),
});

describe("StageRange", () => {
  it("draws every stage with accessible sliders for both ends", () => {
    const wrapper = mountRange({ from: "media", until: "output" });
    expect(wrapper.findAll(".range-label").map((item) => item.text())).toEqual([
      "下载",
      "转写",
      "画面",
      "校对",
      "输出",
      "整理",
    ]);
    const { from, until } = thumbs(wrapper);
    expect(from.attributes("role")).toBe("slider");
    expect(from.attributes("aria-valuenow")).toBe("1");
    expect(from.attributes("aria-valuemax")).toBe("4"); // 起点最多到终点
    expect(until.attributes("aria-valuemin")).toBe("1"); // 终点最少到起点
    expect(until.attributes("aria-valuetext")).toBe("输出");
  });

  it("marks reuse, run and not-run zones and explains them in words", () => {
    const wrapper = mountRange({ from: "frames", until: "output", done: ["download", "media"] });
    const zones = wrapper
      .findAll(".range-stop")
      .map((stop) => stop.classes().find((name) => name.startsWith("zone-")));
    expect(zones).toEqual(["zone-reuse", "zone-reuse", "zone-run", "zone-run", "zone-run", "zone-idle"]);
    const text = wrapper.find(".range-legend").text().replace(/\s+/g, " ");
    expect(text).toContain("复用 下载、转写");
    expect(text).toContain("运行 画面 → 输出");
    expect(text).toContain("不运行 整理");
    expect(wrapper.find(".range-note").exists()).toBe(false); // 复用的两站都有结果
  });

  it("keeps both sliders visible when they sit on the same stage", () => {
    expect(mountRange({ from: "frames", until: "frames" }).find(".range-track").classes()).toContain(
      "together",
    );
    expect(mountRange({ from: "frames", until: "output" }).find(".range-track").classes()).not.toContain(
      "together",
    );
    expect(mountRange({ until: "frames", single: true }).find(".range-track").classes()).not.toContain(
      "together",
    );
  });

  it("tells the user which stage to be reused has no result", () => {
    const wrapper = mountRange({ from: "frames", until: "organize", done: ["download"] });
    expect(wrapper.find(".range-note").text()).toContain("转写");
    expect(wrapper.findAll(".range-stop")[1].classes()).toContain("missing");
  });

  it("moves with the keyboard and never lets the start pass the stop", async () => {
    const wrapper = mountRange({ from: "frames", until: "frames" });
    const { from, until } = thumbs(wrapper);
    await from.trigger("keydown", { key: "ArrowRight" });
    expect(wrapper.emitted("update:from")?.pop()).toEqual(["frames"]); // 起点已经在终点上
    await from.trigger("keydown", { key: "ArrowLeft" });
    expect(wrapper.emitted("update:from")?.pop()).toEqual(["media"]);
    await from.trigger("keydown", { key: "Home" });
    expect(wrapper.emitted("update:from")?.pop()).toEqual(["download"]);
    await until.trigger("keydown", { key: "ArrowLeft" });
    expect(wrapper.emitted("update:until")?.pop()).toEqual(["frames"]); // 终点不会越过起点
    await until.trigger("keydown", { key: "End" });
    expect(wrapper.emitted("update:until")?.pop()).toEqual(["organize"]);
    const before = wrapper.emitted("update:until")?.length ?? 0;
    await until.trigger("keydown", { key: "a" });
    expect(wrapper.emitted("update:until")?.length ?? 0).toBe(before);
  });

  it("moves the nearest slider when a stage name is clicked", async () => {
    const wrapper = mountRange({ from: "media", until: "organize" });
    const label = (text: string) => wrapper.findAll(".range-label").find((item) => item.text() === text)!;
    await label("下载").trigger("click"); // 在起点之前：移动起点
    expect(wrapper.emitted("update:from")?.pop()).toEqual(["download"]);
    await label("校对").trigger("click"); // 在中间：离起点更近
    expect(wrapper.emitted("update:from")?.pop()).toEqual(["proofread"]);
    await wrapper.setProps({ from: "download", until: "organize" });
    await label("输出").trigger("click"); // 在中间：离终点更近
    expect(wrapper.emitted("update:until")?.pop()).toEqual(["output"]);
  });

  it("follows a dragged slider to the nearest stop and lets go on release", async () => {
    const wrapper = mountRange({ from: "download", until: "organize" });
    const track = wrapper.find(".range-track").element as HTMLElement;
    track.getBoundingClientRect = () => ({ left: 100, width: 500, top: 0, height: 30 }) as DOMRect;
    const until = thumbs(wrapper).until.element as HTMLElement;
    const fire = (type: string, clientX: number) =>
      until.dispatchEvent(new MouseEvent(type, { bubbles: true, clientX, button: 0 }));
    fire("pointerdown", 600);
    fire("pointermove", 100 + 500 * 0.6); // 60% 的位置最近的是第 4 站「校对」
    expect(wrapper.emitted("update:until")?.pop()).toEqual(["proofread"]);
    fire("pointerup", 400);
    const before = wrapper.emitted("update:until")?.length ?? 0;
    fire("pointermove", 100); // 松手之后不再跟随
    expect(wrapper.emitted("update:until")?.length ?? 0).toBe(before);
  });

  it("offers a single stop slider when only the end can be chosen", async () => {
    const wrapper = mountRange({ until: "download", single: true, skipped: ["frames"] });
    expect(wrapper.find(".thumb-from").exists()).toBe(false);
    expect(wrapper.find(".range-legend").text().replace(/\s+/g, " ")).toContain("稍后继续 转写");
    expect(wrapper.find(".range-note").exists()).toBe(false);
    expect(wrapper.findAll(".range-label")[2].classes()).toContain("skipped"); // 被设置关掉的阶段划线
    await wrapper.find(".thumb-until").trigger("keydown", { key: "ArrowRight" });
    expect(wrapper.emitted("update:until")?.pop()).toEqual(["media"]);
    await wrapper.findAll(".range-label")[4].trigger("click");
    expect(wrapper.emitted("update:until")?.pop()).toEqual(["output"]);
  });
});
