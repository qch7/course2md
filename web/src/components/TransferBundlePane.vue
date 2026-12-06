<script setup lang="ts">
import { ref, watch } from "vue";

import { courseBundleUrl, jobBundleUrl } from "@/api/client";
import type { ConflictMode } from "@/composables/useTransfer";
import type { LocalGroup } from "@/composables/useTransferGroups";
import { sessionLabel } from "@/utils/format";

// 离线产物包标签页：导入 .c2m.zip，或导出本机课程。状态由页面的 useTransfer 持有。
defineProps<{ groups: LocalGroup[]; importing: boolean }>();
defineEmits<{ import: [] }>();
const file = defineModel<File | null>("file", { required: true });
const conflict = defineModel<ConflictMode>("conflict", { required: true });
const exportWithCache = defineModel<boolean>("exportWithCache", { required: true });

const fileInput = ref<HTMLInputElement | null>(null);

function onFileChange(event: Event): void {
  file.value = (event.target as HTMLInputElement).files?.[0] ?? null;
}

// 导入成功后页面清空已选文件，文件框也要跟着清空，否则看起来还选着上一个包
watch(file, (value) => {
  if (!value && fileInput.value) fileInput.value.value = "";
});
</script>

<template>
  <div class="transfer-pane">
    <div class="bundle-import-box">
      <h4>导入 .c2m.zip 产物包</h4>
      <p class="hint">两个 Hub 无法直接互通时，可先导出 .c2m.zip 文件，再在此导入。</p>
      <div class="hub-form-grid">
        <label class="field compact">
          <span>选择产物包</span>
          <input ref="fileInput" type="file" accept=".zip,.c2m.zip" @change="onFileChange" />
        </label>
        <label class="field compact">
          <span>已有同名课次时</span>
          <select v-model="conflict">
            <option value="skip">跳过已有课次</option>
            <option value="overwrite">覆盖已有课次</option>
            <option value="copy">另存为新副本</option>
          </select>
        </label>
      </div>
      <div class="inline-actions">
        <button class="primary-button" :disabled="importing || !file" @click="$emit('import')">
          {{ importing ? "正在导入…" : "导入到当前 Hub" }}
        </button>
      </div>
    </div>

    <div class="bundle-export-box">
      <h4>导出当前 Hub 的课程产物包</h4>
      <label class="check-line">
        <input v-model="exportWithCache" type="checkbox" />
        <span>带上各阶段缓存</span>
      </label>
      <div v-if="groups.length" class="transfer-tree">
        <div v-for="group in groups" :key="group.key" class="transfer-course-box">
          <div class="transfer-course-head">
            <strong>{{ group.title }}</strong>
            <a
              v-if="group.courseId && group.transferable.length"
              class="quiet-button"
              :href="courseBundleUrl(group.courseId, undefined, exportWithCache)"
            >
              导出整门课程（{{ group.transferable.length }} 节）
            </a>
          </div>
          <div class="transfer-job-list">
            <div v-for="job in group.transferable" :key="job.id" class="transfer-job-row">
              <span class="transfer-job-title">{{ sessionLabel(job) }}</span>
              <a class="quiet-button" :href="jobBundleUrl(job.id, exportWithCache)">导出单节</a>
            </div>
          </div>
        </div>
      </div>
      <p v-else class="hint">暂无可导出的已完成课次。</p>
    </div>
  </div>
</template>
