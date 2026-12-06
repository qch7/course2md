"""节点执行循环：领取任务 → 续约 → 执行阶段 → 上传输出。

内置 Worker 直接操作 Hub 的任务队列（:class:`course2md.core.queue.TaskQueue`），
独立节点通过 HTTP 访问（:mod:`.client`）；两者满足同一组方法（:class:`Transport`）。
"""

from __future__ import annotations

import platform
import threading
import time
import traceback
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Protocol

from .. import __version__
from ..core.queue import PROTOCOL_CAPABILITY, ClaimedTask, LeaseLost
from ..stages.base import Cancelled, StageContext
from ..stages.codec import decode, encode, options_from_dict
from ..stages.dispatch import output_model
from ..stages.registry import create_stage


class Transport(Protocol):
    def register_worker(
        self, worker_id: str, name: str, capabilities: list[str] | set[str], kind: str = ..., version: str = ...
    ) -> None: ...
    def touch_worker(self, worker_id: str) -> None: ...
    def leave(self, worker_id: str) -> None: ...
    def claim(
        self, worker_id: str, capabilities: set[str] | list[str], lease_seconds: float = ...
    ) -> ClaimedTask | None: ...
    def renew(self, task_id: str, worker_id: str, lease_seconds: float = ...) -> bool: ...
    def release(self, task_id: str, worker_id: str) -> None: ...
    def progress(
        self, task_id: str, worker_id: str, stage: str, fraction: float, message: str, sub: float | None = ...
    ) -> None: ...
    def add_event(self, task_id: str, event: dict[str, Any]) -> None: ...
    def complete(
        self, task_id: str, worker_id: str, output: Any, warnings: list[str] | None = ..., model: str = ...
    ) -> str: ...
    def fail(
        self,
        task_id: str,
        worker_id: str,
        error: str,
        error_type: str = ...,
        cancelled: bool = ...,
        warnings: list[str] | None = ...,
    ) -> None: ...


@dataclass
class _TaskRun:
    """一次任务执行中执行线程与心跳线程共享的状态。"""

    cancel: threading.Event = field(default_factory=threading.Event)
    lost: threading.Event = field(default_factory=threading.Event)
    done: threading.Event = field(default_factory=threading.Event)
    warnings: list[str] = field(default_factory=list)
    outcome: str = "completed"
    error_text: str = ""


# 空闲维护（清理节点上过期的缓存视频等）的间隔；外部 Hub 连接的领取循环（worker/link.py）也按它触发
MAINTENANCE_INTERVAL = 3600.0


