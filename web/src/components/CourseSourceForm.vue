<script setup lang="ts">
import { computed } from "vue";

import AppIcon from "@/components/AppIcon.vue";
import { isAdmin, session } from "@/stores/session";

// 课程来源输入框：粘贴回放链接或本地视频路径后解析。解析请求由页面发出。
defineProps<{ resolving: boolean }>();
const emit = defineEmits<{ resolve: [] }>();
const source = defineModel<string>("source", { required: true });

const supportsLocalSource = computed(
  () => !session.config?.server || Boolean(session.config?.has_local_node && isAdmin()),
);
const visibleResolvers = computed(() =>
  (session.config?.resolvers ?? []).filter((item) => item.name !== "local" || supportsLocalSource.value),
);
const resolverLabels = computed(() => visibleResolvers.value.map((item) => item.label));
</script>

<template>
  <form class="source-card" :aria-busy="resolving" @submit.prevent="emit('resolve')">
    <div class="source-heading">
      <AppIcon name="link" :size="16" /><span>从这里开始</span
      ><span class="source-format">{{ supportsLocalSource ? "链接 / 本地视频" : "课程链接" }}</span>
    </div>
    <label class="sr-only" for="source">课程回放链接或本地视频路径</label>
    <textarea
      id="source"
      v-model="source"
      rows="3"
      :placeholder="supportsLocalSource ? '粘贴课程回放链接，或输入本地视频路径…' : '粘贴课程回放链接…'"
      required
      @keydown.ctrl.enter.prevent="!resolving && emit('resolve')"
      @keydown.meta.enter.prevent="!resolving && emit('resolve')"
    ></textarea>
    <div class="source-actions">
      <span :title="visibleResolvers.map((item) => `${item.label}：${item.hint}`).join('\n')">
        {{
          resolverLabels.length
            ? `支持${resolverLabels.join("、")}`
            : supportsLocalSource
              ? "支持本地视频"
              : "请先在服务器配置来源解析插件"
        }}
      </span>
      <div class="source-submit">
        <kbd class="source-shortcut">Ctrl / ⌘ + Enter</kbd>
        <button class="quiet-button resolve-button" type="submit" :disabled="resolving || !source.trim()">
          <AppIcon v-if="resolving" name="loader" :size="15" class="spinning" />
          {{ resolving ? "读取中" : "解析来源" }}
          <AppIcon v-if="!resolving" name="arrow" :size="15" />
        </button>
      </div>
    </div>
  </form>
</template>
