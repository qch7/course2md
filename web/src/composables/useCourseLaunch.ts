import type { Ref } from "vue";

import { ApiError, client, type Course, type CreateJobRequest, type Job, unwrap } from "@/api/client";
import { absorb, absorbCourse, dropJob, store, watchJob } from "@/stores/jobs";
import { options } from "@/stores/session";
import { showError, toast } from "@/stores/ui";
import { nextStage, stageIndex, stageNames } from "@/utils/format";

import { useAsyncAction } from "./useAsyncAction";
import type { CourseSessions } from "./useCourseSessions";

export type OverwriteChoice = "cancel" | "skip" | "overwrite";

export interface CourseLaunchDeps {
  course: Ref<Course | null>;
  /** 还没解析成课程时，直接提交输入框里的来源 */
  source: Ref<string>;
  termStart: Ref<string>;
  picker: CourseSessions;
  /** 部分课次已有结果时询问覆盖、跳过还是取消；payload 是服务器 409 响应的内容 */
  confirmOverwrite: (payload: Record<string, unknown>) => Promise<OverwriteChoice>;
  /** 提交成功后打开第一个任务 */
  openJob: (jobId: string) => void;
}

/** 按当前整理选项生成创建任务的请求体。 */
export function buildJobRequest(
  course: Course | null,
  source: string,
  termStart: string,
  ids: string[],
  replace: boolean,
): CreateJobRequest {
  const choice = options.agentChoices[options.agent];
  return {
    source: course?.source || source.trim(),
    session_ids: ids,
    course_id: course?.id ?? null,
    course: course?.course || course?.title || null,
    term_start: termStart || null,
    views: course?.view_options?.length ? options.views : null,
    out_dir: options.outDir || null,
    formats: options.formats,
    model: options.model,
    device: options.device,
    ai: options.refine,
    proofread: options.proofread && options.refine,
    detail: options.detail,
    frames: options.frames,
    frame_selector: options.frameSelector || null,
    keep_audio: options.keepAudio,
    delete_video: options.deleteVideo,
    delete_node_video: options.deleteNodeVideo,
    until: options.until,
    agent: options.agent,
    llm_base: options.llmBase || null,
    llm_model: options.llmModel || null,
    ...(choice ? { agent_provider: choice.provider, agent_model: choice.model } : {}),
    overwrite: replace,
  };
}

/** 409 响应里列出的已有结果的课次 id，选择「跳过已有」时从提交列表中去掉。 */
export function existingSessionIds(payload: Record<string, unknown>): Set<string> {
  const existing = (payload.existing as Record<string, unknown>[] | undefined) ?? [];
  return new Set(existing.map((item) => String(item.session_id ?? "")));
}

function needsConfirmation(error: unknown): error is ApiError {
  return error instanceof ApiError && error.status === 409 && Boolean(error.payload.requires_confirmation);
}

/** 提交课程整理：先把能续跑的课次从下一阶段继续，其余新建任务，已有结果时询问是否覆盖。 */
export function useCourseLaunch(deps: CourseLaunchDeps) {
  const { pending: submitting, run } = useAsyncAction();

  /** 已经处理到中间阶段的课次：从下一个阶段继续，之前的结果直接复用。 */
  async function resumeSessions(ids: string[]): Promise<{ ids: Set<string>; jobs: Job[] }> {
    const choice = options.agentChoices[options.agent];
    const handled = new Set<string>();
    const jobs: Job[] = [];
    for (const id of ids) {
      const item = deps.picker.sessions.find((entry) => (entry.id ?? "") === id);
      const job = item && deps.picker.resumableJob(item);
      if (!job) continue;
      handled.add(id);
      const from = nextStage(job.until);
      if (stageIndex(options.until) < stageIndex(from)) {
        toast(`「${item.title}」已经处理到「${stageNames[job.until ?? ""]}」`);
        continue;
      }
      const data = await unwrap(
        client.POST("/api/v1/jobs/{job_id}/rerun", {
          params: { path: { job_id: job.id } },
          body: {
            from_stage: from,
            until: options.until,
            agent: options.agent || "none",
            llm_model: options.llmModel || null,
            ...(choice ? { agent_provider: choice.provider, agent_model: choice.model } : {}),
          },
        }),
      );
      absorb(data.job);
      watchJob(job.id);
      jobs.push(data.job);
    }
    return { ids: handled, jobs };
  }

  function announce(jobs: Job[]): void {
    if (!jobs[0]) return;
    const verb = options.until === "download" ? "下载" : "整理";
    toast(jobs.length > 1 ? `已加入 ${jobs.length} 个课次` : `已加入${verb}队列`);
    deps.openJob(jobs[0].id);
  }

  const request = (ids: string[], replace: boolean) =>
    unwrap(
      client.POST("/api/v1/jobs", {
        body: buildJobRequest(deps.course.value, deps.source.value, deps.termStart.value, ids, replace),
      }),
    );

  /** 新建任务；已有结果时按用户选择覆盖或跳过，取消时返回 null。 */
  async function createJobs(ids: string[]): Promise<Job[] | null> {
    let data;
    try {
      data = await request(ids, false);
    } catch (error) {
      if (!needsConfirmation(error)) throw error;
      const choice = await deps.confirmOverwrite(error.payload);
      if (choice === "cancel") return null;
      if (choice === "skip") {
        const skip = existingSessionIds(error.payload);
        ids = ids.filter((id) => !skip.has(id));
        if (!ids.length) {
          toast("选中的课次都已有结果");
          return null;
        }
      }
      data = await request(ids, choice === "overwrite");
    }
    if (data.course) absorbCourse(data.course);
    const created = data.jobs ?? [];
    for (const job of created) {
      // 同一输出目录的旧任务记录会被新任务取代
      [...store.jobs.values()].forEach((existing) => {
        if (existing.id !== job.id && existing.out_dir === job.out_dir) dropJob(existing.id);
      });
      absorb(job);
      watchJob(job.id);
    }
    return created;
  }

  async function start(): Promise<void> {
    if (!options.formats.length) return showError("请至少选择一种转写输出格式");
    const hasSessions = deps.picker.sessions.length > 0;
    let ids = hasSessions ? deps.picker.chosenIds() : [];
    if (hasSessions && !ids.length) return showError("请至少选择一个课次");
    showError("");
    await run(async () => {
      const resumed = await resumeSessions(ids);
      ids = ids.filter((id) => !resumed.ids.has(id));
      if (hasSessions && !ids.length) return announce(resumed.jobs);
      const created = await createJobs(ids);
      if (created) announce([...resumed.jobs, ...created]);
    });
  }

  return { submitting, start };
}