class WorkerRunner:
    """kind：builtin 或 remote。prepare / finish 是执行前后的钩子（远程节点用来下载输入、上传文件）。"""

    def __init__(
        self,
        transport: Transport,
        capabilities: set[str],
        worker_id: str | None = None,
        name: str = "",
        kind: str = "builtin",
        lease_seconds: float = 60.0,
        poll_interval: float = 1.0,
        progress_interval: float = 0.25,
        resources: dict[str, Any] | None = None,
        exec_lock: threading.Lock | None = None,
        on_task_start: Callable[[ClaimedTask], None] | None = None,
        on_task_end: Callable[[ClaimedTask, str, str], None] | None = None,
    ) -> None:
        self.transport = transport
        # 协议版本是节点自带的属性，不由调用方（本机节点配置、命令行）勾选
        self.capabilities = {*capabilities, PROTOCOL_CAPABILITY}
        self.worker_id = worker_id or f"{kind}-{uuid.uuid4().hex[:12]}"
        self.name = name or platform.node() or self.worker_id
        self.kind = kind
        self.lease_seconds = lease_seconds
        self.poll_interval = poll_interval
        self.progress_interval = progress_interval
        # 允许同机多个节点连接共享已加载的模型资源与执行互斥锁，避免重复占显存
        self.resources: dict[str, Any] = resources if resources is not None else {}
        self._exec_lock = exec_lock
        # run_once 在领取前已拿到执行锁、并交给本次执行沿用时为 True；只由本节点自己的线程读写
        self._lock_from_claim = False
        self._on_task_start = on_task_start
        self._on_task_end = on_task_end
        self.current: str | None = None
        self._current_cancel: threading.Event | None = None
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    # ------------------------------------------------------------ 生命周期
    def register(self) -> None:
        self.transport.register_worker(
            self.worker_id, self.name, sorted(self.capabilities), kind=self.kind, version=__version__
        )

    def start(self) -> WorkerRunner:
        self.register()
        self._thread = threading.Thread(target=self.run_forever, name=f"worker-{self.worker_id}", daemon=True)
        self._thread.start()
        return self

    def interrupt(self) -> None:
        """让主循环停下并取消正在执行的阶段，不等待、不下线；停机时由调用方自己 join 与下线。"""
        self._stop.set()
        cancel = self._current_cancel
        if cancel is not None:
            cancel.set()

    def stop(self, timeout: float = 15) -> None:
        self.interrupt()
        if self._thread is not None:
            self._thread.join(timeout=timeout)
        try:
            self.transport.leave(self.worker_id)
        except Exception:  # noqa: BLE001  离线标记失败时依靠心跳超时
            pass

    def on_maintenance(self) -> None:
        """低频空闲维护钩子（默认每小时触发一次），子类可覆盖以清理本地过期缓存。"""

    def run_forever(self) -> None:
        last_touch = 0.0
        last_maintenance = 0.0
        while not self._stop.is_set():
            try:
                now = time.monotonic()
                if now - last_touch > 20:
                    self.transport.touch_worker(self.worker_id)
                    last_touch = now
                if now - last_maintenance > MAINTENANCE_INTERVAL:
                    self.on_maintenance()
                    last_maintenance = now
                if self.run_once():
                    continue
            except Exception as exc:  # noqa: BLE001  网络或数据库暂时不可用时稍后重试
                print(f"[worker] {exc}")
            self._stop.wait(self.poll_interval)

    def run_once(self) -> bool:
        """领取并执行一个任务。

        同机的多个节点连接共用执行锁：先非阻塞地拿到锁再领取，并一直持有到阶段执行完。
        先看锁、后领取不是原子的，几个连接会同时领到任务，后领到的带着租约空等，
        这些任务本可以被别处空闲的节点领走。
        """
        lock = self._exec_lock
        if lock is not None and not lock.acquire(blocking=False):
            return False
        self._lock_from_claim = lock is not None
        try:
            task = self.transport.claim(self.worker_id, self.capabilities, self.lease_seconds)
            if task is None:
                return False
            self.execute(task)
            return True
        finally:
            if self._lock_from_claim and lock is not None:  # 没走到阶段执行（未领到、准备输入失败）
                lock.release()
            self._lock_from_claim = False

    # ------------------------------------------------------------ 执行
    def prepare(self, task: ClaimedTask, payload: dict[str, Any]) -> dict[str, Any]:
        return payload

    def finish(self, task: ClaimedTask, output: Any) -> Any:
        return output

    def execute(self, task: ClaimedTask) -> None:
        self.current = task.id
        if self._on_task_start is not None:
            self._on_task_start(task)
        run = _TaskRun()
        self._current_cancel = run.cancel
        if self._stop.is_set():
            run.cancel.set()
        beat = threading.Thread(target=self._heartbeat, args=(task, run), daemon=True)
        beat.start()
        try:
            self._run_stage(task, run)
        except Cancelled as exc:
            self._on_cancelled(task, run, str(exc))
        except LeaseLost:
            run.outcome = "released"
            run.done.set()
        except Exception as exc:  # noqa: BLE001  失败原因交给 Hub 展示
            if run.cancel.is_set() and not run.lost.is_set():
                # Agent、读图等代码取消时抛的是各自的业务错误（如 AgentError("任务已取消")），
                # 按取消处理，否则用户取消的整理在 Hub 上记成失败
                self._on_cancelled(task, run, str(exc) or "已取消")
            else:
                self._on_failed(task, run, exc)
        finally:
            run.done.set()
            beat.join(timeout=5)
            self.current = None
            self._current_cancel = None
            if self._on_task_end is not None:
                self._on_task_end(task, run.outcome, run.error_text)

    def _heartbeat(self, task: ClaimedTask, run: _TaskRun) -> None:
        """后台续约租约；Hub 要求取消或租约丢失时通知执行线程。"""
        while not run.done.wait(max(1.0, self.lease_seconds / 3)):
            try:
                if self.transport.renew(task.id, self.worker_id, self.lease_seconds):
                    run.cancel.set()
                self.transport.touch_worker(self.worker_id)
            except LeaseLost:
                run.lost.set()
                run.cancel.set()
                return
            except Exception as exc:  # noqa: BLE001  暂时失败，下次再续
                print(f"[worker] 续约失败：{exc}")

    def _make_reporters(
        self, task: ClaimedTask
    ) -> tuple[Callable[[str, float, str, float | None], None], Callable[[dict[str, Any]], None]]:
        """构造进度上报（同一阶段按间隔限流）与事件转发回调。"""
        last: dict[str, Any] = {"time": 0.0, "stage": ""}

        def report(stage: str, fraction: float, message: str, sub: float | None = None) -> None:
            now = time.monotonic()
            if stage == last["stage"] and now - last["time"] < self.progress_interval:
                return
            last.update(time=now, stage=stage)
            try:
                self.transport.progress(task.id, self.worker_id, stage, fraction, message, sub)
            except Exception:  # noqa: BLE001  进度丢失不影响执行
                pass

        def emit(event: dict[str, Any]) -> None:
            try:
                self.transport.add_event(task.id, event)
            except Exception:  # noqa: BLE001
                pass

        return report, emit

    def _run_stage(self, task: ClaimedTask, run: _TaskRun) -> None:
        """准备输入、持互斥锁执行阶段、上传输出；租约已丢失时不再回报。"""
        report, emit = self._make_reporters(task)
        payload = self.prepare(task, task.payload)
        options = options_from_dict(payload["options"])
        ctx = StageContext(options=options, progress=report, cancel=run.cancel, on_output=emit, warnings=run.warnings)
        lock = self._exec_lock
        acquired, self._lock_from_claim = self._lock_from_claim, False
        try:
            if lock is not None:
                while not acquired:
                    ctx.check()
                    acquired = lock.acquire(timeout=0.2)
            stage = create_stage(task.stage, **self.resources)
            ctx.check()
            output = stage.run(ctx, decode(payload["inputs"]))
            self.resources.update(stage.resources())
        finally:
            if acquired and lock is not None:
                lock.release()
        output = self.finish(task, output)
        ctx.check()
        if not run.lost.is_set():
            self.submit(task, encode(output), run.warnings, output_model(task.stage, options))
        else:
            run.outcome = "released"

    def submit(self, task: ClaimedTask, output: Any, warnings: list[str], model: str) -> None:
        """把编码后的阶段输出交给 Hub。远程节点覆盖它，先上传本阶段写出的文件再提交。"""
        self.transport.complete(task.id, self.worker_id, output, warnings, model=model)

    def _on_cancelled(self, task: ClaimedTask, run: _TaskRun, message: str) -> None:
        """停机导致的取消交还任务，用户取消则回报为已取消。"""
        run.outcome = "released" if self._stop.is_set() else "cancelled"
        run.error_text = message
        if not run.lost.is_set():
            if self._stop.is_set():
                self.transport.release(task.id, self.worker_id)
            else:
                self.transport.fail(
                    task.id, self.worker_id, message, "Cancelled", cancelled=True, warnings=run.warnings
                )

    def _on_failed(self, task: ClaimedTask, run: _TaskRun, exc: Exception) -> None:
        """停机时交还任务，否则把失败原因回报给 Hub。"""
        run.outcome = "released" if self._stop.is_set() else "failed"
        run.error_text = str(exc) or type(exc).__name__
        traceback.print_exc()
        if not run.lost.is_set():
            try:
                if self._stop.is_set():
                    self.transport.release(task.id, self.worker_id)
                else:
                    self.transport.fail(
                        task.id,
                        self.worker_id,
                        run.error_text,
                        type(exc).__name__,
                        warnings=run.warnings,
                    )
            except LeaseLost:
                pass
