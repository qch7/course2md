"""课次目录里已有结果的检测。"""

import json

from course2md.jobs.sessions import existing_result


def test_lists_both_notes_and_is_complete(tmp_path):
    (tmp_path / "transcripts").mkdir()
    (tmp_path / "transcripts" / "课_教室全景.srt").write_text("1\n", encoding="utf-8")
    detailed = tmp_path / "编译原理_2026-11-09_详细笔记.md"
    detailed.write_text("# 详细版\n", encoding="utf-8")
    (tmp_path / "编译原理_2026-11-09_缩略笔记.md").write_text("# 缩略版\n", encoding="utf-8")
    (tmp_path / "job.json").write_text(json.dumps({"detailed_notes": str(detailed)}), encoding="utf-8")

    found = existing_result(tmp_path)

    assert found is not None and found["complete"] is True
    assert found["notes"] == ["编译原理_2026-11-09_缩略笔记.md", "编译原理_2026-11-09_详细笔记.md"]


def test_a_transcript_only_session_counts_as_an_interrupted_result(tmp_path):
    # 转写完成后中断：顶层没有任何文件，只有 transcripts/ 里有，仍应提示“已有未完成的结果”
    (tmp_path / "transcripts").mkdir()
    (tmp_path / "transcripts" / "课.srt").write_text("1\n", encoding="utf-8")

    found = existing_result(tmp_path)

    assert found is not None and found["complete"] is False and found["notes"] == []
    assert found["updated_at"] > 0


def test_folder_with_only_downloaded_video_is_not_a_result(tmp_path):
    (tmp_path / "media").mkdir()
    (tmp_path / "media" / "课.mp4").write_bytes(b"v")

    assert existing_result(tmp_path) is None
    assert existing_result(tmp_path / "missing") is None
