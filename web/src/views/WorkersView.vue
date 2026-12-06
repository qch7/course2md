<script setup lang="ts">
import { useQuery } from "@tanstack/vue-query";
import { computed, ref } from "vue";

import { client, type HubLink, unwrap } from "@/api/client";
import AddWorkerSection from "@/components/AddWorkerSection.vue";
import ConfirmDialog from "@/components/ConfirmDialog.vue";
import ExternalHubsSection from "@/components/ExternalHubsSection.vue";
import LocalNodeDialog from "@/components/LocalNodeDialog.vue";
import LocalNodesSection from "@/components/LocalNodesSection.vue";
import MeshLegend from "@/components/MeshLegend.vue";
import MeshTopology, { type MeshNode } from "@/components/MeshTopology.vue";
import NodeDetailDialog, { type DetailAction } from "@/components/NodeDetailDialog.vue";
import WorkerListSection from "@/components/WorkerListSection.vue";
import { type MeshSelection, useComputeMesh } from "@/composables/useComputeMesh";
import { useConfirm } from "@/composables/useConfirm";
import { useLocalNodeActions } from "@/composables/useLocalNodeActions";
import { useServiceRestart } from "@/composables/useServiceRestart";
import { useWorkerActions } from "@/composables/useWorkerActions";
import { isAdmin, session } from "@/stores/session";
import { ui } from "@/stores/ui";
import type { MeshGroup } from "@/utils/meshLayout";

const canSeeLocal = computed(() => session.mode === "local" || isAdmin());
const workers = useQuery({
  queryKey: ["workers"],
  queryFn: () => unwrap(client.GET("/api/v1/workers")),
  refetchInterval: 10000,
});
const localNodes = useQuery({
  queryKey: ["local-nodes"],
  queryFn: () => unwrap(client.GET("/api/v1/local-nodes")),
  enabled: canSeeLocal,
  refetchInterval: 5000,
});
const hubLinks = useQuery({
  queryKey: ["hub-links"],
  queryFn: () => unwrap(client.GET("/api/v1/hub-links")),
  enabled: canSeeLocal,
  refetchInterval: 5000,
});

const hubUrl = location.origin;
const canManageLinks = computed(() => Boolean(hubLinks.data.value?.can_manage));
const outgoingLinks = computed(() => hubLinks.data.value?.links ?? []);
const allWorkers = computed(() => workers.data.value?.workers ?? []);
// 本机节点由 /local-nodes 管理；拿不到时（普通用户、纯 Hub）退回只读展示进程内节点
const canManageLocalNodes = computed(() => Boolean(localNodes.data.value?.can_manage));
const localNodeList = computed(() => localNodes.data.value?.nodes ?? []);
const availableCapabilities = computed(() => localNodes.data.value?.available_capabilities ?? []);
const incomingWorkers = computed(() =>
  canManageLocalNodes.value ? allWorkers.value.filter((item) => item.kind !== "builtin") : allWorkers.value,
);

const { dialog: confirmation, confirm } = useConfirm();
const externalHubs = ref<InstanceType<typeof ExternalHubsSection> | null>(null);
const localNodeDialog = ref<InstanceType<typeof LocalNodeDialog> | null>(null);
const selected = ref<MeshSelection>(null);

const {
  hub: meshHub,
  local: meshLocal,
  remote: meshRemote,
  external: meshExternal,
  addable: meshAddable,
  counts: meshCounts,
  selectedKey,
  detail,
} = useComputeMesh(
  {
    workers: allWorkers,
    localNodes: localNodeList,
    links: outgoingLinks,
    canManageLocalNodes,
    canManageLinks,
    hubCapabilities: () =>
      canManageLocalNodes.value ? availableCapabilities.value : (hubLinks.data.value?.capabilities ?? []),
    hubUrl,
  },
  selected,
);

const localNodeActions = useLocalNodeActions({
  confirm,
  refresh: () => Promise.all([localNodes.refetch(), workers.refetch()]),
  onDeleted: (node) => {
    if (selected.value?.id === node.id) selected.value = null;
  },
});
const localNodeBusy = localNodeActions.busy;
const workerActions = useWorkerActions({ confirm, refresh: () => workers.refetch() });
const { removing, created } = workerActions;
const { restarting, restart: restartApp } = useServiceRestart({ confirm });

function openNode(node: MeshNode): void {
  selected.value = { kind: node.kind, id: node.id };
}

function scrollToSection(id: string): void {
  document.getElementById(id)?.scrollIntoView({ behavior: "smooth", block: "start" });
}

function addFromGraph(kind: MeshGroup): void {
  if (kind === "local") {
    localNodeDialog.value?.openCreate();
  } else if (kind === "external") {
    externalHubs.value?.openAdd();
    scrollToSection("section-external-hubs");
  } else {
    scrollToSection("section-add-node");
  }
}

