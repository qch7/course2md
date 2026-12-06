"""课后对话：续接会话只发送变化的上下文，会话过期时退回完整上下文。"""

from __future__ import annotations

import json

import pytest

from course2md.agents import AgentConfig, AgentError
from course2md.asr.formats import Segment
from course2md.config import LlmConfig


@pytest.fixture
def chat_workspace(tmp_path):
    from unittest.mock import Mock

    from course2md.frames.sampling import Frame
    from course2md.refine import lesson

    image = tmp_path / "画面.jpg"
    image.write_bytes(b"classroom-image")
    segments = [Segment(0, 4, "我们下周开始期中检查。"), Segment(60, 65, "例题选 B，这个是考试重点。")]
    data = {
        "overview": "消除左递归。",
        "topics": [
            {
                "title": "左递归",
                "timestamp": "00:01:00",
                "explanation": "引入新符号。",
                "key_points": ["保留 ε。"],
                "figure_ids": ["f1"],
            }
        ],
        "examples": [],
        "teacher_points": [{"evidence_id": "e1", "meaning": "下周期中检查。"}],
        "review_questions": ["为什么需要 ε？"],
        "uncertainties": [],
    }
    client = Mock()
    client.chat.side_effect = [
        json.dumps({"pages": [{"figure_id": "f1", "status": "readable", "content": "E→E+T|T"}]}),
        json.dumps(data),
    ]
    workspace = tmp_path / "work"
    pair = lesson.build_note_pair(
        segments, "课", {}, LlmConfig(vision=True), AgentConfig(), workspace, frames=[Frame(60, image)], client=client
    )
    detailed, _ = lesson.save_note_pair(pair, tmp_path / "课_详细笔记.md")
    (workspace / "agent-session.json").write_text(json.dumps({"backend": "codex", "session_id": "s1"}))
    return workspace, detailed


def test_resumed_chat_sends_only_changing_context(chat_workspace, monkeypatch):
    from course2md.refine import conversation

    workspace, detailed = chat_workspace
    monkeypatch.setattr("course2md.agents.codex.codex_prefix", lambda: ["codex"])
    calls = []

    def fake(directory, cfg, progress, cancel=None, **kwargs):
        calls.append(kwargs)
        return json.dumps({"reply": "选 B。", "lesson": None})

    monkeypatch.setattr(conversation, "execute_agent", fake)
    reply = conversation.continue_notes(
        workspace,
        "本题选什么？",
        [{"role": "user", "text": "旧问题"}],
        detailed,
        LlmConfig(),
        AgentConfig(preset="codex"),
    )
    assert reply.text == "选 B。" and len(calls) == 1
    sent = calls[0]["input_text"]
    assert calls[0]["resume_id"] == "s1"
    assert "本题选什么？" in sent and "当前课程记录" in sent
    assert "原始课程转写" not in sent and "旧问题" not in sent


def test_expired_session_falls_back_to_full_context(chat_workspace, monkeypatch):
    from course2md.refine import conversation

    workspace, detailed = chat_workspace
    monkeypatch.setattr("course2md.agents.codex.codex_prefix", lambda: ["codex"])
    calls = []

    def fake(directory, cfg, progress, cancel=None, **kwargs):
        calls.append(kwargs)
        if kwargs["resume_id"]:
            raise AgentError("unknown session")
        return json.dumps({"reply": "选 B。", "lesson": None})

    monkeypatch.setattr(conversation, "execute_agent", fake)
    reply = conversation.continue_notes(
        workspace, "本题选什么？", [], detailed, LlmConfig(vision=True), AgentConfig(preset="codex")
    )
    assert reply.text == "选 B。"
    assert [call["resume_id"] for call in calls] == ["s1", None]
    assert "原始课程转写" in calls[1]["input_text"] and "E→E+T|T" in calls[1]["input_text"]
    assert not (workspace / "agent-session.json").exists()
