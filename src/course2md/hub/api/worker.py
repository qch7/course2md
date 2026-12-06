"""计算节点接口：/api/v1/worker/*，使用节点令牌（Authorization: Bearer）鉴权。

节点主动连接 Hub：注册能力、领取任务、续约、回报进度、上传产物文件、提交结果。
路径在 Hub 任务目录与 ``job://`` 之间转换（见 :mod:`course2md.util.job_refs`）。
"""

from __future__ import annotations

import tempfile
import threading
import time
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, Header, HTTPException, Request, Response
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from ...core.queue import NODE_PROTOCOL, ClaimedTask, LeaseLost
from ...stages.artifacts import output_paths
from ...stages.registry import STAGE_TYPES
from ...storage import canonical_json, digest_bytes, file_digest
from ...util.job_refs import LOCAL_ONLY_DIRS, from_job_refs, job_refs, resolve_relative, strings, to_job_refs
from .chunked import assemble_object, list_parts_payload, receive_part, require_chunk_store

router = APIRouter(prefix="/worker", tags=["计算节点"])
MAX_BLOB_BYTES = 2 * 1024 * 1024 * 1024
# 单个分块的上限。节点每块只传 32 MB 左右，远低于 Cloudflare 等代理对单个请求体的限制（免费版 100 MB）
MAX_PART_BYTES = 64 * 1024 * 1024
MAX_PARTS = MAX_BLOB_BYTES // (1024 * 1024)


# 已算过的文件摘要：{(路径, 大小, 修改时间): 摘要}。几百 MB 的视频每次响应前都整体哈希一遍，
# 磁盘慢时节点还没收到第一个字节就超时了；文件没变（大小与修改时间相同）就不必重算。
_DIGESTS: dict[tuple[str, int, int], str] = {}
_DIGESTS_LIMIT = 512
_DIGESTS_LOCK = threading.Lock()


def _digest_key(path: Path) -> tuple[str, int, int]:
    stat = path.stat()
    return str(path.resolve()), stat.st_size, stat.st_mtime_ns


def remember_digest(path: Path, digest: str) -> None:
    """已知的摘要（例如刚发布的上传文件，摘要在上传时就校验过）直接登记，首次下载不用再哈希。"""
    try:
        key = _digest_key(path)
    except OSError:
        return
    with _DIGESTS_LOCK:
        if len(_DIGESTS) >= _DIGESTS_LIMIT:
            _DIGESTS.clear()
        _DIGESTS[key] = digest


def cached_digest(path: Path) -> str:
    key = _digest_key(path)
    with _DIGESTS_LOCK:
        known = _DIGESTS.get(key)
    if known is not None:
        return known
    digest = file_digest(path)
    remember_digest(path, digest)
    return digest


class Unauthorized(HTTPException):
    def __init__(self) -> None:
        super().__init__(status_code=401, detail="节点令牌无效或已停用")


def _queue(request: Request):
    queue = getattr(request.app.state.manager, "queue", None)
    if queue is None:
        raise HTTPException(status_code=503, detail="Hub 未启用任务队列")
    return queue


def current_worker(request: Request, authorization: str = Header("")) -> dict[str, Any]:
    scheme, _, token = authorization.partition(" ")
    if scheme.lower() != "bearer":
        raise Unauthorized()
    worker = _queue(request).authenticate_worker(token.strip())
    if worker is None:
        raise Unauthorized()
    return worker


def _owned_task(request: Request, worker: dict[str, Any], task_id: str) -> dict[str, Any]:
    task = _queue(request).get(task_id)
    if (
        task is None
        or task["worker_id"] != worker["id"]
        or task["status"] != "leased"
        or (task["lease_until"] or 0) < time.time()
    ):
        raise HTTPException(status_code=409, detail="任务不属于该节点或租约已失效")
    return task


def _task_payload(request: Request, task_id: str) -> dict[str, Any]:
    with _queue(request).db.session() as session:
        from ...core.models import TaskRow

        row = session.get(TaskRow, task_id)
        return dict(row.payload)


def _job_root(request: Request, task_id: str) -> Path:
    return Path(_task_payload(request, task_id)["options"]["out_dir"])


def _decode_output(output: Any, payload: dict[str, Any]) -> Any:
    """把节点回传的 ``job://`` 换回 Hub 路径，并拒绝指向任务目录之外的路径。

    Hub 之后会读取、发布甚至删除产物里的文件（笔记版本、视频清理），节点能写进去的任意路径
    就等于能读写 Hub 上的任意文件。唯一的例外是 Hub 在阶段输入里交给节点的原路径（例如本地视频）：
    阶段把输入产物原样带回来是正常的。只认输入、不认选项，用户自己填的来源字符串不能借此放行。
    """
    root = Path(payload["options"]["out_dir"])
    try:
        decoded = from_job_refs(output, root)
        paths = output_paths(decoded)
    except (KeyError, TypeError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=f"输出产物格式无效：{exc}") from None
    given = set(strings(payload.get("inputs")))
    base = root.resolve()
    for path in paths:
        if str(path) not in given and not path.resolve().is_relative_to(base):
            raise HTTPException(status_code=400, detail=f"输出产物引用了任务目录之外的路径：{path}")
    return decoded


