"""分块上传的服务端共用处理：接收单个分块、查询已收到的分块、拼接并校验整体摘要。

节点↔Hub 的产物文件（``/api/v1/worker/blobs/...``）与 Hub↔Hub 的课程产物包
（``/api/v1/bundles/{digest}/...``）都用同一个 :class:`course2md.storage.LocalFileStore` 按内容
摘要存取分块，这里只提取两边都一样的部分；鉴权、路由前缀、最终怎么处理拼好的文件仍由各自的端点决定。
"""

from __future__ import annotations

import tempfile
from typing import Any

from fastapi import HTTPException, Request

from ...storage import MissingParts


def require_chunk_store(store: Any) -> Any:
    """返回支持分块上传的存储，否则 404（当前实现下只会在换了别的 ``ArtifactStore`` 时发生）。"""
    if not hasattr(store, "put_part"):
        raise HTTPException(status_code=404, detail="当前存储不支持分块上传")
    return store


def list_parts_payload(store: Any, digest: str) -> dict[str, Any]:
    try:
        parts = store.list_parts(digest)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None
    return {"parts": {str(index): size for index, size in sorted(parts.items())}}


async def receive_part(
    store: Any,
    digest: str,
    index: int,
    request: Request,
    x_content_sha256: str | None,
    *,
    max_index: int,
    max_part_bytes: int,
) -> int:
    if not 0 <= index < max_index:
        raise HTTPException(status_code=400, detail="分块编号超出范围")
    received = 0
    with tempfile.SpooledTemporaryFile(max_size=8 * 1024 * 1024) as buffer:
        async for chunk in request.stream():
            received += len(chunk)
            if received > max_part_bytes:
                raise HTTPException(status_code=413, detail="分块过大")
            buffer.write(chunk)
        buffer.seek(0)
        try:
            return int(store.put_part(digest, index, buffer, x_content_sha256))
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from None


def assemble_object(store: Any, digest: str, parts: int, *, max_total_bytes: int) -> str:
    """拼接已上传的分块，返回实际摘要；与 ``digest`` 不符、或分块不全时直接抛 ``HTTPException``。"""
    if store.exists(digest):  # 另一个请求已经传完同一份内容
        store.touch(digest)
        return digest
    sizes = store.list_parts(digest)
    if sum(sizes.get(index, 0) for index in range(parts)) > max_total_bytes:
        raise HTTPException(status_code=413, detail="文件过大")
    try:
        actual = store.assemble(digest, parts)
    except MissingParts as exc:
        raise HTTPException(status_code=409, detail=f"分块不全，请补传：{exc.missing[:20]}") from None
    if actual != digest:
        raise HTTPException(status_code=400, detail="文件内容与摘要不符，已丢弃分块，请重新上传")
    return actual


__all__ = ["assemble_object", "list_parts_payload", "receive_part", "require_chunk_store"]
