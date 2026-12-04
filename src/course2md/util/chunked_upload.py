"""大文件分块上传的客户端编排算法：节点↔Hub 的产物文件与 Hub↔Hub 的课程产物包共用。

两边都要绕开反向代理对单个请求体的限制（例如 Cloudflare 免费版 100 MB）、支持断点续传，且在对端不
支持分块接口时退回整文件上传。这里只负责"按编号遍历分块、判断该不该传、对端说分块不全就补传一轮"
这段真正重复的编排逻辑；HTTP 调用、鉴权、超时、网络重试退避、错误类型都由调用方通过回调注入，保持
两边各自原有的错误语义不变。
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

PartMap = dict[int, int]


class ChunkedUploadUnsupported(Exception):
    """``fetch_parts`` 返回 None：对端没有分块接口，调用方应退回整文件上传。"""


class ChunkedUploadStalled(Exception):
    """补传一轮之后对端仍提示分块不全。"""


def upload_in_chunks(
    path: Path,
    size: int,
    chunk_bytes: int,
    *,
    fetch_parts: Callable[[], PartMap | None],
    put_part: Callable[[int, bytes], None],
    assemble: Callable[[int], Any | None],
    progress: Callable[[int, int], None] | None = None,
) -> Any:
    """把 ``path`` 按 ``chunk_bytes`` 分块上传，再请求对端拼接。

    - ``fetch_parts()``：对端已收到的分块 {编号: 字节数}；对端没有分块接口时返回 None。
    - ``put_part(index, data)``：上传一个分块；网络异常的重试由调用方自己处理，这里只负责编排。
    - ``assemble(count)``：请求对端拼接，返回 None 表示对端提示分块不全（会重新查询并补传一轮），
      否则把返回值原样传回给调用方。
    """
    have = fetch_parts()
    if have is None:
        raise ChunkedUploadUnsupported("对端没有分块接口")
    count = -(-size // chunk_bytes)
    for _round in range(2):  # 第二轮：拼接时发现对端丢了分块（例如被清理），补传后再拼一次
        with path.open("rb") as handle:
            for index in range(count):
                length = min(chunk_bytes, size - index * chunk_bytes)
                if have.get(index) != length:
                    handle.seek(index * chunk_bytes)
                    put_part(index, handle.read(length))
                if progress is not None:
                    progress(min(size, (index + 1) * chunk_bytes), size)
        result = assemble(count)
        if result is not None:
            return result
        have = fetch_parts() or {}
    raise ChunkedUploadStalled("分块上传后对端仍缺少分块，请重试")


__all__ = ["ChunkedUploadStalled", "ChunkedUploadUnsupported", "upload_in_chunks"]
