import { computed } from "vue";

import type { Job } from "@/api/client";
import { isBusy, store } from "@/stores/jobs";

/** 本地课程分组（供推送与导出）；没有课程记录的旧任务按课程名归到 standalone 分组。 */
export interface LocalGroup {
  key: string;
  courseId: string;
  title: string;
  jobs: Job[];
  transferable: Job[];
}

/** 已经有产物、且没在运行的课次才能传输。 */
export function isTransferable(job: Job): boolean {
  return !isBusy(job) && (job.files?.length ?? 0) > 0;
}

export function useTransferGroups() {
  const localGroups = computed<LocalGroup[]>(() => {
    const map = new Map<string, LocalGroup>();
    [...store.courses.values()]
      .sort((a, b) => (b.updated_at ?? 0) - (a.updated_at ?? 0))
      .forEach((course) =>
        map.set(course.id, {
          key: course.id,
          courseId: course.id,
          title: course.title || course.course || "课程",
          jobs: [],
          transferable: [],
        }),
      );
    [...store.jobs.values()]
      .sort((a, b) => (b.started_at ?? 0) - (a.started_at ?? 0))
      .forEach((job) => {
        const key =
          job.course_id && map.has(job.course_id) ? job.course_id : `standalone:${job.course || "未分类"}`;
        if (!map.has(key)) {
          map.set(key, {
            key,
            courseId: "",
            title: job.course || "未分类",
            jobs: [],
            transferable: [],
          });
        }
        const group = map.get(key)!;
        group.jobs.push(job);
        if (isTransferable(job)) group.transferable.push(job);
      });
    return [...map.values()].filter((group) => group.jobs.length > 0);
  });

  return { localGroups };
}
