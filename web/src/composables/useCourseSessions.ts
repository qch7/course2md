import { computed, reactive, type Ref } from "vue";

import type { Course, Job, Session } from "@/api/client";
import { isBusy, store } from "@/stores/jobs";
import { isPartial } from "@/utils/format";

import { useSelection } from "./useSelection";

/**
 * 课程页的课次列表与勾选：正在整理的课次不能勾选，只处理到中间阶段的课次可以直接继续。
 * 返回 reactive 对象，模板里可以直接读 picker.sessions、picker.chosenCount。
 */
export function useCourseSessions(course: Ref<Course | null>) {
  const sessions = computed<Session[]>(() => course.value?.sessions ?? []);
  const selection = useSelection<string>();

  function jobOf(item: Session): Job | undefined {
    return [...store.jobs.values()].find((entry) => entry.out_dir === item.folder);
  }

  function sessionBusy(item: Session): boolean {
    const job = jobOf(item);
    return job ? isBusy(job) : ["queued", "running"].includes(item.status ?? "");
  }

  /** 只处理到中间某个阶段、可以直接继续的课次。 */
  function resumableJob(item: Session): Job | undefined {
    const job = jobOf(item);
    return job && isPartial(job) ? job : undefined;
  }

  const available = computed(() => sessions.value.filter((item) => !sessionBusy(item)));
  const chosen = computed(() => available.value.filter((item) => selection.has(item.id ?? "")));
  const chosenCount = computed(() => chosen.value.length);
  const allChosen = computed(
    () => available.value.length > 0 && chosenCount.value === available.value.length,
  );

  function toggleAll(checked: boolean): void {
    selection.replace(checked ? available.value.map((item) => item.id ?? "") : []);
  }

  /** 课程刚读出来时，默认勾选还没有结果、也没在整理的课次。 */
  function selectFresh(data: Course): void {
    selection.replace(
      (data.sessions ?? [])
        .filter((item) => !item.existing && !sessionBusy(item))
        .map((item) => item.id ?? ""),
    );
  }

  /** 已勾选且可以提交的课次 id */
  function chosenIds(): string[] {
    return chosen.value.map((item) => item.id ?? "");
  }

  return reactive({
    sessions,
    selection,
    available,
    chosenCount,
    allChosen,
    sessionBusy,
    resumableJob,
    toggleAll,
    selectFresh,
    chosenIds,
  });
}

export type CourseSessions = ReturnType<typeof useCourseSessions>;
