"""完整流水线经任务队列交给内置 Worker 执行，结果与进程内执行一致。"""

from __future__ import annotations

import threading
from types import SimpleNamespace

import pytest

from course2md import pipeline
from course2md.agents import AgentConfig
from course2md.asr.formats import Segment
from course2md.core import Database, TaskQueue
from course2md.core.queue import PROTOCOL_CAPABILITY
from course2md.refine.lesson import NotePair
from course2md.resolvers import ResolverError
from course2md.resolvers.base import MediaRef
from course2md.stages import Cancelled
from course2md.stages import download as download_stage
from course2md.stages import media as media_stage
from course2md.stages.executor import QueueExecutor
from course2md.stages.options import JobOptions
from course2md.storage import LocalFileStore
from course2md.worker import WorkerRunner


@pytest.fixture
def hub(tmp_path, monkeypatch):
    from course2md.refine import lesson

    refs = [MediaRef(str(tmp_path / "room.mp4"), "room.mp4", view=1)]
    calls = {"transcribe": 0, "notes": 0}

    def transcribe(samples):
        calls["transcribe"] += 1
        return [Segment(0, 2, "教室讲话。"), Segment(100, 102, "结尾。")]

    def build_notes(segments, title, *args, progress=None, on_output=None, **kwargs):
        calls["notes"] += 1
        progress(0.5, "整理中")
        if on_output:
            on_output({"type": "text", "text": "Agent 输出"})
        return NotePair(f"# 详细版 {calls['notes']}\n", "# 缩略版\n")

    monkeypatch.setattr(download_stage, "get_resolver", lambda source: SimpleNamespace(resolve=lambda *args: refs))
    monkeypatch.setattr(media_stage, "WhisperBackend", lambda cfg: SimpleNamespace(cfg=cfg, transcribe=transcribe))
    monkeypatch.setattr(media_stage.audio_mod, "prepare", lambda path, wav: (wav, 120))
    monkeypatch.setattr(media_stage.audio_mod, "read_wav", lambda path: [])
    monkeypatch.setattr(lesson, "build_note_pair", build_notes)

    db = Database.at(tmp_path / "hub.sqlite3")
    queue = TaskQueue(db, LocalFileStore(tmp_path / "objects"))
    worker = WorkerRunner(
        queue,
        {"asr", "frames", "llm-api", "hub", "agent:custom"},
        worker_id="builtin",
        poll_interval=0.02,
        progress_interval=0,
    )
    worker.start()
    options = JobOptions(source="mock", out_dir=tmp_path / "out", proofread=False, frames=False)
    yield SimpleNamespace(queue=queue, worker=worker, options=options, calls=calls, tmp_path=tmp_path)
    worker.stop()
    db.dispose()


def _run(hub, job_id="job", reuse=frozenset(), **kwargs):
    executor = QueueExecutor(hub.queue, job_id, reuse=reuse, poll_interval=0.02)
    return pipeline.run_job(hub.options, executor=executor, **kwargs), executor


def test_queue_run_matches_local_outputs(hub):
    progress, events = [], []
    result, executor = _run(hub, progress=lambda *args: progress.append(args), on_output=events.append)
    assert result.primary_media == "room"
    assert result.transcripts["srt"].is_file()
    assert result.detailed_notes.read_text(encoding="utf-8") == "# 详细版 1\n"
    tasks = hub.queue.tasks_for_job("job")
    assert [task["stage"] for task in tasks] == ["download", "media", "output", "organize"]
    assert all(task["status"] == "done" for task in tasks)
    assert {task["stage"]: task["worker_id"] for task in tasks} == {
        "download": "builtin",
        "media": "builtin",
        "output": "hub",
        "organize": "builtin",
    }
    assert tasks[0]["requires"] == [PROTOCOL_CAPABILITY]  # 替身解析器没有登记名称，下载不需要转写能力
    assert tasks[1]["requires"] == ["asr", "hub", PROTOCOL_CAPABILITY]  # 替身视频是本地文件，只有 Hub 所在电脑读得到
    assert ("整理", pytest.approx(0.84), "整理中", 0.5) in progress
    assert events == [{"type": "text", "text": "Agent 输出"}]
    # 视频存放在 Hub，后续阶段不绑定下载它的节点
    assert all(task["affinity"] is None for task in tasks)


def test_rerun_reuses_completed_stages(hub):
    _run(hub, job_id="job")
    assert hub.calls == {"transcribe": 1, "notes": 1}
    result, _ = _run(hub, job_id="job", reuse={"download", "media", "frames", "proofread", "output"})
    assert hub.calls == {"transcribe": 1, "notes": 2}  # 只重新整理
    assert result.detailed_notes.read_text(encoding="utf-8") == "# 详细版 2\n"
    stages = [task["stage"] for task in hub.queue.tasks_for_job("job")]
    assert stages == ["download", "media", "output", "organize", "organize"]