class RegisterBody(BaseModel):
    name: str = ""
    capabilities: list[str] = Field(default_factory=list)
    version: str = ""


class ClaimBody(BaseModel):
    capabilities: list[str] = Field(default_factory=list)
    lease_seconds: float = Field(60.0, ge=5, le=3600)


class RenewBody(BaseModel):
    lease_seconds: float = Field(60.0, ge=5, le=3600)


class ProgressBody(BaseModel):
    stage: str = ""
    fraction: float = 0.0
    message: str = ""
    sub: float | None = None


class CompleteBody(BaseModel):
    output: Any = None
    warnings: list[str] = Field(default_factory=list)
    model: str = ""
    files: dict[str, str] = Field(default_factory=dict, description="任务目录内相对路径 → 内容摘要")


class FailBody(BaseModel):
    error: str = ""
    error_type: str = ""
    cancelled: bool = False
    warnings: list[str] = Field(default_factory=list)


@router.post("/register", summary="注册或更新节点能力")
def register(body: RegisterBody, request: Request, worker=Depends(current_worker)) -> dict[str, Any]:
    _queue(request).register_worker(
        worker["id"], body.name or worker["name"], body.capabilities, kind="remote", version=body.version
    )
    return {"worker_id": worker["id"], "protocol": NODE_PROTOCOL}


@router.post("/heartbeat", summary="节点在线心跳")
def heartbeat(request: Request, worker=Depends(current_worker)) -> dict[str, Any]:
    _queue(request).touch_worker(worker["id"])
    return {"ok": True}


@router.post("/leave", summary="节点正常退出")
def leave(request: Request, worker=Depends(current_worker)) -> dict[str, Any]:
    _queue(request).leave(worker["id"])
    return {"ok": True}


@router.post("/claim", summary="领取一个能力满足的任务；没有任务时 task 为 null")
def claim(body: ClaimBody, request: Request, worker=Depends(current_worker)) -> dict[str, Any]:
    queue = _queue(request)
    queue.touch_worker(worker["id"])
    task = queue.claim(worker["id"], set(body.capabilities), body.lease_seconds)
    if task is None:
        return {"task": None}
    try:
        return {"task": _claimed_payload(task)}
    except BaseException:
        # 领取已提交但响应没发出去：立即归还，而不是让任务被占着直到租约过期（最长一小时）
        queue.release(task.id, worker["id"])
        raise


def _claimed_payload(task: ClaimedTask) -> dict[str, Any]:
    """交给节点的任务：路径换成 job://，并列出节点需要从 Hub 取回的输入文件。"""
    root = Path(task.payload["options"]["out_dir"])
    payload = to_job_refs(task.payload, root)
    input_files: list[str] = []
    stage = STAGE_TYPES.get(task.stage)
    skipped = LOCAL_ONLY_DIRS if stage is not None and stage.needs_media else (*LOCAL_ONLY_DIRS, "media")
    for relative in set(job_refs(payload["inputs"])):
        target = resolve_relative(root, relative)
        candidates = target.rglob("*") if target.is_dir() else [target]
        for path in candidates:
            if (
                path.is_file()
                and path.resolve().is_relative_to(root.resolve())
                and path.relative_to(root).parts[0] not in skipped
                and not path.name.endswith((".part", ".lock"))
            ):
                input_files.append(path.relative_to(root).as_posix())
    payload["input_files"] = sorted(set(input_files))
    return {
        "id": task.id,
        "job_id": task.job_id,
        "stage": task.stage,
        "attempts": task.attempts,
        "lease_until": task.lease_until,
        "payload": payload,
    }


@router.post("/tasks/{task_id}/renew", summary="续约；返回是否已请求取消")
def renew(task_id: str, body: RenewBody, request: Request, worker=Depends(current_worker)) -> dict[str, Any]:
    try:
        return {"cancel": _queue(request).renew(task_id, worker["id"], body.lease_seconds)}
    except LeaseLost as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from None


@router.post("/tasks/{task_id}/progress", summary="回报进度")
def progress(task_id: str, body: ProgressBody, request: Request, worker=Depends(current_worker)) -> dict[str, Any]:
    _queue(request).progress(task_id, worker["id"], body.stage, body.fraction, body.message, body.sub)
    return {"ok": True}


