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

  const selects = () => wrapper.findAll(".inline-form select");
  const fields = () => ({ from: selects()[0], until: selects()[1] });

  async function rerunBody(): Promise<Record<string, unknown>> {
    await wrapper.find(".inline-form .primary-button").trigger("click");
    await flushPromises();
    const call = vi.mocked(client.POST).mock.calls[0] as unknown as [
      string,
      { body: Record<string, unknown> },
    ];
    return call[1].body;
  }

  it("keeps a download-only job download-only when it is rerun from the download stage", async () => {
    await render(job({ until: "download" }));
    const { from, until } = fields();
    await from.setValue("download");
    expect((until.element as HTMLSelectElement).value).toBe("download");
    expect(await rerunBody()).toMatchObject({ from_stage: "download", until: "download" });
  });

  it("runs to the end when the saved stop is earlier than the chosen start", async () => {
    await render(job({ until: "download" }));
    // 默认起始阶段是「整理」，保存的「下载」早于它，所以跑到最后
    expect((fields().until.element as HTMLSelectElement).value).toBe("organize");
    expect(await rerunBody()).toMatchObject({ from_stage: "organize", until: "organize" });
  });

  it("lets the user pick a different stop and disables stages before the start", async () => {
    await render(job({ until: "organize" }));
    const { from, until } = fields();
    await from.setValue("frames");
    await until.setValue("output");
    const disabled = until
      .findAll("option")
      .filter((option) => (option.element as HTMLOptionElement).disabled)
      .map((option) => option.text());
    expect(disabled).toEqual(["下载", "转写"]);
    expect(await rerunBody()).toMatchObject({ from_stage: "frames", until: "output" });
  });
});
