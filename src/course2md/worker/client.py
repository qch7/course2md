"""独立计算节点：通过 HTTP 连接 Hub。

- :class:`HttpTransport` 实现与 :class:`course2md.core.queue.TaskQueue` 相同的节点方法。
- :class:`RemoteWorker` 在本地工作目录（``<work_dir>/<job_id>``）执行阶段：执行前下载需要的 Hub 文件，
  执行后上传新产生的文件，Hub 再写回自己的任务目录。下载的视频由 Hub 保存，中间音频留在节点上。
"""

from __future__ import annotations

import hashlib
import os
import re
import shutil
import threading
import time
from collections.abc import Callable, Collection
from pathlib import Path
from typing import Any
from urllib.parse import urljoin

import requests

from ..config import default_worker_cache_days
from ..core.queue import NODE_PROTOCOL, ClaimedTask, LeaseLost
from ..stages.registry import STAGE_TYPES
from ..storage import file_digest
from ..util.chunked_upload import ChunkedUploadStalled, ChunkedUploadUnsupported, upload_in_chunks
from ..util.job_refs import LOCAL_ONLY_DIRS, SCHEME, from_job_refs, job_refs, resolve_relative, to_job_refs
from .runner import WorkerRunner

# 超过这个大小的文件分块上传。每块 32 MB，远低于常见反向代理对单个请求体的限制（Cloudflare 免费版 100 MB）
UPLOAD_CHUNK_BYTES = 32 * 1024 * 1024
UPLOAD_PART_ATTEMPTS = 3
# 提交结果遇到网络错误或 5xx 时的尝试次数。退避共约 30 秒，期间心跳线程照常续约；
# Hub 对同一份结果的重复提交按成功返回，所以响应丢失后重试是安全的
COMPLETE_ATTEMPTS = 6
DOWNLOAD_BLOCK_BYTES = 64 * 1024
DOWNLOAD_ATTEMPTS = 5  # 传输中断后的重试次数，每次用 Range 续传
DOWNLOAD_TIMEOUT = (15, 120)  # (连接, 读取)：读取按每次等待数据计，不是整个下载的时限
PART_TIMEOUT = 300
ASSEMBLE_TIMEOUT = 600  # Hub 拼接并校验整个文件，几百 MB 需要数秒到数十秒
# 节点上缓存到缓存期结束的目录：下载好的视频（含没下完的 .part，可续传）
CACHED_DIRS = ("media",)
SMALL_FILE_BYTES = 8 * 1024 * 1024  # 不超过这个大小的文件用内容摘要判断是否变化，更大的用大小加修改时间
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