@router.post("/tasks/{task_id}/release", summary="节点停机时归还任务，供重启后接续")
def release(task_id: str, request: Request, worker=Depends(current_worker)) -> dict[str, Any]:
    _owned_task(request, worker, task_id)
    _queue(request).release(task_id, worker["id"])
    return {"ok": True}


@router.post("/tasks/{task_id}/events", summary="回报运行输出")
def events(task_id: str, body: dict[str, Any], request: Request, worker=Depends(current_worker)) -> dict[str, Any]:
    _owned_task(request, worker, task_id)
    _queue(request).add_event(task_id, body)
    return {"ok": True}


def _task_file(request: Request, worker: dict[str, Any], task_id: str, rel: str) -> Path:
    """该节点正在执行的任务目录里的一个文件；路径跳出任务目录时 400，不存在时 404。"""
    _owned_task(request, worker, task_id)
    root = _job_root(request, task_id)
    try:
        target = resolve_relative(root, rel).resolve()
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None
    if not target.is_relative_to(root.resolve()) or not target.is_file():
        raise HTTPException(status_code=404, detail="文件不存在")
    return target


@router.head("/tasks/{task_id}/files", summary="查询任务目录中文件的内容摘要，不传输内容")
def task_file_digest(task_id: str, rel: str, request: Request, worker=Depends(current_worker)) -> Response:
    # 节点上传大文件前先问一句：Hub 已有同一份内容（例如节点缓存着的视频）就不必再传几百 MB。
    # 用 GET + If-None-Match 不行：内容不同时会把整个文件发回来
    digest = cached_digest(_task_file(request, worker, task_id, rel))
    return Response(status_code=200, headers={"ETag": f'"{digest}"', "X-Content-SHA256": digest})


@router.get("/tasks/{task_id}/files", summary="下载任务目录中的输入文件", response_class=FileResponse)
def task_file(task_id: str, rel: str, request: Request, worker=Depends(current_worker)) -> Response:
    target = _task_file(request, worker, task_id, rel)
    digest = cached_digest(target)
    headers = {"ETag": f'"{digest}"', "X-Content-SHA256": digest}
    if request.headers.get("if-none-match") == headers["ETag"]:
        return Response(status_code=304, headers=headers)
    # FileResponse 支持 Range / If-Range：节点中途断开后只续传没收到的部分
    return FileResponse(target, media_type="application/octet-stream", headers=headers)


@router.head("/blobs/{digest}", summary="检查产物文件是否已上传")
def blob_exists(digest: str, request: Request, worker=Depends(current_worker)) -> Response:
    store = _queue(request).store
    try:
        exists = store.exists(digest)
        if exists and hasattr(store, "touch"):
            store.touch(digest)
    except ValueError:
        exists = False
    return Response(status_code=200 if exists else 404)


@router.put("/blobs/{digest}", summary="上传产物文件（按内容摘要校验）")
async def upload_blob(digest: str, request: Request, worker=Depends(current_worker)) -> dict[str, Any]:
    store = _queue(request).store
    received = 0
    with tempfile.SpooledTemporaryFile(max_size=8 * 1024 * 1024) as buffer:
        async for chunk in request.stream():
            received += len(chunk)
            if received > MAX_BLOB_BYTES:
                raise HTTPException(status_code=413, detail="文件过大")
            buffer.write(chunk)
        buffer.seek(0)
        actual = store.put_stream(buffer)
    if actual != digest:
        raise HTTPException(status_code=400, detail="文件内容与摘要不符")
    return {"digest": actual}


class AssembleBody(BaseModel):
    parts: int = Field(..., ge=1, le=MAX_PARTS)


@router.get("/blobs/{digest}/parts", summary="已收到的分块，用于断点续传")
def blob_parts(digest: str, request: Request, worker=Depends(current_worker)) -> dict[str, Any]:
    store = require_chunk_store(_queue(request).store)
    return list_parts_payload(store, digest)


@router.put("/blobs/{digest}/parts/{index}", summary="上传一个分块（可带 X-Content-SHA256 校验）")
async def upload_part(
    digest: str,
    index: int,
    request: Request,
    worker=Depends(current_worker),
    x_content_sha256: str | None = Header(None),
) -> dict[str, Any]:
    store = require_chunk_store(_queue(request).store)
    size = await receive_part(
        store, digest, index, request, x_content_sha256, max_index=MAX_PARTS, max_part_bytes=MAX_PART_BYTES
    )
    return {"index": index, "size": size}


@router.post("/blobs/{digest}/assemble", summary="把已上传的分块拼成完整文件并校验摘要")
def assemble_blob(digest: str, body: AssembleBody, request: Request, worker=Depends(current_worker)) -> dict[str, Any]:
    store = require_chunk_store(_queue(request).store)
    actual = assemble_object(store, digest, body.parts, max_total_bytes=MAX_BLOB_BYTES)
    return {"digest": actual}


