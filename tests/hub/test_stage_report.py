"""阶段记录里的摘要与中间产物清单：由阶段声明，按磁盘实际情况统计。"""

from __future__ import annotations

import pytest

from course2md.asr.formats import Segment
from course2md.core import Database, TaskQueue
from course2md.frames.sampling import Frame
from course2md.hub.service.stage_report import describe_task
from course2md.stages.artifacts import FrameSet, MediaFile, MediaOutput, Notes, Transcript, TranscriptFiles
from course2md.stages.codec import encode
from course2md.storage import LocalFileStore


@pytest.fixture
def queue(tmp_path):
    db = Database.at(tmp_path / "hub.sqlite3")
    yield TaskQueue(db, LocalFileStore(tmp_path / "objects"))
    db.dispose()


def _record(queue, stage, output):
    task_id = queue.record_hub_task("job", stage, {"options": {}, "inputs": None, "run_id": ""}, encode(output))
    return queue.get(task_id)


def test_download_lists_videos_and_notices_when_they_are_cleaned(queue, tmp_path):
    root = tmp_path / "job"
    (root / "media").mkdir(parents=True)
    video = root / "media" / "lecture.mp4"
    video.write_bytes(b"12345")
    outside = tmp_path / "elsewhere" / "local.mp4"
    outside.parent.mkdir()
    outside.write_bytes(b"abc")
    task = _record(
        queue,
        "download",
        [
            MediaFile(path=video, name="lecture.mp4", remote=True),
            MediaFile(path=outside, name="local.mp4", remote=False),
        ],
    )

    report = describe_task(queue, task, root.resolve())
    assert report["summary"] == "2 路机位，下载 1 个视频"
    hosted, external = report["artifacts"]
    assert hosted == {
        "label": "lecture.mp4",
        "kind": "video",
        "count": 1,
        "size": 5,
        "exists": True,
        "rel": "media/lecture.mp4",
        "location": "hub",
    }
    # 本地导入的视频在任务目录之外：不暴露路径，也不提供下载
    assert external["location"] == "external" and external["rel"] is None and external["size"] == 3

    video.unlink()
    cleaned = describe_task(queue, task, root.resolve())["artifacts"][0]
    assert cleaned["exists"] is False and cleaned["size"] == 0


def test_frames_are_grouped_and_every_stage_has_a_summary(queue, tmp_path):
    root = tmp_path / "job"
    (root / "frames").mkdir(parents=True)
    shots = [root / "frames" / f"a_{index}.jpg" for index in range(2)]
    for shot in shots:
        shot.write_bytes(b"jpeg")
    index = root / "frames" / "index-a.md"
    index.write_text("索引", encoding="utf-8")
    frames = describe_task(
        queue,
        _record(queue, "frames", [FrameSet(stem="a", frames=[Frame(1, shots[0]), Frame(2, shots[1])], index=index)]),
        root.resolve(),
    )
    assert frames["summary"] == "保存关键帧 2 张"
    group, listing = frames["artifacts"]
    assert group["count"] == 2 and group["size"] == 8 and group["rel"] is None
    assert listing["kind"] == "index" and listing["rel"] == "frames/index-a.md"

    media = MediaFile(path=root / "media" / "a.mp4", name="a.mp4", remote=True)
    transcript = Transcript(stem="a", media=media, duration=60.0, segments=[Segment(0, 1, "你好")], corrected=3)
    assert (
        describe_task(queue, _record(queue, "media", MediaOutput(files=[media], transcripts=[transcript])), root)[
            "summary"
        ]
        == "已转写 1 路，共 1 段"
    )
    assert describe_task(queue, _record(queue, "proofread", [transcript]), root)["summary"] == "校对改动 3 处"

    srt, meta = root / "a.srt", root / "a.meta.json"
    srt.write_text("1", encoding="utf-8")
    meta.write_text("{}", encoding="utf-8")
    output = describe_task(queue, _record(queue, "output", [TranscriptFiles("a", {"srt": srt}, meta)]), root)
    assert output["summary"] == "写出 1 个转写文件"
    assert output["artifacts"][0]["count"] == 2 and output["artifacts"][0]["rel"] is None

    (root / "notes" / "agent-workspace" / "w").mkdir(parents=True)
    detailed, brief = root / "notes" / "a.notes.md", root / "notes" / "a.brief.md"
    detailed.write_text("详", encoding="utf-8")
    brief.write_text("略", encoding="utf-8")
    (root / "notes" / "agent-workspace" / "w" / "context.json").write_text("{}", encoding="utf-8")
    notes = describe_task(
        queue, _record(queue, "organize", Notes(detailed, brief, root / "notes" / "agent-workspace" / "w")), root
    )
    assert [item["kind"] for item in notes["artifacts"]] == ["notes", "notes", "workspace"]
    assert notes["artifacts"][2]["size"] == 2 and notes["artifacts"][0]["rel"] == "notes/a.notes.md"


def test_unfinished_or_unreadable_tasks_have_no_report(queue, tmp_path):
    task_id = queue.enqueue("job", "download", {"options": {}, "inputs": None})
    pending = queue.get(task_id)
    assert describe_task(queue, pending, tmp_path) == {"summary": "", "artifacts": []}
    unknown = _record(queue, "chat", None)
    assert describe_task(queue, unknown, tmp_path) == {"summary": "", "artifacts": []}
