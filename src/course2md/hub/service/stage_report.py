"""阶段记录的人话摘要与中间产物清单。

摘要与产物由各阶段自己声明（``BaseStage.summarize`` / ``BaseStage.artifacts``），这里只负责读出阶段输出、
把产物换算成相对任务目录的路径，并按磁盘上的实际情况统计大小与是否仍然存在。
大小是实时统计的：视频被清理后，对应的产物会显示为已清理，而不是沿用阶段输出里的旧信息。
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Any

from ...stages.base import ArtifactRef
from ...stages.codec import decode
from ...stages.registry import STAGE_TYPES

if TYPE_CHECKING:
    from ...core.queue import TaskQueue


def describe_task(queue: TaskQueue, task: dict[str, Any], root: Path) -> dict[str, Any]:
    """已完成阶段的摘要与产物；未完成、没有输出或输出读不出来时返回空摘要与空清单。"""
    empty: dict[str, Any] = {"summary": "", "artifacts": []}
    stage = STAGE_TYPES.get(task["stage"])
    if stage is None or task["status"] != "done" or not task["result"]:
        return empty
    try:
        output = decode(queue.output(task))
    except (OSError, ValueError, KeyError, TypeError):
        return empty
    return {
        "summary": stage.summarize(output),
        "artifacts": [describe_artifact(ref, root) for ref in stage.artifacts(output)],
    }


def describe_artifact(ref: ArtifactRef, root: Path) -> dict[str, Any]:
    size, present, inside = 0, 0, True
    for path in ref.paths:
        resolved = path.resolve()
        if not resolved.is_relative_to(root):
            inside = False
        if resolved.is_file():
            size += resolved.stat().st_size
            present += 1
        elif resolved.is_dir():
            size += sum(item.stat().st_size for item in resolved.rglob("*") if item.is_file())
            present += 1
    single = ref.paths[0].resolve() if len(ref.paths) == 1 else None
    return {
        "label": ref.label,
        "kind": ref.kind,
        "count": len(ref.paths),
        "size": size,
        "exists": present == len(ref.paths) and bool(ref.paths),
        # 只有位于任务目录内的单个文件可以直接下载或预览
        "rel": single.relative_to(root).as_posix() if single is not None and single.is_file() and inside else None,
        "location": "hub" if inside else "external",
    }
