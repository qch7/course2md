import { reactive, ref } from "vue";

import {
  type BundleImportResponse,
  client,
  importBundle,
  type RemoteCatalogResponse,
  type TransferResultResponse,
  unwrap,
} from "@/api/client";
import { absorb, absorbCourse } from "@/stores/jobs";
import { showError, toast } from "@/stores/ui";

import { useAsyncAction } from "./useAsyncAction";
import { useSelection } from "./useSelection";

export type ConflictMode = "skip" | "overwrite" | "copy";
export type TransferResult = TransferResultResponse | BundleImportResponse;

/** 推送目标或拉取来源：选中已保存的对端，或临时填写地址与令牌。 */
export interface HubTarget {
  peerId: string;
  hubUrl: string;
  token: string;
  conflict: ConflictMode;
  includeCache: boolean;
}

export function newHubTarget(): HubTarget {
  return reactive({ peerId: "", hubUrl: "", token: "", conflict: "skip", includeCache: false });
}

/** 已保存的对端只传 id；临时填写时才带地址和令牌。 */
export function hubTargetBody(target: HubTarget): {
  peer_id: string | null;
  hub_url: string | null;
  token: string | null;
} {
  return {
    peer_id: target.peerId || null,
    hub_url: target.peerId ? null : target.hubUrl.trim(),
    token: target.peerId ? null : target.token.trim(),
  };
}

const hasTarget = (target: HubTarget): boolean => Boolean(target.peerId || target.hubUrl.trim());

export function summaryText(data: TransferResult): string {
  const imp = data.imported?.length ?? 0;
  const ov = data.overwritten?.length ?? 0;
  const sk = data.skipped?.length ?? 0;
  return `传输完成：新增 ${imp} 节，覆盖 ${ov} 节，跳过 ${sk} 节`;
}

/** 把导入到本机的课程与课次并入任务列表，侧栏不必等下一次全量刷新。 */
export function absorbTransferResult(data: TransferResultResponse): void {
  for (const course of data.courses ?? []) absorbCourse(course);
  for (const job of [...(data.imported ?? []), ...(data.overwritten ?? [])]) absorb(job);
}

export function absorbBundleResult(data: BundleImportResponse): void {
  if (data.course) absorbCourse(data.course);
  for (const job of [...(data.imported ?? []), ...(data.overwritten ?? [])]) absorb(job);
}

/**
 * 课程互传页的全部状态：推送、拉取与离线产物包导入。三种方式共用最近一次的传输结果。
 * 状态放在页面里而不是各个标签页组件里，切换标签时已填写的内容和勾选不会丢失。
 */
export function useTransfer() {
  const lastResult = ref<TransferResult | null>(null);

  function report(data: TransferResult): void {
    lastResult.value = data;
    toast(summaryText(data));
  }

  // ---------------------------------------------------------------- 推送
  const pushTarget = newHubTarget();
  const pushSelection = useSelection<string>();
  const { pending: pushing, run: runPushing } = useAsyncAction();

  async function runPush(): Promise<void> {
    const jobIds = [...pushSelection.items];
    if (!jobIds.length) return showError("请先勾选要推送的课次");
    if (!hasTarget(pushTarget)) return showError("请选择或填写目标 Hub 地址");
    lastResult.value = null;
    await runPushing(async () => {
      const data = await unwrap(
        client.POST("/api/v1/transfer/push", {
          body: {
            ...hubTargetBody(pushTarget),
            job_ids: jobIds,
            conflict: pushTarget.conflict,
            include_cache: pushTarget.includeCache,
          },
        }),
      );
      report(data);
    });
  }

  // ---------------------------------------------------------------- 拉取
  const pullSource = newHubTarget();
  const pullSelection = useSelection<string>();
  const remoteCatalog = ref<RemoteCatalogResponse | null>(null);
  const { pending: loadingRemote, run: runLoading } = useAsyncAction();
  const { pending: pulling, run: runPulling } = useAsyncAction();

  /** 读取对端课程目录，默认勾选所有可传输的课次。 */
  async function fetchRemoteCatalog(): Promise<void> {
    if (!hasTarget(pullSource)) return showError("请选择或填写来源 Hub 地址");
    remoteCatalog.value = null;
    pullSelection.clear();
    await runLoading(async () => {
      const data = await unwrap(client.POST("/api/v1/transfer/remote", { body: hubTargetBody(pullSource) }));
      remoteCatalog.value = data;
      pullSelection.replace(
        (data.courses ?? []).flatMap((course) =>
          (course.jobs ?? []).filter((job) => job.transferable).map((job) => job.id),
        ),
      );
      if (!(data.courses ?? []).length) toast("对端 Hub 暂无可拉取的课程产物");
    });
  }

  async function runPull(): Promise<void> {
    const jobIds = [...pullSelection.items];
    if (!jobIds.length) return showError("请先勾选要拉取的对端课次");
    lastResult.value = null;
    await runPulling(async () => {
      const data = await unwrap(
        client.POST("/api/v1/transfer/pull", {
          body: {
            ...hubTargetBody(pullSource),
            job_ids: jobIds,
            conflict: pullSource.conflict,
            include_cache: pullSource.includeCache,
          },
        }),
      );
      absorbTransferResult(data);
      report(data);
    });
  }

  // ---------------------------------------------------------------- 离线产物包
  const bundle = reactive({
    file: null as File | null,
    conflict: "skip" as ConflictMode,
    exportWithCache: false,
  });
  const { pending: importingBundle, run: runImporting } = useAsyncAction();

  async function uploadBundle(): Promise<void> {
    const file = bundle.file;
    if (!file) return showError("请先选择 .c2m.zip 产物包");
    lastResult.value = null;
    await runImporting(async () => {
      const data = await importBundle(file, bundle.conflict);
      absorbBundleResult(data);
      bundle.file = null;
      report(data);
    });
  }

  return {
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
  };
}
