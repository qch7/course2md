"""节点上传期间的租约与按内容同步回归。"""

import os
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import update

from course2md.core import Database, TaskQueue
from course2md.core.models import TaskRow
from course2md.hub.app import create_app
from course2md.jobs.manager import JobManager
from course2md.stages.artifacts import MediaFile, Notes
from course2md.stages.codec import options_to_dict
from course2md.stages.options import JobOptions
from course2md.storage import LocalFileStore
from course2md.worker import WorkerRunner
from course2md.worker.client import RemoteWorker


def test_lease_and_online_heartbeat_continue_during_slow_completion(tmp_path, monkeypatch):
    db = Database.at(tmp_path / "tasks.sqlite3")
    queue = TaskQueue(db, LocalFileStore(tmp_path / "objects"))
    renewed = threading.Event()
    uploading = threading.Event()
    original_renew, original_complete = queue.renew, queue.complete

    def renew(*args):
        result = original_renew(*args)
        if uploading.is_set():
            renewed.set()
        return result

    def complete(*args, **kwargs):
        uploading.set()
        assert renewed.wait(4), "上传时必须继续续约"
        return original_complete(*args, **kwargs)

    monkeypatch.setattr(queue, "renew", renew)
    monkeypatch.setattr(queue, "complete", complete)
    monkeypatch.setattr(
        "course2md.worker.runner.create_stage", lambda *a, **k: SimpleNamespace(run=lambda *a: None, resources=dict)
    )
    runner = WorkerRunner(queue, set(), worker_id="w", lease_seconds=3)
    runner.register()
    task = queue.enqueue(
        "job", "output", {"options": options_to_dict(JobOptions(source="x", out_dir=tmp_path)), "inputs": None}
    )
    try:
        assert runner.run_once()
        assert queue.get(task)["status"] == "done"
        assert queue.workers()[0]["online"]
    finally:
        db.dispose()


def test_modified_outputs_upload_even_with_unchanged_mtime(tmp_path):
    transport = Mock()
    node = RemoteWorker(transport, set(), tmp_path)
    file = tmp_path / "notes.md"
    file.write_text("old")
    old_time = file.stat().st_mtime
    node._before["t"] = node._files(tmp_path)
    file.write_text("new")
    os.utime(file, (old_time, old_time))
    assert "notes.md" in node.upload_outputs("t", tmp_path)
    transport.upload.assert_called_once()


def test_stopping_worker_returns_task_to_queue_for_restart(tmp_path, monkeypatch):
    db = Database.at(tmp_path / "tasks.sqlite3")
    queue = TaskQueue(db, LocalFileStore(tmp_path / "objects"))
    started = threading.Event()

    def run(ctx, _inputs):
        started.set()
        assert ctx.cancel.wait(4)
        ctx.check()

    monkeypatch.setattr(
        "course2md.worker.runner.create_stage", lambda *a, **k: SimpleNamespace(run=run, resources=dict)
    )
    task = queue.enqueue(
        "job",
        "output",
        {
            "options": options_to_dict(JobOptions(source="x", out_dir=tmp_path)),
            "inputs": None,
        },
    )
    runner = WorkerRunner(queue, set(), worker_id="w", poll_interval=0.02).start()
    try:
        assert started.wait(4)
        runner.stop()
        assert queue.get(task)["status"] == "pending"
        assert queue.claim("replacement", set()).id == task
    finally:
        runner.stop()
        db.dispose()


