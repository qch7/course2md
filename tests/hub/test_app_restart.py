"""从网页重启本地应用：只在本地应用里可用，有任务运行时需要确认。"""

from __future__ import annotations

import threading
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from course2md.hub.app import create_app
from course2md.hub.service import app_restart
from course2md.jobs import manager as server


@pytest.fixture
def app(tmp_path, monkeypatch):
    monkeypatch.setattr("course2md.agents.dsh.dsh_prefix", list)
    monkeypatch.setattr("course2md.agents.codex.codex_prefix", list)
    # 计时器在 start() 时立刻执行：重启是否被安排在请求返回时就已确定，断言“没有重启”不必等待
    monkeypatch.setattr(
        app_restart,
        "threading",
        SimpleNamespace(Timer=lambda delay, action: SimpleNamespace(daemon=True, start=action)),
    )
    manager = server.JobManager(tmp_path / "out" / ".course2md" / "workspace.sqlite3")
    application = create_app(manager)
    fired = threading.Event()
    application.state.request_restart = fired.set
    with TestClient(application, base_url="http://127.0.0.1:8765") as client:
        client.fired, client.manager = fired, manager
        yield client
    manager.close()


def test_restart_runs_the_hook_after_the_response(app):
    response = app.post("/api/v1/system/restart", json={})
    assert response.status_code == 200 and response.json()["ok"] is True
    assert app.fired.is_set()


def test_running_jobs_need_confirmation_before_a_restart(app):
    from course2md.jobs.job import Job

    job = Job(id="j1", source="s", title="t", out_dir=app.manager.data_dir / "j1", status="running")
    with app.manager.locked():
        app.manager.jobs["j1"] = job
    response = app.post("/api/v1/system/restart", json={})
    assert response.status_code == 409
    body = response.json()
    assert body["requires_confirmation"] is True and body["busy"]["jobs"] == 1
    assert not app.fired.is_set()  # 没有确认就不重启

    assert app.post("/api/v1/system/restart", json={"force": True}).status_code == 200
    assert app.fired.is_set()


def test_restart_is_unavailable_without_a_hook(app):
    app.app.state.request_restart = None
    response = app.post("/api/v1/system/restart", json={})
    assert response.status_code == 400 and "不支持" in response.json()["error"]


def test_the_server_form_cannot_be_restarted_from_the_web(app):
    app.manager.mode = "server"
    response = app.post("/api/v1/system/restart", json={"force": True})
    assert response.status_code in (401, 403)
    assert not app.fired.is_set()


def test_respawn_reuses_the_command_line_without_opening_the_browser(monkeypatch):
    from course2md.hub import app as hub_app

    started = []
    monkeypatch.setattr(hub_app.subprocess, "Popen", lambda argv: started.append(argv))
    monkeypatch.setattr(hub_app.sys, "orig_argv", ["python", "-m", "course2md", "web", "--port", "8800"])
    hub_app._respawn()
    assert started == [["python", "-m", "course2md", "web", "--port", "8800", "--no-open"]]

    started.clear()
    monkeypatch.setattr(hub_app.sys, "orig_argv", ["python", "-m", "course2md", "web", "--no-open"])
    hub_app._respawn()
    assert started == [["python", "-m", "course2md", "web", "--no-open"]]
