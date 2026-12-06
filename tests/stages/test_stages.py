"""阶段拆分：产物格式、执行器接口与阶段顺序。"""

from __future__ import annotations

import json
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from course2md import pipeline
from course2md.asr.formats import Segment
from course2md.core.queue import PROTOCOL_CAPABILITY
from course2md.frames.sampling import Frame
from course2md.refine.lesson import NotePair
from course2md.resolvers.base import MediaRef
from course2md.stages import (
    Cancelled,
    FrameSet,
    LocalExecutor,
    MediaFile,
    Notes,
    StageContext,
    Transcript,
    TranscriptFiles,
    load_artifact,
    select_primary,
)
from course2md.stages import download as download_stage
from course2md.stages import media as media_stage
from course2md.stages.options import JobOptions


def _media(**kwargs) -> MediaFile:
    return MediaFile(
        path=Path("media") / "a.mp4",
        name="a.mp4",
        remote=True,
        view=2,
        primary=False,
        meta={"subject": "编译原理"},
        **kwargs,
    )


@pytest.mark.parametrize(
    "artifact",
    [
        _media(),
        Transcript(
            stem="a",
            media=_media(),
            duration=12.5,
            segments=[Segment(0, 1.5, "你好。"), Segment(2, 3, "世界。")],
            meta={"机位": "2"},
            corrected=1,
        ),
        FrameSet(stem="a", frames=[Frame(1.0, Path("frames/a_1.jpg"))], index=Path("frames/index-a.md")),
        FrameSet(stem="b"),
        TranscriptFiles(stem="a", files={"srt": Path("a.srt")}, meta_path=Path("a.meta.json")),
        Notes(detailed=Path("a_详细笔记.md"), brief=Path("a_缩略笔记.md"), workspace=None),
    ],
)
def test_artifacts_round_trip_through_json(artifact):
    data = json.loads(json.dumps(artifact.to_dict(), ensure_ascii=False))
    assert load_artifact(data) == artifact
    assert type(artifact).from_dict(data) == artifact


def test_artifact_kind_and_version_are_checked():
    data = Notes(detailed=Path("d.md"), brief=Path("b.md")).to_dict()
    with pytest.raises(ValueError, match="类型不符"):
        Transcript.from_dict(data)
    with pytest.raises(ValueError, match="版本"):
        load_artifact({**data, "version": 999})
    with pytest.raises(ValueError, match="未知产物"):
        load_artifact({"kind": "video"})


def test_older_artifact_versions_stay_readable(monkeypatch):
    """提升 ARTIFACT_VERSION 后，旧版本的阶段缓存与产物包仍能读出（由 from_dict 升级），更旧的才拒绝。"""
    from course2md.stages import artifacts

    data = Notes(detailed=Path("d.md"), brief=Path("b.md")).to_dict()
    monkeypatch.setattr(artifacts, "ARTIFACT_VERSION", data["version"] + 1)
    assert load_artifact(data) == Notes(detailed=Path("d.md"), brief=Path("b.md"))
    monkeypatch.setattr(artifacts, "MIN_ARTIFACT_VERSION", data["version"] + 1)
    with pytest.raises(ValueError, match="过旧"):
        load_artifact(data)
    with pytest.raises(ValueError, match="版本"):
        load_artifact({**data, "version": "1"})


def test_frame_selector_survives_queue_serialization_and_changes_cache_keys(tmp_path):
    from course2md.stages.artifacts import OrganizeInput
    from course2md.stages.codec import options_from_dict, options_to_dict
    from course2md.stages.dispatch import cache_key, requires_for

    legacy = options_to_dict(JobOptions("local", tmp_path))
    legacy.pop("frame_selector")
    classroom = options_from_dict(legacy)
    assert classroom.frame_selector == "classroom"
    options = JobOptions("local", tmp_path, frame_selector="last-two")
    payload = options_to_dict(options)
    assert options_from_dict(payload).frame_selector == "last-two"
    for stage in ("frames", "organize"):
        assert cache_key(stage, legacy, None) == cache_key(stage, options_to_dict(classroom), None)
        assert cache_key(stage, legacy, None) != cache_key(stage, payload, None)

    transcript = Transcript("a", _media(), 5, [Segment(0, 1, "课堂内容")])
    inputs = OrganizeInput(transcript, [FrameSet("a", [Frame(0, tmp_path / "a.jpg"), Frame(1, tmp_path / "b.jpg")])])
    assert requires_for("frames", options) == ["frames:decode", "frame-selector:last-two", PROTOCOL_CAPABILITY]
    assert requires_for("organize", options, inputs) == ["llm-api", "frame-selector:last-two", PROTOCOL_CAPABILITY]
    assert requires_for("organize", options, OrganizeInput(transcript, [])) == ["llm-api", PROTOCOL_CAPABILITY]