@pytest.mark.parametrize("reason", ["cancelled", "expired"])
def test_lost_lease_during_staging_cannot_overwrite_existing_notes(tmp_path, monkeypatch, reason):
    manager = JobManager(tmp_path / "db.sqlite3", builtin_worker=False)
    root = tmp_path / "course"
    target = root / "course_详细笔记.md"
    target.parent.mkdir(parents=True)
    target.write_text("保留现有笔记", encoding="utf-8")
    queue = manager.queue
    worker, token = queue.create_worker_token("test")
    task = queue.enqueue("job", "organize", {"options": {"out_dir": str(root)}})
    queue.claim(worker, set())
    digest = queue.store.put_bytes("已失效的回传笔记".encode())
    copy_to = queue.store.copy_to

    def lose_lease(digest, path):
        result = copy_to(digest, path)
        if reason == "cancelled":
            queue.cancel(task)
        else:
            with queue.db.session() as session:
                session.execute(update(TaskRow).where(TaskRow.id == task).values(lease_until=time.time() - 1))
        return result

    monkeypatch.setattr(queue.store, "copy_to", lose_lease)
    try:
        client = TestClient(create_app(manager), base_url="http://127.0.0.1")
        response = client.post(
            f"/api/v1/worker/tasks/{task}/complete",
            headers={"Authorization": f"Bearer {token}"},
            json={"output": {}, "files": {"course_详细笔记.md": digest}},
        )
        assert response.status_code == 409
        assert target.read_text(encoding="utf-8") == "保留现有笔记"
        assert not list(root.parent.glob(".course2md-publish-*"))
    finally:
        manager.close()


def _complete_as_node(tmp_path, output, inputs=None):
    """以远程节点身份领取一个整理任务并提交 output，返回响应与任务目录。"""
    manager = JobManager(tmp_path / "db.sqlite3", builtin_worker=False)
    root = tmp_path / "course"
    root.mkdir()
    queue = manager.queue
    worker, token = queue.create_worker_token("test")
    task = queue.enqueue("job", "organize", {"options": {"out_dir": str(root)}, "inputs": inputs})
    queue.claim(worker, set())
    try:
        client = TestClient(create_app(manager), base_url="http://127.0.0.1")
        response = client.post(
            f"/api/v1/worker/tasks/{task}/complete",
            headers={"Authorization": f"Bearer {token}"},
            json={"output": output},
        )
        return response, queue.get(task)["status"]
    finally:
        manager.close()


def test_node_cannot_point_outputs_at_files_outside_the_job_directory(tmp_path):
    """节点回传的笔记路径指向 Hub 上的其它文件时必须拒绝，否则 Hub 会把它读进笔记版本。"""
    secret = tmp_path / "secret.env"
    secret.write_text("API_KEY=x", encoding="utf-8")
    output = {**Notes(detailed=secret, brief=secret).to_dict(), "brief": "job://notes/b.md"}
    response, status = _complete_as_node(tmp_path, output)
    assert response.status_code == 400
    assert "任务目录之外" in response.json()["error"]
    assert status == "leased"


def test_node_outputs_inside_the_job_directory_are_accepted(tmp_path):
    output = {
        **Notes(detailed=Path(), brief=Path()).to_dict(),
        "detailed": "job://notes/a.md",
        "brief": "job://notes/b.md",
    }
    response, status = _complete_as_node(tmp_path, output)
    assert response.status_code == 200, response.text
    assert status == "done"


def test_node_may_hand_back_a_path_the_hub_gave_it(tmp_path):
    """本地视频不在任务目录内，但它来自 Hub 交给节点的输入，原样带回是正常的。"""
    video = tmp_path / "videos" / "lecture.mp4"
    media = MediaFile(path=video, name="lecture").to_dict()
    response, status = _complete_as_node(tmp_path, [media], inputs=[media])
    assert response.status_code == 200, response.text
    assert status == "done"


