<script setup lang="ts">
import { computed } from "vue";

import type { TransferPeer } from "@/api/client";
import type { HubTarget } from "@/composables/useTransfer";

// 推送目标 / 拉取来源的表单：选择已保存的对端，或临时填写地址与令牌。推送和拉取只是措辞不同。
const props = defineProps<{ peers: TransferPeer[]; direction: "push" | "pull" }>();
const target = defineModel<HubTarget>("target", { required: true });

const words = computed(() =>
  props.direction === "push"
    ? { side: "目标", conflictSide: "目标", overwrite: "覆盖目标课次", cache: "带上各阶段缓存" }
    : { side: "来源", conflictSide: "本机", overwrite: "覆盖本机课次", cache: "带回各阶段缓存" },
);
</script>

<template>
  <div class="hub-form-grid">
    <label class="field compact">
      <span>{{ words.side }} Hub</span>
      <select v-model="target.peerId">
        <option value="">临时填写地址</option>
        <option v-for="peer in peers" :key="peer.id" :value="peer.id">
          {{ peer.name }}（{{ peer.hub_url }}）
        </option>
      </select>
    </label>
    <label class="field compact">
      <span>{{ words.conflictSide }}已有同名课次时</span>
      <select v-model="target.conflict">
        <option value="skip">跳过已有课次</option>
        <option value="overwrite">{{ words.overwrite }}</option>
        <option value="copy">另存为新副本</option>
      </select>
    </label>
  </div>
  <label class="check-line">
    <input v-model="target.includeCache" type="checkbox" />
    <span>{{ words.cache }}</span>
  </label>
  <slot />
  <div v-if="!target.peerId" class="hub-form-grid">
    <label class="field compact">
      <span>{{ words.side }} Hub 地址</span>
      <input v-model="target.hubUrl" placeholder="例如 https://course.example.com" />
    </label>
    <label class="field compact">
      <span>{{ words.side }} API 令牌（服务器形态必填）</span>
      <input v-model="target.token" type="password" autocomplete="off" />
    </label>
  </div>
</template>
