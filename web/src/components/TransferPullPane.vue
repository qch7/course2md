<script setup lang="ts">
import type { RemoteCatalogResponse, TransferPeer } from "@/api/client";
import HubTargetFields from "@/components/HubTargetFields.vue";
import type { Selection } from "@/composables/useSelection";
import type { HubTarget } from "@/composables/useTransfer";
import { statusNames } from "@/utils/format";

// 拉取标签页：读取对端 Hub 的课程目录，勾选后拉取到本机。状态由页面的 useTransfer 持有。
defineProps<{
  peers: TransferPeer[];
  catalog: RemoteCatalogResponse | null;
  selection: Selection;
  loading: boolean;
  pulling: boolean;
}>();
defineEmits<{ fetch: []; pull: [] }>();
const source = defineModel<HubTarget>("source", { required: true });
</script>

<template>
  <div class="transfer-pane">
    <HubTargetFields v-model:target="source" :peers="peers" direction="pull">
      <p class="hint">拉取后可在本机直接从整理等中间阶段重新运行，不必重新下载与转写。</p>
    </HubTargetFields>

    <div class="inline-actions">
      <button class="quiet-button" :disabled="loading" @click="$emit('fetch')">
        {{ loading ? "正在连接对端 Hub…" : "连接并读取对端课程" }}
      </button>
      <button
        v-if="catalog?.courses?.length"
        class="primary-button"
        :disabled="pulling || !selection.size"
        @click="$emit('pull')"
      >
        {{ pulling ? "正在拉取并导入…" : `拉取所选（${selection.size} 节）` }}
      </button>
    </div>

    <div v-if="catalog" class="transfer-tree">
      <p class="hint">
        已连接 {{ catalog.hub_url }}（{{ catalog.mode === "server" ? "服务器 Hub" : "本地 Hub" }}），共
        {{ catalog.courses?.length ?? 0 }} 门可传输课程。
      </p>
      <div v-for="course in catalog.courses" :key="course.id || course.title" class="transfer-course-box">
        <div class="transfer-course-head">
          <strong>{{ course.title }}</strong>
          <span class="pill">{{ course.jobs?.length ?? 0 }} 节</span>
        </div>
        <div class="transfer-job-list">
          <label
            v-for="job in course.jobs"
            :key="job.id"
            class="transfer-job-row"
            :class="{ disabled: !job.transferable }"
          >
            <input
              type="checkbox"
              :checked="selection.has(job.id)"
              :disabled="!job.transferable"
              @change="selection.toggle(job.id)"
            />
            <span class="transfer-job-title">{{ job.title }}</span>
            <small>
              {{ job.session_date || "" }} · {{ statusNames[job.status ?? ""] ?? job.status }} ·
              {{ job.file_count ?? 0 }} 个文件
            </small>
          </label>
        </div>
      </div>
    </div>
  </div>
</template>
