"""独立计算节点：通过 HTTP 连接 Hub。

- :class:`HttpTransport` 实现与 :class:`course2md.core.queue.TaskQueue` 相同的节点方法。
- :class:`RemoteWorker` 在本地工作目录（``<work_dir>/<job_id>``）执行阶段：执行前下载需要的 Hub 文件，
  执行后上传新产生的文件，Hub 再写回自己的任务目录。下载的视频由 Hub 保存，中间音频留在节点上。
"""

from __future__ import annotations

import hashlib
import os
import shutil
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any
from urllib.parse import urljoin

import requests

from ..config import default_worker_cache_days
from ..core.queue import NODE_PROTOCOL, ClaimedTask, LeaseLost
from ..storage import file_digest
from ..util.job_refs import LOCAL_ONLY_DIRS, SCHEME, from_job_refs, job_refs, resolve_relative, to_job_refs
from .runner import WorkerRunner

# 超过这个大小的文件分块上传。每块 32 MB，远低于常见反向代理对单个请求体的限制（Cloudflare 免费版 100 MB）
UPLOAD_CHUNK_BYTES = 32 * 1024 * 1024
UPLOAD_PART_ATTEMPTS = 3
PART_TIMEOUT = 300
ASSEMBLE_TIMEOUT = 600  # Hub 拼接并校验整个文件，几百 MB 需要数秒到数十秒
# 阶段没有成功提交时保留的目录：下载好的视频（含没下完的 .part，可续传）
RETRY_KEEP_DIRS = ("media",)
UPLOAD_PROGRESS_FRACTION = 0.3  # 上传主要发生在下载阶段之后，沿用下载阶段结束时的总进度

# 上传进度回调：(已上传字节, 总字节)
UploadProgress = Callable[[int, int], None]


class HubError(RuntimeError):
    pass


class ProtocolMismatch(HubError):
    """节点与 Hub 的阶段约定版本不一致：继续连接只会领到处理不了的任务，应停下并提示升级。"""


def mismatch_message(hub_protocol: int) -> str:
    if hub_protocol > NODE_PROTOCOL:
        return (
            f"本机的 course2md 版本过旧（节点协议 {NODE_PROTOCOL}，Hub 为 {hub_protocol}）。"
            "请更新本机代码并重启本应用或节点后再连接"
        )
    return (
        f"Hub 的版本过旧（Hub 协议 {hub_protocol}，本机为 {NODE_PROTOCOL}）。请先升级 Hub，或换用与 Hub 匹配的节点版本"
    )


class AuthError(HubError):
    """节点令牌无效或已停用，应停止重试并提示重新生成令牌。"""


