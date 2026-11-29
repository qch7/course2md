<script setup lang="ts">
import { useQuery } from "@tanstack/vue-query";
import { computed, ref } from "vue";

import { client, unwrap } from "@/api/client";
import ConfirmDialog from "@/components/ConfirmDialog.vue";
import { loadAll } from "@/stores/jobs";
import { showError, toast, ui } from "@/stores/ui";
import { fileSize, jobStatus } from "@/utils/format";

// 柱状条里各类型的顺序与颜色；颜色沿用主题变量，保证深浅色下都清晰。
const kindOrder = ["video", "frames", "audio", "transcript", "notes", "workspace", "other"];
const kindColors: Record<string, string> = {
  video: "var(--accent)",
  frames: "var(--success)",
  audio: "var(--muted)",
  transcript: "var(--ink)",
  notes: "var(--line-strong)",
  workspace: "var(--faint)",
  other: "var(--sunken)",
};
const tableKinds = ["video", "frames", "transcript", "notes"];

const confirmation = ref<InstanceType<typeof ConfirmDialog> | null>(null);
const storage = useQuery({
  queryKey: ["storage"],
  queryFn: () => unwrap(client.GET("/api/v1/storage")),
});
const data = computed(() => storage.data.value);

const chosenKinds = ref(new Set<string>(["video"]));
const selected = ref(new Set<string>());
const working = ref(false);
const collapsed = ref(new Set<string>());

const catalog = computed(() => data.value?.catalog ?? []);
const cleanable = computed(() => catalog.value.filter((item) => item.cleanable));
const labels = computed<Record<string, string>>(() =>
  Object.fromEntries(catalog.value.map((item) => [item.kind, item.label ?? item.kind])),
);
const courses = computed(() => data.value?.courses ?? []);
const allJobs = computed(() => courses.value.flatMap((course) => course.jobs ?? []));
const idleJobs = computed(() => allJobs.value.filter((job) => !job.busy));

const segments = computed(() => {
  const total = data.value?.total_size || 0;
  return kindOrder
    .map((kind) => ({ kind, size: data.value?.kinds?.[kind]?.size ?? 0 }))
    .filter((item) => item.size > 0)
    .map((item) => ({ ...item, percent: total ? (item.size / total) * 100 : 0 }));
});

/** 所选课次里、所选类型合计能释放的空间（按已有统计估算，真正的数字以清理结果为准）。 */
const reclaimable = computed(() =>
  allJobs.value
    .filter((job) => selected.value.has(job.id))
    .reduce(
      (sum, job) =>
        sum + [...chosenKinds.value].reduce((inner, kind) => inner + (job.kinds?.[kind]?.size ?? 0), 0),
      0,
    ),
);
const impacts = computed(() => cleanable.value.filter((item) => chosenKinds.value.has(item.kind)));
const canClean = computed(() => selected.value.size > 0 && chosenKinds.value.size > 0 && !working.value);

function withMember(set: Set<string>, id: string, checked: boolean): Set<string> {
  const next = new Set(set);
  if (checked) next.add(id);
  else next.delete(id);
  return next;
}

function toggleKind(kind: string, checked: boolean): void {
  chosenKinds.value = withMember(chosenKinds.value, kind, checked);
}

function toggleJob(id: string, checked: boolean): void {
  selected.value = withMember(selected.value, id, checked);
}

function toggleCourse(ids: string[], checked: boolean): void {
  const next = new Set(selected.value);
  for (const id of ids) {
    if (checked) next.add(id);
    else next.delete(id);
  }
  selected.value = next;
}

function idleIds(course: { jobs?: { id: string; busy?: boolean }[] }): string[] {
  return (course.jobs ?? []).filter((job) => !job.busy).map((job) => job.id);
}

function courseChecked(course: { jobs?: { id: string; busy?: boolean }[] }): boolean {
  const ids = idleIds(course);
  return ids.length > 0 && ids.every((id) => selected.value.has(id));
}

/** 勾选所有还有视频的课次：最常见的回收空间方式。 */
function pickWithVideo(): void {
  chosenKinds.value = new Set(["video"]);
  selected.value = new Set(
    idleJobs.value.filter((job) => (job.kinds?.video?.size ?? 0) > 0).map((job) => job.id),
  );
}

function run(dryRun: boolean) {
  return unwrap(
    client.POST("/api/v1/storage/cleanup", {
      body: { job_ids: [...selected.value], kinds: [...chosenKinds.value], dry_run: dryRun },
    }),
  );
}

async function clean(): Promise<void> {
  if (!canClean.value) return;
  working.value = true;
  try {
    const preview = await run(true);
    const kinds = [...chosenKinds.value].map((kind) => labels.value[kind]).join("、");
    const confirmed = await confirmation.value?.open({
      title: "清理存储",
      message: `清理 ${selected.value.size} 个课次的${kinds}，预计释放 ${fileSize(preview.freed)}？`,
      detail: `${impacts.value.map((item) => `${item.label}：${item.impact}`).join("\n")}\n转写文件与笔记不会被删除。`,
      confirmText: "清理",
    });
    if (!confirmed) return;
    const done = await run(false);
    const skipped = (done.jobs ?? []).filter((job) => job.skipped).length;
    selected.value = new Set();
    await Promise.all([storage.refetch(), loadAll()]);
    toast(`已释放 ${fileSize(done.freed)}${skipped ? `，${skipped} 个课次正在运行已跳过` : ""}`);
  } catch (error) {
    showError(error);
  } finally {
    working.value = false;
  }
}

