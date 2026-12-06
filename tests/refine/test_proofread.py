"""转写校对、笔记切块与模型客户端。"""

from __future__ import annotations

import json

import pytest

from course2md.asr.formats import Segment, merge_paragraphs
from course2md.refine.notes import build_chunks


class FakeClient:
    """返回固定 JSON 差异清单的假客户端。"""

    def __init__(self, reply):
        self.reply = reply

    def chat(self, messages, **kwargs):
        return self.reply if isinstance(self.reply, str) else json.dumps(self.reply, ensure_ascii=False)


def test_proofread_applies_only_matching_corrections():
    import json

    from course2md.config import LlmConfig
    from course2md.refine.proofread import proofread

    segments = [Segment(0, 2, "对列里面放邮件"), Segment(65, 68, "用 Wreshk 抓包")]
    reply = json.dumps(
        [
            {"ts": "00:00:00", "old": "对列里面放邮件", "new": "队列里面放邮件"},
            {"ts": "00:01:05", "old": "用 Wreshk 抓包", "new": "用 Wireshark 抓包"},
        ],
        ensure_ascii=False,
    )
    result = proofread(segments, "测试", LlmConfig(), client=FakeClient(reply))
    assert [s.text for s in result.segments] == ["队列里面放邮件", "用 Wireshark 抓包"]
    assert result.changed == 2 and result.rejected == 0


def test_proofread_rejects_when_old_text_differs():
    import json

    from course2md.config import LlmConfig
    from course2md.refine.proofread import proofread

    segments = [Segment(0, 2, "原文一")]
    reply = json.dumps([{"ts": "00:00:00", "old": "完全不同的原文", "new": "改坏它"}], ensure_ascii=False)
    result = proofread(segments, "测试", LlmConfig(), client=FakeClient(reply))
    assert [s.text for s in result.segments] == ["原文一"]
    assert result.changed == 0 and result.rejected == 1


@pytest.mark.parametrize("old", [None, "", " ", 123])
def test_proofread_requires_original_text(old):
    from course2md.refine.proofread import apply_corrections

    segments = [Segment(0, 1, "原文")]
    fixed, changed, rejected = apply_corrections(segments, [{"ts": "00:00:00", "old": old, "new": "替换"}])
    assert fixed == segments
    assert (changed, rejected) == (0, 1)


def test_proofread_matches_different_lines_in_the_same_second():
    from course2md.refine.proofread import apply_corrections

    segments = [Segment(1.1, 1.3, "对列"), Segment(1.4, 1.8, "Wreshk")]
    fixed, changed, rejected = apply_corrections(
        segments,
        [
            {"ts": "00:00:01", "old": "Wreshk", "new": "Wireshark"},
            {"ts": "00:00:01", "old": "对列", "new": "队列"},
        ],
    )
    assert [segment.text for segment in fixed] == ["队列", "Wireshark"]
    assert [(segment.start, segment.end) for segment in fixed] == [(1.1, 1.3), (1.4, 1.8)]
    assert (changed, rejected) == (2, 0)


def test_proofread_rejects_ambiguous_and_repeated_corrections():
    from course2md.refine.proofread import apply_corrections

    segments = [Segment(0.1, 0.3, "重复"), Segment(0.4, 0.8, "重复"), Segment(1, 2, "对列")]
    correction = {"ts": "00:00:01", "old": "对列", "new": "队列"}
    fixed, changed, rejected = apply_corrections(
        segments,
        [
            {"ts": "00:00:00", "old": "重复", "new": "歧义替换"},
            correction,
            correction,
        ],
    )
    assert [segment.text for segment in fixed] == ["重复", "重复", "队列"]
    assert (changed, rejected) == (1, 2)


def test_proofread_tolerates_fenced_and_garbage_json():
    from course2md.config import LlmConfig
    from course2md.refine.proofread import parse_corrections, proofread

    assert parse_corrections('```json\n[{"ts": "00:00:00", "old": "a", "new": "b"}]\n```')
    assert parse_corrections("没有要改的") == []
    segments = [Segment(0, 2, "a")]
    result = proofread(segments, "测试", LlmConfig(), client=FakeClient("我们不需要改"))
    assert [s.text for s in result.segments] == ["a"]


def test_chunks_cover_all_paragraphs():
    paragraphs = merge_paragraphs([Segment(i * 5, i * 5 + 4, f"这是第{i}句课堂内容。") for i in range(40)])
    chunks = build_chunks(paragraphs, chunk_chars=200)
    assert len(chunks) > 1
    assert chunks[0].index == 1 and chunks[-1].index == len(chunks)
    assert all(c.body.strip() for c in chunks)
    assert chunks[0].start == paragraphs[0].start
    assert chunks[-1].end == paragraphs[-1].end


def test_chat_client_retries_on_truncation(monkeypatch):
    from course2md.config import LlmConfig
    from course2md.refine import llm as llm_mod

    calls = []

    class FakeResp:
        status_code = 200
        text = ""

        def __init__(self, finish, content):
            self._finish, self._content = finish, content

        def json(self):
            return {"choices": [{"message": {"content": self._content}, "finish_reason": self._finish}]}

    def fake_post(url, headers=None, json=None, timeout=None):
        calls.append(json["max_tokens"])
        return FakeResp("length", "半截") if len(calls) == 1 else FakeResp("stop", "完整结果")

    monkeypatch.setattr(llm_mod.requests, "post", fake_post)
    cfg = LlmConfig(api_key="test", max_tokens=1000)
    text = llm_mod.ChatClient(cfg).chat([{"role": "user", "content": "hi"}])
    assert text == "完整结果"
    assert calls == [1000, 2000]
