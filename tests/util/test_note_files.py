from pathlib import Path

import pytest

from course2md.util.note_files import (
    is_note_file,
    new_note_paths,
    note_base,
    note_paths,
    note_title,
)


@pytest.mark.parametrize(
    ("course", "date", "fallback", "expected"),
    [
        ("编译原理", "2026-11-09", "编译原理_2026-11-09_教室全景", "编译原理_2026-11-09"),
        ("编译原理", "", "lecture", "编译原理"),
        ("", "2026-11-09", "lecture", "2026-11-09"),
        ("", "", "lecture", "lecture"),
        ("  ", " ", "lecture", "lecture"),
        ("操作系统/实验", "2026-11-09", "x", "操作系统_实验_2026-11-09"),
    ],
)
def test_note_base_prefers_course_and_date(course, date, fallback, expected):
    assert note_base(course, date, fallback) == expected


@pytest.mark.parametrize(
    ("course", "date", "fallback", "expected"),
    [
        ("编译原理", "2026-11-09", "编译原理_2026-11-09_教室全景", "编译原理 2026-11-09"),
        ("编译原理", "", "lecture", "编译原理"),
        ("", "2026-11-09", "lecture", "2026-11-09"),
        ("", "", "lecture_room", "lecture_room"),
        (" 编译原理 ", " ", "lecture", "编译原理"),
        # 标题不是文件名，用不着替换斜杠之类的字符
        ("操作系统/实验", "2026-11-09", "x", "操作系统/实验 2026-11-09"),
    ],
)
def test_note_title_reads_well_and_never_carries_the_camera_view(course, date, fallback, expected):
    assert note_title(course, date, fallback) == expected


def test_new_layout_puts_notes_on_top_and_support_files_under_notes(tmp_path):
    paths = new_note_paths(tmp_path, "编译原理_2026-11-09")
    assert paths.detailed == tmp_path / "编译原理_2026-11-09_详细笔记.md"
    assert paths.brief == tmp_path / "编译原理_2026-11-09_缩略笔记.md"
    assert paths.assets == tmp_path / "notes" / "assets"
    assert paths.bundle == tmp_path / "notes" / "编译原理_2026-11-09_笔记.zip"
    assert paths.lock.parent == tmp_path / "notes"
    # 从详细版路径反推（追问改写笔记时只拿得到这个路径）必须得到同一组路径
    assert note_paths(paths.detailed) == paths


@pytest.mark.parametrize(
    ("name", "base"),
    [("课_详细笔记.md", "课"), ("课堂 笔记.md", "课堂 笔记"), ("notes.md", "notes"), ("a", "a")],
)
def test_custom_names_from_refine_out_use_their_stem_as_base(tmp_path, name, base):
    """``refine -o`` 可以指定任意文件名：缩略版、ZIP 与锁都跟着它的主体走。"""
    paths = note_paths(tmp_path / name)
    assert paths.detailed == tmp_path / name
    assert paths.brief == tmp_path / f"{base}_缩略笔记.md"
    assert paths.assets == tmp_path / "notes" / "assets"
    assert paths.bundle == tmp_path / "notes" / f"{base}_笔记.zip"
    assert paths.lock == tmp_path / "notes" / f"{base}.lock"


def test_recognises_the_two_notes_only():
    for name in ("课_详细笔记.md", "课_缩略笔记.md"):
        assert is_note_file(name)
    # 转写稿同样可能是 .md，不能被当成笔记；旧命名早已由迁移脚本改掉，不再识别
    for name in ("课_教室全景.md", "课.srt", "课.meta.json", "详细笔记.md", "notes.md", "课.notes.md", "课.brief.md"):
        assert not is_note_file(name)


def test_paths_are_plain_path_objects(tmp_path):
    paths = new_note_paths(tmp_path, "x")
    assert all(isinstance(item, Path) for item in (paths.detailed, paths.brief, paths.assets, paths.bundle, paths.lock))
