"""导入产物包：校验归档完整性与路径边界，在暂存目录解压后于锁内安装，失败时还原。"""

from __future__ import annotations

import copy
import hashlib
import json
import os
import shutil
import sys
import tempfile
import time
import uuid
import zipfile
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from ...agents import AgentConfig
from ...config import LlmConfig
from ...core.versions import NoteVersions
from ...errors import InvalidRequest
from ...pipeline import JobResult
from ...resolvers import public_source
from ...stages.codec import options_from_dict
from ...stages.options import JobOptions
from ...util.job_refs import from_job_refs, resolve_relative
from ...util.text import safe_name
from ..job import ACTIVE_STATUSES, Job, collect_files
from ..manager import JobManager
from ..records import CourseRecord, CourseView, SessionRecord, ViewOption
from ..stage_cache import restore_stage_cache
from .format import (
    BUNDLE_FORMAT,
    BUNDLE_VERSION,
    CONFLICT_MODES,
    MAX_BUNDLE_BYTES,
    MAX_BUNDLE_FILES,
    MAX_MANIFEST_BYTES,
    MAX_UNCOMPRESSED_BYTES,
    ImportSummary,
    SkippedSession,
    UntrustedJson,
    _check_archive_entry,
    _read_zip_member,
    _sanitize_messages,
)


def _optional_int(value: object) -> int | None:
    """清单里的整数字段：类型不对就当作没有（bool 也是 int 的子类，要排除）。"""
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _view_options(value: object) -> list[ViewOption]:
    if not isinstance(value, list):
        return []
    return [
        {"id": item["id"], "label": str(item.get("label") or ""), "default": bool(item.get("default"))}
        for item in value
        if isinstance(item, dict) and _optional_int(item.get("id")) is not None
    ]


def _match_course(
    manager: JobManager,
    owner: str,
    root: Path,
    course_meta: UntrustedJson,
    fallback_title: str,
) -> CourseRecord:
    title = str(course_meta.get("course") or course_meta.get("title") or fallback_title or "导入课程").strip()
    incoming_source = str(course_meta.get("source") or "").strip()
    with manager.locked():
        owned = [item for item in manager.courses.values() if item.get("owner") == owner and not item.get("deleted_at")]
        # 优先匹配同公开来源且同名课程；其次匹配同根目录同名课程
        for candidate in owned:
            cand_source = str(candidate.get("source") or "")
            cand_public = public_source(cand_source) if cand_source else ""
            if incoming_source and cand_public == incoming_source and str(candidate.get("title") or "") == title:
                return copy.deepcopy(candidate)
        for candidate in owned:
            if (
                str(candidate.get("title") or "") == title
                and Path(str(candidate.get("out_dir") or "")).resolve() == root
            ):
                # 深拷贝：导入过程中会改课次列表里的条目，浅拷贝等于在锁外改线上记录，导入失败也撤不回
                return copy.deepcopy(candidate)

        base_id = hashlib.sha256(f"{owner}\n{root}\nimported:{title}".encode()).hexdigest()[:20]
        course_id = base_id
        existing = manager.courses.get(course_id)
        if existing is not None and existing.get("owner") != owner:
            course_id = uuid.uuid4().hex[:20]

        sessions: list[SessionRecord] = []
        course_dir = safe_name(title, "未分类")
        for item in course_meta.get("sessions") or []:
            if not isinstance(item, dict):
                continue
            folder_name = safe_name(
                str(item.get("folder_name") or item.get("date") or item.get("title") or item.get("id") or "session"),
                "session",
            )
            sessions.append(
                {
                    "id": str(item.get("id") or ""),
                    "date": str(item.get("date") or ""),
                    "title": str(item.get("title") or ""),
                    "views": _optional_int(item.get("views")),
                    "week": _optional_int(item.get("week")),
                    "course": str(item.get("course") or title),
                    "meta": dict(item["meta"]) if isinstance(item.get("meta"), dict) else {},
                    "folder": str(root / course_dir / folder_name),
                }
            )
        return {
            "id": course_id,
            "owner": owner,
            "title": title,
            "course": title,
            "source": incoming_source,
            "out_dir": str(root),
            "resolver": str(course_meta.get("resolver") or ""),
            "resolver_label": str(course_meta.get("resolver_label") or ""),
            "view_options": _view_options(course_meta.get("view_options")),
            "term_start": str(course_meta.get("term_start") or ""),
            "term_source": str(course_meta.get("term_source") or ""),
            "sessions": sessions,
            "updated_at": time.time(),
        }


