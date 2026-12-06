"""节点协议版本：旧节点领不到任务、界面能看出需要升级，版本不一致的节点不会硬连上去。"""

from __future__ import annotations

import threading
import time
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from course2md.core import Database, TaskQueue
from course2md.core.queue import NODE_PROTOCOL, PROTOCOL_CAPABILITY, node_protocol
from course2md.hub.service.workers import list_workers
from course2md.stages.executor import QueueExecutor
from course2md.storage import LocalFileStore
from course2md.worker import WorkerRunner
from course2md.worker.client import HttpTransport, ProtocolMismatch, RemoteWorker, mismatch_message
from course2md.worker.link import HubLinkManager


@pytest.fixture
def queue(tmp_path):
    db = Database.at(tmp_path / "hub.sqlite3")
    yield TaskQueue(db, LocalFileStore(tmp_path / "objects"))
    db.dispose()


def test_nodes_without_a_declaration_count_as_protocol_one():
    assert node_protocol(["asr", "frames"]) == 1
    assert node_protocol(["asr", PROTOCOL_CAPABILITY]) == NODE_PROTOCOL
    assert node_protocol(["protocol:7", "protocol:x"]) == 7


def test_every_runner_declares_the_protocol_itself(queue):
    runner = WorkerRunner(queue, {"asr"}, worker_id="new")
    assert PROTOCOL_CAPABILITY in runner.capabilities and "asr" in runner.capabilities
    runner.register()
    assert PROTOCOL_CAPABILITY in queue.workers()[0]["capabilities"]


def test_an_old_node_never_claims_a_task_and_a_new_one_does(queue):
    queue.register_worker("old", "旧节点", ["asr"], kind="remote")
    queue.register_worker("new", "新节点", ["asr", PROTOCOL_CAPABILITY], kind="remote")
    task_id = queue.enqueue("job", "media", {}, requires=["asr", PROTOCOL_CAPABILITY])
    assert queue.claim("old", {"asr"}) is None
    assert queue.claim("new", {"asr", PROTOCOL_CAPABILITY}).id == task_id


def test_the_worker_list_flags_nodes_that_need_an_upgrade(queue):
    queue.register_worker("old", "旧节点", ["asr"], kind="remote")
    queue.register_worker("new", "新节点", ["asr", PROTOCOL_CAPABILITY], kind="remote")
    manager = SimpleNamespace(queue=queue)
    by_id = {item["id"]: item for item in list_workers(manager)}
    assert by_id["old"]["compatible"] is False and by_id["old"]["protocol"] == 1
    assert by_id["new"]["compatible"] is True and by_id["new"]["protocol"] == NODE_PROTOCOL
    assert by_id["old"]["hub_protocol"] == NODE_PROTOCOL


def test_waiting_for_an_old_node_says_the_version_does_not_match(queue):
    queue.register_worker("old", "旧节点", ["asr"], kind="remote")
    executor = QueueExecutor(queue, "job")
    message = executor._waiting_message(["asr", PROTOCOL_CAPABILITY], None)
    assert "版本" in message and "升级" in message

    # 没有任何节点具备所需能力时，仍然提示缺少的能力，而且不把协议要求当成"缺失的能力"
    message = executor._waiting_message(["agent:dsh", PROTOCOL_CAPABILITY], None)
    assert "agent:dsh" in message and "protocol" not in message


def test_register_refuses_a_hub_with_another_protocol(tmp_path):
    transport = Mock()
    transport.hub_protocol = NODE_PROTOCOL + 1
    transport.worker_id = "node-1"
    worker = RemoteWorker(transport, {"asr"}, tmp_path)
    with pytest.raises(ProtocolMismatch, match="版本过旧"):
        worker.register()
    transport.leave.assert_called_once_with("node-1")  # 立刻下线，不让 Hub 以为它可用

    transport.hub_protocol = 1  # 旧 Hub 不返回协议版本，按 1 计
    with pytest.raises(ProtocolMismatch, match="Hub 的版本过旧"):
        RemoteWorker(transport, {"asr"}, tmp_path).register()

    transport.hub_protocol = NODE_PROTOCOL
    RemoteWorker(transport, {"asr"}, tmp_path).register()  # 一致时正常登记


