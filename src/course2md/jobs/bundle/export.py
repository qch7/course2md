"""打包课次产物：剥离来源凭证与本机临时文件，把任务目录内的绝对路径改写为 ``job://`` 相对引用。"""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
import time
import zipfile
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any

from ... import __version__
from ...core.versions import NoteVersions
from ...errors import InvalidRequest
from ...resolvers import public_source
from ...stages.codec import options_to_dict
from ...util.job_refs import to_job_refs
from ..job import ACTIVE_STATUSES, Job
from ..manager import JobManager
from ..records import CourseRecord
from ..stage_cache import collect_stage_cache
from .format import (
    BUNDLE_FORMAT,
    BUNDLE_VERSION,
    MAX_BUNDLE_BYTES,
    MAX_BUNDLE_FILES,
    MAX_UNCOMPRESSED_BYTES,
    BundleCourse,
    BundleFile,
    BundleJob,
    BundleManifest,
    BundleSession,
    BundleVersion,
    ExportSummary,
    _sanitize_messages,
    _should_pack,
)


def _portable_file_bytes(path: Path, relative: PurePosixPath, out_dir: Path) -> bytes:
    """读取待打包文件，对 job.json 与 context.json 做路径便携化与来源脱敏。"""
    raw = path.read_bytes()
    if relative.as_posix() == "job.json":
        try:
            data = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            return raw
        if isinstance(data, dict):
            if isinstance(data.get("source"), str) and data["source"]:
                data["source"] = public_source(data["source"])
            data = to_job_refs(data, out_dir)
            return (json.dumps(data, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
        return raw
    if relative.name == "context.json" and "agent-workspace" in relative.parts:
        try:
            data = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            return raw
        if isinstance(data, dict) and isinstance(data.get("figures"), dict):
            data["figures"] = to_job_refs(data["figures"], out_dir)
            return (json.dumps(data, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
        return raw
    return raw


def _serialize_course(course: CourseRecord | None, jobs: list[Job]) -> BundleCourse | None:
    if course is None:
        first = jobs[0] if jobs else None
        if first is None:
            return None
        title = first.course or first.title or "导入课程"
        return {
            "origin_id": first.course_id or "",
            "title": title,
            "course": title,
            "source": public_source(first.source) if first.source else "",
            "resolver": "",
            "resolver_label": "",
            "view_options": [],
            "term_start": "",
            "term_source": "",
            "updated_at": time.time(),
            "sessions": [],
        }
    sessions: list[BundleSession] = []
    for session in course.get("sessions") or []:
        if not isinstance(session, dict):
            continue
        folder = str(session.get("folder") or "")
        folder_name = Path(folder).name if folder else ""
        sessions.append(
            {
                "id": str(session.get("id") or ""),
                "date": str(session.get("date") or ""),
                "title": str(session.get("title") or ""),
                "views": session.get("views"),
                "week": session.get("week"),
                "course": str(session.get("course") or course.get("course") or course.get("title") or ""),
                "meta": dict(session.get("meta") or {}),
                "folder_name": folder_name,
            }
        )
    source = str(course.get("source") or "")
    return {
        "origin_id": str(course.get("id") or ""),
        "title": str(course.get("title") or course.get("course") or "课程"),
        "course": str(course.get("course") or course.get("title") or "课程"),
        "source": public_source(source) if source else "",
        "resolver": str(course.get("resolver") or ""),
        "resolver_label": str(course.get("resolver_label") or ""),
        "view_options": list(course.get("view_options") or []),
        "term_start": str(course.get("term_start") or ""),
        "term_source": str(course.get("term_source") or ""),
        "updated_at": float(course.get("updated_at") or time.time()),
        "sessions": sessions,
    }


@dataclass
class _PackTotals:
    """打包时累计的文件数与字节数；上限对整个产物包生效，因此在各课次间共享。"""

    files: int = 0
    size: int = 0


@dataclass(frozen=True)
class _JobStamp:
    """打包开始时课次的处理状态；打包结束时再比一次，判断期间有没有开始新的处理。"""

    run_id: str
    revision: int
    status: str
    pending_messages: int
    deleted_at: float | None


def _stamp(job: Job) -> _JobStamp:
    with job.locked():
        return _JobStamp(job.run_id, job.revision, job.status, job.pending_messages, job.deleted_at)


def _check_exportable(jobs: list[Job]) -> list[_JobStamp]:
    """确认课次可以打包，并记下各课次此刻的状态。"""
    if not jobs:
        raise InvalidRequest("没有可导出或传输的课次产物")
    stamps: list[_JobStamp] = []
    for job in jobs:
        with job.locked():
            if job.status in ACTIVE_STATUSES or job.pending_messages:
                raise InvalidRequest(f"课次「{job.title}」正在处理中，请等待完成后再导出或传输")
            if not job.out_dir.is_dir():
                raise InvalidRequest(f"课次「{job.title}」的输出目录不存在，无法打包")
            stamps.append(_stamp(job))
    return stamps


def _check_unchanged(manager: JobManager, jobs: list[Job], stamps: list[_JobStamp]) -> None:
    """打包期间课次被重新运行、追问、移入回收站或被同目录的新任务换下时，包里可能新旧文件混杂。

    打包几百 MB 要一段时间，全程锁住课次会让重新运行、追问一直卡着；所以不加锁，打包完再核对，
    有变化就作废这个包，让用户等处理完成后重试。
    """
    with manager.locked():
        for job, stamp in zip(jobs, stamps, strict=True):
            if manager.jobs.get(job.id) is not job or _stamp(job) != stamp:
                raise InvalidRequest(f"课次「{job.title}」在打包期间开始了新的处理，产物可能不完整，请等它完成后重试")


def _job_manifest_entry(job: Job, key: str) -> tuple[Path, BundleJob]:
    """在任务锁内生成清单条目；来源与选项在此脱敏，目录内路径改写为 ``job://`` 引用。"""
    with job.locked():
        out_dir = job.out_dir.resolve()
        job_source = public_source(job.source) if job.source else ""
        serialized_options: dict[str, Any] | None = None
        if job.options is not None:
            raw_opts = options_to_dict(job.options)
            if isinstance(raw_opts.get("source"), str) and raw_opts["source"]:
                raw_opts["source"] = public_source(raw_opts["source"])
            serialized_options = to_job_refs(raw_opts, out_dir)
        serialized_result: dict[str, str | None] | None = None
        if job.result is not None:
            raw_result = {
                name: str(getattr(job.result, name)) if getattr(job.result, name) else None
                for name in ("notes", "detailed_notes", "brief_notes", "note_workspace")
            }
            serialized_result = to_job_refs(raw_result, out_dir)
        job_meta: BundleJob = {
            "key": key,
            "origin_id": job.id,
            "title": job.title,
            "course": job.course,
            "session_id": job.session_id,
            "session_date": job.session_date,
            "week": job.week,
            "folder_name": out_dir.name,
            "source": job_source,
            "status": job.status if job.status not in ACTIVE_STATUSES else "done",
            "stage": job.stage,
            "progress": job.progress,
            "message": job.message,
            "error": job.error,
            "agent": job.agent,
            "agent_model": job.agent_model,
            "timings": dict(job.timings),
            "started_at": job.started_at,
            "messages": _sanitize_messages(job.messages),
            "revision": job.revision,
            "options": serialized_options,
            "result": serialized_result,
            "versions": [],
            "files": [],
        }
    return out_dir, job_meta


def _pack_job_files(
    archive: zipfile.ZipFile, key: str, job: Job, out_dir: Path, totals: _PackTotals
) -> list[BundleFile]:
    """把课次目录下允许打包的文件写入归档，返回带校验和的文件清单。"""
    file_records: list[BundleFile] = []
    for path in sorted(out_dir.rglob("*")):
        if path.is_symlink() or not path.is_file():
            continue
        try:
            resolved = path.resolve()
        except OSError:
            continue
        if not resolved.is_relative_to(out_dir):
            continue
        rel = PurePosixPath(path.relative_to(out_dir).as_posix())
        if not _should_pack(rel):
            continue
        try:
            payload = _portable_file_bytes(path, rel, out_dir)
        except FileNotFoundError:
            # 扫描之后被删掉（存储页回收视频、关键帧）：包里本来就不该再有它
            continue
        totals.files += 1
        totals.size += len(payload)
        if totals.files > MAX_BUNDLE_FILES:
            raise InvalidRequest(f"产物包文件数量超过上限（{MAX_BUNDLE_FILES}）")
        if totals.size > MAX_UNCOMPRESSED_BYTES:
            raise InvalidRequest("产物包内容总大小超过上限（1 GB）")
        arcname = f"jobs/{key}/files/{rel.as_posix()}"
        archive.writestr(arcname, payload)
        file_records.append(
            {
                "rel": rel.as_posix(),
                "size": len(payload),
                "sha256": hashlib.sha256(payload).hexdigest(),
            }
        )
    if not file_records:
        raise InvalidRequest(f"课次「{job.title}」没有可打包的产物文件")
    return file_records


def _pack_versions(archive: zipfile.ZipFile, key: str, versions: NoteVersions, job_id: str) -> list[BundleVersion]:
    """把笔记版本历史写入归档，返回版本清单。"""
    version_entries: list[BundleVersion] = []
    for ver in versions.export_all(job_id):
        num = int(ver["version"])
        detailed_arc = f"jobs/{key}/versions/v{num}.detailed.md"
        detailed_bytes: bytes = ver["detailed_bytes"]
        archive.writestr(detailed_arc, detailed_bytes)
        brief_arc = ""
        brief_bytes: bytes | None = ver["brief_bytes"]
        if brief_bytes is not None:
            brief_arc = f"jobs/{key}/versions/v{num}.brief.md"
            archive.writestr(brief_arc, brief_bytes)
        version_entries.append(
            {
                "version": num,
                "label": str(ver["label"]),
                "model": str(ver["model"]),
                "created_at": float(ver["created_at"]),
                "detailed_file": detailed_arc,
                "brief_file": brief_arc,
            }
        )
    return version_entries


def _pack_stage_cache(
    archive: zipfile.ZipFile, key: str, manager: JobManager, job: Job, totals: _PackTotals
) -> list[dict[str, Any]]:
    """把各阶段的缓存输出写入归档，返回阶段缓存清单；与文件共用同一份总量上限。"""
    stage_entries: list[dict[str, Any]] = []
    for meta, output in collect_stage_cache(manager, job):
        payload = (json.dumps(output, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
        totals.files += 1
        totals.size += len(payload)
        if totals.files > MAX_BUNDLE_FILES or totals.size > MAX_UNCOMPRESSED_BYTES:
            raise InvalidRequest("产物包内容超过上限，请取消「带上阶段缓存」后重试")
        arcname = f"jobs/{key}/stages/{meta['stage']}.json"
        archive.writestr(arcname, payload)
        stage_entries.append(
            {
                **meta,
                "file": arcname,
                "sha256": hashlib.sha256(payload).hexdigest(),
                "size": len(payload),
            }
        )
    return stage_entries


def export_bundle(
    manager: JobManager,
    jobs: list[Job],
    target_path: Path,
    *,
    course: CourseRecord | None = None,
    include_cache: bool = False,
) -> ExportSummary:
    """将一个或多个已完成课次任务打包为便携的 .c2m.zip 产物包。

    include_cache 为 True 时同时带上各阶段的输出（转写、画面、校对结果等），
    目标 Hub 导入后可以直接从中间阶段重新运行，不必重新下载与转写。
    """
    stamps = _check_exportable(jobs)

    target_path = Path(target_path)
    target_path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=target_path.parent, prefix=".c2m-bundle-", suffix=".zip")
    os.close(fd)
    totals = _PackTotals()
    job_entries: list[BundleJob] = []

    try:
        with zipfile.ZipFile(tmp_name, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            for index, job in enumerate(jobs):
                key = f"job-{index}"
                out_dir, job_meta = _job_manifest_entry(job, key)
                job_meta["files"] = _pack_job_files(archive, key, job, out_dir, totals)

                job_meta["versions"] = _pack_versions(archive, key, manager.versions, job.id)
                if include_cache:
                    job_meta["stage_cache"] = _pack_stage_cache(archive, key, manager, job, totals)
                job_entries.append(job_meta)

            manifest: BundleManifest = {
                "format": BUNDLE_FORMAT,
                "version": BUNDLE_VERSION,
                "exported_at": time.time(),
                "course2md_version": __version__,
                "course": _serialize_course(course, jobs),
                "jobs": job_entries,
            }
            archive.writestr("bundle.json", (json.dumps(manifest, ensure_ascii=False, indent=2) + "\n").encode("utf-8"))

        _check_unchanged(manager, jobs, stamps)
        if Path(tmp_name).stat().st_size > MAX_BUNDLE_BYTES:
            raise InvalidRequest(f"产物包大小超过上限（{MAX_BUNDLE_BYTES // (1024 * 1024)} MB）")
        os.replace(tmp_name, target_path)
    finally:
        if Path(tmp_name).exists():
            Path(tmp_name).unlink(missing_ok=True)

    return {
        "path": target_path,
        "job_count": len(job_entries),
        "file_count": totals.files,
        "size": target_path.stat().st_size,
    }
