import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ref } from "vue";

import { ApiError, client, type Course, type Job } from "@/api/client";
import { absorb, resetJobs, store } from "@/stores/jobs";
import { options, resetSession } from "@/stores/session";
import { ui } from "@/stores/ui";

import {
  buildJobRequest,
  existingSessionIds,
  type OverwriteChoice,
  useCourseLaunch,
} from "./useCourseLaunch";
import { useCourseSessions } from "./useCourseSessions";

const ok = (data: unknown) => ({ data, response: new Response() }) as never;

const course = {
  id: "course-1",
  title: "高等数学",
  course: "高等数学",
  source: "https://example.com/c/1",
  sessions: [
    { id: "s1", title: "第 1 讲", folder: "/out/s1" },
    { id: "s2", title: "第 2 讲", folder: "/out/s2", existing: { path: "/out/s2", complete: true } },
    { id: "s3", title: "第 3 讲", folder: "/out/s3", status: "running" },
  ],
} as Course;

beforeEach(() => {
  resetSession();
});

afterEach(() => {
  resetJobs();
  vi.restoreAllMocks();
});

describe("useCourseSessions", () => {
  it("preselects fresh sessions and never offers busy ones", () => {
    const picker = useCourseSessions(ref(course));
    picker.selectFresh(course);
    expect([...picker.selection.items]).toEqual(["s1"]);
    expect(picker.available.map((item) => item.id)).toEqual(["s1", "s2"]);
    expect(picker.allChosen).toBe(false);
    picker.toggleAll(true);
    expect(picker.chosenCount).toBe(2);
    expect(picker.allChosen).toBe(true);
    expect(picker.chosenIds()).toEqual(["s1", "s2"]);
    picker.toggleAll(false);
    expect(picker.chosenCount).toBe(0);
  });

  it("treats a session as busy or resumable from its job record", () => {
    absorb({ id: "job-1", out_dir: "/out/s1", status: "running" } as Job);
    absorb({ id: "job-3", out_dir: "/out/s3", status: "done", until: "media" } as Job);
    const picker = useCourseSessions(ref(course));
    expect(picker.sessionBusy(course.sessions![0]!)).toBe(true);
    expect(picker.sessionBusy(course.sessions![2]!)).toBe(false);
    expect(picker.resumableJob(course.sessions![2]!)?.id).toBe("job-3");
  });
});

describe("useCourseLaunch", () => {
  function setup(choice: OverwriteChoice = "overwrite") {
    const current = ref<Course | null>(course);
    const picker = useCourseSessions(current);
    const confirmOverwrite = vi.fn().mockResolvedValue(choice);
    const openJob = vi.fn();
    const launch = useCourseLaunch({
      course: current,
      source: ref(""),
      termStart: ref("2026-09-01"),
      picker,
      confirmOverwrite,
      openJob,
    });
    return { picker, launch, confirmOverwrite, openJob };
  }

  it("builds the job request from the current options", () => {
    options.agent = "codex";
    options.agentChoices = { codex: { provider: "openai", model: "gpt" } };
    const body = buildJobRequest(course, "", "2026-09-01", ["s1"], true);
    expect(body).toMatchObject({
      source: "https://example.com/c/1",
      session_ids: ["s1"],
      course_id: "course-1",
      term_start: "2026-09-01",
      views: null,
      agent: "codex",
      agent_provider: "openai",
      agent_model: "gpt",
      overwrite: true,
    });
    expect(buildJobRequest(null, " https://x ", "", [], false)).toMatchObject({
      source: "https://x",
      course_id: null,
    });
    expect(existingSessionIds({ existing: [{ session_id: "s2" }] })).toEqual(new Set(["s2"]));
  });

  it("asks for at least one session", async () => {
    const { launch } = setup();
    await launch.start();
    expect(ui.error).toBe("请至少选择一个课次");
  });

  it("creates jobs, replaces stale records and opens the first job", async () => {
    absorb({ id: "old", out_dir: "/out/s1", status: "failed" } as Job);
    vi.spyOn(client, "POST").mockResolvedValue(
      ok({ jobs: [{ id: "new", out_dir: "/out/s1", status: "queued" }] }),
    );
    const { picker, launch, openJob } = setup();
    picker.selection.toggle("s1");
    await launch.start();
    expect(client.POST).toHaveBeenCalledWith("/api/v1/jobs", {
      body: expect.objectContaining({ session_ids: ["s1"], overwrite: false }),
    });
    expect(store.jobs.has("old")).toBe(false);
    expect(store.jobs.has("new")).toBe(true);
    expect(ui.toast).toBe("已加入整理队列");
    expect(openJob).toHaveBeenCalledWith("new");
    expect(launch.submitting.value).toBe(false);
  });

  it("skips sessions that already have results when the user chooses to", async () => {
    vi.spyOn(client, "POST")
      .mockRejectedValueOnce(
        new ApiError("已有结果", 409, { requires_confirmation: true, existing: [{ session_id: "s2" }] }),
      )
      .mockResolvedValue(ok({ jobs: [{ id: "j1", out_dir: "/out/s1" }] }));
    const { picker, launch, confirmOverwrite } = setup("skip");
    picker.toggleAll(true);
    await launch.start();
    expect(confirmOverwrite).toHaveBeenCalled();
    expect(client.POST).toHaveBeenLastCalledWith("/api/v1/jobs", {
      body: expect.objectContaining({ session_ids: ["s1"], overwrite: false }),
    });
  });

  it("does nothing more when the overwrite question is cancelled", async () => {
    vi.spyOn(client, "POST").mockRejectedValue(
      new ApiError("已有结果", 409, { requires_confirmation: true }),
    );
    const { picker, launch, openJob } = setup("cancel");
    picker.selection.toggle("s2");
    await launch.start();
    expect(client.POST).toHaveBeenCalledTimes(1);
    expect(openJob).not.toHaveBeenCalled();
    expect(ui.error).toBe("");
  });

  it("continues a partially processed session from its next stage", async () => {
    absorb({ id: "partial", out_dir: "/out/s1", status: "done", until: "media" } as Job);
    vi.spyOn(client, "POST").mockResolvedValue(ok({ job: { id: "partial", status: "queued" } }));
    const { picker, launch, openJob } = setup();
    picker.selection.toggle("s1");
    await launch.start();
    expect(client.POST).toHaveBeenCalledTimes(1);
    expect(client.POST).toHaveBeenCalledWith("/api/v1/jobs/{job_id}/rerun", {
      params: { path: { job_id: "partial" } },
      body: expect.objectContaining({ from_stage: "frames", until: "organize", agent: "none" }),
    });
    expect(openJob).toHaveBeenCalledWith("partial");
  });
});