def _find_conflicting_job(
    manager: JobManager,
    owner: str,
    course_id: str,
    session_id: str,
    target_dir: Path,
) -> Job | None:
    resolved_target = target_dir.resolve()
    with manager.locked():
        for job in manager.jobs.values():
            if job.owner != owner or job.deleted_at is not None:
                continue
            if job.out_dir.resolve() == resolved_target:
                return job
            if session_id and job.course_id == course_id and job.session_id == session_id:
                return job
    return None


def _allocate_copy_dir(manager: JobManager, parent: Path, base_name: str, root: Path) -> Path:
    with manager.locked():
        occupied = {job.out_dir.resolve() for job in manager.jobs.values()}
    for index in range(2, 1000):
        candidate = (parent / f"{base_name}-{index}").resolve()
        if not candidate.is_relative_to(root):
            raise InvalidRequest("生成的副本目录超出输出根目录")
        if not candidate.exists() and candidate not in occupied:
            return candidate
    raise InvalidRequest("无法为副本分配唯一目录名")


def _rename_dir(src: Path, dst: Path) -> None:
    """移动目录；Windows 上新建目录刚写完文件时偶发短暂句柄占用（WinError 5），短暂重试。"""
    attempts = 6 if sys.platform == "win32" else 1
    for attempt in range(attempts):
        try:
            os.replace(src, dst)
            return
        except PermissionError:
            if attempt + 1 >= attempts:
                raise
            time.sleep(0.05 * (attempt + 1))


