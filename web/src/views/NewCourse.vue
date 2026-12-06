<script lang="ts">
// 解析后跳转到 /course/:id 会重新创建组件；刚解析过的课程不必立即再刷新一次。
let justResolved = "";
</script>

<script setup lang="ts">
import { onMounted, ref } from "vue";
import { useRouter } from "vue-router";

import { client, type Course, unwrap } from "@/api/client";
import AppIcon from "@/components/AppIcon.vue";
import BrandMark from "@/components/BrandMark.vue";
import CourseSourceForm from "@/components/CourseSourceForm.vue";
import LaunchPanel from "@/components/LaunchPanel.vue";
import OptionsDialog from "@/components/OptionsDialog.vue";
import OverwriteDialog from "@/components/OverwriteDialog.vue";
import SessionPicker from "@/components/SessionPicker.vue";
import { useAsyncAction } from "@/composables/useAsyncAction";
import { useCourseLaunch } from "@/composables/useCourseLaunch";
import { useCourseSessions } from "@/composables/useCourseSessions";
import { absorbCourse, store } from "@/stores/jobs";
import { options, session } from "@/stores/session";
import { showError, ui } from "@/stores/ui";

const props = defineProps<{ courseId?: string }>();
const router = useRouter();

const source = ref("");
const status = ref("");
const editingSource = ref(!props.courseId);
const course = ref<Course | null>(null);
const termStart = ref(session.config?.term_start ?? "");
const optionsDialog = ref<InstanceType<typeof OptionsDialog> | null>(null);
const overwriteDialog = ref<InstanceType<typeof OverwriteDialog> | null>(null);
const { pending: resolving, run } = useAsyncAction();

const picker = useCourseSessions(course);
const { submitting, start } = useCourseLaunch({
  course,
  source,
  termStart,
  picker,
  confirmOverwrite: (payload) => overwriteDialog.value!.open(payload),
  openJob: (jobId) => router.push({ name: "job", params: { jobId } }),
});

function apply(data: Course): void {
  course.value = data;
  absorbCourse(data);
  termStart.value = data.term_start ?? "";
  options.views = (data.view_options ?? []).filter((item) => item.default).map((item) => Number(item.id));
  picker.selectFresh(data);
}

async function refresh(): Promise<void> {
  const courseId = props.courseId;
  if (!courseId) return;
  status.value = "正在刷新课次…";
  await run(
    async () => {
      const data = await unwrap(
        client.POST("/api/v1/courses/{course_id}/refresh", {
          params: { path: { course_id: courseId } },
          body: {},
        }),
      );
      apply(data);
      status.value = `共 ${picker.sessions.length} 个课次，可勾选后继续下载整理`;
    },
    {
      onError: (error) => {
        status.value = "已显示上次保存的课次";
        showError(`${(error as Error).message}。可通过“更新来源链接”重新解析。`);
      },
    },
  );
}

async function resolve(): Promise<void> {
  const text = source.value.trim();
  if (!text) return;
  showError("");
  status.value = "正在读取课程信息…";
  await run(
    async () => {
      const data = await unwrap(
        client.POST("/api/v1/resolve", {
          body: {
            source: text,
            out_dir: options.outDir || null,
            term_start: termStart.value || null,
            course_id: props.courseId || null,
          },
        }),
      );
      apply(data);
      const id = data.course_id || data.id;
      status.value = data.sessions?.length
        ? `已识别 ${data.resolver_label || data.resolver} · ${data.sessions.length} 个课次`
        : "该来源可直接提交整理";
      editingSource.value = false;
      if (id && id !== props.courseId) {
        justResolved = id;
        router.replace({ name: "course", params: { courseId: id } });
      }
    },
    {
      onError: (error) => {
        status.value = "";
        showError(error);
      },
    },
  );
}

onMounted(() => {
  if (!props.courseId) return;
  const saved = store.courses.get(props.courseId);
  if (saved) {
    apply(saved);
    source.value = saved.source ?? "";
  }
  if (justResolved === props.courseId) justResolved = "";
  else refresh();
});
</script>

<template>
  <header class="topbar">
    <button
      class="icon-button mobile-menu"
      aria-label="展开课程列表"
      @click="ui.sidebarOpen = !ui.sidebarOpen"
    >
      <AppIcon name="menu" :size="19" />
    </button>
    <div class="course-heading">
      <span class="folder-icon" aria-hidden="true"></span>
      <h1>{{ course ? course.title : "课程笔记" }}</h1>
    </div>
    <span v-if="!course" class="topbar-note">一点一滴，学有所获</span>
    <div v-else class="topbar-actions">
      <RouterLink class="quiet-button" :to="{ name: 'transfer', query: { courseId: course.id } }">
        互传 / 导出
      </RouterLink>
    </div>
  </header>
  <div class="workspace-content">
    <section class="new-view" :class="{ 'has-course': course }">
      <div class="new-content">
        <div class="new-intro" :class="{ 'course-intro': course }">
          <template v-if="!course">
            <BrandMark class="welcome-mark" />
            <p class="intro-eyebrow">给知识一点沉淀的时间</p>
          </template>
          <h2>{{ course ? course.title : "让课堂，留下来。" }}</h2>
          <p class="intro-description">
            {{
              course
                ? "选好这次想读懂的课次，剩下的交给我们。"
                : "从一段回放开始，把听过的内容变成读懂的笔记。"
            }}
          </p>
        </div>
        <div v-if="course" class="course-actions">
          <button type="button" class="quiet-button" :disabled="resolving" @click="refresh">刷新课次</button>
          <button type="button" class="quiet-button" @click="editingSource = true">更新来源链接</button>
        </div>
        <CourseSourceForm
          v-if="editingSource"
          v-model:source="source"
          :resolving="resolving"
          @resolve="resolve"
        />
        <div v-if="status" class="resolve-status" aria-live="polite">
          <AppIcon v-if="resolving" name="loader" :size="14" class="spinning" />{{ status }}
        </div>
        <SessionPicker v-model:term-start="termStart" :picker="picker" />
        <LaunchPanel
          :submitting="submitting"
          :disabled="!(course || source.trim()) || (picker.sessions.length > 0 && picker.chosenCount === 0)"
          :count="picker.chosenCount"
          @start="start"
          @options="optionsDialog?.open()"
        />
        <div v-if="!course" class="learning-notes" aria-label="笔记整理流程">
          <div>
            <AppIcon name="file" :size="20" /><strong>听过，也记得</strong>
            <p>本地转写，留住课堂细节</p>
          </div>
          <div>
            <AppIcon name="spark" :size="20" /><strong>重点，慢慢清晰</strong>
            <p>AI 梳理思路，串起知识脉络</p>
          </div>
          <div>
            <AppIcon name="book" :size="20" /><strong>随时，重新读懂</strong>
            <p>详细与缩略两版，复习有章可循</p>
          </div>
        </div>
        <p v-if="!course" class="new-footnote">每一次回顾，都是新的理解。</p>
      </div>
    </section>
  </div>
  <OptionsDialog ref="optionsDialog" :view-options="course?.view_options ?? []" />
  <OverwriteDialog ref="overwriteDialog" />
</template>
