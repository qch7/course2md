export const agentNames: Record<string, string> = {
  dsh: "DeepSeek Harness",
  codex: "Codex",
  builtin: "内置模型",
  custom: "自定义 Agent",
};

export const statusNames: Record<string, string> = {
  queued: "排队中",
  running: "整理中",
  done: "已完成",
  failed: "失败",
  cancelled: "已取消",
  interrupted: "已中断",
  pending: "等待节点",
  leased: "执行中",
};

export const stageNames: Record<string, string> = {
  download: "下载",
  media: "转写",
  frames: "画面",
  proofread: "校对",
  output: "输出",
  organize: "整理",
};

/** 流水线阶段的执行顺序，与后端 PIPELINE_STAGES 一致。 */
export const stageOrder = ["download", "media", "frames", "proofread", "output", "organize"] as const;

export function stageIndex(stage: string): number {
  return (stageOrder as readonly string[]).indexOf(stage);
}

/** 只处理到某个阶段就停下的课次，完成后显示的状态。 */
const partialNames: Record<string, string> = {
  download: "已下载",
  media: "已转写",
  frames: "已抽帧",
  proofread: "已校对",
  output: "已输出转写",
};

/** 停在整理之前、还可以继续处理的课次。 */
export function isPartial(job: { status?: string; until?: string }): boolean {
  return job.status === "done" && Boolean(job.until) && job.until !== "organize";
}

/** 继续处理时的起始阶段：停下的阶段之后的那一个。 */
export function nextStage(until: string | undefined): string {
  const index = stageIndex(until ?? "organize");
  return stageOrder[Math.min(index + 1, stageOrder.length - 1)];
}

export function jobStatus(job: { status?: string; until?: string }): string {
  if (isPartial(job)) return partialNames[job.until ?? ""] ?? statusNames.done;
  return statusNames[job.status ?? ""] ?? job.status ?? "";
}

export function agentName(name: string | undefined): string {
  return agentNames[name ?? ""] ?? name ?? "";
}

export function backendLabel(job: { agent?: string; agent_model?: string }): string {
  const name = agentName(job.agent);
  return job.agent_model ? `${name} · ${job.agent_model}` : name;
}

export function sessionLabel(job: { course?: string; title?: string }): string {
  const course = job.course ?? "";
  const title = job.title ?? "";
  if (course && title.startsWith(course)) {
    const rest = title.slice(course.length).trim();
    if (rest) return rest;
  }
  return title;
}

export function dateTime(seconds: number | null | undefined): string {
  if (!seconds) return "";
  return new Date(seconds * 1000).toLocaleString("zh-CN", { hour12: false });
}

export function fileSize(bytes: number | null | undefined): string {
  if (!bytes) return "0 B";
  const units = ["B", "KB", "MB", "GB", "TB"];
  let value = bytes;
  let unit = 0;
  while (value >= 1024 && unit < units.length - 1) {
    value /= 1024;
    unit += 1;
  }
  return `${value >= 100 || unit === 0 ? Math.round(value) : value.toFixed(1)} ${units[unit]}`;
}

export function duration(start?: number | null, end?: number | null): string {
  if (!start || !end) return "";
  const seconds = Math.max(0, end - start);
  return seconds >= 60
    ? `${Math.floor(seconds / 60)} 分 ${Math.round(seconds % 60)} 秒`
    : `${seconds.toFixed(1)} 秒`;
}
