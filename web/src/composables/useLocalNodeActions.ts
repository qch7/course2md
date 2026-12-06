import { client, type LocalNode, unwrap } from "@/api/client";
import type { LocalNodeForm } from "@/components/LocalNodeDialog.vue";
import { toast } from "@/stores/ui";

import { useAsyncAction } from "./useAsyncAction";
import type { ConfirmOptions } from "./useConfirm";

export interface LocalNodeActionDeps {
  confirm: (options: ConfirmOptions) => Promise<boolean>;
  /** 改动后刷新本机节点与节点列表 */
  refresh: () => Promise<unknown>;
  /** 节点删除成功后调用，用于关闭指向它的详情弹窗 */
  onDeleted?: (node: LocalNode) => void;
}

const nodePath = (id: string) => ({ params: { path: { node_id: id } } });

/** 本机节点的新建、编辑、启停、重启与删除；所有操作共用一个 busy 标记，避免并发改动同一组节点。 */
export function useLocalNodeActions(deps: LocalNodeActionDeps) {
  const { pending: busy, run } = useAsyncAction();

  /** 保存新建或编辑的节点；成功后先调用 saved（关闭对话框）再刷新列表。 */
  async function save(id: string | null, form: LocalNodeForm, saved?: () => void): Promise<void> {
    await run(async () => {
      const body = {
        name: form.name.trim(),
        auto: form.auto,
        capabilities: form.auto ? [] : form.capabilities,
        enabled: form.enabled,
      };
      if (id) {
        await unwrap(client.PATCH("/api/v1/local-nodes/{node_id}", { ...nodePath(id), body }));
        toast("本机节点已更新");
      } else {
        await unwrap(client.POST("/api/v1/local-nodes", { body }));
        toast("本机节点已创建");
      }
      saved?.();
      await deps.refresh();
    });
  }

  async function toggle(node: LocalNode): Promise<void> {
    await run(async () => {
      await unwrap(
        client.PATCH("/api/v1/local-nodes/{node_id}", {
          ...nodePath(node.id),
          body: { enabled: !node.enabled },
        }),
      );
      toast(node.enabled ? "本机节点已停用" : "本机节点已启用");
      await deps.refresh();
    });
  }

  /** 节点正在执行阶段时先确认：重启会取消当前阶段并交还队列。 */
  async function restart(node: LocalNode): Promise<void> {
    if (
      node.busy &&
      !(await deps.confirm({
        title: "重启本机节点",
        message: `节点「${node.name || node.id}」正在执行阶段，确定立即重启？`,
        detail: "当前阶段会被取消并交还队列，节点重新上线后会重新领取。",
        confirmText: "立即重启",
      }))
    )
      return;
    await run(async () => {
      await unwrap(client.POST("/api/v1/local-nodes/{node_id}/restart", nodePath(node.id)));
      toast("本机节点已重启");
      await deps.refresh();
    });
  }

  async function remove(node: LocalNode): Promise<void> {
    const confirmed = await deps.confirm({
      title: "删除本机节点",
      message: `确定删除本机节点「${node.name || node.id}」？`,
      detail: "节点配置会被移除；课程、笔记和历史记录会保留。内置节点不能删除。",
      confirmText: "删除节点",
    });
    if (!confirmed) return;
    await run(async () => {
      await unwrap(client.DELETE("/api/v1/local-nodes/{node_id}", nodePath(node.id)));
      deps.onDeleted?.(node);
      toast("本机节点已删除");
      await deps.refresh();
    });
  }

  return { busy, save, toggle, restart, remove };
}