class HubUnavailable(HubError):
    """Hub 或它前面的代理返回 5xx：通常是暂时的（重启、代理断流），可以稍后重试。"""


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
        if response.status_code >= 500:
            raise HubUnavailable(f"Hub 返回 {response.status_code}：{_detail(response)}")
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
        """从 Hub 取回任务目录里的文件。返回 False 表示 Hub 上没有这个文件。

        文件没变（摘要与本地一致）时 Hub 返回 304，不重复传输。大文件可能传到一半断开（读超时、代理断流）：
        没收完的内容保存在 ``.part``，重试时用 Range 只取剩下的，几百 MB 的视频不必从头再来。
        """
        target.parent.mkdir(parents=True, exist_ok=True)
        temp = target.with_name(f".{target.name}.part")
        for round_ in range(2):  # 第二轮：续传出来的文件与 Hub 上的摘要对不上（Hub 上的文件换过了），丢弃重来
            outcome = self._fetch_file(task_id, relative, target, temp)
            if isinstance(outcome, bool):
                return outcome
            expected, resumed = outcome
            if not expected or file_digest(temp) == expected:
                os.replace(temp, target)
                return True
            temp.unlink(missing_ok=True)
            if not resumed or round_ == 1:
                raise HubError(f"下载 {relative} 的内容摘要不符，请重试")
        raise HubError(f"下载 {relative} 失败")  # pragma: no cover  循环内必然返回或抛出

    def _fetch_file(self, task_id: str, relative: str, target: Path, temp: Path) -> bool | tuple[str | None, bool]:
        """把文件取到 temp：返回 (整个文件的摘要, 是否从已有分块续传)；304 / 404 直接返回 True / False。"""
        url = self._url(f"tasks/{task_id}/files")
        expected = etag = None
        resumed = False
        failures = 0
        while True:
            have = temp.stat().st_size if temp.is_file() else 0
            headers = {}
            if have:
                headers["Range"] = f"bytes={have}-"
                if etag:
                    headers["If-Range"] = etag
                resumed = True
            elif target.is_file():
                headers["If-None-Match"] = f'"{file_digest(target)}"'
            try:
                with self.session.get(
                    url, params={"rel": relative}, headers=headers, stream=True, timeout=DOWNLOAD_TIMEOUT
                ) as response:
                    status = response.status_code
                    if status in (304, 404):
                        return status == 304
                    if status == 416:  # 本地分块与 Hub 上的文件对不上（比文件还长）：丢掉重来
                        temp.unlink(missing_ok=True)
                        resumed = False
                        continue
                    if status >= 400:
                        raise HubError(f"下载 {relative} 失败：{_detail(response)}")
                    etag = response.headers.get("ETag") or etag
                    expected = response.headers.get("X-Content-SHA256") or expected
                    total = _total_size(response)
                    with temp.open("ab" if status == 206 else "wb") as handle:
                        # 块要小：连接中途断开时，正在读的那一块会整块丢失，1 MB 的块断流时什么都落不了盘
                        for block in response.iter_content(DOWNLOAD_BLOCK_BYTES):
                            handle.write(block)
                if total is not None and temp.stat().st_size < total:
                    raise requests.ConnectionError("连接提前关闭，内容不完整")
            except requests.RequestException as exc:
                failures += 1
                if failures >= DOWNLOAD_ATTEMPTS:
                    received = temp.stat().st_size / 1048576 if temp.is_file() else 0
                    raise HubError(
                        f"下载 {relative} 中断（重试 {failures} 次仍失败，已收到 {received:.0f} MB 并保留，重新运行会续传）：{exc}"
                    ) from exc
                time.sleep(min(2.0**failures, 15.0))
                continue
            return expected, resumed

    def remote_digest(self, task_id: str, relative: str) -> str | None:
        """Hub 任务目录里这个文件的内容摘要；Hub 没有这个文件或查不到时返回 None。

        只用来省掉重复上传：旧 Hub 没有这个接口（405）、Hub 出错或网络中断都返回 None，
        调用方照常上传，不让阶段因为一次可有可无的查询而失败。令牌失效与租约丢失照常抛出。
        """
        try:
            response = self.session.head(
                self._url(f"tasks/{task_id}/files"), params={"rel": relative}, timeout=self.timeout
            )
        except requests.RequestException:
            return None
        if response.status_code == 401:
            raise AuthError("节点令牌无效或已停用，请在 Hub 的计算服务页重新生成")
        if response.status_code == 409:
            raise LeaseLost("任务不属于该节点或租约已失效")  # HEAD 没有响应体，读不到 Hub 的说明
        if response.status_code != 200:
            return None
        return response.headers.get("X-Content-SHA256") or None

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
        try:
            upload_in_chunks(
                path,
                size,
                UPLOAD_CHUNK_BYTES,
                fetch_parts=lambda: self._received_parts(digest),
                put_part=lambda index, data: self._put_part(digest, index, data),
                assemble=lambda count: True if self._assemble_blob(digest, count) else None,
                progress=progress,
            )
        except ChunkedUploadUnsupported:
            return False
        except ChunkedUploadStalled as exc:
            raise HubError(str(exc)) from exc
        return True

    def _assemble_blob(self, digest: str, count: int) -> bool:
        """请求 Hub 拼接已上传的分块。返回 False 表示 Hub 提示分块不全，调用方会补传后再试一轮。"""
        response = self.session.post(
            self._url(f"blobs/{digest}/assemble"), json={"parts": count}, timeout=ASSEMBLE_TIMEOUT
        )
        if response.status_code == 200:
            return True
        if response.status_code == 409:
            return False
        raise HubError(f"拼接上传的文件失败（{response.status_code}）：{_detail(response)}")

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