def test_repeating_a_complete_that_already_took_effect_returns_the_same_result(tmp_path):
    """节点没收到响应而重试：同一份结果按成功返回，换了内容的提交仍然拒绝。"""
    manager = JobManager(tmp_path / "db.sqlite3", builtin_worker=False)
    root = tmp_path / "course"
    root.mkdir()
    queue = manager.queue
    worker, token = queue.create_worker_token("test")
    task = queue.enqueue("job", "organize", {"options": {"out_dir": str(root)}, "inputs": None})
    queue.claim(worker, set())
    output = {**Notes(detailed=Path(), brief=Path()).to_dict(), "detailed": "job://a.md", "brief": "job://b.md"}
    try:
        client = TestClient(create_app(manager), base_url="http://127.0.0.1")
        url, headers = f"/api/v1/worker/tasks/{task}/complete", {"Authorization": f"Bearer {token}"}
        first = client.post(url, headers=headers, json={"output": output})
        again = client.post(url, headers=headers, json={"output": output})
        changed = client.post(url, headers=headers, json={"output": {**output, "brief": "job://c.md"}})
        assert first.status_code == 200 and again.status_code == 200
        assert again.json()["result"] == first.json()["result"]
        assert changed.status_code == 409
    finally:
        manager.close()


def _runner_with_stage(tmp_path, run, exec_lock=None):
    db = Database.at(tmp_path / "tasks.sqlite3")
    queue = TaskQueue(db, LocalFileStore(tmp_path / "objects"))
    runner = WorkerRunner(queue, set(), worker_id="w", exec_lock=exec_lock)
    runner.register()
    task = queue.enqueue(
        "job", "output", {"options": options_to_dict(JobOptions(source="x", out_dir=tmp_path)), "inputs": None}
    )
    return db, queue, runner, task


def test_a_stage_cancelled_through_its_own_error_type_is_reported_as_cancelled(tmp_path, monkeypatch):
    """Agent 取消时抛 AgentError("任务已取消")：Hub 上应记为已取消，而不是失败。"""
    from course2md.agents import AgentError

    def run(ctx, inputs):
        ctx.cancel.set()
        raise AgentError("任务已取消")

    monkeypatch.setattr(
        "course2md.worker.runner.create_stage", lambda *a, **k: SimpleNamespace(run=run, resources=dict)
    )
    db, queue, runner, task = _runner_with_stage(tmp_path, run)
    try:
        assert runner.run_once()
        assert queue.get(task)["status"] == "cancelled"
    finally:
        db.dispose()


def test_nodes_sharing_an_exec_lock_hold_it_while_claiming(tmp_path, monkeypatch):
    """先拿锁再领取：否则同机几条连接会同时领到任务，后领到的带着租约空等。"""
    lock = threading.Lock()
    seen = []
    monkeypatch.setattr(
        "course2md.worker.runner.create_stage",
        lambda *a, **k: SimpleNamespace(run=lambda *a: seen.append(("run", lock.locked())), resources=dict),
    )
    db, queue, runner, task = _runner_with_stage(tmp_path, None, exec_lock=lock)
    claim = queue.claim

    def spy(*args, **kwargs):
        seen.append(("claim", lock.locked()))
        return claim(*args, **kwargs)

    monkeypatch.setattr(queue, "claim", spy)
    try:
        assert runner.run_once()
        assert seen == [("claim", True), ("run", True)]
        assert not lock.locked()  # 执行完释放
        assert not runner.run_once()  # 没有任务时也不会把锁留着
        assert not lock.locked()
        assert queue.get(task)["status"] == "done"
    finally:
        db.dispose()


def test_a_claim_whose_response_fails_is_handed_back_at_once(tmp_path, monkeypatch):
    """领取已提交、但组装响应时出错：任务立即回到队列，而不是被占着直到租约过期。"""
    manager = JobManager(tmp_path / "db.sqlite3", builtin_worker=False)
    queue = manager.queue
    worker, token = queue.create_worker_token("test")
    task = queue.enqueue("job", "organize", {"options": {"out_dir": str(tmp_path / "course")}, "inputs": None})

    def broken(task):
        raise OSError("磁盘读取失败")

    monkeypatch.setattr("course2md.hub.api.worker._claimed_payload", broken)
    try:
        client = TestClient(create_app(manager), base_url="http://127.0.0.1", raise_server_exceptions=False)
        response = client.post(
            "/api/v1/worker/claim", headers={"Authorization": f"Bearer {token}"}, json={"capabilities": []}
        )
        assert response.status_code == 500
        # 未预料的异常只进服务端日志，原始消息（可能带路径等内部信息）不回给客户端
        assert "磁盘读取失败" not in response.text
        state = queue.get(task)
        assert state["status"] == "pending" and state["attempts"] == 0
    finally:
        manager.close()


