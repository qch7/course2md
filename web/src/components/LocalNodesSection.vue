<script setup lang="ts">
import type { LocalNode } from "@/api/client";
import CapabilityTags from "@/components/CapabilityTags.vue";
import { localNodeStatus } from "@/utils/mesh";

// 本机节点列表：只负责展示，增删改由页面里的 useLocalNodeActions 完成。
defineProps<{ nodes: LocalNode[]; busy: boolean }>();
defineEmits<{
  create: [];
  open: [node: LocalNode];
  edit: [node: LocalNode];
  toggle: [node: LocalNode];
  remove: [node: LocalNode];
}>();
</script>

<template>
  <section id="section-local-nodes" class="node-section">
    <div class="section-head">
      <h2>
        本机节点<span class="pill">{{ nodes.length }}</span>
      </h2>
      <button class="quiet-button small" @click="$emit('create')">+ 新建本机节点</button>
    </div>
    <p class="hint">与 Hub 同进程运行，可各自承担一部分能力。所有本机节点共享显存，一次只执行一个阶段。</p>
    <div class="worker-list">
      <article v-for="node in nodes" :key="node.id" class="node-card local-node-card">
        <div class="worker-head">
          <span class="node-icon kind-local" aria-hidden="true"></span>
          <div class="node-name">
            <div class="node-title">
              <button type="button" class="node-link" @click="$emit('open', node)">
                {{ node.name || node.id }}
              </button>
              <span v-if="node.builtin" class="pill">内置</span>
            </div>
            <small class="node-meta"
              >{{ node.auto ? "能力自动跟随本机检测" : "能力为手动选择" }} · {{ node.id }}</small
            >
          </div>
          <span class="status-chip"
            ><span class="online" :class="localNodeStatus(node)"></span
            >{{ !node.enabled ? "已停用" : node.busy ? "执行中" : node.online ? "在线" : "离线" }}</span
          >
          <div class="worker-actions">
            <button class="quiet-button small" :disabled="busy" @click="$emit('edit', node)">编辑</button>
            <button class="quiet-button small" :disabled="busy" @click="$emit('toggle', node)">
              {{ node.enabled ? "停用" : "启用" }}
            </button>
            <button
              v-if="!node.builtin"
              class="quiet-button small"
              :disabled="busy"
              @click="$emit('remove', node)"
            >
              删除
            </button>
          </div>
        </div>
        <CapabilityTags :capabilities="node.capabilities" empty="没有可承担的能力" />
      </article>
    </div>
  </section>
</template>
