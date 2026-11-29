"""本地应用：任务经内置 Worker 执行，可查看阶段记录，并能只重新整理。"""

from __future__ import annotations

import time
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from course2md.asr.formats import Segment
from course2md.hub.app import create_app
from course2md.jobs import manager as server
from course2md.refine.lesson import NotePair
from course2md.resolvers.base import MediaRef
from course2md.stages import download as download_stage
from course2md.stages import media as media_stage


@pytest.fixture
def local_app(tmp_path, monkeypatch):
    from course2md.refine import lesson

    video = tmp_path / "lecture.mp4"
    video.write_bytes(b"video")
    calls = {"transcribe": 0, "notes": []}

    def transcribe(samples):
        calls["transcribe"] += 1
        return [Segment(0, 2, "讲话。")]

    def build_notes(segments, title, meta, llm, agent_config, *args, **kwargs):
        calls["notes"].append(agent_config.preset or "builtin")
        return NotePair(f"# 第 {len(calls['notes'])} 次\n", "# 缩略版\n")

    monkeypatch.setattr("course2md.agents.dsh.dsh_prefix", lambda: ["fake-dsh"])
    monkeypatch.setattr("course2md.agents.codex.codex_prefix", lambda: ["fake-codex"])
    monkeypatch.setattr(media_stage, "WhisperBackend", lambda cfg: SimpleNamespace(cfg=cfg, transcribe=transcribe))
    monkeypatch.setattr(media_stage.audio_mod, "prepare", lambda path, wav: (wav, 60))
    monkeypatch.setattr(media_stage.audio_mod, "read_wav", lambda path: [])
    monkeypatch.setattr(
        download_stage,
        "get_resolver",
        lambda source: SimpleNamespace(resolve=lambda *args: [MediaRef(str(video), "lecture.mp4", view=1)]),
    )
    monkeypatch.setattr(lesson, "build_note_pair", build_notes)
    monkeypatch.setenv("COURSE2MD_OUT_DIR", str(tmp_path / "out"))
    monkeypatch.setenv("COURSE2MD_API_KEY", "test-key")

    manager = server.JobManager(tmp_path / "out" / ".course2md" / "workspace.sqlite3")
    manager.builtin_worker.poll_interval = 0.02
    with TestClient(create_app(manager), base_url="http://127.0.0.1:8765") as client:
        client.calls = calls
        yield client
    manager.close()


def _wait(client, job_id, status="done", timeout=20):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        job = client.get(f"/api/v1/jobs/{job_id}").json()
        if job["status"] in ("done", "failed", "cancelled"):
            assert job["status"] == status, job.get("error") or job["logs"][-3:]
            return job
        time.sleep(0.05)
    raise AssertionError("任务未在限定时间内结束")


def test_job_runs_through_builtin_worker_and_reruns_organize(local_app):
    client = local_app
    workers = client.get("/api/v1/workers").json()["workers"]
    assert workers[0]["id"] == "builtin" and workers[0]["online"]
    assert {"hub", "llm-api", "agent:dsh"} <= set(workers[0]["capabilities"])

    response = client.post(
        "/api/v1/jobs",
        json={"source": "lecture.mp4", "agent": "none", "proofread": False, "frames": False, "delete_video": False},
    )
    assert response.status_code == 200, response.text
    job_id = response.json()["id"]
    _wait(client, job_id)
    tasks = client.get(f"/api/v1/jobs/{job_id}/tasks").json()["tasks"]
    assert [task["stage"] for task in tasks] == ["download", "media", "output", "organize"]
    assert all("payload" not in task for task in tasks)
    by_stage = {task["stage"]: task for task in tasks}
    assert by_stage["organize"]["summary"] == "已生成详细版与缩略版笔记"
    assert [item["kind"] for item in by_stage["organize"]["artifacts"]][:2] == ["notes", "notes"]
    assert all(item["exists"] for item in by_stage["output"]["artifacts"])
    assert {task["stage"]: task["worker_id"] for task in tasks} == {
        "download": "builtin",
        "media": "builtin",
        "output": "hub",
        "organize": "builtin",
    }

    response = client.post(f"/api/v1/jobs/{job_id}/rerun", json={"from_stage": "organize", "agent": "dsh"})
    assert response.status_code == 200, response.text
    job = _wait(client, job_id)
    assert client.calls["transcribe"] == 1
    assert client.calls["notes"] == ["builtin", "dsh"]
    assert job["agent"] == "dsh"
    tasks = client.get(f"/api/v1/jobs/{job_id}/tasks").json()["tasks"]
    assert [task["stage"] for task in tasks] == ["download", "media", "output", "organize", "organize"]


def test_rerun_validates_stage_and_state(local_app):
    client = local_app
    job_id = client.post(
        "/api/v1/jobs", json={"source": "lecture.mp4", "agent": "none", "proofread": False, "frames": False}
    ).json()["id"]
    _wait(client, job_id)
    response = client.post(f"/api/v1/jobs/{job_id}/rerun", json={"from_stage": "render"})
    assert response.status_code == 400 and "from_stage" in response.json()["error"]
    assert client.post("/api/v1/jobs/missing/rerun", json={}).status_code == 404


