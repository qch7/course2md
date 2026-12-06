<script setup lang="ts">
import type { Worker } from "@/api/client";
import CapabilityTags from "@/components/CapabilityTags.vue";
import { canManageWorker } from "@/composables/useComputeMesh";
import { session } from "@/stores/session";
import { dateTime } from "@/utils/format";

// 连入本机的节点列表：只负责展示，停用与删除交给页面处理。
defineProps<{
  workers: Worker[];
  /** 本机同时能连出外部 Hub 时，标题强调这些是「连入」的节点 */
  incomingTitle: boolean;
  /** 正在删除的节点 id */
  removing: string | null;
}>();
defineEmits<{ disable: [id: string, label: string]; remove: [id: string, label: string] }>();
</script>

<template>
  <section class="node-section">
    <div class="section-head">
      <h2>
        {{ incomingTitle ? "连入本机的节点" : "节点" }}<span class="pill">{{ workers.length }}</span>
      </h2>
    </div>
    <p v-if="!workers.length" class="node-empty">
      {{
        session.mode === "server"
          ? "当前服务器以纯 Hub 模式运行，尚未连接任何计算节点。请在下方生成令牌，并在装有显卡或解析插件的电脑上通过本地网页「计算服务 → 连出到外部 Hub」或 course2md worker 接入。"
          : "暂无连入的计算节点，可在下方生成令牌以允许其它电脑接入。"
      }}
    </p>
    <div v-else class="worker-list">
      <article v-for="worker in workers" :key="worker.id" class="node-card worker-card">
        <div class="worker-head">
          <span
            class="node-icon"
            :class="worker.kind === 'builtin' ? 'kind-local' : 'kind-remote'"
            aria-hidden="true"
          ></span>
          <div class="node-name">
            <div class="node-title">
              <strong>{{ worker.name || worker.id }}</strong>
              <span class="pill">{{
                worker.kind === "builtin" ? "内置" : worker.owner_id ? "个人节点" : "共享节点"
              }}</span>
              <span
                v-if="worker.compatible === false"
                class="pill failed"
                title="节点版本与 Hub 不匹配，领不到任务；请更新并重启节点"
                >需要升级</span
              >
            </div>
            <small class="node-meta"
              >{{ worker.id }}{{ worker.version ? ` · ${worker.version}` : ""
              }}{{ worker.last_seen ? ` · 最近在线 ${dateTime(worker.last_seen)}` : "" }}</small
            >
          </div>
          <span class="status-chip"
            ><span class="online" :class="{ on: worker.online }"></span
            >{{ worker.online ? "在线" : worker.disabled ? "已停用" : "离线" }}</span
          >
          <div v-if="canManageWorker(worker)" class="worker-actions">
            <button
              v-if="!worker.disabled"
              class="quiet-button small"
              :disabled="removing === worker.id"
              @click="$emit('disable', worker.id, worker.name || worker.id)"
            >
              停用
            </button>
            <button
              class="quiet-button small"
              :disabled="removing === worker.id"
              @click="$emit('remove', worker.id, worker.name || worker.id)"
            >
              {{ removing === worker.id ? "删除中…" : "删除" }}
            </button>
          </div>
        </div>
        <CapabilityTags :capabilities="worker.capabilities" empty="尚未连接" />
      </article>
    </div>
  </section>
</template>
