"""存储管理：按课次统计任务目录里的中间产物，并按类型清理。

课次的文件都在各自的任务目录里（视频、截图、转写文件、笔记等），这里按目录归类统计大小，
让用户看清空间花在哪、哪些可以安全回收。清理只删除文件，阶段记录原样保留：之后从被清理文件
所在的阶段重跑时，执行器会发现缓存的文件已丢失而重新执行该阶段（见 ``QueueExecutor._usable``）。
"""

from __future__ import annotations

import os
import shutil
from pathlib import Path, PurePosixPath
from typing import Any

from ...config import default_out_dir
from ...core.accounts import LOCAL_USER, User
from ...errors import InvalidRequest
from ...jobs.job import ACTIVE_STATUSES, Job, collect_files
from ...jobs.manager import JobManager
from ...pipeline import JobResult
from ...stages.output import TRANSCRIPT_DIR
from ...util.note_files import is_note_file
from .common import get_job, visible

# 产物类型：展示名、能否清理、清理后的影响
CATALOG: dict[str, dict[str, Any]] = {
    "video": {
        "label": "视频",
        "cleanable": True,
        "impact": "已完成的转写与笔记不受影响；之后从「转写」重跑会重新下载，来源链接需仍然有效。",
    },
    "audio": {"label": "中间音频", "cleanable": True, "impact": "只是转写时留下的临时音频，可随时清理。"},
    "frames": {
        "label": "关键帧",
        "cleanable": True,
        "impact": "笔记里的配图已另存，不受影响；追问时读不到原始截图，从「画面」重跑需要视频。",
    },
    "transcript": {"label": "转写文件", "cleanable": False, "impact": ""},
    "notes": {"label": "笔记", "cleanable": False, "impact": ""},
    "workspace": {"label": "整理工作区", "cleanable": False, "impact": ""},
    "other": {"label": "其他", "cleanable": False, "impact": ""},
}
CLEANABLE = tuple(kind for kind, info in CATALOG.items() if info["cleanable"])
MAX_JOBS_PER_CLEANUP = 200


def classify(relative: PurePosixPath) -> str:
    """任务目录内的文件按所在位置归类。"""
    parts = relative.parts
    top = parts[0]
    if top == "media":
        return "video"
    if top == "audio":
        return "audio"
    if top == "frames":
        return "frames"
    if top == "notes":
        return "workspace" if len(parts) > 1 and parts[1] == "agent-workspace" else "notes"
    if top == TRANSCRIPT_DIR:
        return "transcript"
    if len(parts) == 1 and is_note_file(relative.name):
        return "notes"
    return "other"


def job_usage(root: Path) -> dict[str, dict[str, int]]:
    """任务目录按类型统计：{类型: {size, files}}，只包含有文件的类型。"""
    usage: dict[str, dict[str, int]] = {}
    if not root.is_dir():
        return usage
    for directory, _dirs, names in os.walk(root):
        for name in names:
            path = Path(directory, name)
            try:
                if path.is_symlink():
                    continue
                size = path.stat().st_size
            except OSError:
                continue
            entry = usage.setdefault(
                classify(PurePosixPath(path.relative_to(root).as_posix())), {"size": 0, "files": 0}
            )
            entry["size"] += size
            entry["files"] += 1
    return usage


def _disk(root: Path) -> dict[str, int] | None:
    target = root
    while not target.exists() and target != target.parent:
        target = target.parent
    try:
        usage = shutil.disk_usage(target)
    except OSError:
        return None
    return {"total": usage.total, "free": usage.free}


def _job_entry(job: Job) -> dict[str, Any]:
    usage = job_usage(job.out_dir)
    return {
        "id": job.id,
        "title": job.title,
        "session_date": job.session_date,
        "week": job.week,
        "status": job.status,
        "until": job.options.until if job.options else "organize",
        "busy": job.status in ACTIVE_STATUSES,
        "size": sum(item["size"] for item in usage.values()),
        "kinds": usage,
    }


