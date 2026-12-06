import { reactive, ref } from "vue";

import { client, unwrap } from "@/api/client";
import { toast } from "@/stores/ui";

import { useAsyncAction, useKeyedAction } from "./useAsyncAction";
import type { ConfirmOptions } from "./useConfirm";

export interface CreatedWorker {
  worker_id: string;
  token: string;
  name: string;
  shared: boolean;
}

export interface WorkerActionDeps {
  confirm: (options: ConfirmOptions) => Promise<boolean>;
  /** 改动后刷新节点列表 */
  refresh: () => Promise<unknown>;
}

/**
 * 连入节点的令牌生成、停用与删除。新令牌只在 created 里保留到删除该节点或生成下一个为止，
 * 刷新页面后就看不到了。
 */
export function useWorkerActions(deps: WorkerActionDeps) {
  const draft = reactive({ name: "", personal: false });
  const created = ref<CreatedWorker | null>(null);
  const { pending: removing, run: runRemoval } = useKeyedAction<string>();
  // 停用很快完成，原本就不显示进行中状态，这里只借用统一的报错处理
  const { run } = useAsyncAction();

  async function create(): Promise<void> {
    await run(async () => {
      const data = await unwrap(
        client.POST("/api/v1/workers", {
          body: { name: draft.name || "计算节点", personal: draft.personal },
        }),
      );
      created.value = {
        worker_id: data.worker_id,
        token: data.token ?? "",
        name: data.name ?? "",
        shared: !!data.shared,
      };
      draft.name = "";
      void deps.refresh();
    });
  }

  async function disable(id: string, label: string): Promise<void> {
    const confirmed = await deps.confirm({
      title: "停用节点",
      message: `确定停用节点「${label}」？`,
      detail: "其令牌将立即作废，节点记录会保留。",
      confirmText: "停用节点",
    });
    if (!confirmed) return;
    await run(async () => {
      await unwrap(client.DELETE("/api/v1/workers/{worker_id}", { params: { path: { worker_id: id } } }));
      toast("节点已停用");
      void deps.refresh();
    });
  }

  async function remove(id: string, label: string): Promise<void> {
    const confirmed = await deps.confirm({
      title: "删除节点",
      message: `确定删除节点「${label}」？`,
      detail: "其令牌将立即作废，重新连接需要添加新节点。课程、笔记和历史记录会保留。",
      confirmText: "删除节点",
    });
    if (!confirmed) return;
    await runRemoval(id, async () => {
      await unwrap(
        client.DELETE("/api/v1/workers/{worker_id}", {
          params: { path: { worker_id: id }, query: { permanent: true } },
        }),
      );
      if (created.value?.worker_id === id) created.value = null;
      toast("节点已删除");
      await deps.refresh();
    });
  }

  return { draft, created, removing, create, disable, remove };
}
