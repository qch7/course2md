"""校对与分段提炼在每段之间响应取消，LLM 重试用尽后不再空等。"""

from __future__ import annotations

import threading

import pytest

from course2md.asr.formats import Segment
from course2md.config import LlmConfig
from course2md.refine.notes import Chunk, summarize_chunks
from course2md.refine.proofread import proofread
from course2md.stages.base import Cancelled, StageContext
from course2md.stages.options import JobOptions


class _CancelAfterFirstCall:
    """第一次请求后置位取消标志，记下实际发出的请求数。"""

    def __init__(self, cancel: threading.Event) -> None:
        self.cancel = cancel
        self.calls = 0

    def chat(self, messages, **kwargs) -> str:
        self.calls += 1
        self.cancel.set()
        return "[]"


def _check(cancel: threading.Event):
    def check() -> None:
        if cancel.is_set():
            raise Cancelled("任务已取消")

    return check


def test_proofread_stops_between_chunks_once_cancelled() -> None:
    cancel = threading.Event()
    client = _CancelAfterFirstCall(cancel)
    # 每段约 3000 字，分块上限 2000～8000 字，保证切成多块
    segments = [Segment(index * 60.0, index * 60.0 + 5, "字" * 3000) for index in range(4)]

    with pytest.raises(Cancelled):
        proofread(segments, "测试", LlmConfig(chunk_chars=2000), client=client, check_cancel=_check(cancel))  # type: ignore[arg-type]

    assert client.calls == 1


def test_summarize_chunks_stops_between_chunks_once_cancelled() -> None:
    cancel = threading.Event()
    client = _CancelAfterFirstCall(cancel)
    chunks = [Chunk(index, 0.0, 1.0, "内容") for index in range(1, 4)]

    with pytest.raises(Cancelled):
        summarize_chunks(chunks, "测试", client, check_cancel=_check(cancel))  # type: ignore[arg-type]

    assert client.calls == 1


def test_proofread_stage_reports_cancellation_instead_of_a_warning(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    import sys

    from course2md.stages.artifacts import MediaFile, Transcript
    from course2md.stages.proofread import ProofreadStage

    def cancelled(*args, **kwargs):
        raise Cancelled("任务已取消")

    # refine 包把同名函数导出为 refine.proofread，只能从 sys.modules 拿到模块本身
    monkeypatch.setattr(sys.modules["course2md.refine.proofread"], "proofread", cancelled)
    ctx = StageContext(options=JobOptions(source="x", out_dir=tmp_path))
    media = MediaFile(tmp_path / "课.mp4", "课.mp4")
    item = Transcript("课", media, 60.0, [Segment(0, 1, "你好")])

    with pytest.raises(Cancelled):
        ProofreadStage().run(ctx, [item])
    assert ctx.warnings == []


def test_chat_does_not_sleep_after_the_last_attempt(monkeypatch: pytest.MonkeyPatch) -> None:
    from course2md.refine import llm as llm_mod

    class _Unavailable:
        status_code = 503
        text = "busy"

    sleeps: list[float] = []
    monkeypatch.setattr(llm_mod.requests, "post", lambda *args, **kwargs: _Unavailable())
    monkeypatch.setattr(llm_mod.time, "sleep", sleeps.append)

    with pytest.raises(llm_mod.LlmError):
        llm_mod.ChatClient(LlmConfig(api_key="test", retries=3)).chat([{"role": "user", "content": "hi"}])

    assert len(sleeps) == 2