def storage_overview(manager: JobManager, user: User = LOCAL_USER) -> dict[str, Any]:
    """当前用户全部课次的占用：按课程分组，附总计、各类型合计与磁盘剩余空间。"""
    with manager.locked():
        jobs = [job for job in manager.jobs.values() if visible(user, job.owner) and job.deleted_at is None]
        titles = {key: (item.get("title") or item.get("course") or "") for key, item in manager.courses.items()}
    groups: dict[str, dict[str, Any]] = {}
    kinds: dict[str, dict[str, int]] = {}
    for job in sorted(jobs, key=lambda item: (item.session_date or "", item.title)):
        entry = _job_entry(job)
        group = groups.setdefault(
            job.course_id,
            {"id": job.course_id, "title": titles.get(job.course_id) or job.course or "未分类", "size": 0, "jobs": []},
        )
        group["jobs"].append(entry)
        group["size"] += entry["size"]
        for kind, item in entry["kinds"].items():
            total = kinds.setdefault(kind, {"size": 0, "files": 0})
            total["size"] += item["size"]
            total["files"] += item["files"]
    courses = sorted(groups.values(), key=lambda item: -item["size"])
    return {
        "total_size": sum(item["size"] for item in kinds.values()),
        "total_files": sum(item["files"] for item in kinds.values()),
        "kinds": kinds,
        "catalog": [{"kind": kind, **info} for kind, info in CATALOG.items()],
        "courses": courses,
        "disk": _disk(Path(default_out_dir()).expanduser().resolve()),
    }


def _remove_kinds(root: Path, kinds: tuple[str, ...], dry_run: bool) -> tuple[int, int]:
    """删除任务目录里指定类型的文件，返回（释放的字节数, 文件数）。符号链接与目录外的内容一律不碰。"""
    freed = removed = 0
    if not root.is_dir():
        return freed, removed
    resolved = root.resolve()
    for directory, _dirs, names in os.walk(root):
        for name in names:
            path = Path(directory, name)
            try:
                if path.is_symlink() or not path.resolve().is_relative_to(resolved):
                    continue
                if classify(PurePosixPath(path.relative_to(root).as_posix())) not in kinds:
                    continue
                size = path.stat().st_size
                if not dry_run:
                    path.unlink()
            except OSError:
                continue
            freed += size
            removed += 1
    if not dry_run:
        _prune_empty_directories(root, kinds)
    return freed, removed


def _prune_empty_directories(root: Path, kinds: tuple[str, ...]) -> None:
    top_levels = {"video": "media", "audio": "audio", "frames": "frames"}
    for kind in kinds:
        base = root / top_levels[kind]
        for directory, _dirs, _names in os.walk(base, topdown=False):
            try:
                Path(directory).rmdir()
            except OSError:
                pass


def cleanup_storage(
    manager: JobManager, user: User, job_ids: list[str], kinds: list[str], dry_run: bool = False
) -> dict[str, Any]:
    """清理所选课次里指定类型的文件。dry_run 只统计会释放多少空间。正在运行的课次跳过。"""
    chosen = tuple(dict.fromkeys(kinds))
    if not chosen or any(kind not in CLEANABLE for kind in chosen):
        raise InvalidRequest(f"kinds 可选 {', '.join(CLEANABLE)}")
    ids = list(dict.fromkeys(job_ids))
    if not ids:
        raise InvalidRequest("请至少选择一个课次")
    if len(ids) > MAX_JOBS_PER_CLEANUP:
        raise InvalidRequest(f"一次最多清理 {MAX_JOBS_PER_CLEANUP} 个课次")
    results: list[dict[str, Any]] = []
    # 与重跑、取消共用管理器锁，避免清理的同时课次开始运行
    with manager.locked():
        for job_id in ids:
            job = get_job(manager, job_id, user)
            if job.status in ACTIVE_STATUSES:
                results.append(
                    {"id": job.id, "title": job.title, "freed": 0, "removed": 0, "skipped": "正在运行，请稍后再清理"}
                )
                continue
            freed, removed = _remove_kinds(job.out_dir, chosen, dry_run)
            if removed and not dry_run:
                labels = "、".join(CATALOG[kind]["label"] for kind in chosen)
                job.log(f"已清理{labels}：{removed} 个文件，释放 {freed / 1048576:.1f} MB")
                job.files = collect_files(job.result or JobResult(output_dir=job.out_dir))
                manager.save_job(job)
            results.append({"id": job.id, "title": job.title, "freed": freed, "removed": removed, "skipped": ""})
    return {"freed": sum(item["freed"] for item in results), "dry_run": dry_run, "jobs": results}