def _total_size(response: requests.Response) -> int | None:
    """响应对应的整个文件的字节数：206 看 Content-Range，200 看 Content-Length；Hub 没给时返回 None。"""
    if response.status_code == 206:
        match = re.fullmatch(r"bytes (\d+)-(\d+)/(\d+)", response.headers.get("Content-Range", ""))
        return int(match[3]) if match else None
    length = response.headers.get("Content-Length", "")
    return int(length) if length.isdecimal() else None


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
        # 阶段开始时任务目录里各文件的指纹，以及其中真正从 Hub 取回的输入
        self._before: dict[str, dict[str, str]] = {}
        self._fetched: dict[str, set[str]] = {}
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
        fetched: set[str] = set()
        for relative in payload.get("input_files", sorted(set(job_refs(payload["inputs"])))):
            target = resolve_relative(root, relative)
            if Path(relative).parts[0] in LOCAL_ONLY_DIRS:
                continue
            if not self.http.download(task.id, relative, target):
                raise HubError(f"Hub 缺少输入文件：{relative}，请重新运行前置阶段")
            fetched.add(relative)
        # 记下阶段开始时目录里已有的文件：结束时没变化的不必回传。视频会在节点上缓存到缓存期结束，
        # 之后的阶段看到它还在，不能每次都当作新文件再传一遍几百 MB
        self._before[task.id] = self._files(root)
        self._fetched[task.id] = fetched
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
        declared = STAGE_TYPES.get(task.stage)
        backfill = declared is not None and declared.produces_media

        def complete(task_id: str, worker_id: str, output: Any, warnings=None, model: str = "") -> str:
            return self._complete_with_retry(original, task_id, root, worker_id, output, warnings, model, backfill)

        self.transport.complete = complete  # type: ignore[method-assign]
        try:
            super().execute(task)
        finally:
            self.transport.complete = original  # type: ignore[method-assign]
            self._before.pop(task.id, None)
            self._fetched.pop(task.id, None)
            # 视频在节点上缓存到缓存期结束：失败后重试、同一节点接着做转写或抽帧都不必再传几百 MB。
            # 整理完成后若选了清理节点视频，Hub 会派 node_cleanup 任务来删；其余由 prune_cache 回收
            self._cleanup_temp(root, keep=CACHED_DIRS)
            self._active_job_id = None

    def _complete_with_retry(
        self,
        complete: Callable[..., str],
        task_id: str,
        root: Path,
        worker_id: str,
        output: Any,
        warnings,
        model: str,
        backfill: bool = False,
    ) -> str:
        """上传本阶段的文件并提交。

        - Hub 说文件尚未上传时重新上传再提交一次：另一个任务提交了相同内容时，Hub 发布后会立即删除
          对象库里的上传副本，晚到的提交就会遇到这种情况；
        - 网络错误或 5xx 时退避重试，阶段已经做完，不能因为一次抖动就判为失败。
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

        referenced = set(job_refs(refs))
        files = self.upload_outputs(task_id, root, report, referenced, backfill)
        reuploaded, failures = False, 0
        while True:
            try:
                return complete(task_id, worker_id, refs, warnings, model, files=files)
            except (requests.RequestException, HubUnavailable):
                failures += 1
                if failures >= COMPLETE_ATTEMPTS:
                    raise
                time.sleep(min(2.0 ** (failures - 1), 16.0))
            except HubError as exc:
                if reuploaded or "尚未上传" not in str(exc):
                    raise
                reuploaded = True
                files = self.upload_outputs(task_id, root, report, referenced, backfill)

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
    def _fingerprint(path: Path) -> str:
        """判断文件有没有变的指纹。小文件用内容摘要：内容变了但大小与修改时间都没变的情况（同一时间戳内被重写）
        必须识别出来；大文件（视频）用大小加修改时间，免得每个阶段都把几百 MB 哈希两遍。"""
        stat = path.stat()
        if stat.st_size <= SMALL_FILE_BYTES:
            return file_digest(path)
        return f"stat:{stat.st_size}:{stat.st_mtime_ns}"

    def _files(self, root: Path) -> dict[str, str]:
        """任务目录里各文件的指纹，不含临时文件与只留在节点本地的目录。"""
        return {
            path.relative_to(root).as_posix(): self._fingerprint(path)
            for path in sorted(root.rglob("*"))
            if path.is_file()
            and not path.name.endswith((".part", ".lock"))
            and path.relative_to(root).parts[0] not in LOCAL_ONLY_DIRS
        }

    def upload_outputs(
        self,
        task_id: str,
        root: Path,
        report: Callable[[str, int, int], None] | None = None,
        referenced: Collection[str] = (),
        backfill: bool = False,
    ) -> dict[str, str]:
        """上传本阶段新产生或修改的文件（不含 audio），返回 相对路径 → 摘要。

        阶段开始时就在目录里、而且没变的文件不传。例外（仅 ``backfill``，即产生视频的下载阶段）：
        输出引用了、但不是从 Hub 取回的文件（重新运行下载阶段时已缓存在节点上的视频）仍要补传，
        否则 Hub 永远收不到它。其它阶段的输出里也带着视频路径（转写结果引用视频），但它们不产生视频，
        不补传：Hub 上的视频若被「整理后删除视频」清理过，重跑校对不该把它又传回去。
        大文件上传前先问 Hub 是否已有同一份内容，有就跳过。
        report(文件名, 已上传字节, 总字节) 只在分块上传的大文件上被调用。
        """
        before = self._before.get(task_id, {})
        fetched = self._fetched.get(task_id, set())
        files: dict[str, str] = {}
        for relative, fingerprint in self._files(root).items():
            unchanged = before.get(relative) == fingerprint
            if unchanged and not (backfill and relative in referenced and relative not in fetched):
                continue
            path = root / relative
            digest = file_digest(path)
            if self._hub_has(task_id, relative, path, digest):
                continue
            name = Path(relative).name
            progress = (lambda done, total, name=name: report(name, done, total)) if report is not None else None
            self.http.upload(path, digest, progress)
            files[relative] = digest
        return files

    def _hub_has(self, task_id: str, relative: str, path: Path, digest: str) -> bool:
        """Hub 任务目录里是否已有同一份内容。只问大文件：几百张关键帧逐个多一次请求反而更慢，
        小文件靠对象库按摘要去重已经足够。"""
        return path.stat().st_size > SMALL_FILE_BYTES and self.http.remote_digest(task_id, relative) == digest


__all__ = [
    "SCHEME",
    "AuthError",
    "HttpTransport",
    "HubError",
    "HubUnavailable",
    "ProtocolMismatch",
    "RemoteWorker",
    "mismatch_message",
]