def _extract_member(
    archive: zipfile.ZipFile,
    info: zipfile.ZipInfo,
    prefix: str,
    staging: Path,
    target_dir: Path,
    expected_hashes: Mapping[str, str],
    budget: list[int],
) -> str:
    """校验并把单个成员写入暂存目录，返回它相对任务目录的路径。"""
    rel = info.filename[len(prefix) :]
    dest = resolve_relative(staging, rel)
    if not dest.resolve().is_relative_to(staging.resolve()):
        raise InvalidRequest(f"非法的任务内路径：{rel!r}")
    raw = _read_zip_member(archive, info.filename, budget)
    expected = expected_hashes.get(rel)
    if expected and hashlib.sha256(raw).hexdigest() != expected:
        raise InvalidRequest(f"产物包文件校验失败（内容可能已损坏）：{rel}")
    if rel == "job.json":
        try:
            manifest_data = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            manifest_data = None
        if isinstance(manifest_data, dict):
            rewritten = from_job_refs(manifest_data, target_dir)
            raw = (json.dumps(rewritten, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(raw)
    return rel


def _install_staged(staging: Path, target_dir: Path, *, replace_existing: bool) -> Path | None:
    """把暂存目录换到目标位置；覆盖时先留备份，换入失败则还原。

    返回被换下来的旧目录，由调用方在释放锁之后删除：里面可能有几百 MB 的视频，删起来不快。
    """
    backup: Path | None = None
    try:
        if target_dir.exists():
            if not replace_existing:
                raise InvalidRequest(f"目标目录已存在：{target_dir}")
            backup = target_dir.with_name(f".c2m-backup-{uuid.uuid4().hex[:8]}")
            _rename_dir(target_dir, backup)
        _rename_dir(staging, target_dir)
        return backup
    except BaseException:
        if backup is not None and backup.exists() and not target_dir.exists():
            try:
                _rename_dir(backup, target_dir)
            except OSError:
                pass
        raise


def _stage_job_files(
    archive: zipfile.ZipFile,
    key: str,
    file_records: Sequence[object],
    target_dir: Path,
    budget: list[int],
) -> Path:
    """把课次文件校验后解到目标目录旁的暂存目录并返回它；换入目标位置由调用方在锁内完成。"""
    prefix = f"jobs/{key}/files/"
    expected_hashes = {
        str(item["rel"]): str(item.get("sha256") or "")
        for item in file_records
        if isinstance(item, dict) and item.get("rel")
    }
    members = [info for info in archive.infolist() if not info.is_dir() and info.filename.startswith(prefix)]
    if not members:
        raise InvalidRequest(f"产物包中缺少课次文件（{key}）")

    target_dir.parent.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(dir=target_dir.parent, prefix=".c2m-import-"))
    try:
        seen_rels: set[str] = set()
        for info in members:
            seen_rels.add(_extract_member(archive, info, prefix, staging, target_dir, expected_hashes, budget))
        missing = set(expected_hashes) - seen_rels
        if missing:
            raise InvalidRequest(f"产物包缺少清单声明的文件：{sorted(missing)[0]}")
        return staging
    except BaseException:
        if staging.exists():
            shutil.rmtree(staging, ignore_errors=True)
        raise


def _read_stage_cache(
    archive: zipfile.ZipFile,
    key: str,
    raw: object,
    names: set[str],
    budget: list[int],
) -> list[tuple[dict[str, Any], Any]]:
    """读出并校验包内某课次的阶段缓存。清单与文件不符属于损坏的产物包，整体拒绝；没有缓存时返回空列表。"""
    if not isinstance(raw, list):
        return []
    prefix = f"jobs/{key}/stages/"
    items: list[tuple[dict[str, Any], Any]] = []
    for meta in raw:
        if not isinstance(meta, dict):
            continue
        member = str(meta.get("file") or "")
        if not member.startswith(prefix) or member not in names:
            raise InvalidRequest(f"产物包缺少清单声明的阶段缓存：{member or meta.get('stage')}")
        payload = _read_zip_member(archive, member, budget, limit=MAX_MANIFEST_BYTES)
        expected = str(meta.get("sha256") or "")
        if expected and hashlib.sha256(payload).hexdigest() != expected:
            raise InvalidRequest(f"产物包阶段缓存校验失败（内容可能已损坏）：{member}")
        try:
            items.append((meta, json.loads(payload.decode("utf-8"))))
        except (UnicodeDecodeError, ValueError) as exc:
            raise InvalidRequest(f"产物包阶段缓存无法解析：{member}") from exc
    return items


def _sanitize_imported_options(
    raw_options: object,
    target_dir: Path,
    *,
    server_mode: bool,
    is_admin: bool,
) -> JobOptions | None:
    if not isinstance(raw_options, dict):
        return None
    try:
        resolved = from_job_refs(raw_options, target_dir)
        options = options_from_dict(resolved)
    except (ValueError, TypeError, KeyError):
        return None
    llm_cfg = replace(options.llm, api_key="")
    agent_cfg = options.agent
    if server_mode and not is_admin:
        # 服务器普通用户不允许通过导入产物包注入自定义命令或任意模型接口
        llm_cfg = replace(llm_cfg, base_url=LlmConfig.from_env().base_url)
        if agent_cfg.command:
            agent_cfg = AgentConfig()
    return replace(options, out_dir=target_dir, llm=llm_cfg, agent=agent_cfg)


def _resolve_result(raw_result: object, target_dir: Path, timings: dict[str, float]) -> JobResult:
    resolved_dir = target_dir.resolve()
    resolved_paths: dict[str, Path | None] = {
        "notes": None,
        "detailed_notes": None,
        "brief_notes": None,
        "note_workspace": None,
    }
    if isinstance(raw_result, dict):
        mapped = from_job_refs(raw_result, target_dir)
        for field_name in resolved_paths:
            value = mapped.get(field_name)
            if not value:
                continue
            candidate = Path(str(value))
            try:
                cand_resolved = candidate.resolve()
            except OSError:
                continue
            if not cand_resolved.is_relative_to(resolved_dir):
                continue
            if field_name == "note_workspace":
                if cand_resolved.is_dir():
                    resolved_paths[field_name] = cand_resolved
            elif cand_resolved.is_file():
                resolved_paths[field_name] = cand_resolved
    return JobResult(
        output_dir=resolved_dir,
        timings=dict(timings),
        notes=resolved_paths["notes"],
        detailed_notes=resolved_paths["detailed_notes"],
        brief_notes=resolved_paths["brief_notes"],
        note_workspace=resolved_paths["note_workspace"],
    )


def _merge_course_session(course: CourseRecord, job: Job) -> None:
    sessions: list[SessionRecord] = list(course.get("sessions") or [])
    folder_str = str(job.out_dir)
    for item in sessions:
        if (job.session_id and item.get("id") == job.session_id) or item.get("folder") == folder_str:
            item["folder"] = folder_str
            if not item.get("title"):
                item["title"] = job.title
            if not item.get("date") and job.session_date:
                item["date"] = job.session_date
            if item.get("week") is None and job.week is not None:
                item["week"] = job.week
            course["sessions"] = sessions
            return
    sessions.append(
        {
            "id": job.session_id or job.id,
            "date": job.session_date,
            "title": job.title,
            "views": None,
            "week": job.week,
            "course": job.course or course.get("title") or "",
            "meta": {},
            "folder": folder_str,
        }
    )
    course["sessions"] = sessions


@dataclass
class _ImportReport:
    """导入过程中逐课次累积的结果。"""

    imported: list[dict[str, Any]] = field(default_factory=list)
    overwritten: list[dict[str, Any]] = field(default_factory=list)
    skipped: list[SkippedSession] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


@dataclass
class _ImportContext:
    """导入单个产物包时各课次共用的状态；``budget`` 是跨成员共享的解压字节预算。"""

    manager: JobManager
    owner: str
    root: Path
    conflict: str
    server_mode: bool
    is_admin: bool
    origin_label: str
    archive: zipfile.ZipFile
    names: set[str]
    budget: list[int]
    course: CourseRecord
    report: _ImportReport = field(default_factory=_ImportReport)


@dataclass
class _ImportTarget:
    """单个课次的落盘位置与冲突处理结论；``skip_reason`` 非空表示该课次不导入。"""

    target_dir: Path
    existing: Job | None
    overwrite: bool
    is_conflict: bool
    skip_reason: str = ""


def _check_bundle_file(bundle_path: Path) -> None:
    if not bundle_path.is_file():
        raise InvalidRequest("产物包文件不存在")
    if bundle_path.stat().st_size > MAX_BUNDLE_BYTES:
        raise InvalidRequest(f"产物包大小超过上限（{MAX_BUNDLE_BYTES // (1024 * 1024)} MB）")


def _open_bundle(bundle_path: Path) -> zipfile.ZipFile:
    try:
        return zipfile.ZipFile(bundle_path, "r")
    except zipfile.BadZipFile as exc:
        raise InvalidRequest("上传的文件不是有效的 course2md 产物包（ZIP 格式无效）") from exc


def _read_manifest(archive: zipfile.ZipFile, budget: list[int]) -> tuple[set[str], list[object], UntrustedJson]:
    """校验归档的条目数、路径与总大小并解析清单，返回（成员名集合，课次清单，课程清单）。"""
    infos = archive.infolist()
    if len(infos) > MAX_BUNDLE_FILES + 50:
        raise InvalidRequest("产物包内文件数超过安全上限")
    declared_total = 0
    for info in infos:
        _check_archive_entry(info)
        declared_total += info.file_size
        if declared_total > MAX_UNCOMPRESSED_BYTES:
            raise InvalidRequest("产物包解压总大小超过安全上限（1 GB）")
    names = {info.filename for info in infos}
    if "bundle.json" not in names:
        raise InvalidRequest("产物包缺少 bundle.json 清单，不是有效的 course2md 产物包")
    try:
        manifest = json.loads(
            _read_zip_member(archive, "bundle.json", budget, limit=MAX_MANIFEST_BYTES).decode("utf-8")
        )
    except (UnicodeDecodeError, ValueError) as exc:
        raise InvalidRequest("产物包清单 bundle.json 无法解析") from exc
    if not isinstance(manifest, dict) or manifest.get("format") != BUNDLE_FORMAT:
        raise InvalidRequest("不支持的产物包格式")
    if manifest.get("version") != BUNDLE_VERSION:
        raise InvalidRequest(f"不支持的产物包版本：{manifest.get('version')!r}（当前仅支持 {BUNDLE_VERSION}）")
    raw_jobs = manifest.get("jobs")
    if not isinstance(raw_jobs, list) or not raw_jobs:
        raise InvalidRequest("产物包中没有可导入的课次")
    raw_course = manifest.get("course")
    course_meta: UntrustedJson = raw_course if isinstance(raw_course, dict) else {}
    return names, raw_jobs, course_meta


def _plan_target(
    ctx: _ImportContext, entry: UntrustedJson, key: str, title: str, job_course: str, session_id: str
) -> _ImportTarget:
    """决定课次落盘目录，并按冲突策略判断跳过、覆盖或另存副本。"""
    folder_name = safe_name(
        str(entry.get("folder_name") or entry.get("session_date") or title or key),
        "session",
    )
    course_dir = safe_name(job_course or ctx.course.get("title") or "未分类", "未分类")
    target_dir = (ctx.root / course_dir / folder_name).resolve()
    if not target_dir.is_relative_to(ctx.root):
        raise InvalidRequest("目标课次路径超出输出根目录")

    existing = _find_conflicting_job(ctx.manager, ctx.owner, ctx.course["id"], session_id, target_dir)
    dir_non_empty = target_dir.is_dir() and any(target_dir.iterdir())
    is_conflict = existing is not None or dir_non_empty
    overwrite_this = False

    if is_conflict:
        if ctx.conflict == "skip":
            return _ImportTarget(target_dir, existing, False, True, "目标 Hub 已存在同名课次，已跳过")
        if ctx.conflict == "overwrite":
            if existing is not None and (existing.status in ACTIVE_STATUSES or existing.pending_messages):
                return _ImportTarget(target_dir, existing, False, True, "目标课次正在处理中，无法覆盖")
            if existing is not None:
                target_dir = existing.out_dir.resolve()
                if not target_dir.is_relative_to(ctx.root):
                    target_dir = (ctx.root / course_dir / folder_name).resolve()
            overwrite_this = True
        elif ctx.conflict == "copy":
            target_dir = _allocate_copy_dir(ctx.manager, target_dir.parent, folder_name, ctx.root)
            existing = None
    return _ImportTarget(target_dir, existing, overwrite_this, is_conflict)


def _job_from_entry(
    ctx: _ImportContext,
    entry: UntrustedJson,
    *,
    job_id: str,
    target_dir: Path,
    title: str,
    job_course: str,
    session_id: str,
) -> tuple[Job, JobResult]:
    """按清单条目重建任务记录：凭证置空、状态归一、路径还原到目标目录。"""
    raw_timings = entry.get("timings")
    timings = {str(k): float(v) for k, v in raw_timings.items()} if isinstance(raw_timings, dict) else {}
    status = str(entry.get("status") or "done")
    if status in ACTIVE_STATUSES:
        status = "done"
    options = _sanitize_imported_options(
        entry.get("options"),
        target_dir,
        server_mode=ctx.server_mode,
        is_admin=ctx.is_admin,
    )
    result = _resolve_result(entry.get("result"), target_dir, timings)
    job = Job(
        id=job_id,
        source=str(entry.get("source") or ""),
        title=title,
        out_dir=target_dir,
        course=job_course,
        course_id=ctx.course["id"],
        session_id=session_id,
        session_date=str(entry.get("session_date") or ""),
        week=_optional_int(entry.get("week")),
        status=status,
        stage=str(entry.get("stage") or "完成"),
        progress=float(1.0 if entry.get("progress") is None else entry["progress"]),
        message=str(entry.get("message") or f"已从{ctx.origin_label}导入"),
        error=str(entry.get("error") or ""),
        started_at=float(entry.get("started_at") or time.time()),
        agent=str(entry.get("agent") or ""),
        agent_model=str(entry.get("agent_model") or ""),
        owner=ctx.owner,
        timings=timings,
        messages=_sanitize_messages(list(entry.get("messages") or [])),
        revision=max(1, int(entry.get("revision") or 1)),
        options=options,
        result=result,
    )
    return job, result


def _restore_versions(ctx: _ImportContext, versions: NoteVersions, job_id: str, raw_versions: object) -> int:
    """按版本号顺序把包内的笔记版本写回版本库，返回成功还原的数量。"""
    restored = 0
    if not isinstance(raw_versions, list):
        return restored
    for ver in sorted(
        (item for item in raw_versions if isinstance(item, dict)),
        key=lambda item: int(item.get("version") or 0),
    ):
        detailed_arc = str(ver.get("detailed_file") or "")
        if not detailed_arc or detailed_arc not in ctx.names:
            continue
        detailed_bytes = _read_zip_member(ctx.archive, detailed_arc, ctx.budget)
        brief_arc = str(ver.get("brief_file") or "")
        brief_bytes = (
            _read_zip_member(ctx.archive, brief_arc, ctx.budget) if brief_arc and brief_arc in ctx.names else None
        )
        versions.import_version(
            job_id,
            detailed_bytes,
            brief_bytes,
            str(ver.get("label") or "导入"),
            str(ver.get("model") or ""),
            float(ver["created_at"]) if ver.get("created_at") is not None else None,
        )
        restored += 1
    return restored


def _import_versions(
    ctx: _ImportContext, entry: UntrustedJson, job: Job, result: JobResult, *, overwrite: bool
) -> None:
    versions = ctx.manager.versions
    if overwrite:
        versions.discard(job.id)
    restored = _restore_versions(ctx, versions, job.id, entry.get("versions") or [])
    # 包里没有版本历史时，用当前笔记补一条，保证导入后版本列表不为空
    if restored == 0 and result.detailed_notes and result.detailed_notes.is_file():
        ctx.manager.record_version(job, f"从{ctx.origin_label}导入")


def _undo_install(staging: Path, target_dir: Path, replaced: Path | None) -> None:
    try:
        _rename_dir(target_dir, staging)  # 换回暂存位置，由调用方清理
        if replaced is not None:
            _rename_dir(replaced, target_dir)
    except OSError:  # 尽力还原；原始错误由调用方抛出
        pass


def _install_entry(
    ctx: _ImportContext,
    entry: UntrustedJson,
    target: _ImportTarget,
    staging: Path,
    *,
    title: str,
    job_course: str,
    session_id: str,
) -> tuple[Job | None, JobResult | None]:
    """在管理器锁内把暂存目录换到目标位置并登记任务；要覆盖的课次此时已在运行则返回 (None, None)。

    解压可能要几十秒，期间不能持锁；而「目标课次没在运行」必须和换目录、替换任务记录在同一把锁里确认，
    否则这期间被重新运行的课次，输出目录会被整个换掉。
    """
    existing = target.existing
    with ctx.manager.locked():
        if target.overwrite and existing is not None and existing.busy():
            return None, None
        replaced = _install_staged(staging, target.target_dir, replace_existing=target.overwrite)
        try:
            job_id = existing.id if (target.overwrite and existing is not None) else uuid.uuid4().hex[:12]
            job, result = _job_from_entry(
                ctx,
                entry,
                job_id=job_id,
                target_dir=target.target_dir,
                title=title,
                job_course=job_course,
                session_id=session_id,
            )
            job.files = collect_files(result)
            job.log(f"已从{ctx.origin_label}导入")
            ctx.manager.save_job(job, replace_existing=True)
            ctx.manager.jobs[job.id] = job
        except BaseException:
            _undo_install(staging, target.target_dir, replaced)  # 记录没存上：目录也换回去
            raise
    if replaced is not None:
        shutil.rmtree(replaced, ignore_errors=True)
    return job, result


def _import_entry(ctx: _ImportContext, entry: object) -> None:
    """导入清单中的一个课次，结果记入 ``ctx.report``。"""
    if not isinstance(entry, dict) or not entry.get("key"):
        raise InvalidRequest("产物包课次清单格式无效")
    key = str(entry["key"])
    title = str(entry.get("title") or "未命名课次")
    job_course = str(entry.get("course") or ctx.course.get("course") or ctx.course.get("title") or "")
    session_id = str(entry.get("session_id") or "")

    target = _plan_target(ctx, entry, key, title, job_course, session_id)
    if target.skip_reason:
        ctx.report.skipped.append({"title": title, "session_id": session_id, "reason": target.skip_reason})
        return

    stage_items = _read_stage_cache(ctx.archive, key, entry.get("stage_cache"), ctx.names, ctx.budget)
    staging = _stage_job_files(ctx.archive, key, list(entry.get("files") or []), target.target_dir, ctx.budget)
    try:
        job, result = _install_entry(
            ctx,
            entry,
            target,
            staging,
            title=title,
            job_course=job_course,
            session_id="" if (ctx.conflict == "copy" and target.is_conflict) else session_id,
        )
    finally:
        shutil.rmtree(staging, ignore_errors=True)
    if job is None or result is None:
        ctx.report.skipped.append({"title": title, "session_id": session_id, "reason": "目标课次正在处理中，无法覆盖"})
        return

    if stage_items:
        _, cache_warnings = restore_stage_cache(ctx.manager, job, stage_items, replace=target.overwrite)
        ctx.report.warnings.extend(f"「{title}」{message}" for message in cache_warnings)

    _import_versions(ctx, entry, job, result, overwrite=target.overwrite)

    _merge_course_session(ctx.course, job)
    snap = job.snapshot(0)
    (ctx.report.overwritten if target.overwrite else ctx.report.imported).append(snap)


def _save_imported_course(
    manager: JobManager, course: CourseRecord, existed_before: bool, report: _ImportReport
) -> CourseView | None:
    """有课次落地时保存课程记录；返回写入后的课程视图，没有变化且课程原本不存在时为 None。"""
    if report.imported or report.overwritten:
        course["updated_at"] = time.time()
        with manager.locked():
            manager.store.save_course(course)
            manager.courses[course["id"]] = course
        return manager.course_snapshot(course)
    if existed_before:
        return manager.course_snapshot(manager.courses[course["id"]])
    return None


def import_bundle(
    manager: JobManager,
    bundle_path: Path,
    *,
    owner: str = "local",
    root: Path,
    conflict: str = "skip",
    server_mode: bool = False,
    is_admin: bool = True,
    origin_label: str = "产物包",
) -> ImportSummary:
    """校验并导入 .c2m.zip 课程产物包到目标 Hub。"""
    if conflict not in CONFLICT_MODES:
        raise InvalidRequest(f"不支持的冲突处理策略：{conflict!r}，可选 {', '.join(CONFLICT_MODES)}")
    bundle_path = Path(bundle_path)
    _check_bundle_file(bundle_path)

    root = Path(root).expanduser().resolve()
    root.mkdir(parents=True, exist_ok=True)
    budget = [MAX_UNCOMPRESSED_BYTES]

    with _open_bundle(bundle_path) as archive:
        names, raw_jobs, course_meta = _read_manifest(archive, budget)
        first = raw_jobs[0] if isinstance(raw_jobs[0], dict) else {}
        first_title = str(first.get("course") or first.get("title") or "导入课程")
        course = _match_course(manager, owner, root, course_meta, first_title)
        existed_before = course["id"] in manager.courses

        ctx = _ImportContext(
            manager=manager,
            owner=owner,
            root=root,
            conflict=conflict,
            server_mode=server_mode,
            is_admin=is_admin,
            origin_label=origin_label,
            archive=archive,
            names=names,
            budget=budget,
            course=course,
        )
        report = ctx.report
        try:
            for entry in raw_jobs:
                _import_entry(ctx, entry)
        except BaseException:
            # 后面的课次失败时，前面已经落地的课次照样保留，课程记录也要存下来，
            # 否则它们指向一个不存在的 course_id，成了列表里看不到的孤儿任务
            if report.imported or report.overwritten:
                _save_imported_course(manager, course, existed_before, report)
            raise
        return {
            "course": _save_imported_course(manager, course, existed_before, report),
            "imported": report.imported,
            "overwritten": report.overwritten,
            "skipped": report.skipped,
            "warnings": report.warnings,
        }