def test_changed_options_are_not_reused(hub):
    _run(hub)
    hub.options.asr.model = "small"
    _run(hub, reuse={"media"})
    assert hub.calls["transcribe"] == 2


def test_stage_errors_keep_their_type(hub, monkeypatch):
    def missing(source):
        raise ResolverError("没有能处理该来源的解析器")

    monkeypatch.setattr(download_stage, "get_resolver", missing)
    with pytest.raises(ResolverError, match="没有能处理"):
        _run(hub)
    assert hub.queue.tasks_for_job("job")[0]["error_type"] == "ResolverError"


def test_cancel_reaches_the_worker(hub, monkeypatch):
    from course2md.refine import lesson

    started = threading.Event()

    def slow(*args, cancel=None, **kwargs):
        started.set()
        while not cancel.is_set():
            cancel.wait(0.01)
        raise Cancelled("任务已取消")

    monkeypatch.setattr(lesson, "build_note_pair", slow)
    hub.worker.lease_seconds = 0.3  # 让续约（以及取消通知）更频繁
    cancel = threading.Event()
    threading.Thread(target=lambda: (started.wait(5), cancel.set()), daemon=True).start()
    with pytest.raises(Cancelled):
        _run(hub, cancel=cancel)
    assert hub.queue.tasks_for_job("job")[-1]["status"] == "cancelled"


def test_waiting_for_missing_capability_is_reported(hub):
    hub.worker.stop()
    hub.options.agent = AgentConfig(command=["fake-agent"])
    progress = []
    cancel = threading.Event()
    executor = QueueExecutor(hub.queue, "job", poll_interval=0.02, wait_hint_after=0.05)

    def watch():
        while not any(item[0] == "等待节点" for item in progress):
            threading.Event().wait(0.02)
        cancel.set()

    threading.Thread(target=watch, daemon=True).start()
    with pytest.raises(Cancelled):
        pipeline.run_job(hub.options, executor=executor, cancel=cancel, progress=lambda *args: progress.append(args))
    message = next(item[2] for item in progress if item[0] == "等待节点")
    assert "计算节点" in message


def test_runs_recorded_before_the_download_split_are_still_reused(hub):
    """拆分前下载与转写同属 media 阶段：已有课次只换 Agent 重新整理时，不应重新下载或转写。"""
    from course2md.stages.artifacts import MediaFile, MediaOutput, Transcript
    from course2md.stages.codec import encode, options_to_dict
    from course2md.stages.download import legacy_media_key

    options = options_to_dict(hub.options)
    video = MediaFile(path=hub.tmp_path / "room.mp4", name="room.mp4", remote=False, view=1)
    transcript = Transcript(
        stem="room",
        media=video,
        duration=120.0,
        segments=[Segment(0, 2, "教室讲话。"), Segment(100, 102, "结尾。")],
        meta={"机位": "1"},
    )
    hub.queue.record_hub_task(
        "job",
        "media",
        {"options": options, "inputs": None, "run_id": ""},
        encode(MediaOutput(files=[video], transcripts=[transcript])),
        cache_key=legacy_media_key(options),
        worker_id="builtin",
    )

    _run(hub, reuse={"download", "media"})
    assert hub.calls["transcribe"] == 0
    stages = [task["stage"] for task in hub.queue.tasks_for_job("job")]
    assert stages == ["media", "download", "output", "organize"]  # 下载记录由旧记录补登

    _run(hub, reuse={"download", "media"})
    assert hub.calls["transcribe"] == 0
    assert [task["stage"] for task in hub.queue.tasks_for_job("job")].count("download") == 1  # 第二次直接命中新键


def test_download_is_redone_when_the_video_is_gone(hub):
    """视频被清理后从转写阶段重跑：下载阶段的缓存已不可用，必须重新下载而不是命中缓存。"""
    refs = [MediaRef("https://cdn.example/room.mp4", "room.mp4", view=1)]
    fetched = []

    def fetch(ref, dest, **kwargs):
        fetched.append(dest)
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(b"video")
        return dest

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(download_stage, "get_resolver", lambda source: SimpleNamespace(resolve=lambda *args: refs))
        patch.setattr(download_stage, "download", fetch)
        _run(hub)
        assert len(fetched) == 1 and fetched[0].is_file()

        _run(hub, job_id="job", reuse={"download"})
        assert len(fetched) == 1  # 视频还在：直接复用

        fetched[0].unlink()
        _run(hub, job_id="job", reuse={"download"})
        assert len(fetched) == 2  # 视频已被清理：重新下载