def test_the_message_tells_which_side_to_upgrade():
    assert "本机" in mismatch_message(NODE_PROTOCOL + 1) and "更新" in mismatch_message(NODE_PROTOCOL + 1)
    assert "升级 Hub" in mismatch_message(NODE_PROTOCOL - 1)


def test_the_http_handshake_returns_the_hub_protocol(monkeypatch, tmp_path):
    transport = HttpTransport("https://hub.example.com", "token")
    monkeypatch.setattr(transport, "_call", lambda *args, **kwargs: {"worker_id": "w1", "protocol": NODE_PROTOCOL})
    transport.register_worker("", "n", ["asr"])
    assert transport.hub_protocol == NODE_PROTOCOL
    monkeypatch.setattr(transport, "_call", lambda *args, **kwargs: {"worker_id": "w1"})
    transport.register_worker("", "n", ["asr"])
    assert transport.hub_protocol == 1


def _wait_until(predicate, timeout: float = 5.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.05)
    return False


def test_a_link_to_a_mismatched_hub_stops_with_a_clear_status(tmp_path):
    """版本不一致时重试没有意义：状态变为 version_mismatch、给出原因，并且不再反复连接。"""
    calls = {"register": 0}

    class OldHub(HttpTransport):
        def register_worker(self, worker_id, name, capabilities, kind="remote", version=""):
            calls["register"] += 1
            self.worker_id = "node-1"
            self.hub_protocol = 1

        def leave(self, worker_id=""):
            return None

    def factory(cfg, caps, work_dir, resources, exec_lock, on_start, on_end):
        return RemoteWorker(OldHub(cfg.hub_url, cfg.token), caps, work_dir, name=cfg.name, resources=resources)

    manager = HubLinkManager(tmp_path / "hub-links.json", worker_factory=factory)
    try:
        link = manager.add_link("https://hub.example.com", "c2m_sometoken123456")
        assert _wait_until(lambda: manager.get_link(link["id"])["status"] == "version_mismatch")
        # 线程结束才说明不会再重连
        assert _wait_until(lambda: not manager._sessions[link["id"]].is_active())
        assert calls["register"] == 1
        snapshot = manager.get_link(link["id"])
        assert "Hub 的版本过旧" in snapshot["last_error"]
        assert any("版本不匹配" in line for line in snapshot["logs"])
    finally:
        manager.close()


def test_restarting_a_link_reconnects_it(tmp_path):
    registered = threading.Semaphore(0)
    ids = []

    class Hub(HttpTransport):
        def register_worker(self, worker_id, name, capabilities, kind="remote", version=""):
            self.worker_id = f"node-{len(ids)}"
            ids.append(self.worker_id)
            self.hub_protocol = NODE_PROTOCOL
            registered.release()

        def touch_worker(self, worker_id):
            return None

        def leave(self, worker_id=""):
            return None

        def claim(self, *args, **kwargs):
            return None

    def factory(cfg, caps, work_dir, resources, exec_lock, on_start, on_end):
        worker = RemoteWorker(Hub(cfg.hub_url, cfg.token), caps, work_dir, name=cfg.name, resources=resources)
        worker.poll_interval = 0.02
        return worker

    manager = HubLinkManager(tmp_path / "hub-links.json", worker_factory=factory)
    try:
        link = manager.add_link("https://hub.example.com", "c2m_sometoken123456")
        assert registered.acquire(timeout=5)
        assert _wait_until(lambda: manager.get_link(link["id"])["status"] == "online")
        manager.restart(link["id"])
        assert registered.acquire(timeout=5)  # 重新向 Hub 登记了一次
        assert _wait_until(lambda: manager.get_link(link["id"])["status"] == "online")
        assert len(ids) == 2
        with pytest.raises(KeyError):
            manager.restart("missing")
    finally:
        manager.close()
