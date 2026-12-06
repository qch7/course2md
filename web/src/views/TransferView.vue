<script setup lang="ts">
import { useQuery } from "@tanstack/vue-query";
import { computed, onMounted, ref, watch } from "vue";
import { useRoute } from "vue-router";

import { client, type TransferPeer, unwrap } from "@/api/client";
import AppIcon from "@/components/AppIcon.vue";
import ConfirmDialog from "@/components/ConfirmDialog.vue";
import TransferBundlePane from "@/components/TransferBundlePane.vue";
import TransferPeersPanel from "@/components/TransferPeersPanel.vue";
import TransferPullPane from "@/components/TransferPullPane.vue";
import TransferPushPane from "@/components/TransferPushPane.vue";
import { useConfirm } from "@/composables/useConfirm";
import { summaryText, useTransfer } from "@/composables/useTransfer";
import { isTransferable, useTransferGroups } from "@/composables/useTransferGroups";
import { store } from "@/stores/jobs";
import { ui } from "@/stores/ui";

type TransferTab = "push" | "pull" | "bundle";

const route = useRoute();
const { dialog: confirmation } = useConfirm();
const tab = ref<TransferTab>("push");

const peersQuery = useQuery({
  queryKey: ["transfer-peers"],
  queryFn: () => unwrap(client.GET("/api/v1/transfer/peers")),
});
const peers = computed(() => peersQuery.data.value?.peers ?? []);

const { localGroups } = useTransferGroups();
const {
  lastResult,
  pushTarget,
  pushSelection,
  pushing,
  runPush,
  pullSource,
  pullSelection,
  remoteCatalog,
  loadingRemote,
  pulling,
  fetchRemoteCatalog,
  runPull,
  bundle,
  importingBundle,
  uploadBundle,
} = useTransfer();

// 新保存的对端成为尚未选择时的默认目标；删除的对端不能再是目标
function selectNewPeer(peerId: string): void {
  if (!pushTarget.peerId) pushTarget.peerId = peerId;
  if (!pullSource.peerId) pullSource.peerId = peerId;
}

function forgetPeer(peerId: string): void {
  if (pushTarget.peerId === peerId) pushTarget.peerId = "";
  if (pullSource.peerId === peerId) pullSource.peerId = "";
}

function usePeerForPush(peer: TransferPeer): void {
  pushTarget.peerId = peer.id;
  tab.value = "push";
}

function usePeerForPull(peer: TransferPeer): void {
  pullSource.peerId = peer.id;
  tab.value = "pull";
  void fetchRemoteCatalog();
}

let appliedRouteKey = "";

/** 从课程页或课次页跳过来时（?jobId= / ?courseId=），预先勾选对应课次；数据晚到时再试一次。 */
function applyRouteSelection(): void {
  const jobId = typeof route.query.jobId === "string" ? route.query.jobId : "";
  const courseId = typeof route.query.courseId === "string" ? route.query.courseId : "";
  const key = `${jobId}|${courseId}`;
  if (!jobId && !courseId) return;
  if (appliedRouteKey === key && pushSelection.size > 0) return;
  if (jobId) {
    const job = store.jobs.get(jobId);
    if (job && isTransferable(job)) {
      pushSelection.replace([jobId]);
      tab.value = "push";
      appliedRouteKey = key;
    }
  } else if (courseId) {
    const group = localGroups.value.find((item) => item.courseId === courseId);
    if (group && group.transferable.length) {
      pushSelection.replace(group.transferable.map((item) => item.id));
      tab.value = "push";
      appliedRouteKey = key;
    }
  }
}

watch(
  peers,
  (list) => {
    if (list.length) {
      if (!pushTarget.peerId && !pushTarget.hubUrl) pushTarget.peerId = list[0]!.id;
      if (!pullSource.peerId && !pullSource.hubUrl) pullSource.peerId = list[0]!.id;
    }
  },
  { immediate: true },
);

watch(
  () => [route.query.jobId, route.query.courseId, store.jobs.size, store.courses.size],
  () => applyRouteSelection(),
);

onMounted(() => {
  applyRouteSelection();
});
</script>

<template>
  <header class="topbar">
    <button
      class="icon-button mobile-menu"
      aria-label="展开课程列表"
      @click="ui.sidebarOpen = !ui.sidebarOpen"
    >
      <AppIcon name="menu" :size="19" />
    </button>
    <div class="course-heading"><h1>课程互传</h1></div>
  </header>
  <div class="workspace-content">
    <div class="page">
      <!-- 对端 Hub 管理 -->
      <TransferPeersPanel
        :peers="peers"
        :confirm="confirmation"
        @changed="peersQuery.refetch()"
        @saved="selectNewPeer"
        @deleted="forgetPeer"
        @use-push="usePeerForPush"
        @use-pull="usePeerForPull"
      />

      <!-- 操作区 -->
      <section class="panel">
        <div class="view-tabs" role="tablist" aria-label="互传方式">
          <button role="tab" :aria-selected="tab === 'push'" @click="tab = 'push'">推送到对端 Hub</button>
          <button role="tab" :aria-selected="tab === 'pull'" @click="tab = 'pull'">从对端 Hub 拉取</button>
          <button role="tab" :aria-selected="tab === 'bundle'" @click="tab = 'bundle'">
            离线产物包（.c2m.zip）
          </button>
        </div>

        <TransferPushPane
          v-if="tab === 'push'"
          :target="pushTarget"
          :peers="peers"
          :groups="localGroups"
          :selection="pushSelection"
          :pushing="pushing"
          @push="runPush"
        />
        <TransferPullPane
          v-if="tab === 'pull'"
          :source="pullSource"
          :peers="peers"
          :catalog="remoteCatalog"
          :selection="pullSelection"
          :loading="loadingRemote"
          :pulling="pulling"
          @fetch="fetchRemoteCatalog"
          @pull="runPull"
        />
        <TransferBundlePane
          v-if="tab === 'bundle'"
          v-model:file="bundle.file"
          v-model:conflict="bundle.conflict"
          v-model:export-with-cache="bundle.exportWithCache"
          :groups="localGroups"
          :importing="importingBundle"
          @import="uploadBundle"
        />

        <!-- 传输结果摘要 -->
        <div v-if="lastResult" class="transfer-summary">
          <strong>{{ summaryText(lastResult) }}</strong>
          <ul v-if="lastResult.skipped?.length">
            <li v-for="(item, idx) in lastResult.skipped" :key="idx">
              已跳过「{{ item.title }}」：{{ item.reason }}
            </li>
          </ul>
        </div>
      </section>
    </div>
  </div>
  <ConfirmDialog ref="confirmation" />
</template>
