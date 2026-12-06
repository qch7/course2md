<script setup lang="ts">
import { computed } from "vue";

import AppIcon from "@/components/AppIcon.vue";
import StageRange from "@/components/StageRange.vue";
import { options, session } from "@/stores/session";
import { agentName, stageNames, stageOrder } from "@/utils/format";

// 整理设置：整理方式、处理到哪个阶段、完成后是否清理视频，以及开始按钮。选项直接写入全局 options。
const props = defineProps<{
  submitting: boolean;
  /** 开始按钮不可用（没有来源，或一个课次都没勾选） */
  disabled: boolean;
  /** 勾选了多个课次时在按钮上显示数量，否则为 0 */
  count: number;
}>();
defineEmits<{ start: []; options: [] }>();

const agents = computed(() => Object.keys(session.config?.agents ?? {}));
const stopsEarly = computed(() => options.until !== "organize");

/** 被整理开关关掉的阶段在滑块上变灰：它们会被跳过，不会真的执行。 */
function stageSkipped(stage: string): boolean {
  if (stage === "frames") return !options.refine || !options.frames;
  if (stage === "proofread") return !options.refine || !options.proofread;
  if (stage === "organize") return !options.refine;
  return false;
}
const skippedStages = computed(() => stageOrder.filter(stageSkipped));

const startLabel = computed(() =>
  options.until === "download"
    ? "开始下载"
    : stopsEarly.value
      ? `处理到${stageNames[options.until]}`
      : "开始整理",
);

const agentHint = computed(() => {
  if (stopsEarly.value)
    return `只处理到「${stageNames[options.until]}」，视频与中间结果保存在 Hub，之后可在课程页继续处理。`;
  if (options.agent === "codex")
    return `本地筛选课件代表图，Codex 每批最多读取 ${session.config?.max_images ?? 12} 张，生成两版笔记。`;
  if (options.agent === "dsh") return "本地筛选课件代表图，DeepSeek Harness 分批读取后生成两版笔记。";
  return session.config?.llm_vision
    ? "内置 API 已启用视觉输入，读取本地筛选的课件代表图后整理。"
    : "内置模型依据转写整理，截图可在笔记中回看。";
});

const buttonText = computed(() =>
  props.submitting
    ? "正在提交…"
    : props.count > 1
      ? `${startLabel.value} ${props.count} 个课次`
      : startLabel.value,
);
</script>

<template>
  <section class="launch-panel" aria-label="整理设置">
    <div class="launch-row">
      <label class="backend-select">
        <span>整理方式</span>
        <select v-model="options.agent" :disabled="stopsEarly">
          <option value="">内置模型</option>
          <option v-for="name in agents" :key="name" :value="name">{{ agentName(name) }}</option>
        </select>
      </label>
      <button class="quiet-button options-button" type="button" @click="$emit('options')">
        <AppIcon name="settings" :size="16" />整理选项
      </button>
      <div class="stage-slider" title="先把视频都下载下来，之后再慢慢处理；中间结果都保存在 Hub">
        <StageRange v-model:until="options.until" single compact :skipped="skippedStages" />
      </div>
      <button class="primary-button start-button" :disabled="submitting || disabled" @click="$emit('start')">
        <AppIcon v-if="submitting" name="loader" :size="16" class="spinning" />
        {{ buttonText }}
        <AppIcon v-if="!submitting" name="arrow" :size="16" />
      </button>
    </div>
    <div class="launch-row secondary">
      <p class="hint">{{ agentHint }}</p>
      <div
        class="cleanup-choice"
        role="group"
        aria-label="整理完成后清理视频"
        title="保留已生成的转写稿、笔记与配图；本地导入的视频由你管理"
      >
        <span>{{ stopsEarly ? "提前停下时保留视频" : "整理完成后清理视频：" }}</span>
        <label title="Hub 上下载的视频">
          <input v-model="options.deleteVideo" type="checkbox" :disabled="stopsEarly" />
          <span>Hub</span>
        </label>
        <label
          title="各计算节点上缓存的视频。不勾选时保留到缓存期结束（默认 7 天），同一节点接着转写、抽帧不必再从 Hub 取"
        >
          <input v-model="options.deleteNodeVideo" type="checkbox" :disabled="stopsEarly" />
          <span>节点</span>
        </label>
      </div>
    </div>
  </section>
</template>