function toggleCollapsed(id: string): void {
  const next = new Set(collapsed.value);
  if (next.has(id)) next.delete(id);
  else next.add(id);
  collapsed.value = next;
}
</script>

<template>
  <header class="topbar">
    <button
      class="icon-button mobile-menu"
      aria-label="展开课程列表"
      @click="ui.sidebarOpen = !ui.sidebarOpen"
    >
      ☰
    </button>
    <div class="course-heading"><h1>存储</h1></div>
  </header>
  <div class="workspace-content">
    <div class="page storage-page">
      <section class="panel">
        <h3>空间占用</h3>
        <p class="hint">
          下载的视频与各阶段的中间结果都保存在 Hub
          上。这里按类型统计空间，可以回收视频、关键帧等可以重新生成的文件；转写文件与笔记不会被清理。
        </p>
        <div class="storage-summary">
          <strong>{{ fileSize(data?.total_size) }}</strong>
          <span>{{ data?.total_files ?? 0 }} 个文件</span>
          <span v-if="data?.disk">
            磁盘剩余 {{ fileSize(data.disk.free) }} / {{ fileSize(data.disk.total) }}
          </span>
        </div>
        <div v-if="segments.length" class="storage-bar" role="img" aria-label="各类型占用比例">
          <i
            v-for="item in segments"
            :key="item.kind"
            :style="{ width: `${item.percent}%`, background: kindColors[item.kind] }"
            :title="`${labels[item.kind]} ${fileSize(item.size)}`"
          ></i>
        </div>
        <ul class="storage-legend">
          <li v-for="item in segments" :key="item.kind">
            <i :style="{ background: kindColors[item.kind] }"></i>{{ labels[item.kind] }}
            <small>{{ fileSize(item.size) }}</small>
          </li>
        </ul>
      </section>

      <section class="panel">
        <h3>清理</h3>
        <div class="storage-actions">
          <span class="storage-label">清理的内容</span>
          <label v-for="item in cleanable" :key="item.kind" class="storage-check">
            <input
              type="checkbox"
              :checked="chosenKinds.has(item.kind)"
              @change="toggleKind(item.kind, ($event.target as HTMLInputElement).checked)"
            />
            {{ item.label }}
            <small>{{ fileSize(data?.kinds?.[item.kind]?.size) }}</small>
          </label>
          <button type="button" class="quiet-button small" @click="pickWithVideo">
            勾选所有有视频的课次
          </button>
        </div>
        <p v-for="item in impacts" :key="item.kind" class="hint">
          <b>{{ item.label }}：</b>{{ item.impact }}
        </p>
        <div class="storage-actions">
          <span>已选 {{ selected.size }} 个课次，预计释放 {{ fileSize(reclaimable) }}</span>
          <button type="button" class="primary-button" :disabled="!canClean" @click="clean">
            清理所选课次
          </button>
        </div>
      </section>

      <section class="panel">
        <h3>课程与课次</h3>
        <p v-if="!courses.length" class="hint">还没有任何课次。</p>
        <table v-else class="data-table storage-table">
          <thead>
            <tr>
              <th></th>
              <th>课程 / 课次</th>
              <th>状态</th>
              <th v-for="kind in tableKinds" :key="kind">{{ labels[kind] }}</th>
              <th>合计</th>
            </tr>
          </thead>
          <tbody>
            <template v-for="course in courses" :key="course.id">
              <tr class="course-row">
                <td>
                  <input
                    type="checkbox"
                    :checked="courseChecked(course)"
                    :aria-label="`选择「${course.title}」的全部课次`"
                    @change="toggleCourse(idleIds(course), ($event.target as HTMLInputElement).checked)"
                  />
                </td>
                <td class="wrap">
                  <button type="button" class="link-button" @click="toggleCollapsed(course.id ?? '')">
                    {{ collapsed.has(course.id ?? "") ? "▸" : "▾" }} {{ course.title }}
                  </button>
                  <small class="hint">{{ course.jobs?.length ?? 0 }} 个课次</small>
                </td>
                <td></td>
                <td :colspan="tableKinds.length"></td>
                <td>{{ fileSize(course.size) }}</td>
              </tr>
              <template v-if="!collapsed.has(course.id ?? '')">
                <tr v-for="job in course.jobs" :key="job.id">
                  <td>
                    <input
                      type="checkbox"
                      :disabled="job.busy"
                      :checked="selected.has(job.id)"
                      :aria-label="`选择「${job.title}」`"
                      @change="toggleJob(job.id, ($event.target as HTMLInputElement).checked)"
                    />
                  </td>
                  <td class="wrap">
                    {{ job.session_date || job.title }}
                    <b v-if="job.week" class="week-badge">第 {{ job.week }} 周</b>
                  </td>
                  <td>{{ jobStatus(job) }}</td>
                  <td v-for="kind in tableKinds" :key="kind">
                    {{ job.kinds?.[kind] ? fileSize(job.kinds[kind].size) : "—" }}
                  </td>
                  <td>{{ fileSize(job.size) }}</td>
                </tr>
              </template>
            </template>
          </tbody>
        </table>
      </section>
    </div>
  </div>
  <ConfirmDialog ref="confirmation" />
</template>