@router.post("/tasks/{task_id}/complete", summary="提交输出产物；files 中的文件写回 Hub 任务目录")
def complete(task_id: str, body: CompleteBody, request: Request, worker=Depends(current_worker)) -> dict[str, Any]:
    queue = _queue(request)
    task = queue.get(task_id)
    if task is None or task["worker_id"] != worker["id"]:
        raise HTTPException(status_code=409, detail="任务不属于该节点或租约已失效")
    payload = _task_payload(request, task_id)
    root = Path(payload["options"]["out_dir"])
    output = _decode_output(body.output, payload)
    if task["status"] == "done" and task["result"] == digest_bytes(canonical_json(output)):
        # 上次提交已在 Hub 生效、只是响应在路上丢了（代理 502、连接重置）：节点重试时按成功返回，
        # 否则几小时的转写会因为一次网络抖动被判为失败
        return {"result": task["result"]}
    _owned_task(request, worker, task_id)
    targets = {}
    for relative, digest in body.files.items():
        try:
            target = resolve_relative(root, relative)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from None
        if not queue.store.exists(digest):
            raise HTTPException(status_code=400, detail=f"文件 {relative} 尚未上传")
        targets[target] = digest
    root.parent.mkdir(parents=True, exist_ok=True)
    # 大文件先写到课程目录之外，期间仍可续约；拿到任务行锁后只做快速改名。
    with tempfile.TemporaryDirectory(prefix=".course2md-publish-", dir=root.parent) as directory:
        staged = {}
        for index, (target, digest) in enumerate(targets.items()):
            try:
                staged[target] = queue.store.copy_to(digest, Path(directory) / str(index))
            except (KeyError, FileNotFoundError):  # 检查之后恰好被另一个任务发布并删除了同一份内容
                raise HTTPException(status_code=400, detail=f"文件 {target.name} 尚未上传") from None

        sizes = {digest: path.stat().st_size for path, digest in zip(staged.values(), targets.values(), strict=True)}
        publication = _Publication(staged, Path(directory))
        try:
            digest = queue.complete(
                task_id, worker["id"], output, body.warnings, body.model, publish=publication.publish
            )
        except LeaseLost as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from None
        except BaseException:
            publication.undo()  # 发布之后提交失败：数据库已回滚，任务目录也恢复原样
            raise
    for target, blob_digest in targets.items():
        remember_digest(target, blob_digest)
    _drop_published_blobs(queue, sizes)
    return {"result": digest}


class _Publication:
    """把暂存文件发布到任务目录，任何一步失败都能把任务目录恢复原样。

    被替换的旧文件先挪进暂存目录作备份。Windows 上笔记正被 Obsidian 或同步盘打开时替换会抛
    PermissionError，之前已替换的文件就成了新旧混杂、而数据库里还是旧结果。
    """

    def __init__(self, staged: dict[Path, Path], backup_dir: Path) -> None:
        self._staged = staged
        self._backup_dir = backup_dir
        self._done: list[tuple[Path, Path | None]] = []

    def publish(self) -> None:
        try:
            for index, (target, temporary) in enumerate(self._staged.items()):
                target.parent.mkdir(parents=True, exist_ok=True)
                backup = None
                if target.exists():
                    backup = self._backup_dir / f"backup-{index}"
                    target.replace(backup)
                self._done.append((target, backup))
                temporary.replace(target)
        except BaseException:
            self.undo()
            raise

    def undo(self) -> None:
        for target, backup in reversed(self._done):
            try:
                if backup is not None:
                    backup.replace(target)
                else:
                    target.unlink(missing_ok=True)
            except OSError:  # 尽力恢复：其余文件照常还原，原始错误由调用方抛出
                continue
        self._done.clear()


# 小文件留给定时回收即可；视频这类大文件已写进任务目录，再留一份在对象库里等于占两倍空间
BLOB_DROP_MIN_BYTES = 1024 * 1024


def _drop_published_blobs(queue: Any, sizes: dict[str, int]) -> None:
    """文件发布到任务目录后立即删除对象库里的上传副本。

    若另一个任务恰好也依赖同一份内容，它提交时会发现文件不在了，节点会据此重新上传（见 ``RemoteWorker``）。
    """
    for digest, size in sizes.items():
        if size >= BLOB_DROP_MIN_BYTES and hasattr(queue.store, "delete"):
            queue.store.delete(digest)


@router.post("/tasks/{task_id}/fail", summary="报告失败或已取消")
def fail(task_id: str, body: FailBody, request: Request, worker=Depends(current_worker)) -> dict[str, Any]:
    _queue(request).fail(
        task_id, worker["id"], body.error, body.error_type, cancelled=body.cancelled, warnings=body.warnings
    )
    return {"ok": True}