/** 详情弹窗里的按钮转交给对应的操作；编辑类操作先关掉详情，免得两个弹窗叠在一起。 */
async function handleDetailAction(action: DetailAction): Promise<void> {
  const target = detail.value;
  if (action === "add-local") {
    selected.value = null;
    localNodeDialog.value?.openCreate();
    return;
  }
  if (!target) return;
  if (target.kind === "local") {
    if (action === "edit-local") {
      selected.value = null;
      localNodeDialog.value?.openEdit(target.node);
    } else if (action === "toggle-local") await localNodeActions.toggle(target.node);
    else if (action === "restart-local") await localNodeActions.restart(target.node);
    else if (action === "delete-local") await localNodeActions.remove(target.node);
  } else if (target.kind === "remote") {
    const name = target.worker.name || target.worker.id;
    if (action === "disable-worker") await workerActions.disable(target.worker.id, name);
    else if (action === "delete-worker") await workerActions.remove(target.worker.id, name);
  } else if (target.kind === "external") {
    await handleLinkAction(action, target.link);
  }
  // 节点被删除或停用后详情已无对应对象，关闭弹窗
  if (!detail.value) selected.value = null;
}

async function handleLinkAction(action: DetailAction, link: HubLink): Promise<void> {
  if (action === "connect-link") await externalHubs.value?.connect(link.id);
  else if (action === "disconnect-link") await externalHubs.value?.disconnect(link);
  else if (action === "restart-link") await externalHubs.value?.restart(link);
  else if (action === "delete-link") await externalHubs.value?.remove(link);
  else if (action === "edit-link") {
    selected.value = null;
    externalHubs.value?.edit(link);
    scrollToSection(`link-${link.id}`);
  }
}
</script>

<template>
  <header class="topbar">
    <button
      class="icon-button mobile-menu"
      aria-label="展开课程列表"
      @click="ui.sidebarOpen = !ui.sidebarOpen"
    >
      ☰
    </button>
    <div class="course-heading"><h1>计算服务</h1></div>
    <div v-if="session.mode === 'local' && canManageLocalNodes" class="topbar-actions">
      <button
        type="button"
        class="quiet-button"
        :disabled="restarting"
        title="重新加载已更新的代码；本机节点与外部 Hub 连接随之重启"
        @click="restartApp"
      >
        {{ restarting ? "重启中…" : "重启本机服务" }}
      </button>
    </div>
  </header>
  <div class="workspace-content">
    <div class="page workers-page">
      <p class="hint">
        {{
          canManageLinks
            ? "本机既是接收其它节点连入的 Hub，也可以作为计算节点连入多个外部 Hub。本地与外部任务共用显存自动排队，下载的视频保存在 Hub 上。"
            : "转写、画面与整理由具备相应能力的计算节点完成。节点主动连接 Hub，不需要公网地址；下载的视频由节点上传到 Hub 保存。"
        }}
      </p>

      <section class="mesh-card" aria-label="网状计算拓扑">
        <MeshTopology
          :hub="meshHub"
          :local="meshLocal"
          :remote="meshRemote"
          :external="meshExternal"
          :addable="meshAddable"
          :selected-key="selectedKey"
          @select="openNode"
          @add="addFromGraph"
        />
        <MeshLegend :counts="meshCounts" :show-external="canManageLinks" />
      </section>

      <LocalNodesSection
        v-if="canManageLocalNodes"
        :nodes="localNodeList"
        :busy="localNodeBusy"
        @create="localNodeDialog?.openCreate()"
        @open="(node) => (selected = { kind: 'local', id: node.id })"
        @edit="(node) => localNodeDialog?.openEdit(node)"
        @toggle="localNodeActions.toggle"
        @remove="localNodeActions.remove"
      />

      <ExternalHubsSection
        v-if="canManageLinks"
        ref="externalHubs"
        :links="outgoingLinks"
        :default-name="hubLinks.data.value?.default_name"
        :confirm="confirmation"
        :default-work-dir="hubLinks.data.value?.default_work_dir"
        @changed="hubLinks.refetch()"
      />

      <WorkerListSection
        :workers="incomingWorkers"
        :incoming-title="canManageLinks"
        :removing="removing"
        @disable="workerActions.disable"
        @remove="workerActions.remove"
      />

      <AddWorkerSection
        v-model:name="workerActions.draft.name"
        v-model:personal="workerActions.draft.personal"
        :hub-url="hubUrl"
        :incoming-title="canManageLinks"
        :created="created"
        @create="workerActions.create"
      />
    </div>
  </div>
  <ConfirmDialog ref="confirmation" />
  <NodeDetailDialog
    :target="detail"
    :busy="localNodeBusy || (externalHubs?.busy ?? null) !== null || removing !== null"
    @close="selected = null"
    @action="handleDetailAction"
  />
  <LocalNodeDialog
    ref="localNodeDialog"
    :available="availableCapabilities"
    :busy="localNodeBusy"
    @save="(id, form) => localNodeActions.save(id, form, () => localNodeDialog?.close())"
  />
</template>