def test_job_can_stop_after_download_and_continue_later(local_app):
    client = local_app
    response = client.post(
        "/api/v1/jobs",
        json={
            "source": "lecture.mp4",
            "agent": "none",
            "proofread": False,
            "frames": False,
            "until": "download",
            "delete_video": True,
        },
    )
    assert response.status_code == 200, response.text
    job_id = response.json()["id"]
    job = _wait(client, job_id)
    assert job["until"] == "download"
    assert "已完成到「下载」阶段" in job["message"]
    assert client.calls["transcribe"] == 0
    stages = [task["stage"] for task in client.get(f"/api/v1/jobs/{job_id}/tasks").json()["tasks"]]
    assert stages == ["download"]
    assert not any(item["kind"] == "notes" for item in job["files"])

    # 继续处理：从下一个阶段开始，下载直接复用；目标阶段默认回到整理
    response = client.post(f"/api/v1/jobs/{job_id}/rerun", json={"from_stage": "media"})
    assert response.status_code == 200, response.text
    job = _wait(client, job_id)
    assert job["until"] == "organize"
    assert client.calls["transcribe"] == 1
    tasks = client.get(f"/api/v1/jobs/{job_id}/tasks").json()["tasks"]
    assert [task["stage"] for task in tasks].count("download") == 1
    assert [task["stage"] for task in tasks][-1] == "organize"
    assert any(item["kind"] == "notes" for item in job["files"])


def test_until_is_validated(local_app):
    client = local_app
    response = client.post("/api/v1/jobs", json={"source": "lecture.mp4", "agent": "none", "until": "render"})
    assert response.status_code == 400 and "until" in response.json()["error"]
    job_id = client.post(
        "/api/v1/jobs",
        json={"source": "lecture.mp4", "agent": "none", "proofread": False, "frames": False, "until": "media"},
    ).json()["id"]
    _wait(client, job_id)
    response = client.post(f"/api/v1/jobs/{job_id}/rerun", json={"from_stage": "output", "until": "media"})
    assert response.status_code == 400 and "until" in response.json()["error"]


def test_rerun_keeps_the_stage_the_job_was_told_to_stop_at(local_app):
    """只选了「下载」的课次，重新运行（例如重试下载）不该悄悄变成跑完整条流水线。"""
    client = local_app
    job_id = client.post(
        "/api/v1/jobs",
        json={"source": "lecture.mp4", "agent": "none", "proofread": False, "frames": False, "until": "download"},
    ).json()["id"]
    assert _wait(client, job_id)["until"] == "download"

    response = client.post(f"/api/v1/jobs/{job_id}/rerun", json={"from_stage": "download"})  # 没有说明 until
    assert response.status_code == 200, response.text
    job = _wait(client, job_id)
    assert job["until"] == "download" and "已完成到「下载」阶段" in job["message"]
    assert client.calls["transcribe"] == 0  # 没有转写

    # 明确说明时按说明来；从更靠后的阶段开始时原来的设置不再适用，跑到最后
    job = client.post(f"/api/v1/jobs/{job_id}/rerun", json={"from_stage": "download", "until": "media"}).json()["job"]
    assert job["until"] == "media"
    _wait(client, job_id)
    assert client.calls["transcribe"] == 1
    response = client.post(f"/api/v1/jobs/{job_id}/rerun", json={"from_stage": "output"})
    assert response.status_code == 200, response.text
    assert response.json()["job"]["until"] == "organize"
    _wait(client, job_id)


def test_rerun_between_two_stages_keeps_a_later_saved_stop(local_app):
    client = local_app
    job_id = client.post(
        "/api/v1/jobs",
        json={"source": "lecture.mp4", "agent": "none", "proofread": False, "frames": False, "until": "output"},
    ).json()["id"]
    _wait(client, job_id)
    job = client.post(f"/api/v1/jobs/{job_id}/rerun", json={"from_stage": "media"}).json()["job"]
    assert job["until"] == "output"  # 保存的设置不早于起始阶段，沿用
    _wait(client, job_id)


def test_the_local_app_does_not_dispatch_node_cleanup_to_its_own_nodes(local_app):
    """本机节点与 Hub 共用任务目录，视频由 Hub 一侧的清理处理，不需要再给它们派节点清理任务。"""
    client = local_app
    job_id = client.post(
        "/api/v1/jobs",
        json={
            "source": "lecture.mp4",
            "agent": "none",
            "proofread": False,
            "frames": False,
            "delete_video": True,
            "delete_node_video": True,
        },
    ).json()["id"]
    _wait(client, job_id)
    stages = [task["stage"] for task in client.get(f"/api/v1/jobs/{job_id}/tasks").json()["tasks"]]
    assert "node_cleanup" not in stages
