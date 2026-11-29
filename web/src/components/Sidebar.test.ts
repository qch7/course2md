import { QueryClient, VueQueryPlugin } from "@tanstack/vue-query";
import { flushPromises, mount, type VueWrapper } from "@vue/test-utils";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { defineComponent } from "vue";
import { createMemoryHistory, createRouter, type Router } from "vue-router";

import { client, type Course, type Job } from "@/api/client";
import { absorb, absorbCourse, resetJobs, store } from "@/stores/jobs";
import { session } from "@/stores/session";
import { ui } from "@/stores/ui";

import Sidebar from "./Sidebar.vue";

const Blank = defineComponent({ template: "<div />" });

function makeCourse(overrides: Partial<Course> = {}): Course {
  return {
    id: "course-1",
    title: "编译原理",
    course: "编译原理",
    source: "https://example.com/course/1",
    out_dir: "/tmp/out",
    resolver: "generic",
    resolver_label: "通用",
    sessions: [],
    updated_at: 100,
    ...overrides,
  } as Course;
}

function makeJob(overrides: Partial<Job> = {}): Job {
  return {
    id: "job-1",
    course_id: "course-1",
    course: "编译原理",
    title: "编译原理 第一讲",
    status: "done",
    agent: "codex",
    files: [],
    started_at: 100,
    ...overrides,
  } as Job;
}

