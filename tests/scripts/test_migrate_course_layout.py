"""一次性迁移脚本：把旧布局的课次升级到现行布局，文件与库里的路径一起改。"""

import importlib.util
import json
import sys
import zipfile
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import quote

import pytest

from course2md.core import TaskQueue
from course2md.core.models import ArtifactRow, NoteVersionRow, TaskRow
from course2md.core.versions import NoteVersions
from course2md.jobs.job import Job, collect_files
from course2md.jobs.serialization import job_from_record, job_to_record
from course2md.jobs.workspace_store import WorkspaceStore
from course2md.pipeline import JobResult
from course2md.stages.artifacts import Notes, TranscriptFiles
from course2md.stages.codec import decode, encode, options_to_dict
from course2md.stages.executor import cached_files_exist
from course2md.stages.options import JobOptions
from course2md.storage import LocalFileStore

ROOT = Path(__file__).resolve().parents[2]
STEM = "编译原理_2026-11-09_教室全景"
BASE = "编译原理_2026-11-09"
ASSET = "00-12-34-0123456789ab.jpg"


@pytest.fixture(scope="module")
def migrate():
    spec = importlib.util.spec_from_file_location(
        "migrate_course_layout", ROOT / "scripts" / "migrate_course_layout.py"
    )
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # dataclass 解析字符串注解时要按模块名找到模块
    try:
        spec.loader.exec_module(module)
        yield module
    finally:
        sys.modules.pop(spec.name, None)


