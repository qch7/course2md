import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { client, type Course, type Job } from "@/api/client";
import { absorb, absorbCourse, resetJobs, store } from "@/stores/jobs";
import { ui } from "@/stores/ui";

import { hubTargetBody, newHubTarget, summaryText, useTransfer } from "./useTransfer";
import { isTransferable, useTransferGroups } from "./useTransferGroups";

const ok = (data: unknown) => ({ data, response: new Response() }) as never;

function job(overrides: Partial<Job>): Job {
  return {
    id: "job-1",
    course_id: "course-1",
    course: "高等数学",
    status: "done",
    files: [{ path: "a.md", name: "a.md", kind: "note", size: "1 B" }],
    started_at: 1,
    ...overrides,
  } as Job;
}

beforeEach(() => {
  resetJobs();
  ui.error = "";
  ui.toast = "";
});

afterEach(() => {
  resetJobs();
  vi.restoreAllMocks();
});

describe("transfer helpers", () => {
  it("sends only the peer id for a saved peer and the address otherwise", () => {
    const target = newHubTarget();
    target.peerId = "peer-1";
    target.hubUrl = "https://ignored";
    expect(hubTargetBody(target)).toEqual({ peer_id: "peer-1", hub_url: null, token: null });
    target.peerId = "";
    target.hubUrl = " https://lab.example.com ";
    target.token = " t ";
    expect(hubTargetBody(target)).toEqual({ peer_id: null, hub_url: "https://lab.example.com", token: "t" });
  });

  it("summarises how many sessions were imported, overwritten and skipped", () => {
    expect(
      summaryText({ imported: [job({})], overwritten: [], skipped: [{ title: "x", reason: "y" }] } as never),
    ).toBe("传输完成：新增 1 节，覆盖 0 节，跳过 1 节");
  });
});

describe("useTransferGroups", () => {
  it("groups jobs under their course and keeps orphans in a standalone group", () => {
    absorbCourse({ id: "course-1", title: "高等数学", updated_at: 2 } as Course);
    absorbCourse({ id: "course-empty", title: "空课程", updated_at: 3 } as Course);
    absorb(job({}));
    absorb(job({ id: "job-2", status: "running" }));
    absorb(job({ id: "job-3", course_id: "", course: "旧课程", files: [] }));
    const { localGroups } = useTransferGroups();
    expect(localGroups.value.map((group) => group.key)).toEqual(["course-1", "standalone:旧课程"]);
    expect(localGroups.value[0]!.transferable.map((item) => item.id)).toEqual(["job-1"]);
    expect(localGroups.value[1]!.transferable).toEqual([]);
    expect(isTransferable(store.jobs.get("job-2")!)).toBe(false);
  });
});

describe("useTransfer", () => {
  it("refuses to push without a selection or a target", async () => {
    vi.spyOn(client, "POST");
    const transfer = useTransfer();
    await transfer.runPush();
    expect(ui.error).toBe("请先勾选要推送的课次");
    transfer.pushSelection.toggle("job-1");
    await transfer.runPush();
    expect(ui.error).toBe("请选择或填写目标 Hub 地址");
    expect(client.POST).not.toHaveBeenCalled();
  });

  it("pushes the selected sessions and reports the result", async () => {
    vi.spyOn(client, "POST").mockResolvedValue(ok({ imported: [], overwritten: [], skipped: [] }));
    const transfer = useTransfer();
    transfer.pushTarget.peerId = "peer-1";
    transfer.pushTarget.includeCache = true;
    transfer.pushSelection.toggle("job-1");
    const promise = transfer.runPush();
    expect(transfer.pushing.value).toBe(true);
    await promise;
    expect(client.POST).toHaveBeenCalledWith("/api/v1/transfer/push", {
      body: {
        peer_id: "peer-1",
        hub_url: null,
        token: null,
        job_ids: ["job-1"],
        conflict: "skip",
        include_cache: true,
      },
    });
    expect(transfer.lastResult.value).toEqual({ imported: [], overwritten: [], skipped: [] });
    expect(ui.toast).toBe("传输完成：新增 0 节，覆盖 0 节，跳过 0 节");
    expect(transfer.pushing.value).toBe(false);
  });

  it("preselects transferable remote sessions, then pulls and absorbs them", async () => {
    const pulled = job({ id: "job-remote" });
    vi.spyOn(client, "POST").mockImplementation(((path: string) =>
      Promise.resolve(
        path === "/api/v1/transfer/remote"
          ? ok({
              hub_url: "https://lab",
              courses: [
                {
                  id: "c",
                  title: "线代",
                  jobs: [
                    { id: "job-remote", transferable: true },
                    { id: "job-busy", transferable: false },
                  ],
                },
              ],
            })
          : ok({
              courses: [{ id: "course-remote", title: "线代" }],
              imported: [pulled],
              overwritten: [],
              skipped: [],
            }),
      )) as never);
    const transfer = useTransfer();
    transfer.pullSource.peerId = "peer-1";
    await transfer.fetchRemoteCatalog();
    expect([...transfer.pullSelection.items]).toEqual(["job-remote"]);
    await transfer.runPull();
    expect(store.jobs.has("job-remote")).toBe(true);
    expect(store.courses.has("course-remote")).toBe(true);
  });

  it("tells the user when the remote hub has nothing to pull", async () => {
    vi.spyOn(client, "POST").mockResolvedValue(ok({ hub_url: "https://lab", courses: [] }));
    const transfer = useTransfer();
    transfer.pullSource.hubUrl = "https://lab";
    await transfer.fetchRemoteCatalog();
    expect(ui.toast).toBe("对端 Hub 暂无可拉取的课程产物");
    expect(transfer.pullSelection.size).toBe(0);
  });

  it("imports a bundle file and clears the chosen file afterwards", async () => {
    vi.spyOn(globalThis, "fetch").mockResolvedValueOnce(
      new Response(JSON.stringify({ imported: [job({ id: "job-zip" })], overwritten: [], skipped: [] }), {
        status: 200,
      }),
    );
    const transfer = useTransfer();
    await transfer.uploadBundle();
    expect(ui.error).toBe("请先选择 .c2m.zip 产物包");
    transfer.bundle.file = new File(["x"], "a.c2m.zip");
    transfer.bundle.conflict = "copy";
    await transfer.uploadBundle();
    expect(globalThis.fetch).toHaveBeenCalledWith("/api/v1/bundles/import?conflict=copy", expect.anything());
    expect(transfer.bundle.file).toBeNull();
    expect(store.jobs.has("job-zip")).toBe(true);
  });
});
