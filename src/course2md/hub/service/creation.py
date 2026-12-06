"""创建任务：把解析出的课次展开为任务并提交。"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from ...config import (
    AsrConfig,
    LlmConfig,
    default_agent,
    default_delete_node_video,
    default_delete_video,
    default_detail,
    default_formats,
    default_frame_interval,
    default_frames,
    default_term_start,
)
from ...core.accounts import LOCAL_USER, User
from ...errors import InvalidRequest
from ...jobs.job import ACTIVE_STATUSES, ConfirmationRequired, Job
from ...jobs.manager import FORMATS, JobManager
from ...jobs.sessions import describe_sessions, existing_result, resolver_fields, session_folder
from ...resolvers import (
    ResolverError,
    get_resolver,
    parse_date,
    public_source,
    resolve_term_start,
    week_of,
)
from ...resolvers.base import SessionInfo
from ...stages.options import JobOptions
from ...util.text import safe_name
from ..access import Forbidden, server_mode
from ..plugins import ensure_ready
from .common import get_course, output_root, parse_until
from .server_config import resolve_frame_selector
from .sources import check_source, list_sessions, stored_sessions


def _wanted_session_ids(body: dict) -> list[str]:
    """请求里要处理的课次编号，去重并保持顺序；兼容单个 session_id。"""
    wanted = body.get("session_ids")
    if isinstance(wanted, list):
        wanted = [str(item).strip() for item in wanted if str(item).strip()]
    else:
        wanted = []
    if not wanted and body.get("session_id"):
        wanted = [str(body["session_id"])]
    return list(dict.fromkeys(wanted))


def _load_sessions(
    manager: JobManager, body: dict, source: str, user: User, wanted: list[str]
) -> tuple[Any, str, list[SessionInfo], Exception | None]:
    """解析来源并列出课次；解析失败时不立刻抛出，由调用方决定是否因指定了课次而报错。"""
    sessions: list[SessionInfo] = []
    resolver: Any = None
    resolver_name = ""
    failure: Exception | None = None
    try:
        resolver = get_resolver(source)
        resolver_name = resolver.name
        check_source(manager, user, resolver_name)
        sessions = (
            stored_sessions(manager, body, source, user, wanted) if server_mode(manager) else []
        ) or list_sessions(manager, source, resolver, user)
    except (ResolverError, OSError) as exc:
        failure = exc
    return resolver, resolver_name, sessions, failure


def _pick_sessions(wanted: list[str], sessions: list[SessionInfo], failure: Exception | None) -> list[SessionInfo]:
    """按请求挑出课次；未指定时取最新一节，没有课次时返回空列表。"""
    if wanted:
        if not sessions:
            raise failure or ResolverError("没有查到任何课次，请重新解析来源")
        known = {session.session_id: session for session in sessions}
        missing = [session_id for session_id in wanted if session_id not in known]
        if missing:
            raise ResolverError("课次列表已更新，请重新解析来源后再试")
        return [known[session_id] for session_id in wanted]
    if sessions:
        return [sessions[0]]
    return []


def _build_targets(
    body: dict, source: str, root: Path, picked: list[SessionInfo], term_start: Any
) -> list[dict[str, Any]]:
    """把挑出的课次变成带输出目录的目标；没有课次时按来源生成单个目标，并保证目录互不相同。"""
    targets: list[dict[str, Any]] = []
    for session in picked:
        day = parse_date(session.date)
        week = week_of(day, term_start) if day and term_start else None
        course = session.course or (body.get("course") or "").strip()
        folder = root / safe_name(course, "未分类") / safe_name(session_folder(session, course), "session")
        targets.append(
            {
                "id": uuid.uuid4().hex[:12],
                "session_id": session.session_id,
                "title": session.title,
                "course": course,
                "date": session.date,
                "week": week,
                "folder": folder,
            }
        )
    if not targets:
        title = body.get("title") or safe_name(Path(source.split("?", maxsplit=1)[0]).stem or "course")
        targets.append(
            {
                "id": uuid.uuid4().hex[:12],
                "session_id": None,
                "title": title,
                "course": (body.get("course") or "").strip(),
                "date": "",
                "week": None,
                "folder": None,
            }
        )
    for target in targets:
        if target["folder"] is None:
            target["folder"] = root / f"{safe_name(target['title'])}-{target['id']}"
    folders = [target["folder"] for target in targets]
    if len(set(folders)) != len(folders):
        raise InvalidRequest("选中的课次指向同一个输出目录，请只保留一个")
    return targets


def _resolve_targets(
    manager: JobManager, body: dict, source: str, root: Path, user: User
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """解析来源并展开目标，返回目标与课程记录字段。

    这一步可能访问课程平台，服务器上还要等节点回传（最长 ``SESSIONS_WAIT_SECONDS``），
    因此不能在管理器锁内执行，否则期间所有任务的调度、列表和进度都会卡住。
    """
    wanted = _wanted_session_ids(body)
    resolver, resolver_name, sessions, failure = _load_sessions(manager, body, source, user, wanted)

    hint = next((session.meta.get("term_start") for session in sessions if session.meta.get("term_start")), "")
    term_start, _ = resolve_term_start(
        body.get("term_start") or default_term_start(), hint, [session.date for session in sessions]
    )

    picked = _pick_sessions(wanted, sessions, failure)
    targets = _build_targets(body, source, root, picked, term_start)
    resolved = {
        **describe_sessions(sessions, root, body.get("term_start", "")),
        **(resolver_fields(resolver, source) if resolver_name else {"resolver": ""}),
    }
    if not resolved["course"]:
        resolved["course"] = targets[0]["course"] or targets[0]["title"]
    return targets, resolved


def _attach_course(
    manager: JobManager, body: dict, source: str, root: Path, user: User, targets: list[dict], resolved: dict
) -> None:
    course = manager.remember_course(source, root, resolved, body.get("course_id", ""), owner=user.id)
    for target in targets:
        target["course_id"] = course["id"]


def create_targets(manager: JobManager, body: dict, source: str, root: Path, user: User = LOCAL_USER) -> list[dict]:
    """把请求里的课次展开成「一个课次一个任务」的目标列表。"""
    targets, resolved = _resolve_targets(manager, body, source, root, user)
    _attach_course(manager, body, source, root, user, targets, resolved)
    return targets


def _parse_formats(body: dict) -> tuple[str, ...]:
    formats = body.get("formats") or default_formats()
    if not isinstance(formats, (list, tuple)):
        raise InvalidRequest("输出格式必须是列表")
    formats = tuple(dict.fromkeys(str(item).strip() for item in formats))
    unknown = [item for item in formats if item not in FORMATS]
    if unknown:
        raise InvalidRequest(f"不支持的输出格式：{', '.join(unknown)}，可选 {', '.join(FORMATS)}")
    return formats


def _parse_frame_interval(body: dict) -> float:
    try:
        frame_interval = float(body.get("frame_interval", default_frame_interval()))
    except (TypeError, ValueError):
        raise InvalidRequest("画面采样间隔必须是数字") from None
    if not 0 < frame_interval < float("inf"):
        raise InvalidRequest("画面采样间隔必须为大于 0 的有限秒数")
    return frame_interval


def _parse_llm_base(body: dict, llm_env: LlmConfig) -> str:
    llm_base = str(body.get("llm_base") or llm_env.base_url).strip()
    address = urlparse(llm_base)
    if address.scheme not in ("http", "https") or not address.netloc:
        raise InvalidRequest("大模型接口地址必须是 http(s) 链接")
    return llm_base


def _build_asr(body: dict, asr_env: AsrConfig) -> AsrConfig:
    device = body.get("device") or asr_env.device
    if device not in ("cuda", "cpu"):
        raise InvalidRequest("转写设备只能是 cuda 或 cpu")
    return replace(
        asr_env,
        model=body.get("model") or asr_env.model,
        device=device,
        compute_type=body.get("compute_type")
        or (asr_env.compute_type if device == asr_env.device else ("int8_float16" if device == "cuda" else "int8")),
    )


def _resolve_agent(manager: JobManager, body: dict, restricted: bool) -> Any:
    from ...agents import AgentError

    provider, model = body.get("agent_provider"), body.get("agent_model")
    if not all(value is None or isinstance(value, str) for value in (provider, model)):
        raise InvalidRequest("Agent 提供商与模型必须是文字")
    try:
        agent = default_agent(body.get("agent"), provider=provider, model=model)
    except AgentError as exc:
        raise InvalidRequest(str(exc)) from None
    if restricted and agent.command:
        raise Forbidden("服务器上不能运行自定义整理命令，请选择 dsh、codex 或内置整理")
    if agent.preset and not agent.resolved_command() and not server_mode(manager):
        # 服务器上 Agent 通常装在计算节点而不是 Hub，交给有 agent:<名称> 能力的节点执行
        raise InvalidRequest(f"找不到 {agent.preset}，请安装对应 CLI 或检查启动路径配置")
    return agent


def _parse_views(body: dict) -> list[int] | None:
    views = body.get("views") or None
    if views:
        if not isinstance(views, list) or not all(str(v).isdecimal() and int(v) > 0 for v in views):
            raise InvalidRequest("机位编号必须是正整数列表")
        views = [int(v) for v in views]
    return views


def _ensure_not_running(manager: JobManager, targets: list[dict[str, Any]]) -> None:
    for target in targets:
        for current in manager.jobs.values():
            if current.out_dir == target["folder"] and current.status in ACTIVE_STATUSES:
                raise InvalidRequest(f"「{current.title}」正在整理中，请等待当前任务完成")


def _require_overwrite_confirmation(body: dict, targets: list[dict[str, Any]]) -> None:
    """目标目录里已有整理结果且请求未带 overwrite 时，要求用户确认后再覆盖。"""
    existing = []
    for target in targets:
        found = existing_result(target["folder"])
        if found:
            existing.append(
                {
                    **found,
                    "session_id": target["session_id"] or "",
                    "title": target["title"],
                    "date": target["date"],
                    "week": target["week"],
                }
            )
    if existing and not body.get("overwrite"):
        raise ConfirmationRequired(
            {
                "error": f"有 {len(existing)} 个课次已存在整理结果，确认后才会覆盖",
                "requires_confirmation": True,
                "existing": existing,
                "selected": [
                    {"session_id": target["session_id"] or "", "title": target["title"]} for target in targets
                ],
            }
        )


def _drop_finished_jobs(manager: JobManager, targets: list[dict[str, Any]]) -> None:
    """清掉同一输出目录下已结束的旧任务，新任务提交后不会与它们并存。"""
    for target in targets:
        for current in list(manager.jobs.values()):
            if current.out_dir == target["folder"] and current.status not in ACTIVE_STATUSES:
                manager.jobs.pop(current.id, None)


@dataclass(frozen=True)
class _SharedOptions:
    """所有目标共用的、已校验过的任务选项。"""

    formats: tuple[str, ...]
    views: list[int] | None
    frame_interval: float
    frame_selector: str
    asr: AsrConfig
    llm_env: LlmConfig
    llm_base: str
    agent: Any
    until: str


def _submit_targets(
    manager: JobManager, body: dict, user: User, source: str, targets: list[dict[str, Any]], shared: _SharedOptions
) -> dict:
    """每个目标建一个任务并提交，返回接口响应。"""
    agent = shared.agent
    llm_env = shared.llm_env
    jobs: list[Job] = []
    snapshots: list[dict] = []
    for target in targets:
        job = Job(
            id=target["id"],
            source=source,
            title=target["title"],
            out_dir=target["folder"],
            course=target["course"],
            course_id=target["course_id"],
            session_id=target["session_id"] or "",
            session_date=target["date"],
            week=target["week"],
            agent=agent.preset or ("custom" if agent.command else "builtin"),
            agent_model=agent.label,
            owner=user.id,
        )
        options = JobOptions(
            source=source,
            out_dir=job.out_dir,
            formats=shared.formats,
            session_id=target["session_id"],
            views=shared.views,
            course=target["course"],
            session_date=target["date"],
            week=target["week"],
            ai=bool(body.get("ai", body.get("refine", True))),
            proofread=bool(body.get("proofread", True)),
            detail=bool(body.get("detail", default_detail())),
            frames=bool(body.get("frames", default_frames())),
            frame_interval=shared.frame_interval,
            frame_selector=shared.frame_selector,
            asr=shared.asr,
            llm=replace(llm_env, model=body.get("llm_model") or llm_env.model, base_url=shared.llm_base),
            agent=agent,
            keep_audio=bool(body.get("keep_audio")),
            delete_video=bool(body.get("delete_video", default_delete_video())),
            delete_node_video=bool(body.get("delete_node_video", default_delete_node_video())),
            until=shared.until,
        )
        manager.submit(job, options)
        job.log(f"任务已提交：{public_source(source)[:100]}")
        jobs.append(job)
        snapshots.append(job.snapshot(0))
    course = manager.courses[jobs[0].course_id]
    return {"jobs": snapshots, "id": jobs[0].id, "job": snapshots[0], "course": manager.course_snapshot(course)}


@dataclass(frozen=True)
class _Prepared:
    """在锁外校验、解析完成的创建请求。"""

    source: str
    root: Path
    targets: list[dict[str, Any]]
    resolved: dict[str, Any]
    shared: _SharedOptions


def _prepare(manager: JobManager, body: dict, user: User) -> _Prepared:
    """校验请求并解析来源；不持有管理器锁。"""
    ensure_ready()
    source = (body.get("source") or "").strip()
    if not source:
        raise InvalidRequest("请先填写链接或路径")
    asr_env, llm_env = AsrConfig.from_env(), LlmConfig.from_env()
    root = output_root(manager, user, body.get("out_dir"))
    restricted = server_mode(manager) and not user.is_admin
    if restricted and body.get("llm_base") and str(body["llm_base"]).strip() != llm_env.base_url:
        raise Forbidden("服务器上只能使用管理员配置的大模型接口")
    with manager.locked():
        if body.get("course_id") and body["course_id"] in manager.courses:
            get_course(manager, body["course_id"], user)
    formats = _parse_formats(body)
    frame_interval = _parse_frame_interval(body)
    llm_base = _parse_llm_base(body, llm_env)
    asr = _build_asr(body, asr_env)
    agent = _resolve_agent(manager, body, restricted)
    frame_selector = resolve_frame_selector(manager, body.get("frame_selector"))
    views = _parse_views(body)
    until = parse_until(body.get("until"))

    targets, resolved = _resolve_targets(manager, body, source, root, user)
    shared = _SharedOptions(formats, views, frame_interval, frame_selector, asr, llm_env, llm_base, agent, until)
    return _Prepared(source, root, targets, resolved, shared)


def create_job(manager: JobManager, body: dict, user: User = LOCAL_USER) -> dict:
    prepared = _prepare(manager, body, user)
    # 锁内只做与其它请求互相影响的部分：检查正在运行的任务、登记课程、提交
    with manager.locked():
        targets = prepared.targets
        _ensure_not_running(manager, targets)
        _require_overwrite_confirmation(body, targets)
        _attach_course(manager, body, prepared.source, prepared.root, user, targets, prepared.resolved)
        _drop_finished_jobs(manager, targets)
        return _submit_targets(manager, body, user, prepared.source, targets, prepared.shared)
