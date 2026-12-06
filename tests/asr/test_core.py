"""转写：幻觉过滤、字幕格式与分段合并、逐段取消。"""

from __future__ import annotations

import threading
from types import SimpleNamespace

import numpy as np
import pytest

from course2md.asr.filters import is_hallucination
from course2md.asr.formats import (
    Segment,
    merge_paragraphs,
    parse_markdown,
    parse_srt,
    to_markdown,
    to_srt,
)
from course2md.config import AsrConfig


def test_hallucination_detection():
    assert is_hallucination("请不吝点赞 订阅 转发 打赏支持明镜与点点栏目")
    assert is_hallucination("字幕志愿者 杨茜茜")
    assert is_hallucination("   ")
    # 真实内容必须保留，哪怕很短
    assert not is_hallucination("所以它是什么呢")
    assert not is_hallucination("7779")


def test_paragraph_merge_splits_on_sentence_end():
    segments = [
        Segment(0, 2, "第一句话"),
        Segment(2, 4, "第二句话。"),
        Segment(9, 11, "停顿之后"),
    ]
    paragraphs = merge_paragraphs(segments, gap=1.6)
    assert len(paragraphs) == 2
    assert paragraphs[0].text == "第一句话，第二句话。"
    assert paragraphs[1].start == 9


def test_srt_roundtrip():
    segments = [Segment(0.5, 2.25, "你好"), Segment(3, 4.5, "世界")]
    text = to_srt(segments)
    parsed = parse_srt(text)
    assert [s.text for s in parsed] == ["你好", "世界"]
    assert parsed[0].start == pytest.approx(0.5, abs=0.001)


def test_markdown_roundtrip():
    segments = [Segment(65, 70, "第一段"), Segment(70, 75, "第二段")]
    md = to_markdown(segments, "标题", {"课程": "计算机网络"})
    parsed = parse_markdown(md)
    assert len(parsed) == 1
    assert parsed[0].start == 65


def test_transcription_stops_between_segments():
    from course2md.asr.whisper import WhisperBackend
    from course2md.stages import Cancelled

    produced = []

    def segments():
        for index in range(100):
            produced.append(index)
            yield SimpleNamespace(start=index, end=index + 0.9, text=f"第{index}句")

    backend = WhisperBackend(AsrConfig())
    backend._model = SimpleNamespace(transcribe=lambda *args, **kwargs: (segments(), None))
    cancel = threading.Event()

    def check():
        if len(produced) >= 3:
            cancel.set()
        if cancel.is_set():
            raise Cancelled("任务已取消")

    backend.check_cancel = check
    with pytest.raises(Cancelled):
        backend.transcribe(np.zeros(16000 * 120, dtype=np.float32))
    assert len(produced) == 3