def test_a_failed_publish_puts_every_file_back(tmp_path, monkeypatch):
    """第二个文件替换失败（Windows 上被 Obsidian 打开）：已替换的第一个文件也要还原，任务目录不能新旧混杂。"""
    manager = JobManager(tmp_path / "db.sqlite3", builtin_worker=False)
    root = tmp_path / "course"
    (root / "notes").mkdir(parents=True)
    detailed, brief = root / "a_详细笔记.md", root / "a_缩略笔记.md"
    detailed.write_text("旧详细", encoding="utf-8")
    brief.write_text("旧缩略", encoding="utf-8")
    queue = manager.queue
    worker, token = queue.create_worker_token("test")
    task = queue.enqueue("job", "organize", {"options": {"out_dir": str(root)}, "inputs": None})
    queue.claim(worker, set())
    files = {
        "a_详细笔记.md": queue.store.put_bytes("新详细".encode()),
        "a_缩略笔记.md": queue.store.put_bytes("新缩略".encode()),
        "notes/new.png": queue.store.put_bytes(b"png"),
    }
    real_replace = Path.replace

    def locked(self, target):
        if brief in (self, Path(target)):  # 被打开的文件既挪不走，也不能被覆盖
            raise PermissionError("文件正被另一个程序使用")
        return real_replace(self, target)

    monkeypatch.setattr(Path, "replace", locked)
    try:
        client = TestClient(create_app(manager), base_url="http://127.0.0.1", raise_server_exceptions=False)
        response = client.post(
            f"/api/v1/worker/tasks/{task}/complete",
            headers={"Authorization": f"Bearer {token}"},
            json={"output": None, "files": files},
        )
        assert response.status_code == 500
        assert detailed.read_text(encoding="utf-8") == "旧详细"
        assert brief.read_text(encoding="utf-8") == "旧缩略"
        assert not (root / "notes" / "new.png").exists()
        assert queue.get(task)["status"] == "leased"
    finally:
        manager.close()


def test_runner_hands_the_result_to_submit_and_interrupt_cancels_the_running_stage(tmp_path, monkeypatch):
    """子类通过 submit 改变提交方式（远程节点先上传文件），interrupt 取消正在执行的阶段，都不必碰私有成员。"""
    started = threading.Event()

    def wait_for_cancel(ctx, inputs):
        started.set()
        while not ctx.cancel.is_set():
            time.sleep(0.01)

    stages = iter([lambda ctx, inputs: None, wait_for_cancel])
    monkeypatch.setattr(
        "course2md.worker.runner.create_stage", lambda *a, **k: SimpleNamespace(run=next(stages), resources=dict)
    )
    db, queue, runner, task = _runner_with_stage(tmp_path, None)
    submitted = []
    runner.submit = lambda task, output, warnings, model: submitted.append(task.id)
    try:
        assert runner.run_once()
        assert submitted == [task]

        second = queue.enqueue(
            "job", "output", {"options": options_to_dict(JobOptions(source="x", out_dir=tmp_path)), "inputs": None}
        )
        worker = threading.Thread(target=runner.run_once)
        worker.start()
        assert started.wait(5)
        runner.interrupt()
        worker.join(5)
        assert not worker.is_alive()
        assert queue.get(second)["status"] == "pending"  # 停机导致的取消交还任务
        assert submitted == [task]
    finally:
        db.dispose()