class HttpTransport:
    def __init__(self, hub: str, token: str, timeout: float = 30.0, session: requests.Session | None = None) -> None:
        self.base = hub.rstrip("/") + "/"
        self.session = session or requests.Session()
        self.session.headers["Authorization"] = f"Bearer {token}"
        self.timeout = timeout
        self.worker_id = ""
        self.hub_protocol = 0

    def _url(self, path: str) -> str:
        return urljoin(self.base, "api/v1/worker/" + path.lstrip("/"))

    def _call(self, method: str, path: str, **kwargs) -> Any:
        response = self.session.request(method, self._url(path), timeout=kwargs.pop("timeout", self.timeout), **kwargs)
        if response.status_code == 409:
            raise LeaseLost(_detail(response))
        if response.status_code == 401:
            raise AuthError("节点令牌无效或已停用，请在 Hub 的计算服务页重新生成")
        if response.status_code >= 400:
            raise HubError(f"Hub 返回 {response.status_code}：{_detail(response)}")
        return response.json() if response.content else None

    # ------------------------------------------------------------ Transport
    def register_worker(self, worker_id: str, name: str, capabilities, kind: str = "remote", version: str = "") -> None:
        data = self._call(
            "POST", "register", json={"name": name, "capabilities": sorted(capabilities), "version": version}
        )
        self.worker_id = data["worker_id"]
        self.hub_protocol = int(data.get("protocol") or 1)  # 旧 Hub 不返回：按 1 计

    def touch_worker(self, worker_id: str) -> None:
        self._call("POST", "heartbeat")

    def leave(self, worker_id: str) -> None:
        self._call("POST", "leave", timeout=5)

    def claim(self, worker_id: str, capabilities, lease_seconds: float = 60.0) -> ClaimedTask | None:
        data = self._call("POST", "claim", json={"capabilities": sorted(capabilities), "lease_seconds": lease_seconds})
        task = data.get("task")
        if not task:
            return None
        return ClaimedTask(
            task["id"], task["job_id"], task["stage"], task["payload"], task["attempts"], task["lease_until"]
        )

    def renew(self, task_id: str, worker_id: str, lease_seconds: float = 60.0) -> bool:
        return bool(self._call("POST", f"tasks/{task_id}/renew", json={"lease_seconds": lease_seconds})["cancel"])

    def release(self, task_id: str, worker_id: str) -> None:
        self._call("POST", f"tasks/{task_id}/release")

    def progress(
        self, task_id: str, worker_id: str, stage: str, fraction: float, message: str, sub: float | None = None
    ) -> None:
        self._call(
            "POST",
            f"tasks/{task_id}/progress",
            json={"stage": stage, "fraction": fraction, "message": message, "sub": sub},
        )

    def add_event(self, task_id: str, event: dict[str, Any]) -> None:
        self._call("POST", f"tasks/{task_id}/events", json=event)

    def complete(
        self,
        task_id: str,
        worker_id: str,
        output: Any,
        warnings: list[str] | None = None,
        model: str = "",
        files: dict[str, str] | None = None,
    ) -> str:
        data = self._call(
            "POST",
            f"tasks/{task_id}/complete",
            timeout=300,
            json={"output": output, "warnings": list(warnings or []), "model": model, "files": files or {}},
        )
        return data["result"]

    def fail(
        self,
        task_id: str,
        worker_id: str,
        error: str,
        error_type: str = "",
        cancelled: bool = False,
        warnings: list[str] | None = None,
    ) -> None:
        self._call(
            "POST",
            f"tasks/{task_id}/fail",
            json={"error": error, "error_type": error_type, "cancelled": cancelled, "warnings": list(warnings or [])},
        )

    # ------------------------------------------------------------ 文件
    def download(self, task_id: str, relative: str, target: Path) -> bool:
        headers = {"If-None-Match": f'"{file_digest(target)}"'} if target.is_file() else {}
        with self.session.get(
            self._url(f"tasks/{task_id}/files"),
            params={"rel": relative},
            headers=headers,
            stream=True,
            timeout=self.timeout,
        ) as response:
            if response.status_code == 304:
                return True
            if response.status_code == 404:
                return False
            if response.status_code >= 400:
                raise HubError(f"下载 {relative} 失败：{_detail(response)}")
            target.parent.mkdir(parents=True, exist_ok=True)
            temp = target.with_name(f".{target.name}.part")
            try:
                with temp.open("wb") as handle:
                    for block in response.iter_content(1024 * 1024):
                        handle.write(block)
                expected = response.headers.get("X-Content-SHA256")
                if expected and file_digest(temp) != expected:
                    raise HubError(f"下载 {relative} 的内容摘要不符，请重试")
                os.replace(temp, target)
            finally:
                temp.unlink(missing_ok=True)
            return True

    def upload(self, path: Path, digest: str, progress: UploadProgress | None = None) -> None:
        """上传一个文件。超过 UPLOAD_CHUNK_BYTES 的文件分块上传，其余一次传完。

        分块是为了绕开反向代理对单个请求体的限制（例如 Cloudflare 免费版 100 MB），也让中断后可以续传。
        """
        if self.session.head(self._url(f"blobs/{digest}"), timeout=self.timeout).status_code == 200:
            return
        size = path.stat().st_size
        if size > UPLOAD_CHUNK_BYTES and self._upload_chunked(path, digest, size, progress):
            return
        with path.open("rb") as handle:
            self._call(
                "PUT", f"blobs/{digest}", data=handle, timeout=600, headers={"Content-Type": "application/octet-stream"}
            )

    def _received_parts(self, digest: str) -> dict[int, int] | None:
        """Hub 已收到的分块；Hub 没有分块接口（旧版本）时返回 None。"""
        response = self.session.get(self._url(f"blobs/{digest}/parts"), timeout=self.timeout)
        if response.status_code == 404:
            return None
        if response.status_code == 401:
            raise AuthError("节点令牌无效或已停用，请在 Hub 的计算服务页重新生成")
        if response.status_code >= 400:
            raise HubError(f"Hub 返回 {response.status_code}：{_detail(response)}")
        return {int(index): int(size) for index, size in response.json()["parts"].items()}

    def _upload_chunked(self, path: Path, digest: str, size: int, progress: UploadProgress | None) -> bool:
        """分块上传并让 Hub 拼接校验。返回 False 表示 Hub 不支持分块，调用方改用整文件上传。"""
        have = self._received_parts(digest)
        if have is None:
            return False
        count = -(-size // UPLOAD_CHUNK_BYTES)
        for _round in range(2):  # 第二轮用于拼接时发现 Hub 丢了分块（例如被清理）
            with path.open("rb") as handle:
                for index in range(count):
                    length = min(UPLOAD_CHUNK_BYTES, size - index * UPLOAD_CHUNK_BYTES)
                    if have.get(index) != length:
                        handle.seek(index * UPLOAD_CHUNK_BYTES)
                        self._put_part(digest, index, handle.read(length))
                    if progress is not None:
                        progress(min(size, (index + 1) * UPLOAD_CHUNK_BYTES), size)
            response = self.session.post(
                self._url(f"blobs/{digest}/assemble"), json={"parts": count}, timeout=ASSEMBLE_TIMEOUT
            )
            if response.status_code == 200:
                return True
            if response.status_code != 409:
                raise HubError(f"拼接上传的文件失败（{response.status_code}）：{_detail(response)}")
            have = self._received_parts(digest) or {}
        raise HubError("分块上传后 Hub 仍缺少分块，请重试")

    def _put_part(self, digest: str, index: int, data: bytes) -> None:
        """上传一个分块，网络中断时退避重试；其余错误（鉴权、校验失败）直接抛出。"""
        headers = {"Content-Type": "application/octet-stream", "X-Content-SHA256": hashlib.sha256(data).hexdigest()}
        for attempt in range(UPLOAD_PART_ATTEMPTS):
            try:
                self._call("PUT", f"blobs/{digest}/parts/{index}", data=data, timeout=PART_TIMEOUT, headers=headers)
                return
            except requests.RequestException:
                if attempt == UPLOAD_PART_ATTEMPTS - 1:
                    raise
                time.sleep(min(2.0**attempt, 10.0))


def _detail(response: requests.Response) -> str:
    try:
        return str(response.json().get("error") or response.text[:200])
    except ValueError:
        return response.text[:200]


class RemoteWorker(WorkerRunner):
    """独立节点。work_dir 下每个任务一个目录。"""

    def __init__(
        self,
        transport: HttpTransport,
        capabilities: set[str],
        work_dir: Path,
        name: str = "",
        lease_seconds: float = 60.0,
        poll_interval: float = 2.0,
        resources: dict[str, Any] | None = None,
        exec_lock: threading.Lock | None = None,
        on_task_start: Callable[[ClaimedTask], None] | None = None,
        on_task_end: Callable[[ClaimedTask, str, str], None] | None = None,
    ) -> None:
        super().__init__(
            transport,
            capabilities,
            worker_id="pending",
            name=name,
            kind="remote",
            lease_seconds=lease_seconds,
            poll_interval=poll_interval,
            resources=resources,
            exec_lock=exec_lock,
            on_task_start=on_task_start,
            on_task_end=on_task_end,
        )
        self.http = transport
        self.work_dir = work_dir
        self._before: dict[str, dict[str, str]] = {}
        self._active_job_id: str | None = None

    def register(self) -> None:
        super().register()
        self.worker_id = self.http.worker_id
        if self.http.hub_protocol != NODE_PROTOCOL:
            self._leave_quietly()
            raise ProtocolMismatch(mismatch_message(self.http.hub_protocol))

    def _leave_quietly(self) -> None:
        """版本不一致时立刻下线，别让 Hub 以为这个节点可用。"""
        try:
            self.http.leave(self.worker_id)
        except Exception:  # noqa: BLE001  下线通知失败时依靠 Hub 心跳超时
            pass

    def job_dir(self, task: ClaimedTask) -> Path:
        return self.work_dir / task.job_id

    def prepare(self, task: ClaimedTask, payload: dict[str, Any]) -> dict[str, Any]:
        root = self.job_dir(task)
        root.mkdir(parents=True, exist_ok=True)
        fetched: dict[str, str] = {}
        for relative in payload.get("input_files", sorted(set(job_refs(payload["inputs"])))):
            target = resolve_relative(root, relative)
            if Path(relative).parts[0] in LOCAL_ONLY_DIRS:
                continue
            if not self.http.download(task.id, relative, target):
                raise HubError(f"Hub 缺少输入文件：{relative}，请重新运行前置阶段")
            fetched[relative] = file_digest(target)
        # 只有真正从 Hub 取回的输入才算"没变化就不必回传"。任务目录里遗留的文件（例如上次失败后保留的视频）
        # 不是 Hub 给的输入，阶段结束时要当作输出上传，否则 Hub 永远收不到它
        self._before[task.id] = fetched
        local = from_job_refs(payload, root)
        local["options"]["out_dir"] = str(root)
        return local

    def finish(self, task: ClaimedTask, output: Any) -> Any:
        return output

    def execute(self, task: ClaimedTask) -> None:
        # 让 complete 携带上传的文件清单：包装 transport.complete
        root = self.job_dir(task)
        original = self.http.complete
        self._active_job_id = task.job_id

        committed = False

        def complete(task_id: str, worker_id: str, output: Any, warnings=None, model: str = "") -> str:
            nonlocal committed
            result = self._complete_with_retry(original, task_id, root, worker_id, output, warnings, model)
            committed = True
            return result

        self.transport.complete = complete  # type: ignore[method-assign]
        try:
            super().execute(task)
        finally:
            self.transport.complete = original  # type: ignore[method-assign]
            self._before.pop(task.id, None)
            # 阶段没有成功提交（失败、取消、停机、上传中断）时，下载好的视频是节点上唯一的副本：
            # 留着，重试才不必把几百 MB 重新下载一遍；超过保留期的由 prune_cache 回收
            self._cleanup_temp(root, keep=() if committed else RETRY_KEEP_DIRS)
            self._active_job_id = None

    def _complete_with_retry(
        self, complete: Callable[..., str], task_id: str, root: Path, worker_id: str, output: Any, warnings, model: str
    ) -> str:
        """上传本阶段的文件并提交；Hub 说文件尚未上传时重新上传再提交一次。

        另一个任务提交了相同内容时，Hub 发布后会立即删除对象库里的上传副本，晚到的提交就会遇到这种情况。
        """
        refs = to_job_refs(output, root)

        def report(name: str, done: int, total: int) -> None:
            # 上传发生在阶段做完之后，几百 MB 的视频要传几分钟：把进度告诉 Hub，界面上才不会像卡住了
            try:
                self.http.progress(
                    task_id,
                    worker_id,
                    "上传",
                    UPLOAD_PROGRESS_FRACTION,
                    f"上传到 Hub：{name}  {done / 1048576:.0f} / {total / 1048576:.0f} MB",
                    done / total if total else None,
                )
            except Exception:  # noqa: BLE001  进度丢失不影响上传
                pass

        files = self.upload_outputs(task_id, root, report)
        try:
            return complete(task_id, worker_id, refs, warnings, model, files=files)
        except HubError as exc:
            if "尚未上传" not in str(exc):
                raise
            return complete(task_id, worker_id, refs, warnings, model, files=self.upload_outputs(task_id, root, report))

    @staticmethod
    def _cleanup_temp(root: Path, keep: tuple[str, ...] = ()) -> None:
        """清理阶段临时工作文件（下载的输入与已回传的输出），保留 audio/ 等只在节点本地使用的目录与 keep 指定的目录。"""
        if not root.is_dir():
            return
        preserved = (*LOCAL_ONLY_DIRS, *keep)
        for entry in list(root.iterdir()):
            if entry.name in preserved:
                if entry.is_dir():
                    try:
                        entry.rmdir()  # 为空时顺带移除
                    except OSError:
                        pass
                continue
            try:
                if entry.is_dir():
                    shutil.rmtree(entry, ignore_errors=True)
                else:
                    entry.unlink(missing_ok=True)
            except OSError:
                pass
        try:
            root.rmdir()
        except OSError:
            pass

    def prune_cache(self, max_age_seconds: float | None = None, now: float | None = None) -> int:
        """清理工作目录中的空任务目录以及超过保留期的遗留工作目录。"""
        if not self.work_dir.is_dir():
            return 0
        if max_age_seconds is None:
            days = default_worker_cache_days()
            max_age_seconds = days * 86400.0 if days > 0 else 0.0
        current = time.time() if now is None else now
        removed = 0
        for entry in list(self.work_dir.iterdir()):
            if not entry.is_dir() or entry.name == self._active_job_id:
                continue
            files = [path for path in entry.rglob("*") if path.is_file()]
            if not files:
                shutil.rmtree(entry, ignore_errors=True)
                removed += 1
                continue
            if max_age_seconds <= 0:
                continue
            try:
                newest = max(path.stat().st_mtime for path in files)
            except OSError:
                continue
            if current - newest > max_age_seconds:
                shutil.rmtree(entry, ignore_errors=True)
                removed += 1
        return removed

    def on_maintenance(self) -> None:
        self.prune_cache()

    @staticmethod
    def _files(root: Path) -> dict[str, str]:
        return {
            path.relative_to(root).as_posix(): file_digest(path)
            for path in sorted(root.rglob("*"))
            if path.is_file()
            and not path.name.endswith((".part", ".lock"))
            and path.relative_to(root).parts[0] not in LOCAL_ONLY_DIRS
        }

    def upload_outputs(
        self, task_id: str, root: Path, report: Callable[[str, int, int], None] | None = None
    ) -> dict[str, str]:
        """上传本阶段新产生或修改的文件（不含 media、audio），返回 相对路径 → 摘要。

        report(文件名, 已上传字节, 总字节) 只在分块上传的大文件上被调用。
        """
        before = self._before.get(task_id, {})
        files: dict[str, str] = {}
        for relative, digest in self._files(root).items():
            if before.get(relative) == digest:
                continue
            name = Path(relative).name
            progress = (lambda done, total, name=name: report(name, done, total)) if report is not None else None
            self.http.upload(root / relative, digest, progress)
            files[relative] = digest
        return files


__all__ = [
    "SCHEME",
    "AuthError",
    "HttpTransport",
    "HubError",
    "ProtocolMismatch",
    "RemoteWorker",
    "mismatch_message",
]
