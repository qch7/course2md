"""一次性迁移：把旧布局的课次目录升级到现行布局。

旧布局：转写稿（``.srt`` / ``.txt`` / ``.md`` / ``.meta.json``）在课次目录顶层，笔记在 ``notes/`` 下，
叫 ``<主音轨名>.notes.md`` / ``.brief.md``，配图在 ``<主音轨名>.assets/``，压缩包是 ``<主音轨名>.notes.zip``。
现行布局：顶层只有 ``课程名_日期_详细笔记.md`` / ``_缩略笔记.md`` 与 ``job.json``，转写稿在 ``transcripts/``，
配图与压缩包在 ``notes/`` 下（见 ``course2md.util.note_files``）。

先停掉 Hub，再运行::

    uv run python scripts/migrate_course_layout.py            # 演练：只列出会做什么，不改课次数据
    uv run python scripts/migrate_course_layout.py --apply    # 执行

除了目录里的文件，库里凡是记着旧路径的地方都会同步改：课次记录、输出与整理阶段的缓存、笔记版本快照、
``job.json`` 与整理工作区的 ``context.json``。可以重复运行，已经迁移过的课次不会再动。
旧命名只出现在这个脚本里，``course2md`` 包本身不再识别旧布局；旧版本导出的 ``.c2m.zip`` 导入后，再运行一次即可。
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
import time
import uuid
from collections.abc import Callable
from contextlib import closing
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import quote

from sqlalchemy import select, update

from course2md.config import default_out_dir, env
from course2md.core import Database, TaskQueue
from course2md.core.models import ArtifactRow, NoteVersionRow, TaskRow
from course2md.jobs.job import ACTIVE_STATUSES, collect_files
from course2md.jobs.sessions import existing_result
from course2md.jobs.workspace_store import WorkspaceStore
from course2md.pipeline import JobResult
from course2md.refine.lesson import write_note_bundle
from course2md.stages.artifacts import Notes
from course2md.stages.codec import decode
from course2md.stages.executor import cached_files_exist
from course2md.stages.organize import OrganizeStage
from course2md.stages.output import TRANSCRIPT_DIR, TRANSCRIPT_FORMATS, OutputStage
from course2md.storage import LocalFileStore, canonical_json
from course2md.util.note_files import (
    ASSETS_DIR,
    BRIEF_SUFFIX,
    DETAILED_SUFFIX,
    SUPPORT_DIR,
    NotePaths,
    new_note_paths,
    note_base,
    note_title,
)

LEGACY_DETAILED = ".notes.md"
LEGACY_BRIEF = ".brief.md"
LEGACY_BUNDLE = ".notes.zip"
LEGACY_ASSETS = ".assets"
META_SUFFIX = ".meta.json"
MANIFEST = "job.json"
CACHED_STAGES = (OutputStage.name, OrganizeStage.name)  # 缓存里记着转写稿与笔记绝对路径的阶段


class MigrationError(Exception):
    """某个课次无法迁移，需要人工处理；消息写清原因。"""


@dataclass(frozen=True)
class Layout:
    """一个课次迁移前后的命名。stem 是旧笔记名（主音轨名），只转写完还没有笔记时为空。"""

    out_dir: Path
    stem: str = ""
    base: str = ""
    title: str = ""

    @property
    def notes_dir(self) -> Path:
        return self.out_dir / SUPPORT_DIR

    @property
    def new(self) -> NotePaths:
        return new_note_paths(self.out_dir, self.base)

    def legacy(self, suffix: str) -> Path:
        return self.notes_dir / f"{self.stem}{suffix}"


@dataclass
class Step:
    label: str
    run: Callable[[], None]


@dataclass
class Context:
    """一次运行共用的库连接、备份位置与改动记录。"""

    root: Path
    apply: bool
    store: WorkspaceStore
    queue: TaskQueue
    objects: LocalFileStore
    backup_dir: Path
    moves: list[dict[str, str]] = field(default_factory=list)

    def backup(self, path: Path) -> None:
        """改写或删除前把文件原样存一份，位置沿用它相对输出根目录的路径。"""
        try:
            target = self.backup_dir / path.relative_to(self.root)
        except ValueError:
            target = self.backup_dir / "outside" / path.name
        if not target.exists():
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(path.read_bytes())

    def moved(self, source: Path, target: Path) -> None:
        self.moves.append({"from": str(source), "to": str(target)})


# ---------------------------------------------------------------- 纯函数：路径与正文改写
def relocate(layout: Layout, path: Path) -> Path | None:
    """旧路径对应的新路径；不需要搬动的返回 None。只看名字，不看文件还在不在，中断后重跑才能补齐库里的改动。"""
    if path.parent == layout.out_dir:
        return _relocate_top_level(layout, path.name)
    if layout.stem and path.parent == layout.notes_dir:
        if path.name == f"{layout.stem}{LEGACY_DETAILED}":
            return layout.new.detailed
        if path.name == f"{layout.stem}{LEGACY_BRIEF}":
            return layout.new.brief
    return None


def _relocate_top_level(layout: Layout, name: str) -> Path | None:
    if name == MANIFEST or name.endswith((DETAILED_SUFFIX, BRIEF_SUFFIX)):
        return None
    if name.endswith(META_SUFFIX) or name.rpartition(".")[2] in TRANSCRIPT_FORMATS:
        return layout.out_dir / TRANSCRIPT_DIR / name
    return None


def remap_paths(value: Any, layout: Layout) -> Any:
    """把 JSON 结构里所有指向旧位置的路径字符串换成新位置，其余原样保留。"""
    if isinstance(value, str):
        return _remap_string(value, layout)
    if isinstance(value, list):
        return [remap_paths(item, layout) for item in value]
    if isinstance(value, dict):
        return {key: remap_paths(item, layout) for key, item in value.items()}
    return value


def _remap_string(raw: str, layout: Layout) -> str:
    # 路径一定带分隔符且不会太长；挡掉转写正文之类的长文本，省得逐条构造 Path
    if len(raw) > 1024 or "\n" in raw or ("/" not in raw and "\\" not in raw):
        return raw
    target = relocate(layout, Path(raw))
    if target is None:
        return raw
    return str(target) if "\\" in raw else target.as_posix()


def upgrade_note_text(text: str, *, stem: str, base: str, title: str) -> str:
    """旧笔记正文改成现行写法：配图链接、缩略版里指向详细版的链接、一级标题。

    标题只在首行确实是 ``# <旧名> · 详细版/缩略版`` 时才换，追问时被改写过的标题保持原样。
    Windows 上旧笔记是 CRLF 换行，首行末尾带 ``\\r``，行尾原样保留。
    """
    assets = f"{SUPPORT_DIR}/{ASSETS_DIR}/"
    for old in (quote(f"{stem}{LEGACY_ASSETS}/", safe="/"), f"{stem}{LEGACY_ASSETS}/"):
        text = text.replace(old, assets)
    text = text.replace(f"](<{stem}{LEGACY_DETAILED}>)", f"](<{base}{DETAILED_SUFFIX}>)")
    first, newline, rest = text.partition("\n")
    for tail in ("详细版", "缩略版"):
        if first.removesuffix("\r") == f"# {stem} · {tail}":
            first = first.replace(f"# {stem} · {tail}", f"# {title} · {tail}", 1)
    return first + newline + rest


# ---------------------------------------------------------------- 文件操作
def _write_text(path: Path, text: str) -> None:
    temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex}.part")
    try:
        temporary.write_text(text, encoding="utf-8")
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def _move(ctx: Context, source: Path, target: Path) -> None:
    if target.exists():
        raise MigrationError(f"目标已存在，不覆盖：{target}")
    target.parent.mkdir(parents=True, exist_ok=True)
    source.rename(target)
    ctx.moved(source, target)


def _merge_dir(ctx: Context, source: Path, target: Path) -> None:
    """整个目录改名；目标已存在时逐个文件并入（配图名带内容摘要，同名即同内容）。"""
    if not target.exists():
        _move(ctx, source, target)
        return
    for child in sorted(source.iterdir()):
        if (target / child.name).exists():
            child.unlink()
        else:
            _move(ctx, child, target / child.name)
    source.rmdir()


# ---------------------------------------------------------------- 各部分的迁移步骤
def _transcript_steps(ctx: Context, layout: Layout) -> list[Step]:
    stems = {path.name.removesuffix(META_SUFFIX) for path in layout.out_dir.glob(f"*{META_SUFFIX}")}
    names = {f"{stem}.{fmt}" for stem in stems for fmt in TRANSCRIPT_FORMATS} | {
        f"{stem}{META_SUFFIX}" for stem in stems
    }
    pairs = []
    for name in sorted(names):
        source = layout.out_dir / name
        target = relocate(layout, source)
        if source.is_file() and target is not None:
            pairs.append((source, target))
    if not pairs:
        return []

    def run() -> None:
        for source, target in pairs:
            _move(ctx, source, target)

    return [Step(f"转写稿 {len(pairs)} 个移入 {TRANSCRIPT_DIR}/", run)]


def _asset_steps(ctx: Context, layout: Layout) -> list[Step]:
    source = layout.legacy(LEGACY_ASSETS)
    if not layout.stem or not source.is_dir():
        return []
    target = layout.notes_dir / ASSETS_DIR
    return [Step(f"配图目录 {source.name} -> {SUPPORT_DIR}/{ASSETS_DIR}", lambda: _merge_dir(ctx, source, target))]


def _note_steps(ctx: Context, layout: Layout) -> list[Step]:
    if not layout.stem:
        return []
    new = layout.new
    steps = []
    for source, target in ((layout.legacy(LEGACY_DETAILED), new.detailed), (layout.legacy(LEGACY_BRIEF), new.brief)):
        if not source.is_file():
            continue
        if target.exists():
            raise MigrationError(f"新笔记已存在：{target.name}（旧笔记 {source.name} 请核对后手工删除，再重新运行）")
        steps.append(Step(f"笔记 {source.name} -> {target.name}", _note_mover(ctx, layout, source, target)))
    return steps


def _note_mover(ctx: Context, layout: Layout, source: Path, target: Path) -> Callable[[], None]:
    def run() -> None:
        ctx.backup(source)
        text = upgrade_note_text(
            source.read_text(encoding="utf-8"), stem=layout.stem, base=layout.base, title=layout.title
        )
        _write_text(target, text)
        source.unlink()
        ctx.moved(source, target)

    return run


def _bundle_steps(ctx: Context, layout: Layout) -> list[Step]:
    """旧压缩包删掉，按新的笔记与配图目录重新打包；旧锁文件一并清掉。"""
    if not layout.stem:
        return []
    leftovers = [layout.legacy(LEGACY_BUNDLE), layout.legacy(f"{LEGACY_DETAILED}.lock")]
    old_notes = [layout.legacy(LEGACY_DETAILED), layout.legacy(LEGACY_BRIEF)]
    if not any(path.exists() for path in (*leftovers, *old_notes)):
        return []
    new = layout.new

    def run() -> None:
        assets = sorted(path for path in (layout.notes_dir / ASSETS_DIR).glob("*") if path.is_file())
        if new.detailed.is_file() and new.brief.is_file():
            write_note_bundle(new, assets)
        for path in leftovers:
            path.unlink(missing_ok=True)

    return [Step(f"重新打包 {SUPPORT_DIR}/{new.bundle.name}，删除旧压缩包", run)]


def _context_steps(layout: Layout) -> list[Step]:
    """整理工作区的 context.json 里记着标题，追问时会再读到，换成新标题。"""
    if not layout.stem or layout.title == layout.stem:
        return []
    pending = []
    for path in sorted((layout.notes_dir / "agent-workspace").glob("*/context.json")):
        data = json.loads(path.read_text(encoding="utf-8"))
        if data.get("title") == layout.stem:
            pending.append((path, data))
    if not pending:
        return []

    def run() -> None:
        for path, data in pending:
            data["title"] = layout.title
            _write_text(path, json.dumps(data, ensure_ascii=False, indent=2) + "\n")

    return [Step(f"整理工作区标题改为「{layout.title}」（{len(pending)} 处）", run)]


def _manifest_steps(ctx: Context, layout: Layout) -> list[Step]:
    path = layout.out_dir / MANIFEST
    if not path.is_file():
        return []
    old = json.loads(path.read_text(encoding="utf-8"))
    new = remap_paths(old, layout)
    if new == old:
        return []

    def run() -> None:
        ctx.backup(path)
        _write_text(path, json.dumps(new, ensure_ascii=False, indent=2) + "\n")

    return [Step(f"改写 {MANIFEST} 里的路径", run)]


def _stage_cache_steps(ctx: Context, layout: Layout, job_id: str) -> list[Step]:
    """阶段缓存按内容寻址：路径改了摘要就变，要存成新对象并让任务与产物记录改指向它；旧对象由 GC 回收。"""
    changes: dict[str, Any] = {}
    for task in ctx.queue.tasks_for_job(job_id):
        digest = task["result"]
        if task["stage"] not in CACHED_STAGES or not digest or digest in changes:
            continue
        try:
            old = ctx.queue.output(task)
        except OSError:
            continue  # 对象已被回收，这条缓存本来就用不了
        new = remap_paths(old, layout)
        if new != old:
            changes[digest] = new
    if not changes:
        return []

    def run() -> None:
        for old_digest, content in changes.items():
            data = canonical_json(content)
            new_digest = ctx.objects.put_bytes(data)
            with ctx.queue.db.session() as session:
                session.execute(
                    update(TaskRow)
                    .where(TaskRow.job_id == job_id, TaskRow.result == old_digest)
                    .values(result=new_digest)
                )
                session.execute(
                    update(ArtifactRow)
                    .where(ArtifactRow.job_id == job_id, ArtifactRow.digest == old_digest)
                    .values(digest=new_digest, size=len(data))
                )

    return [Step(f"改写阶段缓存里的路径（{len(changes)} 条）", run)]


def _upgraded_snapshot(ctx: Context, layout: Layout, digest: str) -> str | None:
    text = ctx.objects.get_bytes(digest).decode("utf-8")
    upgraded = upgrade_note_text(text, stem=layout.stem, base=layout.base, title=layout.title)
    return upgraded if upgraded != text else None


def _version_steps(ctx: Context, layout: Layout, job_id: str) -> list[Step]:
    """版本快照也带着旧配图链接，恢复旧版本时是原样写回，不改就会断图。"""
    if not layout.stem:
        return []
    changes: list[tuple[int, str | None, str | None]] = []
    with ctx.queue.db.session() as session:
        for row in session.scalars(select(NoteVersionRow).where(NoteVersionRow.job_id == job_id)):
            detailed = _upgraded_snapshot(ctx, layout, row.detailed)
            brief = _upgraded_snapshot(ctx, layout, row.brief) if row.brief else None
            if detailed is not None or brief is not None:
                changes.append((row.id, detailed, brief))
    if not changes:
        return []

    def run() -> None:
        with ctx.queue.db.session() as session:
            for row_id, detailed, brief in changes:
                row = session.get(NoteVersionRow, row_id)
                if row is None:
                    continue
                if detailed is not None:
                    row.detailed = ctx.objects.put_bytes(detailed.encode("utf-8"))
                if brief is not None:
                    row.brief = ctx.objects.put_bytes(brief.encode("utf-8"))

    return [Step(f"改写笔记版本快照（{len(changes)} 个版本）", run)]


def _stale_listing(layout: Layout, record: dict[str, Any]) -> bool:
    """记录里缓存的产物清单是否还列着旧位置的文件。"""
    for item in record.get("files") or []:
        rel = item.get("rel", "")
        if relocate(layout, layout.out_dir / rel) is not None or f"{LEGACY_ASSETS}/" in rel:
            return True
    return False


def _refreshed_listing(layout: Layout, record: dict[str, Any]) -> list[dict[str, str]]:
    """按目录现状重新生成产物清单（载入课次时本来就会这样重算，这里让库里的那份也跟上）。"""
    result = record.get("result") or {}
    paths = {key: Path(result[key]) if result.get(key) else None for key in ("notes", "detailed_notes", "brief_notes")}
    return collect_files(JobResult(layout.out_dir, **paths))


def _record_steps(ctx: Context, layout: Layout, record: dict[str, Any]) -> list[Step]:
    """课次记录放在最后改：旧笔记名要靠它找回，前面哪一步中断，重跑时都还能认出这是个旧课次。"""
    new = remap_paths(record, layout)
    if new == record and not _stale_listing(layout, record):
        return []

    def run() -> None:
        fresh = {**new, "files": _refreshed_listing(layout, new)} if "files" in new else new
        ctx.store.save_job(fresh)

    return [Step("改写课次记录里的路径与产物清单", run)]


# ---------------------------------------------------------------- 单个课次
def find_note_stem(out_dir: Path, record: dict[str, Any]) -> str:
    """旧笔记名。优先取课次记录里的详细版路径，其次看 notes/ 里是否只有一套旧笔记。"""
    result = record.get("result") or {}
    for key in ("detailed_notes", "notes"):
        name = Path(result[key]).name if result.get(key) else ""
        if name.endswith(LEGACY_DETAILED):
            return name.removesuffix(LEGACY_DETAILED)
    stems = sorted(
        path.name.removesuffix(LEGACY_DETAILED) for path in (out_dir / SUPPORT_DIR).glob(f"*{LEGACY_DETAILED}")
    )
    if len(stems) > 1:
        raise MigrationError(f"notes/ 里有 {len(stems)} 套旧笔记（{'、'.join(stems)}），无法判断迁移哪一套，请手工处理")
    return stems[0] if stems else ""


def build_layout(record: dict[str, Any]) -> Layout:
    out_dir = Path(record["out_dir"])
    stem = find_note_stem(out_dir, record)
    if not stem:
        return Layout(out_dir)
    options = record.get("options") or {}
    course = options.get("course") or record.get("course") or ""
    date = options.get("session_date") or record.get("session_date") or ""
    return Layout(out_dir, stem, note_base(course, date, stem), note_title(course, date, stem))


def plan_job(ctx: Context, layout: Layout, record: dict[str, Any]) -> list[Step]:
    """按依赖顺序排好的步骤：先动文件，再改库；课次记录最后。"""
    job_id = record["id"]
    return [
        *_transcript_steps(ctx, layout),
        *_asset_steps(ctx, layout),
        *_note_steps(ctx, layout),
        *_bundle_steps(ctx, layout),
        *_context_steps(layout),
        *_manifest_steps(ctx, layout),
        *_stage_cache_steps(ctx, layout, job_id),
        *_version_steps(ctx, layout, job_id),
        *_record_steps(ctx, layout, record),
    ]


def verify(ctx: Context, layout: Layout, job_id: str) -> tuple[list[str], list[str]]:
    """迁移后的自检，返回（必须修复的问题，仅供参考的提示）。"""
    problems = [
        f"旧位置仍有文件：{path.name}"
        for path in sorted(layout.out_dir.iterdir())
        if path.is_file() and relocate(layout, path) is not None
    ]
    warnings: list[str] = []
    if layout.stem:
        problems += _verify_notes(layout)
    for stage in CACHED_STAGES:
        done = [
            t for t in ctx.queue.tasks_for_job(job_id) if t["stage"] == stage and t["status"] == "done" and t["result"]
        ]
        if done and not cached_files_exist(decode(ctx.queue.output(done[-1]))):
            warnings.append(f"{stage} 阶段的缓存指向的文件不存在，下次重跑会重新执行该阶段")
    return problems, warnings


def _verify_notes(layout: Layout) -> list[str]:
    new = layout.new
    problems = [
        f"旧笔记文件仍在：{layout.legacy(suffix).name}"
        for suffix in (LEGACY_DETAILED, LEGACY_BRIEF, LEGACY_BUNDLE, LEGACY_ASSETS)
        if layout.legacy(suffix).exists()
    ]
    # 与阶段缓存判断可复用的同一套检查：两版笔记都在，且笔记里的每个本地图片链接都指向存在的文件
    if not cached_files_exist(Notes(new.detailed, new.brief, None)):
        problems.append("新笔记缺失，或其中的配图链接指向不存在的文件")
    found = existing_result(layout.out_dir)
    if found is None or new.detailed.name not in [Path(item).name for item in found["notes"]]:
        problems.append("已有结果检测认不出迁移后的笔记")
    return problems


def migrate_job(ctx: Context, record: dict[str, Any]) -> bool:
    """迁移一个课次，返回是否有改动。无法迁移时抛 MigrationError。"""
    layout = build_layout(record)
    steps = plan_job(ctx, layout, record)
    if not steps:
        print("  已是现行布局")
        return False
    for step in steps:
        print(f"  - {step.label}")
    if not ctx.apply:
        return True
    for step in steps:
        step.run()
    problems, warnings = verify(ctx, layout, record["id"])
    for warning in warnings:
        print(f"  警告：{warning}")
    if problems:
        raise MigrationError("；".join(problems))
    print("  完成")
    return True


# ---------------------------------------------------------------- 入口
def backup_sqlite(path: Path, stamp: str) -> Path:
    target = path.with_name(f"{path.name}.bak-{stamp}")
    with closing(sqlite3.connect(path)) as source, closing(sqlite3.connect(target)) as copy:
        source.backup(copy)
    return target


def open_workspace(
    root: Path, database_url: str, apply: bool, stamp: str
) -> tuple[WorkspaceStore, TaskQueue, LocalFileStore]:
    data_dir = root / ".course2md"
    sqlite_path = data_dir / "workspace.sqlite3"
    if not database_url and not sqlite_path.is_file():
        raise SystemExit(
            f"找不到工作区数据库：{sqlite_path}（用 --out-dir 指定输出目录，或 --database-url 指定 PostgreSQL）"
        )
    if apply and not database_url:
        print(f"已备份数据库：{backup_sqlite(sqlite_path, stamp)}")
    elif apply:
        print("PostgreSQL 不会自动备份，请确认已经自行备份。")
    db = Database(database_url) if database_url else Database.at(sqlite_path)
    store = WorkspaceStore(sqlite_path, db=db)
    objects = LocalFileStore(data_dir / "objects")
    return store, TaskQueue(db, objects), objects


def warn_orphans(root: Path, records: list[dict[str, Any]]) -> None:
    """输出根目录下带旧布局特征、但库里没有对应课次的目录：脚本只迁移库里有记录的课次，这些要手工处理。"""
    known = {Path(record["out_dir"]) for record in records}
    for folder in sorted(root.glob("*/*")):
        legacy = folder.is_dir() and (
            any(folder.glob(f"*{META_SUFFIX}")) or any(folder.glob(f"{SUPPORT_DIR}/*{LEGACY_DETAILED}"))
        )
        if legacy and folder not in known:
            print(f"警告：{folder} 是旧布局，但库里没有对应课次，未迁移")


def run_migration(ctx: Context, records: list[dict[str, Any]]) -> tuple[int, int]:
    """逐个课次迁移，返回（有改动的课次数，失败的课次数）。一个课次失败不影响其它课次，修好后重跑即可。"""
    changed = failed = 0
    for index, record in enumerate(sorted(records, key=lambda item: str(item["out_dir"])), 1):
        out_dir = Path(record["out_dir"])
        label = out_dir.relative_to(ctx.root) if out_dir.is_relative_to(ctx.root) else out_dir
        print(f"[{index}/{len(records)}] {label}")
        if record.get("status") in ACTIVE_STATUSES:
            print("  正在排队或运行，跳过（请先让它结束或取消）")
        elif not out_dir.is_dir():
            print("  输出目录不存在，跳过")
        else:
            try:
                changed += migrate_job(ctx, record)
            except MigrationError as exc:
                failed += 1
                print(f"  失败：{exc}")
    return changed, failed


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="把旧布局的课次目录迁移到现行布局（默认只演练）")
    parser.add_argument("--out-dir", default="", help="输出根目录，默认取配置里的输出目录")
    parser.add_argument(
        "--database-url", default=env("COURSE2MD_DATABASE_URL"), help="使用 PostgreSQL 时的连接串，默认取环境变量"
    )
    parser.add_argument("--apply", action="store_true", help="真正执行；不带它只列出会做什么")
    args = parser.parse_args(argv)
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(errors="replace")  # type: ignore[union-attr]  # 控制台编码装不下的字符不能让脚本中途崩掉

    root = Path(args.out_dir or default_out_dir()).expanduser().resolve()
    stamp = time.strftime("%Y%m%d-%H%M%S")
    store, queue, objects = open_workspace(root, args.database_url, args.apply, stamp)
    try:
        ctx = Context(root, args.apply, store, queue, objects, root / ".course2md" / f"layout-backup-{stamp}")
        records = store.load_jobs()
        changed, failed = run_migration(ctx, records)
        warn_orphans(root, records)
        if args.apply and ctx.moves:
            ctx.backup_dir.mkdir(parents=True, exist_ok=True)
            (ctx.backup_dir / "moves.json").write_text(
                json.dumps(ctx.moves, ensure_ascii=False, indent=2), encoding="utf-8"
            )
    finally:
        store.db.dispose()
    verb = "已迁移" if args.apply else "需要迁移"
    print(f"\n{verb} {changed} 个课次，失败 {failed} 个，共 {len(records)} 个课次。")
    if changed and not args.apply:
        print("以上只是演练，加 --apply 才会真正执行。")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
