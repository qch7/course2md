import { ApiError, client, unwrap } from "@/api/client";
import { showError, toast } from "@/stores/ui";

import { useAsyncAction } from "./useAsyncAction";
import type { ConfirmOptions } from "./useConfirm";
import { pollUntil } from "./usePoll";

export interface ServiceRestartDeps {
  confirm: (options: ConfirmOptions) => Promise<boolean>;
  /** 服务恢复后执行，默认刷新整个页面（页面本身要换成新代码） */
  reload?: () => void;
}

// 服务退出到重新监听通常要一两秒；超过一分钟多半是启动失败
const RESTART_POLL = { timeout: 60_000, delay: 1500, interval: 1000 };

function needsConfirmation(error: unknown): boolean {
  return error instanceof ApiError && error.status === 409 && Boolean(error.payload.requires_confirmation);
}

/** 重启整个本机服务：先确认，有任务在跑时再确认一次，然后等服务恢复后刷新页面。 */
export function useServiceRestart(deps: ServiceRestartDeps) {
  const { pending: restarting, run } = useAsyncAction();
  const reload = deps.reload ?? (() => location.reload());

  /** 发送重启请求；返回 false 表示用户在「有任务正在运行」时取消了。 */
  async function requestRestart(): Promise<boolean> {
    let force = false;
    for (;;) {
      try {
        await unwrap(client.POST("/api/v1/system/restart", { body: { force } }));
        return true;
      } catch (error) {
        if (!needsConfirmation(error)) throw error;
        const confirmed = await deps.confirm({
          title: "有任务正在运行",
          message: "重启会中断正在运行的任务，仍然重启？",
          detail: "已完成的阶段会保留，服务恢复后任务自动接续。",
          confirmText: "仍然重启",
        });
        if (!confirmed) return false;
        force = true;
      }
    }
  }

  async function waitForRestart(): Promise<void> {
    const back = await pollUntil(async () => {
      const response = await fetch("/api/v1/auth/status", { cache: "no-store" });
      return response.ok;
    }, RESTART_POLL);
    if (back) reload();
    else showError("本机服务没有在 60 秒内恢复，请在终端里查看或手动启动");
  }

  async function restart(): Promise<void> {
    const confirmed = await deps.confirm({
      title: "重启本机服务",
      message: "重启 course2md 本机服务？",
      detail: "会重新加载已更新的代码，本机节点与外部 Hub 连接随之重新启动。网页会在服务恢复后自动刷新。",
      confirmText: "重启",
    });
    if (!confirmed) return;
    await run(async () => {
      if (!(await requestRestart())) return;
      toast("正在重启本机服务…");
      await waitForRestart();
    });
  }

  return { restarting, restart };
}
