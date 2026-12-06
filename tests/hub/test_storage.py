"""存储管理：按课次统计中间产物，并按类型清理（保留转写与笔记，之后重跑会重新生成被清理的部分）。"""

from __future__ import annotations

import time
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from course2md.asr.formats import Segment
from course2md.core.accounts import User
from course2md.hub.app import create_app
from course2md.hub.service import cleanup_storage, storage_overview
from course2md.hub.service.storage import classify
from course2md.jobs import manager as server
from course2md.refine.lesson import NotePair
from course2md.resolvers.base import MediaRef
from course2md.stages import download as download_stage
from course2md.stages import media as media_stage

VIDEO = b"v" * 2048


@pytest.fixture
def app(tmp_path, monkeypatch):
    from course2md.refine import lesson

    fetched: list[object] = []

    def fetch(ref, dest, **kwargs):
        fetched.append(dest)
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(VIDEO)
        return dest

    monkeypatch.setattr(
        media_stage,
        "WhisperBackend",
        lambda cfg: SimpleNamespace(cfg=cfg, transcribe=lambda s: [Segment(0, 2, "讲话。")]),
    )
    monkeypatch.setattr(media_stage.audio_mod, "prepare", lambda path, wav: (wav, 60))
    monkeypatch.setattr(media_stage.audio_mod, "read_wav", lambda path: [])
    refs = [MediaRef("https://cdn.example/lecture.mp4", "lecture.mp4", view=1)]
    monkeypatch.setattr(download_stage, "get_resolver", lambda source: SimpleNamespace(resolve=lambda *args: refs))
    monkeypatch.setattr(download_stage, "download", fetch)
    monkeypatch.setattr(lesson, "build_note_pair", lambda *args, **kwargs: NotePair("# 详细版\n", "# 缩略版\n"))
    monkeypatch.setenv("COURSE2MD_OUT_DIR", str(tmp_path / "out"))
    monkeypatch.setenv("COURSE2MD_API_KEY", "test-key")

    manager = server.JobManager(tmp_path / "out" / ".course2md" / "workspace.sqlite3")
    manager.builtin_worker.poll_interval = 0.02
    with TestClient(create_app(manager), base_url="http://127.0.0.1:8765") as client:
        client.manager, client.fetched = manager, fetched
        yield client
    manager.close()


def _wait(client, job_id, timeout=20):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        job = client.get(f"/api/v1/jobs/{job_id}").json()
        if job["status"] in ("done", "failed", "cancelled"):
            assert job["status"] == "done", job.get("error") or job["logs"][-3:]
            return job
        time.sleep(0.05)
    raise AssertionError("任务未在限定时间内结束")


def _finished_job(client) -> str:
    response = client.post(
        "/api/v1/jobs",
        json={
            "source": "https://cdn.example/course",
            "agent": "none",
            "proofread": False,
            "frames": False,
            "delete_video": False,
        },
    )
    assert response.status_code == 200, response.text
    job_id = response.json()["id"]
    _wait(client, job_id)
    return job_id


def test_files_are_classified_by_where_they_live():
    from pathlib import PurePosixPath as P

    assert classify(P("media/a.mp4")) == "video"
    assert classify(P("audio/a.wav")) == "audio"
    assert classify(P("frames/a_00-00-05.jpg")) == "frames"
    assert classify(P("notes/agent-workspace/w1/context.json")) == "workspace"
    # 笔记在顶层，转写在 transcripts/，配图与 ZIP 在 notes/ 下
    assert classify(P("课_2026-11-09_详细笔记.md")) == "notes"
    assert classify(P("课_2026-11-09_缩略笔记.md")) == "notes"
    assert classify(P("notes/assets/fig.jpg")) == "notes"
    assert classify(P("notes/课_2026-11-09_笔记.zip")) == "notes"
    assert classify(P("transcripts/a.srt")) == "transcript"
    assert classify(P("transcripts/a.meta.json")) == "transcript"
    # 顶层只认两份笔记，其余（包括 job.json 与不带笔记后缀的 .md）都归"其他"
    assert classify(P("课_教室全景.md")) == "other"
    assert classify(P("job.json")) == "other"
    assert classify(P("misc/readme.bin")) == "other"


