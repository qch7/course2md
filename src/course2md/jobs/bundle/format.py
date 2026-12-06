"""产物包格式：版本、大小上限、打包范围，以及读取归档成员时的路径与大小检查。"""

from __future__ import annotations

import stat
import uuid
import zipfile
from collections.abc import Mapping, Sequence
from pathlib import Path, PurePosixPath
from typing import Any, TypedDict

from ...errors import InvalidRequest
from ..job import ACTIVE_STATUSES
from ..records import CourseView, MessageRecord, ViewOption

BUNDLE_FORMAT = "course2md-bundle"
BUNDLE_VERSION = 1
MAX_BUNDLE_BYTES = 512 * 1024 * 1024
MAX_UNCOMPRESSED_BYTES = 1024 * 1024 * 1024
MAX_MANIFEST_BYTES = 16 * 1024 * 1024
MAX_BUNDLE_FILES = 5000
CONFLICT_MODES = ("skip", "overwrite", "copy")

# 产物包里的 JSON 对象在通过校验之前一律按这个类型处理：结构不可信，每个字段读取时都要检查类型
UntrustedJson = dict[str, Any]


class BundleFile(TypedDict):
    """``bundle.json`` 中课次的一个文件；``rel`` 是相对课次目录的 POSIX 路径。"""

    rel: str
    size: int
    sha256: str


class BundleVersion(TypedDict):
    """一个笔记版本；``brief_file`` 为空表示该版本没有缩略版。"""

    version: int
    label: str
    model: str
    created_at: float
    detailed_file: str
    brief_file: str


class BundleSession(TypedDict):
    """课程下的一个课次。本机目录只带目录名，导入时在目标 Hub 的输出根下重新安排。"""

    id: str
    date: str
    title: str
    views: int | None
    week: int | None
    course: str
    meta: dict[str, Any]
    folder_name: str


class BundleCourse(TypedDict):
    origin_id: str
    title: str
    course: str
    source: str
    resolver: str
    resolver_label: str
    view_options: list[ViewOption]
    term_start: str
    term_source: str
    updated_at: float
    sessions: list[BundleSession]


class _BundleJobRequired(TypedDict):
    key: str
    origin_id: str
    title: str
    course: str
    session_id: str
    session_date: str
    week: int | None
    folder_name: str
    source: str
    status: str
    stage: str
    progress: float
    message: str
    error: str
    agent: str
    agent_model: str
    timings: dict[str, float]
    started_at: float
    messages: list[MessageRecord]
    revision: int
    options: dict[str, Any] | None
    result: dict[str, Any] | None
    versions: list[BundleVersion]
    files: list[BundleFile]


class BundleJob(_BundleJobRequired, total=False):
    """一个课次。``stage_cache`` 只在导出时选了「带上阶段缓存」才有，元信息由 ``stage_cache`` 模块定义。"""

    stage_cache: list[dict[str, Any]]


class BundleManifest(TypedDict):
    """``bundle.json``：导出方写出的完整结构。导入方不能假设对方遵守它，见 :data:`UntrustedJson`。"""

    format: str
    version: int
    exported_at: float
    course2md_version: str
    course: BundleCourse | None
    jobs: list[BundleJob]


class ExportSummary(TypedDict):
    path: Path
    job_count: int
    file_count: int
    size: int


class SkippedSession(TypedDict):
    title: str
    session_id: str
    reason: str


class ImportSummary(TypedDict):
    """导入结果。``imported`` / ``overwritten`` 是导入后课次的快照，与 ``Job.snapshot`` 相同。"""

    course: CourseView | None
    imported: list[dict[str, Any]]
    overwritten: list[dict[str, Any]]
    skipped: list[SkippedSession]
    warnings: list[str]


_SKIP_TOP_DIRS = frozenset({"media", "audio", ".course2md"})
_SKIP_SUFFIXES = (".wav", ".part", ".lock")
_SKIP_WORKSPACE_DIRS = frozenset({"turns", "vision"})
_SKIP_WORKSPACE_FILES = frozenset({"agent-session.json"})


def _should_pack(relative: PurePosixPath) -> bool:
    parts = relative.parts
    if not parts:
        return False
    if parts[0] in _SKIP_TOP_DIRS:
        return False
    if relative.name.endswith(_SKIP_SUFFIXES):
        return False
    if "agent-workspace" in parts:
        idx = parts.index("agent-workspace")
        tail = parts[idx + 1 :]
        if not tail:
            return False
        if relative.name in _SKIP_WORKSPACE_FILES:
            return False
        if any(segment in _SKIP_WORKSPACE_DIRS for segment in tail[:-1]):
            return False
    return True


def _sanitize_messages(messages: Sequence[Mapping[str, Any]]) -> list[MessageRecord]:
    cleaned: list[MessageRecord] = []
    for item in messages:
        if not isinstance(item, dict):
            continue
        status = str(item.get("status") or "done")
        if status in ACTIVE_STATUSES:
            status = "interrupted"
        entry: MessageRecord = {
            "id": str(item.get("id") or uuid.uuid4().hex),
            "role": str(item.get("role") or "user"),
            "text": str(item.get("text") or ""),
            "status": status,
        }
        if "updated" in item:
            entry["updated"] = bool(item["updated"])
        cleaned.append(entry)
    return cleaned


def _check_archive_entry(info: zipfile.ZipInfo) -> None:
    name = info.filename
    if not name or name.startswith("/") or "\\" in name or ":" in name:
        raise InvalidRequest(f"产物包包含非法路径：{name!r}")
    parts = PurePosixPath(name).parts
    if any(part in ("..", "") for part in parts):
        raise InvalidRequest(f"产物包包含越界路径：{name!r}")
    mode = (info.external_attr >> 16) & 0o170000
    if mode == stat.S_IFLNK:
        raise InvalidRequest(f"产物包不允许包含符号链接：{name!r}")


def _read_zip_member(
    archive: zipfile.ZipFile,
    name: str,
    budget: list[int],
    *,
    limit: int | None = None,
) -> bytes:
    """安全读取单个 zip 成员并实时扣减解压总字节预算，防止伪造头部的解压炸弹。"""
    chunks: list[bytes] = []
    size = 0
    with archive.open(name, "r") as handle:
        while True:
            block = handle.read(256 * 1024)
            if not block:
                break
            size += len(block)
            budget[0] -= len(block)
            if limit is not None and size > limit:
                raise InvalidRequest(f"产物包成员过大：{name}")
            if budget[0] < 0:
                raise InvalidRequest("产物包解压总大小超过安全上限（1 GB）")
            chunks.append(block)
    return b"".join(chunks)
