<script setup lang="ts">
import { ref } from "vue";

import type { OverwriteChoice } from "@/composables/useCourseLaunch";

// 提交整理时部分课次已有结果：列出这些课次，让用户选择覆盖、跳过已有或取消。
const dialog = ref<HTMLDialogElement | null>(null);
const overwrite = ref<{ existing: Record<string, unknown>[]; selected: unknown[] } | null>(null);
let resolveChoice: ((choice: OverwriteChoice) => void) | null = null;

/** payload 是服务器 409 响应的内容，包含已有结果的课次 existing 与本次选中的课次 selected。 */
function open(payload: Record<string, unknown>): Promise<OverwriteChoice> {
  overwrite.value = {
    existing: (payload.existing as Record<string, unknown>[]) ?? [],
    selected: (payload.selected as unknown[]) ?? [],
  };
  dialog.value!.returnValue = "";
  dialog.value!.showModal();
  return new Promise((resolve) => (resolveChoice = resolve));
}

function closed(): void {
  resolveChoice?.((dialog.value?.returnValue || "cancel") as OverwriteChoice);
  resolveChoice = null;
}

defineExpose({ open });
</script>

<template>
  <dialog ref="dialog" class="confirm-dialog" @close="closed">
    <form method="dialog" class="dialog-header">
      <div>
        <h2>已有整理结果</h2>
        <p>下列 {{ overwrite?.existing.length }} 个课次已有结果，重新整理会覆盖原来的笔记。</p>
      </div>
      <button class="icon-button" value="cancel" aria-label="关闭">×</button>
    </form>
    <div class="confirm-body">
      <ul class="overwrite-list">
        <li v-for="(item, index) in overwrite?.existing ?? []" :key="index">
          <strong>{{ item.title }}</strong>
          <small>{{
            [item.date, item.week ? `第 ${item.week} 周` : "", item.complete ? "笔记完整" : "上次未完成"]
              .filter(Boolean)
              .join(" · ")
          }}</small>
        </li>
      </ul>
      <p class="hint">覆盖会重新生成详细版、缩略版和配图；已下载的视频会复用，不重新下载。</p>
    </div>
    <form method="dialog" class="dialog-footer confirm-actions">
      <button value="cancel" class="quiet-button">取消</button>
      <button
        v-if="(overwrite?.existing.length ?? 0) < (overwrite?.selected.length ?? 0)"
        value="skip"
        class="quiet-button"
      >
        跳过已有
      </button>
      <button value="overwrite" class="primary-button">覆盖并开始</button>
    </form>
  </dialog>
</template>