def test_overview_groups_usage_by_course_and_kind(app):
    job_id = _finished_job(app)
    data = app.get("/api/v1/storage").json()

    assert data["kinds"]["video"] == {"size": len(VIDEO), "files": 1}
    assert data["kinds"]["transcript"]["size"] > 0 and data["kinds"]["notes"]["size"] > 0
    assert data["total_size"] == sum(item["size"] for item in data["kinds"].values())
    assert data["disk"]["free"] > 0
    (course,) = data["courses"]
    (job,) = course["jobs"]
    assert job["id"] == job_id and job["until"] == "organize" and not job["busy"]
    assert job["kinds"]["video"]["size"] == len(VIDEO) and course["size"] == job["size"] == data["total_size"]
    cleanable = {item["kind"] for item in data["catalog"] if item["cleanable"]}
    assert cleanable == {"video", "audio", "frames"}
    assert all(item["impact"] for item in data["catalog"] if item["cleanable"])


def test_cleanup_removes_only_the_chosen_kinds_and_a_rerun_downloads_again(app):
    job_id = _finished_job(app)
    root = app.manager.get(job_id).out_dir
    assert len(app.fetched) == 1

    preview = app.post("/api/v1/storage/cleanup", json={"job_ids": [job_id], "kinds": ["video"], "dry_run": True})
    assert preview.status_code == 200, preview.text
    assert preview.json()["freed"] == len(VIDEO) and preview.json()["dry_run"] is True
    assert (root / "media" / "lecture.mp4").is_file()  # 预览不删除

    done = app.post("/api/v1/storage/cleanup", json={"job_ids": [job_id], "kinds": ["video"]}).json()
    assert done["freed"] == len(VIDEO) and done["jobs"][0]["removed"] == 1
    assert not (root / "media").exists()
    assert list((root / "transcripts").glob("*.srt")) and list(root.glob("*_详细笔记.md"))  # 转写与笔记保留
    assert not any(item["kind"] == "media" for item in app.get(f"/api/v1/jobs/{job_id}").json()["files"])
    assert "video" not in app.get("/api/v1/storage").json()["kinds"]

    # 视频已被清理：从「转写」重跑时，下载阶段的缓存不可用，重新下载
    response = app.post(f"/api/v1/jobs/{job_id}/rerun", json={"from_stage": "media"})
    assert response.status_code == 200, response.text
    _wait(app, job_id)
    assert len(app.fetched) == 2


def test_cleanup_validates_requests_and_skips_running_jobs(app):
    job_id = _finished_job(app)
    for body in (
        {"job_ids": [job_id], "kinds": ["notes"]},
        {"job_ids": [job_id], "kinds": []},
        {"job_ids": [], "kinds": ["video"]},
    ):
        assert app.post("/api/v1/storage/cleanup", json=body).status_code == 400, body
    assert app.post("/api/v1/storage/cleanup", json={"job_ids": ["missing"], "kinds": ["video"]}).status_code == 404

    job = app.manager.get(job_id)
    job.status = "running"
    result = app.post("/api/v1/storage/cleanup", json={"job_ids": [job_id], "kinds": ["video"]}).json()
    assert result["freed"] == 0 and "正在运行" in result["jobs"][0]["skipped"]
    assert (job.out_dir / "media" / "lecture.mp4").is_file()
    job.status = "done"


def test_other_users_cannot_see_or_clean_these_jobs(app):
    job_id = _finished_job(app)
    stranger = User(id="someone-else", username="别人")
    assert storage_overview(app.manager, stranger)["courses"] == []
    from course2md.hub.access import NotFound

    with pytest.raises(NotFound):
        cleanup_storage(app.manager, stranger, [job_id], ["video"])
    assert (app.manager.get(job_id).out_dir / "media" / "lecture.mp4").is_file()


def test_symlinks_are_never_followed(app, tmp_path):
    job_id = _finished_job(app)
    root = app.manager.get(job_id).out_dir
    outside = tmp_path / "precious.bin"
    outside.write_bytes(b"keep")
    link = root / "media" / "link.mp4"
    try:
        link.symlink_to(outside)
    except OSError:
        pytest.skip("当前系统不允许创建符号链接")
    app.post("/api/v1/storage/cleanup", json={"job_ids": [job_id], "kinds": ["video"]})
    assert outside.read_bytes() == b"keep"
