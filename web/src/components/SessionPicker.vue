<script setup lang="ts">
import type { CourseSessions } from "@/composables/useCourseSessions";
import { jobStatus } from "@/utils/format";
import { weekFor } from "@/utils/week";

// 课次列表与勾选：全选、教学周起算日期、每个课次的状态。勾选状态由页面的 useCourseSessions 持有。
defineProps<{ picker: CourseSessions }>();
const termStart = defineModel<string>("termStart", { required: true });
</script>

<template>
  <div v-if="picker.sessions.length" class="sessions-bar">
    <label class="bulk-select">
      <input
        type="checkbox"
        :checked="picker.allChosen"
        :indeterminate="picker.chosenCount > 0 && !picker.allChosen"
        :disabled="!picker.available.length"
        @change="picker.toggleAll(($event.target as HTMLInputElement).checked)"
      />
      <span>全选</span>
    </label>
    <span class="selection-count">已选 {{ picker.chosenCount }} / {{ picker.sessions.length }} 个课次</span>
    <label v-if="picker.sessions.some((item) => item.date)" class="term-start" title="教学周从周一开始计算">
      <span>第 1 周从</span><input v-model="termStart" type="date" /><span>起算</span>
    </label>
  </div>
  <div class="sessions">
    <label v-for="item in picker.sessions" :key="item.id" class="session-option">
      <input
        type="checkbox"
        :disabled="picker.sessionBusy(item)"
        :checked="picker.selection.has(item.id ?? '')"
        @change="picker.selection.toggle(item.id ?? '', ($event.target as HTMLInputElement).checked)"
      />
      <span class="session-text">
        <span class="session-title">
          {{ item.title }}
          <b v-if="weekFor(item, termStart)" class="week-badge">第 {{ weekFor(item, termStart) }} 周</b>
        </span>
        <small>
          {{ [item.date, item.views ? `${item.views} 路机位` : ""].filter(Boolean).join(" · ") }}
          <template v-if="picker.sessionBusy(item)"> · 已在整理队列中</template>
          <template v-else-if="picker.resumableJob(item)">
            · {{ jobStatus(picker.resumableJob(item)!) }}，可继续处理</template
          >
          <em
            v-if="item.existing"
            class="existing-badge"
            :title="`${item.existing.path}\n开始整理前会再次确认`"
          >
            {{ item.existing.complete ? "已有结果" : "有未完成结果" }}
          </em>
        </small>
      </span>
    </label>
  </div>
</template>
