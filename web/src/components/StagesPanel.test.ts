import { QueryClient, VueQueryPlugin } from "@tanstack/vue-query";
import { flushPromises, mount, type VueWrapper } from "@vue/test-utils";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { client, type Job } from "@/api/client";
import { session } from "@/stores/session";
import { ui } from "@/stores/ui";

import StagesPanel from "./StagesPanel.vue";

function job(overrides: Partial<Job>): Job {
  return {
    id: "job-1",
    status: "done",
    agent: "dsh",
    until: "organize",
    ...overrides,
  } as Job;
}

describe("rerun form", () => {
  let wrapper: VueWrapper;
  let queryClient: QueryClient;

  beforeEach(() => {
    session.config = { agents: {} } as never;
    ui.error = "";
    ui.toast = "";
    vi.spyOn(client, "GET").mockResolvedValue({ data: { tasks: [] }, response: new Response() } as never);
    vi.spyOn(client, "POST").mockResolvedValue({
      data: { job: { id: "job-1", status: "queued" } },
      response: new Response(),
    } as never);
  });

  afterEach(() => {
    wrapper?.unmount();
    queryClient?.clear();
    vi.restoreAllMocks();
  });

  async function render(props: Job): Promise<void> {
    queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    wrapper = mount(StagesPanel, {
      props: { job: props },
      global: { plugins: [[VueQueryPlugin, { queryClient }]] },
    });
    await flushPromises();
  }

  const thumb = (which: "from" | "until") => wrapper.find(`.range-thumb.thumb-${which}`);
  const label = (text: string) => wrapper.findAll(".range-label").find((item) => item.text() === text)!;
  const legend = () => wrapper.find(".range-legend").text().replace(/\s+/g, " ");

  async function rerunBody(): Promise<Record<string, unknown>> {
    await wrapper.find(".rerun-options .primary-button").trigger("click");
    await flushPromises();
    const call = vi.mocked(client.POST).mock.calls[0] as unknown as [
      string,
      { body: Record<string, unknown> },
    ];
    return call[1].body;
  }

  it("keeps a download-only job download-only when it is rerun from the download stage", async () => {
    await render(job({ until: "download" }));
    await label("下载").trigger("click");
    expect(thumb("from").attributes("aria-valuetext")).toBe("下载");
    expect(thumb("until").attributes("aria-valuetext")).toBe("下载");
    expect(legend()).toContain("运行 下载");
    expect(await rerunBody()).toMatchObject({ from_stage: "download", until: "download" });
  });

  it("runs to the end when the saved stop is earlier than the chosen start", async () => {
    await render(job({ until: "download" }));
    // 默认起始阶段是「整理」，保存的「下载」早于它，所以跑到最后
    expect(thumb("until").attributes("aria-valuetext")).toBe("整理");
    expect(await rerunBody()).toMatchObject({ from_stage: "organize", until: "organize" });
  });

  it("lets the user pick a different range, and the stop can never pass the start", async () => {
    await render(job({ until: "organize" }));
    await label("画面").trigger("click");
    await thumb("until").trigger("keydown", { key: "ArrowLeft" });
    expect(thumb("until").attributes("aria-valuetext")).toBe("输出");
    for (let press = 0; press < 6; press += 1) await thumb("until").trigger("keydown", { key: "ArrowLeft" });
    expect(thumb("until").attributes("aria-valuetext")).toBe("画面"); // 停在起点上，不会越过
    await thumb("until").trigger("keydown", { key: "End" });
    await thumb("until").trigger("keydown", { key: "ArrowLeft" });
    expect(await rerunBody()).toMatchObject({ from_stage: "frames", until: "output" });
  });

  it("says what will be reused and what will run", async () => {
    await render(job({ until: "organize" }));
    await label("画面").trigger("click");
    expect(legend()).toContain("复用 下载、转写");
    expect(legend()).toContain("运行 画面 → 整理");
  });

  it("only asks for the organizing method and model when those stages will run", async () => {
    await render(job({ until: "organize" }));
    expect(wrapper.findAll(".rerun-options .field")).toHaveLength(2);
    await label("下载").trigger("click");
    await thumb("until").trigger("keydown", { key: "Home" }); // 只运行「下载」
    expect(wrapper.findAll(".rerun-options .field")).toHaveLength(0);
    for (let press = 0; press < 3; press += 1) await thumb("until").trigger("keydown", { key: "ArrowRight" });
    expect(thumb("until").attributes("aria-valuetext")).toBe("校对");
    expect(wrapper.findAll(".rerun-options .field")).toHaveLength(1); // 只有模型名
  });

  it("warns when a stage to be reused has no result yet", async () => {
    vi.mocked(client.GET).mockResolvedValue({
      data: { tasks: [{ id: "t1", stage: "download", status: "done" }] },
      response: new Response(),
    } as never);
    await render(job({ until: "organize" }));
    await label("校对").trigger("click");
    expect(wrapper.find(".range-note").text()).toContain("转写");
    expect(wrapper.find(".range-note").text()).not.toContain("下载"); // 下载已有结果
  });

  it("counts an earlier success as reusable even when the latest attempt failed", async () => {
    vi.mocked(client.GET).mockResolvedValue({
      data: {
        tasks: [
          { id: "t1", stage: "download", status: "done", artifacts: [{ label: "v", exists: true }] },
          { id: "t2", stage: "download", status: "failed" },
        ],
      },
      response: new Response(),
    } as never);
    await render(job({ until: "organize" }));
    await label("转写").trigger("click");
    expect(wrapper.find(".range-note").exists()).toBe(false); // 下载有成功的结果，可以复用
    expect(wrapper.find(".range-label.failed").exists()).toBe(false); // 也不标红
  });

  it("does not count a result whose files have been cleaned up", async () => {
    vi.mocked(client.GET).mockResolvedValue({
      data: {
        tasks: [{ id: "t1", stage: "download", status: "done", artifacts: [{ label: "v", exists: false }] }],
      },
      response: new Response(),
    } as never);
    await render(job({ until: "organize" }));
    await label("转写").trigger("click");
    expect(wrapper.find(".range-note").text()).toContain("下载"); // 视频已被清理，需要重新下载
  });

  it("folds a long failure into two lines until it is expanded", async () => {
    const long = "HTTPSConnectionPool(host='course.example.com', port=443): Max retries exceeded ".repeat(3);
    vi.mocked(client.GET).mockImplementation(((path: string) =>
      Promise.resolve({
        data: path.includes("/tasks")
          ? { tasks: [{ id: "t1", stage: "download", status: "failed", error: long, worker_id: "node-1" }] }
          : { workers: [{ id: "node-1", name: "我的笔记本" }] },
        response: new Response(),
      })) as never);
    await render(job({}));
    expect(wrapper.find(".task-note").classes()).toContain("clamped");
    expect(wrapper.find("tbody").text()).toContain("我的笔记本"); // 显示节点名称而不是编号
    await wrapper.find(".task-more").trigger("click");
    expect(wrapper.find(".task-note").classes()).not.toContain("clamped");
    expect(wrapper.find(".task-more").text()).toBe("收起");
  });
});
