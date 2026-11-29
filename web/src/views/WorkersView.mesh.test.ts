import { QueryClient, VueQueryPlugin } from "@tanstack/vue-query";
import { flushPromises, mount, type VueWrapper } from "@vue/test-utils";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { client, type Worker } from "@/api/client";
import { session } from "@/stores/session";
import { ui } from "@/stores/ui";

import WorkersView from "./WorkersView.vue";

const available = [
  "asr",
  "frames",
  "frame-selector:general",
  "hub",
  "llm-api",
  "resolver:hdu",
  "resolver:hdu@0.1.0",
];

function worker(overrides: Partial<Worker>): Worker {
  return {
    id: "node-old",
    name: "旧电脑",
    kind: "remote",
    capabilities: [],
    disabled: true,
    online: false,
    owner_id: null,
    last_seen: 0,
    version: "",
    protocol: 2,
    compatible: true,
    hub_protocol: 2,
    ...overrides,
  };
}

const hubLinksData = {
  can_manage: true,
  capabilities: available,
  default_name: "LAPTOP-TEST",
  default_work_dir: "D:\\course2md-worker",
  links: [
    {
      id: "link-1",
      hub_url: "https://course.huaiyu.me",
      name: "LAPTOP-TEST",
      status: "busy",
      worker_id: "node-9",
      capabilities: ["asr"],
      completed_tasks: 3,
      failed_tasks: 1,
      logs: ["[20:00:00] 已连接"],
    },
  ],
};

const localNodesData = {
  can_manage: true,
  available_capabilities: available,
  nodes: [
    {
      id: "builtin",
      name: "内置节点",
      builtin: true,
      enabled: true,
      auto: true,
      selected: [],
      capabilities: available,
      online: true,
      busy: false,
    },
    {
      id: "local-abc",
      name: "只做转写",
      builtin: false,
      enabled: true,
      auto: false,
      selected: ["asr"],
      capabilities: ["asr"],
      online: true,
      busy: true,
    },
  ],
};

const workersData = {
  workers: [
    worker({ id: "builtin", name: "内置节点", kind: "builtin", disabled: false, online: true }),
    worker({
      id: "node-remote",
      name: "实验室显卡机",
      disabled: false,
      online: true,
      capabilities: ["asr", "agent:dsh"],
      last_seen: 1700000000,
    }),
  ],
};

