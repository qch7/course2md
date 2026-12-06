"""跨平台子进程工具：Windows 下不弹出控制台窗口，取消时终止整个进程树。

平台判断统一用 ``sys.platform == "win32"``，mypy 能据此在各平台收窄类型。
"""

from __future__ import annotations

import os
import subprocess
import sys
from collections.abc import Mapping

# Agent CLI 读的是课程内容生成的提示词，可能被注入指令；它不需要本程序的这些密钥，
# 也就不应在环境变量里看到。与 config.schema 中标为 secret 的配置项保持一致（tests/util 校验）。
PRIVATE_ENV = frozenset(
    {
        "COURSE2MD_API_KEY",
        "COURSE2MD_SECRET_KEY",
        "COURSE2MD_DATABASE_URL",
        "COURSE2MD_WORKER_TOKEN",
    }
)

# 传给 subprocess 的 creationflags
if sys.platform == "win32":
    NO_WINDOW: int = subprocess.CREATE_NO_WINDOW
else:
    NO_WINDOW = 0


def agent_env(extra: Mapping[str, str] | None = None) -> dict[str, str]:
    """Agent CLI 子进程的环境变量：继承当前环境，去掉本程序的密钥，再叠加预设给出的变量。"""
    environment = {name: value for name, value in os.environ.items() if name.upper() not in PRIVATE_ENV}
    environment.update(extra or {})
    return environment


def kill_tree(process: subprocess.Popen) -> None:
    """终止进程及其子进程，等待由调用者完成。POSIX 下要求以 ``start_new_session=True`` 启动。"""
    if process.poll() is not None:
        return
    if sys.platform == "win32":
        subprocess.run(
            ["taskkill", "/PID", str(process.pid), "/T", "/F"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=NO_WINDOW,
            timeout=10,
            check=False,
        )
    else:
        import signal

        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass  # 子进程组在终止请求到达前已经退出。
