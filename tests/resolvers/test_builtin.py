"""内置解析器的辅助逻辑：学期周次与本地目录。"""

from __future__ import annotations


def test_week_helpers_align_to_monday_and_report_basis():
    from datetime import date

    from course2md.resolvers.week import parse_date, resolve_term_start, week_of

    assert parse_date("2026-11-09 15:15") == date(2026, 11, 9)
    assert parse_date("2026/9/7") == date(2026, 9, 7)
    assert parse_date("") is None and parse_date("时间未定") is None

    start, source = resolve_term_start("2026-09-07", None, ["2026-11-09"])
    assert (start, source) == (date(2026, 9, 7), "configured")
    assert week_of(date(2026, 11, 9), start) == 10

    start, source = resolve_term_start(None, "2026-09-01", ["2026-11-09"])
    assert (start, source) == (date(2026, 8, 31), "api")

    start, source = resolve_term_start(None, None, ["2026-11-09", "2026-10-26"])
    assert (start, source) == (date(2026, 10, 26), "inferred")
    assert week_of(date(2026, 10, 26), start) == 1
    assert resolve_term_start(None, None, [""]) == (None, "")


def test_local_sessions_group_by_folder(tmp_path):
    from course2md.resolvers.local import LocalResolver

    folder = tmp_path / "计算机网络"
    folder.mkdir()
    video = folder / "第 1 讲.mp4"
    video.write_bytes(b"")

    single = LocalResolver().list_sessions(str(video))
    assert single[0].course == "计算机网络"
    assert single[0].title == "第 1 讲"

    folder_sessions = LocalResolver().list_sessions(str(folder))
    assert [session.course for session in folder_sessions] == ["计算机网络"]