def make_course(tmp_path, *, notes=True, status="done"):
    """按旧版本的写法造出一个课次：真实的目录、工作区库、阶段缓存与笔记版本。"""
    root = tmp_path / "out"
    out_dir = root / "编译原理" / "2026-11-09 13-30"
    support = out_dir / "notes"
    transcripts = {fmt: out_dir / f"{STEM}.{fmt}" for fmt in ("srt", "txt", "md")}
    meta = out_dir / f"{STEM}.meta.json"
    out_dir.mkdir(parents=True)
    for path in (*transcripts.values(), meta):
        path.write_text("转写", encoding="utf-8")
    (out_dir / "frames").mkdir()
    (out_dir / "frames" / "page.jpg").write_bytes(b"frame")

    store = WorkspaceStore(root / ".course2md" / "workspace.sqlite3")
    objects = LocalFileStore(root / ".course2md" / "objects")
    queue = TaskQueue(store.db, objects)
    options = JobOptions("x", out_dir, course="编译原理", session_date="2026-11-09")
    job = Job("job1", "x", "编译原理", out_dir, course="编译原理", session_date="2026-11-09", status=status)
    job.options = options
    payload = {"options": options_to_dict(options), "inputs": None, "run_id": "run"}
    queue.record_hub_task(
        "job1", "output", payload, encode([TranscriptFiles(STEM, transcripts, meta)]), cache_key="output-key"
    )
    detailed = support / f"{STEM}.notes.md"
    brief = support / f"{STEM}.brief.md"
    workspace = support / "agent-workspace" / "w1"
    if notes:
        _write_legacy_notes(support, detailed, brief, workspace)
        job.result = JobResult(
            out_dir, notes=detailed, detailed_notes=detailed, brief_notes=brief, note_workspace=workspace
        )
        queue.record_hub_task(
            "job1", "organize", payload, encode(Notes(detailed, brief, workspace)), cache_key="note-key"
        )
        NoteVersions(store.db, objects).record("job1", detailed, brief, "整理完成")
    job.files = collect_files(job.result or JobResult(out_dir))  # 旧版本入库的产物清单，列的是旧位置的文件
    manifest = {
        "primary_media": STEM,
        "transcripts": {fmt: str(path) for fmt, path in transcripts.items()},
        "detailed_notes": str(detailed) if notes else None,
        "brief_notes": str(brief) if notes else None,
        "frames": str(out_dir / "frames" / "page.jpg"),
    }
    (out_dir / "job.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    store.save_job(job_to_record(job))
    return SimpleNamespace(root=root, out_dir=out_dir, store=store, queue=queue, objects=objects, job=job)


def _write_legacy_notes(support, detailed, brief, workspace):
    assets = support / f"{STEM}.assets"
    assets.mkdir(parents=True)
    (assets / ASSET).write_bytes(b"image")
    link = quote(f"{STEM}.assets/{ASSET}", safe="/")
    detailed.write_text(f"# {STEM} · 详细版\n\n![画面]({link})\n", encoding="utf-8")
    brief.write_text(
        f"# {STEM} · 缩略版\n\n- 要点\n\n[完整题干、推导、画面与待核对项](<{STEM}.notes.md>)\n", encoding="utf-8"
    )
    (support / f"{STEM}.notes.zip").write_bytes(b"old zip")
    workspace.mkdir(parents=True)
    (workspace / "context.json").write_text(json.dumps({"title": STEM, "figures": []}), encoding="utf-8")
    (workspace / "lesson.current.json").write_text("{}", encoding="utf-8")


@pytest.fixture
def legacy(tmp_path):
    course = make_course(tmp_path)
    yield course
    course.store.db.dispose()


def run(migrate, course, *flags):
    return migrate.main(["--out-dir", str(course.root), "--database-url", "", *flags])


def tree(folder):
    return sorted(path.relative_to(folder).as_posix() for path in folder.rglob("*"))


# ---------------------------------------------------------------- 纯函数
def test_upgrade_note_text_rewrites_links_title_and_brief_pointer(migrate):
    link = quote(f"{STEM}.assets/{ASSET}", safe="/")
    detailed = migrate.upgrade_note_text(
        f"# {STEM} · 详细版\n\n![画面]({link})\n", stem=STEM, base=BASE, title="编译原理 2026-11-09"
    )
    assert detailed == f"# 编译原理 2026-11-09 · 详细版\n\n![画面](notes/assets/{ASSET})\n"
    brief = migrate.upgrade_note_text(
        f"# {STEM} · 缩略版\n\n[完整](<{STEM}.notes.md>)\n", stem=STEM, base=BASE, title="编译原理 2026-11-09"
    )
    assert brief == f"# 编译原理 2026-11-09 · 缩略版\n\n[完整](<{BASE}_详细笔记.md>)\n"


def test_upgrade_note_text_handles_crlf_notes_written_on_windows(migrate):
    text = f"# {STEM} · 详细版\r\n\r\n![画面]({STEM}.assets/{ASSET})\r\n"
    upgraded = migrate.upgrade_note_text(text, stem=STEM, base=BASE, title="编译原理 2026-11-09")
    assert upgraded == f"# 编译原理 2026-11-09 · 详细版\r\n\r\n![画面](notes/assets/{ASSET})\r\n"


def test_upgrade_note_text_keeps_edited_titles_and_is_idempotent(migrate):
    text = f"# 我改过的标题\n\n![画面]({STEM}.assets/{ASSET})\n"
    once = migrate.upgrade_note_text(text, stem=STEM, base=BASE, title="新标题")
    assert once.startswith("# 我改过的标题\n") and f"notes/assets/{ASSET}" in once
    assert migrate.upgrade_note_text(once, stem=STEM, base=BASE, title="新标题") == once


def test_remap_paths_only_touches_moved_files(migrate, tmp_path):
    layout = migrate.Layout(tmp_path, STEM, BASE, "编译原理 2026-11-09")
    value = {
        "srt": str(tmp_path / f"{STEM}.srt"),
        "meta": str(tmp_path / f"{STEM}.meta.json"),
        "detailed": str(tmp_path / "notes" / f"{STEM}.notes.md"),
        "frame": str(tmp_path / "frames" / "page.jpg"),
        "manifest": str(tmp_path / "job.json"),
        "workspace": str(tmp_path / "notes" / "agent-workspace" / "w1"),
        "text": "第一句\n第二句 / 带斜杠",
        "list": [str(tmp_path / f"{STEM}.txt"), 3, None],
    }
    expected = {
        **value,
        "srt": str(tmp_path / "transcripts" / f"{STEM}.srt"),
        "meta": str(tmp_path / "transcripts" / f"{STEM}.meta.json"),
        "detailed": str(tmp_path / f"{BASE}_详细笔记.md"),
        "list": [str(tmp_path / "transcripts" / f"{STEM}.txt"), 3, None],
    }
    assert migrate.remap_paths(value, layout) == expected


def test_top_level_new_notes_are_never_taken_for_transcripts(migrate, tmp_path):
    layout = migrate.Layout(tmp_path, STEM, BASE, "x")
    assert migrate.relocate(layout, tmp_path / f"{BASE}_详细笔记.md") is None
    assert migrate.relocate(layout, tmp_path / f"{BASE}_缩略笔记.md") is None


# ---------------------------------------------------------------- 整个课次
def test_dry_run_changes_nothing(migrate, legacy, capsys):
    before_files = tree(legacy.root)
    before_records = legacy.store.load_jobs()
    before_tasks = legacy.queue.tasks_for_job("job1")
    assert run(migrate, legacy) == 0
    assert tree(legacy.root) == before_files
    assert legacy.store.load_jobs() == before_records
    assert legacy.queue.tasks_for_job("job1") == before_tasks
    output = capsys.readouterr().out
    assert "转写稿 4 个移入 transcripts/" in output and "加 --apply" in output


def test_apply_puts_notes_on_top_and_the_rest_in_place(migrate, legacy):
    assert run(migrate, legacy, "--apply") == 0
    out = legacy.out_dir
    top = sorted(path.name for path in out.iterdir())
    assert top == sorted(["job.json", f"{BASE}_详细笔记.md", f"{BASE}_缩略笔记.md", "frames", "notes", "transcripts"])
    assert sorted(path.name for path in (out / "transcripts").iterdir()) == sorted(
        f"{STEM}.{suffix}" for suffix in ("srt", "txt", "md", "meta.json")
    )
    assert (out / "notes" / "assets" / ASSET).read_bytes() == b"image"
    assert not (out / "notes" / f"{STEM}.assets").exists()
    detailed = (out / f"{BASE}_详细笔记.md").read_text(encoding="utf-8")
    assert detailed == f"# 编译原理 2026-11-09 · 详细版\n\n![画面](notes/assets/{ASSET})\n"
    assert f"(<{BASE}_详细笔记.md>)" in (out / f"{BASE}_缩略笔记.md").read_text(encoding="utf-8")
    context = out / "notes" / "agent-workspace" / "w1" / "context.json"
    assert json.loads(context.read_text(encoding="utf-8"))["title"] == "编译原理 2026-11-09"


def test_apply_rebuilds_the_zip_with_relative_entries(migrate, legacy):
    run(migrate, legacy, "--apply")
    support = legacy.out_dir / "notes"
    assert not (support / f"{STEM}.notes.zip").exists()
    with zipfile.ZipFile(support / f"{BASE}_笔记.zip") as archive:
        assert sorted(archive.namelist()) == sorted(
            [f"{BASE}_详细笔记.md", f"{BASE}_缩略笔记.md", f"notes/assets/{ASSET}"]
        )


def test_apply_rewrites_every_place_that_remembers_a_path(migrate, legacy):
    run(migrate, legacy, "--apply")
    out = legacy.out_dir
    detailed, brief = out / f"{BASE}_详细笔记.md", out / f"{BASE}_缩略笔记.md"

    record = legacy.store.load_jobs()[0]
    assert Path(record["result"]["detailed_notes"]) == detailed
    assert Path(record["result"]["brief_notes"]) == brief
    assert job_from_record(record).result.detailed_notes.is_file()
    # 记录里缓存的产物清单也不再列旧位置的文件
    listed = [item["rel"] for item in record["files"]]
    assert f"transcripts/{STEM}.srt" in listed and f"{BASE}_详细笔记.md" in listed
    assert not [
        rel
        for rel in listed
        if ".notes." in rel or ".brief." in rel or ".assets" in rel or ("/" not in rel and rel.endswith(".srt"))
    ]

    manifest = json.loads((out / "job.json").read_text(encoding="utf-8"))
    assert Path(manifest["detailed_notes"]) == detailed
    assert Path(manifest["transcripts"]["srt"]) == out / "transcripts" / f"{STEM}.srt"
    assert Path(manifest["frames"]) == out / "frames" / "page.jpg"

    # 阶段缓存：摘要换了新对象，文件都在，缓存键不变所以仍能被复用
    done = {task["stage"]: task for task in legacy.queue.tasks_for_job("job1")}
    for stage, key in (("output", "output-key"), ("organize", "note-key")):
        assert legacy.queue.find_reusable(key)["id"] == done[stage]["id"]
        assert cached_files_exist(decode(legacy.queue.output(done[stage])))
    with legacy.store.db.session() as session:
        results = {row.result for row in session.query(TaskRow)}
        assert {row.digest for row in session.query(ArtifactRow)} == results

    # 版本快照：恢复旧版本得到的是能显示配图的现行写法
    versions = NoteVersions(legacy.store.db, legacy.objects)
    assert versions.text("job1", 1, "detailed") == detailed.read_bytes().decode("utf-8")
    assert versions.text("job1", 1, "brief") == brief.read_bytes().decode("utf-8")


def test_apply_backs_up_what_it_rewrites(migrate, legacy):
    run(migrate, legacy, "--apply")
    data_dir = legacy.root / ".course2md"
    assert list(data_dir.glob("workspace.sqlite3.bak-*"))
    backup = next(data_dir.glob("layout-backup-*"))
    relative = legacy.out_dir.relative_to(legacy.root)
    assert (backup / relative / "notes" / f"{STEM}.notes.md").read_text(encoding="utf-8").startswith(f"# {STEM}")
    assert (backup / relative / "job.json").is_file()
    moves = json.loads((backup / "moves.json").read_text(encoding="utf-8"))
    assert any(move["to"].endswith("详细笔记.md") for move in moves)


def test_second_run_has_nothing_to_do(migrate, legacy, capsys):
    run(migrate, legacy, "--apply")
    files, record = tree(legacy.root), legacy.store.load_jobs()
    capsys.readouterr()
    assert run(migrate, legacy, "--apply") == 0
    assert "已是现行布局" in capsys.readouterr().out
    assert [item for item in tree(legacy.root) if "layout-backup" not in item and ".bak-" not in item] == [
        item for item in files if "layout-backup" not in item and ".bak-" not in item
    ]
    assert legacy.store.load_jobs() == record


def test_stale_file_listing_left_by_an_earlier_run_is_refreshed(migrate, legacy):
    """目录与其它记录都已迁好、只剩记录里缓存的产物清单还是旧的：重跑要把它刷新。"""
    run(migrate, legacy, "--apply")
    record = legacy.store.load_jobs()[0]
    record["files"] = [{"name": f"{STEM}.srt", "rel": f"{STEM}.srt", "size": "1 KB", "kind": "text"}]
    legacy.store.save_job(record)
    assert run(migrate, legacy, "--apply") == 0
    listed = [item["rel"] for item in legacy.store.load_jobs()[0]["files"]]
    assert f"transcripts/{STEM}.srt" in listed and f"{STEM}.srt" not in listed


def test_interrupted_run_is_finished_by_the_next_one(migrate, legacy):
    """文件搬完、库还没改时中断：重跑必须能补上库里的改动，而不是因为"没有旧文件"就跳过。"""
    record = legacy.store.load_jobs()[0]
    ctx = migrate.Context(
        legacy.root, True, legacy.store, legacy.queue, legacy.objects, legacy.root / "interrupted-backup"
    )
    layout = migrate.build_layout(record)
    for step in migrate.plan_job(ctx, layout, record):
        if not step.label.startswith("改写"):
            step.run()
    assert Path(legacy.store.load_jobs()[0]["result"]["detailed_notes"]).name.endswith(".notes.md")

    assert run(migrate, legacy, "--apply") == 0
    assert Path(legacy.store.load_jobs()[0]["result"]["detailed_notes"]).name == f"{BASE}_详细笔记.md"
    with legacy.store.db.session() as session:
        snapshot = ctx.objects.get_bytes(session.query(NoteVersionRow).one().detailed).decode("utf-8")
    assert f"notes/assets/{ASSET}" in snapshot


def test_course_without_notes_only_moves_transcripts(migrate, tmp_path):
    course = make_course(tmp_path, notes=False)
    try:
        assert run(migrate, course, "--apply") == 0
        assert sorted(path.name for path in course.out_dir.iterdir()) == ["frames", "job.json", "transcripts"]
        task = course.queue.tasks_for_job("job1")[0]
        assert cached_files_exist(decode(course.queue.output(task)))
    finally:
        course.store.db.dispose()


def test_running_course_is_skipped(migrate, tmp_path, capsys):
    course = make_course(tmp_path, status="running")
    try:
        before = tree(course.root)
        assert run(migrate, course, "--apply") == 0
        assert "正在排队或运行，跳过" in capsys.readouterr().out
        assert [item for item in tree(course.root) if ".bak-" not in item] == [
            item for item in before if ".bak-" not in item
        ]
    finally:
        course.store.db.dispose()


def test_existing_new_notes_block_that_course_without_touching_it(migrate, legacy, capsys):
    (legacy.out_dir / f"{BASE}_详细笔记.md").write_text("已经有了", encoding="utf-8")
    before = tree(legacy.out_dir)
    assert run(migrate, legacy, "--apply") == 1
    assert "新笔记已存在" in capsys.readouterr().out
    assert tree(legacy.out_dir) == before


def test_orphan_legacy_folder_is_reported(migrate, legacy, capsys):
    orphan = legacy.root / "编译原理" / "2026-12-01 13-30"
    orphan.mkdir()
    (orphan / f"{STEM}.meta.json").write_text("{}", encoding="utf-8")
    run(migrate, legacy)
    assert "库里没有对应课次" in capsys.readouterr().out