describe("Sidebar", () => {
  let wrapper: VueWrapper;
  let queryClient: QueryClient;
  let router: Router;

  beforeEach(() => {
    localStorage.clear();
    resetJobs();
    ui.error = "";
    ui.toast = "";
    session.mode = "local";
    vi.spyOn(client, "GET").mockResolvedValue({
      data: { links: [] },
      response: new Response(),
    } as never);
    vi.spyOn(client, "DELETE").mockResolvedValue({
      data: { ok: true },
      response: new Response(),
    } as never);
  });

  afterEach(() => {
    wrapper?.unmount();
    queryClient?.clear();
    resetJobs();
    localStorage.clear();
    vi.restoreAllMocks();
  });

  async function render(path = "/", confirm = true): Promise<void> {
    router = createRouter({
      history: createMemoryHistory(),
      routes: [
        { path: "/", name: "new", component: Blank },
        { path: "/course/:courseId", name: "course", component: Blank },
        { path: "/job/:jobId", name: "job", component: Blank },
        { path: "/:pathMatch(.*)*", component: Blank },
      ],
    });
    await router.push(path);
    await router.isReady();
    queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    wrapper = mount(Sidebar, {
      global: {
        plugins: [router, [VueQueryPlugin, { queryClient }]],
        stubs: {
          ConfirmDialog: defineComponent({
            template: "<span />",
            setup: (_, { expose }) => expose({ open: vi.fn().mockResolvedValue(confirm) }),
          }),
        },
      },
    });
    await flushPromises();
  }

  const courseTitles = () => wrapper.findAll(".folder-name").map((item) => item.text());
  const sessionTitles = (group = 0) =>
    wrapper
      .findAll(".course-group")
      [group].findAll(".name-text")
      .map((item) => item.text());

  function seedTwoCourses(): void {
    absorbCourse(makeCourse({ id: "c-old", title: "编译原理", updated_at: 10 }));
    absorbCourse(makeCourse({ id: "c-new", title: "操作系统", updated_at: 20 }));
    absorbCourse(makeCourse({ id: "c-latin", title: "Algorithms", updated_at: 5 }));
  }

  it("cycles the course list through four orders and remembers the choice", async () => {
    seedTwoCourses();
    await render();
    expect(courseTitles()).toEqual(["操作系统", "编译原理", "Algorithms"]);

    const toggle = () => wrapper.find(".sidebar-heading .sort-toggle");
    expect(toggle().attributes("aria-label")).toContain("当前：最近修改在前");

    await toggle().trigger("click");
    expect(courseTitles()).toEqual(["Algorithms", "编译原理", "操作系统"]);
    expect(toggle().attributes("aria-label")).toContain("当前：最早修改在前");

    await toggle().trigger("click");
    expect(courseTitles()).toEqual(["Algorithms", "编译原理", "操作系统"]);
    expect(localStorage.getItem("course2md.sort.courses")).toBe("alpha");

    await toggle().trigger("click");
    expect(courseTitles()).toEqual(["操作系统", "编译原理", "Algorithms"]);
    expect(localStorage.getItem("course2md.sort.courses")).toBe("alpha-desc");

    wrapper.unmount();
    await render();
    expect(courseTitles()).toEqual(["操作系统", "编译原理", "Algorithms"]);

    await toggle().trigger("click"); // 回到起点
    expect(courseTitles()).toEqual(["操作系统", "编译原理", "Algorithms"]);
    expect(localStorage.getItem("course2md.sort.courses")).toBe("recent");
  });

  it("sorts the sessions inside one course independently", async () => {
    absorbCourse(makeCourse());
    absorbCourse(makeCourse({ id: "course-2", title: "操作系统", updated_at: 1 }));
    absorb(makeJob({ id: "j1", title: "编译原理 Beta", started_at: 300 }));
    absorb(makeJob({ id: "j2", title: "编译原理 Alpha", started_at: 100 }));
    absorb(makeJob({ id: "j3", title: "编译原理 Gamma", started_at: 200 }));
    await render();
    expect(sessionTitles()).toEqual(["Beta", "Gamma", "Alpha"]);

    const toggle = () => wrapper.find(".course-group-heading .sort-toggle");
    await toggle().trigger("click");
    expect(sessionTitles()).toEqual(["Alpha", "Gamma", "Beta"]); // 最早在前
    await toggle().trigger("click");
    expect(sessionTitles()).toEqual(["Alpha", "Beta", "Gamma"]);
    // 只影响这个课程，课程列表顺序不变
    expect(courseTitles()).toEqual(["编译原理", "操作系统"]);
    expect(JSON.parse(localStorage.getItem("course2md.sort.sessions") ?? "{}")).toEqual({
      "course-1": "alpha",
    });
  });

  it("hides the sort buttons when there is nothing to reorder", async () => {
    absorbCourse(makeCourse());
    absorb(makeJob());
    await render();
    expect(wrapper.find(".sort-toggle").exists()).toBe(false);
  });

  it("deletes a single session without touching the course", async () => {
    absorbCourse(makeCourse());
    absorb(makeJob({ id: "j1", title: "编译原理 第一讲", started_at: 200 }));
    absorb(makeJob({ id: "j2", title: "编译原理 第二讲", started_at: 100 }));
    await render();
    expect(sessionTitles()).toEqual(["第一讲", "第二讲"]);

    await wrapper.findAll(".item-delete")[0].trigger("click");
    await flushPromises();

    expect(client.DELETE).toHaveBeenCalledWith("/api/v1/jobs/{job_id}", {
      params: { path: { job_id: "j1" } },
    });
    expect(store.jobs.has("j1")).toBe(false);
    expect(store.jobs.has("j2")).toBe(true);
    expect(store.courses.has("course-1")).toBe(true);
    expect(sessionTitles()).toEqual(["第二讲"]);
    expect(ui.toast).toContain("回收站");
  });

  it("goes back to the course page when the open session is deleted", async () => {
    absorbCourse(makeCourse());
    absorb(makeJob({ id: "j1" }));
    absorb(makeJob({ id: "j2", title: "编译原理 第二讲", started_at: 50 }));
    await render("/job/j1");

    await wrapper.findAll(".item-delete")[0].trigger("click");
    await flushPromises();

    expect(router.currentRoute.value.name).toBe("course");
    expect(router.currentRoute.value.params.courseId).toBe("course-1");
  });

  it("keeps the session when the confirmation is declined", async () => {
    absorbCourse(makeCourse());
    absorb(makeJob());
    await render("/", false);

    await wrapper.find(".item-delete").trigger("click");
    await flushPromises();

    expect(client.DELETE).not.toHaveBeenCalled();
    expect(store.jobs.has("job-1")).toBe(true);
  });
});