def test_options_from_a_newer_hub_ignore_unknown_nested_fields(tmp_path):
    """Hub 给嵌套配置加了字段而节点还是旧版本：忽略新字段照常执行，而不是每个任务都 TypeError。"""
    from course2md.stages.codec import options_from_dict, options_to_dict

    payload = options_to_dict(JobOptions("local", tmp_path))
    for section in ("asr", "llm", "agent"):
        payload[section]["added_in_a_later_version"] = 1
    payload["also_new"] = True
    options = options_from_dict(payload)
    assert options.asr == JobOptions("local", tmp_path).asr


def test_select_primary_prefers_marked_then_view_one():
    def item(stem, view, primary=False, text="讲话。"):
        media = MediaFile(path=Path(f"{stem}.mp4"), name=stem, view=view, primary=primary)
        return Transcript(
            stem=stem,
            media=media,
            duration=60,
            segments=[Segment(0, 1, text)] if text else [],
            meta={"机位": str(view)},
        )

    assert select_primary([item("screen", 5), item("room", 1)]).stem == "room"
    assert select_primary([item("screen", 5, primary=True), item("room", 1)]).stem == "screen"
    assert select_primary([item("screen", 5), item("room", 1, text="")]).stem == "screen"
    with pytest.raises(RuntimeError, match="没有得到任何转写"):
        select_primary([])
    with pytest.raises(RuntimeError, match="没有识别到讲话"):
        select_primary([item("room", 1, text="")])


def test_local_executor_checks_cancel_before_stage():
    ran = []
    stage = SimpleNamespace(name="x", requires=(), run=lambda ctx, inputs: ran.append(inputs))
    ctx = StageContext(options=None, cancel=threading.Event())
    LocalExecutor().run(stage, ctx, 1)
    ctx.cancel.set()
    with pytest.raises(Cancelled):
        LocalExecutor().run(stage, ctx, 2)
    assert ran == [1]


class RecordingExecutor(LocalExecutor):
    def __init__(self):
        self.calls: list[tuple[str, tuple[str, ...]]] = []

    def run(self, stage, ctx, inputs):
        self.calls.append((stage.name, tuple(type(stage).requires(ctx.options, inputs))))
        return super().run(stage, ctx, inputs)


def _fake_media(monkeypatch, tmp_path):
    refs = [MediaRef(str(tmp_path / "room.mp4"), "room.mp4", view=1)]
    monkeypatch.setattr(download_stage, "get_resolver", lambda source: SimpleNamespace(resolve=lambda *args: refs))
    monkeypatch.setattr(
        media_stage,
        "WhisperBackend",
        lambda cfg: SimpleNamespace(cfg=cfg, transcribe=lambda samples: [Segment(0, 2, "讲话。")]),
    )
    monkeypatch.setattr(media_stage.audio_mod, "prepare", lambda path, wav: (wav, 60))
    monkeypatch.setattr(media_stage.audio_mod, "read_wav", lambda path: [])


def test_run_job_sends_every_stage_through_executor(tmp_path, monkeypatch):
    from importlib import import_module

    from course2md.frames import sampling as frames
    from course2md.refine import lesson
    from course2md.refine.proofread import ProofreadResult

    _fake_media(monkeypatch, tmp_path)
    monkeypatch.setattr(frames, "extract", lambda *args, **kwargs: [])
    monkeypatch.setattr(
        import_module("course2md.refine.proofread"),
        "proofread",
        lambda segments, *args, **kwargs: ProofreadResult(segments, 0),
    )
    monkeypatch.setattr(lesson, "build_note_pair", lambda *args, **kwargs: NotePair("# 详\n", "# 略\n"))
    executor = RecordingExecutor()
    result = pipeline.run_job(JobOptions(source="mock", out_dir=tmp_path / "out"), executor=executor)
    assert [name for name, _ in executor.calls] == ["download", "media", "frames", "proofread", "output", "organize"]
    assert all(isinstance(requires, tuple) for _, requires in executor.calls)
    assert result.detailed_notes.is_file()


def test_run_job_without_ai_only_runs_media_and_output(tmp_path, monkeypatch):
    _fake_media(monkeypatch, tmp_path)
    executor = RecordingExecutor()
    result = pipeline.run_job(JobOptions(source="mock", out_dir=tmp_path / "out", ai=False), executor=executor)
    assert [name for name, _ in executor.calls] == ["download", "media", "output"]
    assert result.transcripts["srt"].is_file()


def test_media_stage_reuses_matching_backend(tmp_path, monkeypatch):
    _fake_media(monkeypatch, tmp_path)
    options = JobOptions(source="mock", out_dir=tmp_path / "out", ai=False)
    shared = SimpleNamespace(cfg=options.asr, transcribe=lambda samples: [Segment(0, 1, "复用。")])
    stage = media_stage.MediaStage(shared)
    video = MediaFile(path=tmp_path / "room.mp4", name="room.mp4", remote=False, view=1)
    output = stage.run(StageContext(options=options), [video])
    assert stage.backend is shared
    assert output.transcripts[0].segments[0].text == "复用。"
