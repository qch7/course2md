<script setup lang="ts">
import type { TransferPeer } from "@/api/client";
import HubTargetFields from "@/components/HubTargetFields.vue";
import type { Selection } from "@/composables/useSelection";
import type { HubTarget } from "@/composables/useTransfer";
import { isTransferable, type LocalGroup } from "@/composables/useTransferGroups";
import { agentName, sessionLabel, statusNames } from "@/utils/format";

// 推送标签页：勾选本地课次推送到对端 Hub。状态由页面的 useTransfer 持有。
defineProps<{ peers: TransferPeer[]; groups: LocalGroup[]; selection: Selection; pushing: boolean }>();
defineEmits<{ push: [] }>();
const target = defineModel<HubTarget>("target", { required: true });

const ids = (group: LocalGroup): string[] => group.transferable.map((item) => item.id);
</script>

<template>
  <div class="transfer-pane">
    <HubTargetFields v-model:target="target" :peers="peers" direction="push">
      <p class="hint">
        对端可直接从整理等中间阶段重新运行（例如换 Agent 重新整理），不必重新下载与转写；包会稍大一些。
      </p>
    </HubTargetFields>

    <div v-if="groups.length" class="transfer-tree">
      <div v-for="group in groups" :key="group.key" class="transfer-course-box">
        <label class="transfer-course-head">
          <input
            type="checkbox"
            :checked="selection.allOf(ids(group))"
            :disabled="!group.transferable.length"
            @change="selection.toggleAll(ids(group))"
          />
          <strong>{{ group.title }}</strong>
          <span class="pill">{{ group.transferable.length }} / {{ group.jobs.length }} 节可传</span>
        </label>
        <div class="transfer-job-list">
          <label
            v-for="job in group.jobs"
            :key="job.id"
            class="transfer-job-row"
            :class="{ disabled: !isTransferable(job) }"
          >
            <input
              type="checkbox"
              :checked="selection.has(job.id)"
              :disabled="!isTransferable(job)"
              @change="selection.toggle(job.id)"
            />
            <span class="transfer-job-title">{{ sessionLabel(job) }}</span>
            <small>
              {{ agentName(job.agent) }} · {{ statusNames[job.status ?? ""] ?? job.status }} ·
              {{ job.files?.length ?? 0 }} 个文件
            </small>
          </label>
        </div>
      </div>
    </div>
    <p v-else class="hint">当前 Hub 还没有可推送的课程产物。</p>

    <div class="inline-actions">
      <button class="primary-button" :disabled="pushing || !selection.size" @click="$emit('push')">
        {{ pushing ? "正在打包并推送…" : `推送所选（${selection.size} 节）` }}
      </button>
    </div>
  </div>
</template>
