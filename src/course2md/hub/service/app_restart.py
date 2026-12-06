"""从网页重启本地应用。

只有本地应用（``course2md web``）支持：它跑在用户自己的电脑上，重启后才能重新加载已更新的代码，
这是升级后让本机节点换用新版本的办法（节点自己的重启只重新检测能力，不会重新加载代码）。
服务器形态由部署层（Docker、systemd）负责，不开放这个入口。
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from typing import Any

from ...core.accounts import LOCAL_USER, User
from ...errors import InvalidRequest
from ...jobs.job import ACTIVE_STATUSES, ConfirmationRequired
from ...jobs.manager import JobManager
from ..access import Forbidden, server_mode

# 先把响应送出去再开始关闭，否则前端会收到断开的连接而不是确认
RESTART_DELAY_SECONDS = 0.5


def active_work(manager: JobManager) -> dict[str, int]:
    """重启会打断的工作：运行中的课次、正在执行阶段的本机节点与对外连接。"""
    with manager.locked():
        jobs = sum(1 for job in manager.jobs.values() if job.status in ACTIVE_STATUSES and job.deleted_at is None)
    nodes = getattr(manager, "local_nodes", None)
    links = getattr(manager, "hub_links", None)
    return {
        "jobs": jobs,
        "nodes": sum(1 for item in nodes.list_nodes() if item["busy"]) if nodes is not None else 0,
        "links": sum(1 for item in links.list_links() if item["current_task"]) if links is not None else 0,
    }


def restart_app(
    manager: JobManager, restart: Callable[[], None] | None, force: bool, user: User = LOCAL_USER
) -> dict[str, Any]:
    if server_mode(manager):
        raise Forbidden("服务器上不能从网页重启，请在部署层面操作（例如 docker compose restart）")
    if not user.is_admin:
        raise Forbidden("只有管理员可以重启")
    if restart is None:
        raise InvalidRequest("当前运行方式不支持从网页重启，请手动重启")
    busy = active_work(manager)
    if any(busy.values()) and not force:
        raise ConfirmationRequired(
            {
                "error": "有任务正在运行，重启会中断它们（已完成的阶段保留，重启后可以继续）",
                "requires_confirmation": True,
                "busy": busy,
            }
        )
    timer = threading.Timer(RESTART_DELAY_SECONDS, restart)
    timer.daemon = True
    timer.start()
    return {"ok": True, "busy": busy}