describe("mesh topology and local nodes", () => {
  let wrapper: VueWrapper;
  let queryClient: QueryClient;

  beforeEach(() => {
    session.mode = "local";
    session.user = { id: "local", username: "本机", role: "admin", disabled: false };
    ui.error = "";
    ui.toast = "";
    // jsdom 没有实现 <dialog> 的模态方法，这里补一个最小版本
    Object.defineProperty(HTMLDialogElement.prototype, "showModal", {
      configurable: true,
      value(this: HTMLDialogElement) {
        this.open = true;
      },
    });
    Object.defineProperty(HTMLDialogElement.prototype, "close", {
      configurable: true,
      value(this: HTMLDialogElement, returnValue = "") {
        this.returnValue = returnValue;
        this.open = false;
        this.dispatchEvent(new Event("close"));
      },
    });
    vi.spyOn(client, "GET").mockImplementation((path: string) => {
      const data =
        path === "/api/v1/hub-links"
          ? hubLinksData
          : path === "/api/v1/local-nodes"
            ? localNodesData
            : workersData;
      return Promise.resolve({ data, response: new Response() }) as never;
    });
    vi.spyOn(client, "POST").mockResolvedValue({
      data: { node: { id: "local-new" } },
      response: new Response(),
    } as never);
    vi.spyOn(client, "PATCH").mockResolvedValue({
      data: { node: { id: "local-abc" } },
      response: new Response(),
    } as never);
    vi.spyOn(client, "DELETE").mockResolvedValue({ data: { ok: true }, response: new Response() });
  });

  afterEach(() => {
    wrapper?.unmount();
    queryClient?.clear();
    vi.restoreAllMocks();
    Reflect.deleteProperty(HTMLDialogElement.prototype, "showModal");
    Reflect.deleteProperty(HTMLDialogElement.prototype, "close");
  });

  async function render(): Promise<void> {
    queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    wrapper = mount(WorkersView, { global: { plugins: [[VueQueryPlugin, { queryClient }]] } });
    await flushPromises();
  }

  it("draws the hub in the center with colored local, remote and external vertices", async () => {
    await render();
    expect(wrapper.findAll(".mesh-vertex.kind-hub")).toHaveLength(1);
    expect(wrapper.findAll(".mesh-vertex.kind-local:not(.status-add)")).toHaveLength(2);
    expect(wrapper.findAll(".mesh-vertex.kind-remote:not(.status-add)")).toHaveLength(1);
    expect(wrapper.findAll(".mesh-vertex.kind-external:not(.status-add)")).toHaveLength(1);
    expect(wrapper.find(".mesh-vertex.kind-local.status-busy").text()).toContain("只做转写");
    expect(wrapper.find(".mesh-legend").text()).toContain("2 / 2 在线");
    // 内置节点只在「本机节点」里出现，不再混进「连入本机的节点」
    expect(wrapper.findAll(".worker-card").some((card) => card.text().includes("内置节点"))).toBe(false);
  });

  it("points arrows from the side that opened the connection to the hub it connected to", async () => {
    // 节点数据异步到达，新节点先从 Hub 位置弹出，此时挤在一起不画箭头；手动推进动画帧让布局先静止
    let pending: FrameRequestCallback[] = [];
    let clock = 1000;
    vi.stubGlobal("requestAnimationFrame", (callback: FrameRequestCallback) => pending.push(callback));
    vi.stubGlobal("cancelAnimationFrame", () => undefined);
    try {
      await render();
      for (let index = 0; index < 300; index += 1) {
        const callbacks = pending;
        pending = [];
        clock += 17;
        for (const callback of callbacks) callback(clock);
        await flushPromises();
      }
      assertArrows();
    } finally {
      vi.unstubAllGlobals();
    }
  });

  function assertArrows(): void {
    // 本机节点在同一进程内没有连接，不画箭头；连入的节点与外部 Hub 各一支
    expect(wrapper.findAll(".mesh-arrow.kind-local")).toHaveLength(0);
    expect(wrapper.findAll(".mesh-arrow.kind-remote")).toHaveLength(1);
    expect(wrapper.findAll(".mesh-arrow.kind-external")).toHaveLength(1);
    // 「＋」入口不是真实连接
    expect(wrapper.findAll(".mesh-arrow.status-add")).toHaveLength(0);

    const hub = position(".mesh-hub");
    const tip = (kind: string): { x: number; y: number } => {
      const d = wrapper.find(`.mesh-arrow.kind-${kind}`).attributes("d")!;
      const [x, y] = /^M([-\d.e]+) ([-\d.e]+)/.exec(d)!.slice(1).map(Number);
      return { x: x!, y: y! };
    };
    const node = (kind: string): { x: number; y: number } =>
      position(`.mesh-vertex.kind-${kind}:not(.status-add)`);
    const gap = (a: { x: number; y: number }, b: { x: number; y: number }): number =>
      Math.hypot(a.x - b.x, a.y - b.y);

    // 连入的节点主动连 Hub：尖端贴着 Hub 轮廓，而不是节点
    expect(gap(tip("remote"), hub)).toBeCloseTo(50, 0);
    expect(gap(tip("remote"), node("remote"))).toBeGreaterThan(gap(tip("remote"), hub));
    // 本机 Hub 主动连外部 Hub：尖端贴着外部 Hub 轮廓
    expect(gap(tip("external"), node("external"))).toBeCloseTo(29, 0);
    expect(gap(tip("external"), hub)).toBeGreaterThan(gap(tip("external"), node("external")));

    expect(wrapper.find(".mesh-vertex.kind-remote:not(.status-add)").attributes("aria-label")).toContain(
      "由它连入本机 Hub",
    );
    expect(wrapper.find(".mesh-vertex.kind-external:not(.status-add)").attributes("aria-label")).toContain(
      "由本机连出",
    );
    expect(wrapper.find(".mesh-foot").text()).toContain("箭头 = 发起连接的一方");
  }

  function position(selector: string): { x: number; y: number } {
    const match = /translate\(([-\d.e]+) ([-\d.e]+)\)/.exec(wrapper.find(selector).attributes("transform")!)!;
    return { x: Number(match[1]), y: Number(match[2]) };
  }

  // jsdom 没有 PointerEvent，VTU 会退回 MouseEvent 且无法给它赋 clientX，所以直接派发原生事件；
  // MouseEvent 的 button 默认为 0（主键），正好满足拖动条件
  async function pointer(selector: string, type: string, x: number, y: number): Promise<void> {
    wrapper
      .find(selector)
      .element.dispatchEvent(new MouseEvent(type, { bubbles: true, clientX: x, clientY: y }));
    await flushPromises();
  }

  async function dragBy(selector: string, dx: number, dy: number): Promise<void> {
    await pointer(selector, "pointerdown", 100, 100);
    await pointer(selector, "pointermove", 100 + dx, 100 + dy);
    await pointer(selector, "pointerup", 100 + dx, 100 + dy);
  }

  describe("spring physics", () => {
    let queue: FrameRequestCallback[] = [];
    let now = 1000;
    const remote = ".mesh-vertex.kind-remote:not(.status-add)";
    const builtin = ".mesh-vertex.kind-local:not(.status-add)";

    beforeEach(() => {
      queue = [];
      now = 1000;
      // 手动推进动画帧，让弹簧模拟在测试里完全确定
      vi.stubGlobal("requestAnimationFrame", (callback: FrameRequestCallback) => queue.push(callback));
      vi.stubGlobal("cancelAnimationFrame", () => undefined);
    });

    afterEach(() => {
      vi.unstubAllGlobals();
    });

    async function frames(count: number, each?: () => void): Promise<void> {
      for (let index = 0; index < count; index += 1) {
        const callbacks = queue;
        queue = [];
        now += 17;
        for (const callback of callbacks) callback(now);
        await flushPromises();
        each?.();
      }
    }

    it("lets go of a dragged vertex without opening its details and keeps the edge attached", async () => {
      await render();
      await frames(300);
      const before = position(remote);
      await dragBy(remote, 60, -40);
      const moved = position(remote);
      expect(moved.x).toBeCloseTo(before.x + 60);
      expect(moved.y).toBeCloseTo(before.y - 40);
      await wrapper.find(remote).trigger("click");
      expect((wrapper.find(".node-dialog").element as HTMLDialogElement).open).toBe(false);
      const edge = wrapper.findAll(".mesh-edge.kind-remote:not(.status-add)")[0]!;
      expect(Number(edge.attributes("x2"))).toBeCloseTo(moved.x);
      expect(Number(edge.attributes("y2"))).toBeCloseTo(moved.y);
    });

    it("pulls the hub and the other vertices along while one vertex is held", async () => {
      await render();
      await frames(300);
      const hubBefore = position(".mesh-hub");
      const otherBefore = position(".mesh-vertex.kind-external:not(.status-add)");
      await pointer(remote, "pointerdown", 100, 100);
      await pointer(remote, "pointermove", 100 + 20, 100 + 70);
      await frames(40);
      const hubAfter = position(".mesh-hub");
      expect(Math.hypot(hubAfter.x - hubBefore.x, hubAfter.y - hubBefore.y)).toBeGreaterThan(3);
      const otherAfter = position(".mesh-vertex.kind-external:not(.status-add)");
      expect(Math.hypot(otherAfter.x - otherBefore.x, otherAfter.y - otherBefore.y)).toBeGreaterThan(1);
      // 每条连线都挂在 Hub 当前位置上
      for (const edge of wrapper.findAll(".mesh-edge")) {
        expect(Number(edge.attributes("x1"))).toBeCloseTo(hubAfter.x);
        expect(Number(edge.attributes("y1"))).toBeCloseTo(hubAfter.y);
      }
    });

    it("bounces past its home after release, then settles back where it started", async () => {
      await render();
      await frames(300);
      const home = position(remote);
      await dragBy(remote, 0, -70);
      let farthest = home.y;
      await frames(600, () => {
        farthest = Math.max(farthest, position(remote).y);
      });
      expect(farthest).toBeGreaterThan(home.y + 1); // 冲过原位，说明有回弹
      const rested = position(remote);
      expect(Math.hypot(rested.x - home.x, rested.y - home.y)).toBeLessThan(1.5);
      expect(queue).toHaveLength(0); // 静止后不再占用动画帧
    });

    it("treats tiny jitter as a click and pushes a vertex with the arrow keys", async () => {
      await render();
      await frames(300);
      const before = position(builtin);
      await dragBy(builtin, 1, 1);
      expect(position(builtin)).toEqual(before);
      await wrapper.find(builtin).trigger("click");
      expect((wrapper.find(".node-dialog").element as HTMLDialogElement).open).toBe(true);
      await wrapper.find(builtin).trigger("keydown", { key: "ArrowUp" });
      await frames(4);
      expect(position(builtin).y).toBeLessThan(before.y - 1);
    });
  });

  it("opens a detail dialog with grouped capabilities when a vertex is clicked", async () => {
    await render();
    await wrapper.find(".mesh-vertex.kind-remote:not(.status-add)").trigger("click");
    await flushPromises();
    const dialog = wrapper.find(".node-dialog");
    expect((dialog.element as HTMLDialogElement).open).toBe(true);
    expect(dialog.text()).toContain("实验室显卡机");
    expect(dialog.text()).toContain("连入本机的节点");
    expect(dialog.text()).toContain("转写");
    expect(dialog.text()).toContain("DSH");
    await dialog.find(".dialog-footer .quiet-button:last-child").trigger("click");
    await flushPromises();
    expect((wrapper.find(".node-dialog").element as HTMLDialogElement).open).toBe(false);
  });

  it("shows the external hub status, counters and logs in its detail dialog", async () => {
    await render();
    await wrapper.find(".mesh-vertex.kind-external:not(.status-add)").trigger("click");
    await flushPromises();
    const text = wrapper.find(".node-dialog").text();
    expect(text).toContain("course.huaiyu.me");
    expect(text).toContain("执行中");
    expect(text).toContain("3 / 1 次");
    expect(text).toContain("连接日志（1）");
  });

  it("lists a resolver and its versioned declaration as a single choice", async () => {
    await render();
    await wrapper.find(".mesh-vertex.kind-local.status-add").trigger("click");
    const dialog = wrapper.find(".local-node-dialog");
    const labels = dialog.findAll(".check-row label").map((label) => label.text());
    expect(labels.filter((text) => text.includes("hdu"))).toEqual(["来源：hdu v0.1.0"]);
    for (const box of dialog.findAll(".check-row input[type=checkbox]")) {
      await box.setValue(box.element.parentElement!.textContent!.includes("hdu"));
    }
    await dialog.find("form").trigger("submit");
    await flushPromises();
    expect(client.POST).toHaveBeenCalledWith("/api/v1/local-nodes", {
      body: expect.objectContaining({ capabilities: ["resolver:hdu", "resolver:hdu@0.1.0"] }),
    });
  });

  it("creates a local node with a chosen subset of capabilities", async () => {
    await render();
    await wrapper.find(".mesh-vertex.kind-local.status-add").trigger("click");
    await flushPromises();
    const dialog = wrapper.find(".local-node-dialog");
    expect((dialog.element as HTMLDialogElement).open).toBe(true);
    await dialog.find("input[maxlength]").setValue("只做转写2");
    for (const box of dialog.findAll(".check-row input[type=checkbox]")) {
      const label = box.element.parentElement!.textContent!.trim();
      await box.setValue(label === "转写");
    }
    await dialog.find("form").trigger("submit");
    await flushPromises();
    expect(client.POST).toHaveBeenCalledWith("/api/v1/local-nodes", {
      body: { name: "只做转写2", auto: false, capabilities: ["asr"], enabled: true },
    });
    expect(ui.toast).toBe("本机节点已创建");
  });

  it("refuses to save a custom node without any capability", async () => {
    await render();
    await wrapper.find(".mesh-vertex.kind-local.status-add").trigger("click");
    const dialog = wrapper.find(".local-node-dialog");
    for (const box of dialog.findAll(".check-row input[type=checkbox]")) await box.setValue(false);
    expect(dialog.text()).toContain("请至少选择一项能力");
    expect(dialog.find("button[type=submit]").attributes("disabled")).toBeDefined();
    await dialog.find("form").trigger("submit");
    expect(client.POST).not.toHaveBeenCalled();
  });

  it("edits a node's capabilities from its card", async () => {
    await render();
    const card = wrapper.findAll(".local-node-card").find((item) => item.text().includes("只做转写"))!;
    await card
      .findAll("button")
      .find((button) => button.text() === "编辑")!
      .trigger("click");
    const dialog = wrapper.find(".local-node-dialog");
    expect(dialog.find("h2").text()).toBe("编辑本机节点");
    const checked = dialog
      .findAll(".check-row input[type=checkbox]")
      .filter((box) => (box.element as HTMLInputElement).checked);
    expect(checked).toHaveLength(1);
    await dialog.find("input[type=radio]").setValue(true);
    await dialog.find("form").trigger("submit");
    await flushPromises();
    expect(client.PATCH).toHaveBeenCalledWith("/api/v1/local-nodes/{node_id}", {
      params: { path: { node_id: "local-abc" } },
      body: { name: "只做转写", auto: true, capabilities: [], enabled: true },
    });
  });

  it("deletes a custom local node after confirmation but never the builtin node", async () => {
    await render();
    const builtinCard = wrapper.findAll(".local-node-card").find((item) => item.text().includes("内置节点"))!;
    expect(builtinCard.findAll("button").map((button) => button.text())).not.toContain("删除");
    const card = wrapper.findAll(".local-node-card").find((item) => item.text().includes("只做转写"))!;
    await card
      .findAll("button")
      .find((button) => button.text() === "删除")!
      .trigger("click");
    await flushPromises();
    expect(client.DELETE).not.toHaveBeenCalled();
    await wrapper.find(".confirm-dialog .primary-button").trigger("click");
    await flushPromises();
    expect(client.DELETE).toHaveBeenCalledWith("/api/v1/local-nodes/{node_id}", {
      params: { path: { node_id: "local-abc" } },
    });
    expect(ui.toast).toBe("本机节点已删除");
  });
  it("flags a node whose protocol does not match the hub and says what to do", async () => {
    workersData.workers.push(
      worker({
        id: "node-stale",
        name: "旧笔记本",
        disabled: false,
        online: true,
        protocol: 1,
        compatible: false,
        hub_protocol: 2,
      }),
    );
    try {
      await render();
      const cards = wrapper.findAll(".worker-card");
      expect(cards.find((card) => card.text().includes("旧笔记本"))!.text()).toContain("需要升级");
      expect(cards.find((card) => card.text().includes("实验室显卡机"))!.text()).not.toContain("需要升级");
      const vertices = wrapper.findAll(".mesh-vertex.kind-remote:not(.status-add)");
      await vertices[vertices.length - 1].trigger("click");
      await flushPromises();
      const text = wrapper.find(".node-dialog").text();
      expect(text).toContain("协议版本");
      expect(text).toContain("版本与 Hub 不匹配");
    } finally {
      workersData.workers.pop();
    }
  });

  it("restarts a local node from its detail dialog, asking first when it is busy", async () => {
    await render();
    const busyNode = wrapper.findAll(".mesh-vertex.kind-local:not(.status-add)")[1];
    await busyNode.trigger("click");
    await flushPromises();
    const restart = wrapper
      .find(".node-dialog .dialog-footer")
      .findAll("button")
      .find((b) => b.text() === "重启节点")!;
    await restart.trigger("click");
    await flushPromises();
    expect(client.POST).not.toHaveBeenCalled();
    await wrapper.find(".confirm-dialog .primary-button").trigger("click");
    await flushPromises();
    expect(client.POST).toHaveBeenCalledWith("/api/v1/local-nodes/{node_id}/restart", {
      params: { path: { node_id: "local-abc" } },
    });
    expect(ui.toast).toBe("本机节点已重启");
  });

  it("reconnects an external hub in one step", async () => {
    await render();
    await wrapper.find(".mesh-vertex.kind-external:not(.status-add)").trigger("click");
    await flushPromises();
    const reconnect = wrapper
      .find(".node-dialog .dialog-footer")
      .findAll("button")
      .find((b) => b.text() === "重新连接")!;
    await reconnect.trigger("click");
    await flushPromises();
    await wrapper.find(".confirm-dialog .primary-button").trigger("click"); // 链接正在执行阶段，先确认
    await flushPromises();
    expect(client.POST).toHaveBeenCalledWith("/api/v1/hub-links/{link_id}/restart", {
      params: { path: { link_id: "link-1" } },
    });
  });

  it("restarts the whole local service after confirmation and offers it only in the local app", async () => {
    await render();
    const open = () => wrapper.findAll(".topbar button").find((button) => button.text() === "重启本机服务");
    expect(open()).toBeTruthy();
    await open()!.trigger("click");
    await flushPromises();
    expect(client.POST).not.toHaveBeenCalled();
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue({ ok: false }));
    await wrapper.find(".confirm-dialog .primary-button").trigger("click");
    await flushPromises();
    expect(client.POST).toHaveBeenCalledWith("/api/v1/system/restart", { body: { force: false } });
    vi.unstubAllGlobals();

    wrapper.unmount();
    session.mode = "server";
    await render();
    expect(wrapper.findAll(".topbar button").some((button) => button.text() === "重启本机服务")).toBe(false);
  });
});
