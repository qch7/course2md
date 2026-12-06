"""大文件分块上传：绕开代理对单个请求体的限制，支持断点续传，并兼容没有分块接口的旧 Hub。"""

from __future__ import annotations

import hashlib
import os

import pytest

from course2md.hub.app import create_app
from course2md.jobs import manager as server
from course2md.storage import digest_bytes
from course2md.worker import client as worker_client
from course2md.worker.client import HttpTransport, HubError, RemoteWorker
from live_server import LiveServer

CHUNK = 256 * 1024
PROXY_LIMIT = 512 * 1024  # 模拟 Cloudflare 一类代理：超过这个大小的请求体直接拒绝
SIZE = 2 * 1024 * 1024 + 12345  # 约 2.0 MB，分 9 块，最后一块不满


class BodyLimit:
    """放在 Hub 前面的"代理"：拒绝过大的上传请求体，不让它们到达 Hub。同时记录到达 Hub 的请求。"""

    def __init__(self, app, limit: int, log: list[tuple[str, str]], block_parts: bool = False) -> None:
        self.app, self.limit, self.log, self.block_parts = app, limit, log, block_parts

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http":
            self.log.append((scope["method"], scope["path"]))
            headers = {key.decode().lower(): value.decode() for key, value in scope["headers"]}
            too_big = scope["method"] == "PUT" and int(headers.get("content-length") or 0) > self.limit
            hidden = self.block_parts and scope["path"].endswith("/parts")
            if too_big or hidden:
                status, body = (413, b"too large") if too_big else (404, b'{"detail":"Not Found"}')
                await send(
                    {
                        "type": "http.response.start",
                        "status": status,
                        "headers": [(b"content-length", str(len(body)).encode())],
                    }
                )
                await send({"type": "http.response.body", "body": body})
                return
        await self.app(scope, receive, send)


@pytest.fixture
def hub(tmp_path, monkeypatch):
    monkeypatch.setattr(worker_client, "UPLOAD_CHUNK_BYTES", CHUNK)
    monkeypatch.setattr(worker_client, "UPLOAD_PART_ATTEMPTS", 2)
    monkeypatch.setenv("COURSE2MD_OUT_DIR", str(tmp_path / "hub"))
    manager = server.JobManager(tmp_path / "hub" / ".course2md" / "workspace.sqlite3", builtin_worker=False)
    _, token = manager.queue.create_worker_token("上传测试")
    log: list[tuple[str, str]] = []
    live = LiveServer(BodyLimit(create_app(manager, bind_host="127.0.0.1"), PROXY_LIMIT, log))
    transport = HttpTransport(f"http://127.0.0.1:{live.port}", token)
    yield type("Hub", (), {"manager": manager, "transport": transport, "log": log, "live": live, "token": token})
    live.stop()
    manager.close()


@pytest.fixture
def video(tmp_path):
    path = tmp_path / "lecture.mp4"
    path.write_bytes(os.urandom(SIZE))
    return path


def _digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


@pytest.mark.integration
def test_a_file_over_the_proxy_limit_is_uploaded_in_parts(hub, video):
    digest = _digest(video)
    progress = []
    hub.transport.upload(video, digest, lambda done, total: progress.append((done, total)))

    assert hub.manager.queue.store.get_bytes(digest) == video.read_bytes()
    assert progress[-1] == (SIZE, SIZE) and len(progress) == 9
    puts = [path for method, path in hub.log if method == "PUT"]
    assert len(puts) == 9 and all("/parts/" in path for path in puts)  # 没有任何一次整文件 PUT
    assert not hub.manager.queue.store.part_dir(digest).exists()


@pytest.mark.integration
def test_the_old_single_request_upload_would_have_been_rejected(hub, video, monkeypatch):
    """复现线上故障：整文件一次 PUT 超过代理限制。"""
    monkeypatch.setattr(worker_client, "UPLOAD_CHUNK_BYTES", 10 * SIZE)
    with pytest.raises(HubError, match="413"):
        hub.transport.upload(video, _digest(video))


@pytest.mark.integration
def test_an_interrupted_upload_resumes_with_only_the_missing_parts(hub, video, monkeypatch):
    digest = _digest(video)
    real = HttpTransport._put_part
    sent: list[int] = []

    def flaky(self, d, index, data):
        if index == 5:
            raise ConnectionError("连接被重置")
        sent.append(index)
        return real(self, d, index, data)

    monkeypatch.setattr(HttpTransport, "_put_part", flaky)
    with pytest.raises(ConnectionError):
        hub.transport.upload(video, digest)
    assert sent == [0, 1, 2, 3, 4]
    assert sorted(hub.manager.queue.store.list_parts(digest)) == [0, 1, 2, 3, 4]
    assert not hub.manager.queue.store.exists(digest)

    monkeypatch.setattr(HttpTransport, "_put_part", real)
    sent.clear()
    hub.log.clear()
    hub.transport.upload(video, digest)
    uploaded = [path.rsplit("/", 1)[1] for method, path in hub.log if method == "PUT"]
    assert uploaded == ["5", "6", "7", "8"]  # 前面已收到的分块没有重传
    assert hub.manager.queue.store.get_bytes(digest) == video.read_bytes()


@pytest.mark.integration
def test_a_part_that_fails_on_the_network_is_retried(hub, video, monkeypatch):
    import requests

    digest = _digest(video)
    real = HttpTransport._call
    failures = {"left": 1}

    def call(self, method, path, **kwargs):
        if method == "PUT" and path.endswith("/parts/2") and failures["left"]:
            failures["left"] -= 1
            raise requests.ConnectionError("EOF")
        return real(self, method, path, **kwargs)

    monkeypatch.setattr(worker_client.time, "sleep", lambda _seconds: None)
    monkeypatch.setattr(HttpTransport, "_call", call)
    hub.transport.upload(video, digest)
    assert hub.manager.queue.store.get_bytes(digest) == video.read_bytes()
    assert failures["left"] == 0


@pytest.mark.integration
def test_parts_the_hub_lost_before_assembly_are_sent_again(hub, video, monkeypatch):
    digest = _digest(video)
    store = hub.manager.queue.store
    real = store.assemble
    state = {"dropped": False}

    def assemble(d, count):
        if not state["dropped"]:  # 第一次拼接前丢一块（例如被清理）
            state["dropped"] = True
            (store.part_dir(d) / "3").unlink()
        return real(d, count)

    monkeypatch.setattr(store, "assemble", assemble)
    hub.transport.upload(video, digest)
    assert store.get_bytes(digest) == video.read_bytes()
    assert state["dropped"]


@pytest.mark.integration
def test_content_that_does_not_match_the_digest_is_rejected(hub, video):
    wrong = digest_bytes(b"not this file")
    with pytest.raises(HubError, match="不符"):
        hub.transport.upload(video, wrong)
    assert not hub.manager.queue.store.exists(wrong)
    assert not hub.manager.queue.store.part_dir(wrong).exists()


@pytest.mark.integration
def test_an_old_hub_without_part_endpoints_gets_the_single_request_upload(hub, tmp_path, monkeypatch):
    """旧 Hub 没有分块接口：退回整文件上传（小于代理限制时仍然可用）。"""
    small = tmp_path / "small.bin"
    small.write_bytes(os.urandom(300 * 1024))  # 超过分块阈值，但低于代理限制
    hub.live.stop()
    live = LiveServer(BodyLimit(create_app(hub.manager, bind_host="127.0.0.1"), PROXY_LIMIT, hub.log, block_parts=True))
    try:
        transport = HttpTransport(f"http://127.0.0.1:{live.port}", hub.token)
        digest = _digest(small)
        transport.upload(small, digest)
        assert hub.manager.queue.store.get_bytes(digest) == small.read_bytes()
        assert ("PUT", f"/api/v1/worker/blobs/{digest}") in hub.log
    finally:
        live.stop()


@pytest.mark.integration
def test_files_below_the_threshold_still_upload_in_one_request(hub, tmp_path):
    tiny = tmp_path / "tiny.bin"
    tiny.write_bytes(b"x" * 1000)
    hub.transport.upload(tiny, _digest(tiny))
    assert [path for method, path in hub.log if method == "PUT"] == [f"/api/v1/worker/blobs/{_digest(tiny)}"]


@pytest.mark.integration
def test_the_worker_reports_upload_progress_to_the_hub(hub, video, tmp_path):
    """阶段做完后传几百 MB 要好几分钟：进度要告诉 Hub，界面才不会像卡住了。"""
    queue = hub.manager.queue
    task_id = queue.enqueue("job", "download", {"options": {"out_dir": str(tmp_path / "hubjob")}, "inputs": None})
    node = RemoteWorker(hub.transport, set(), tmp_path / "node")
    hub.transport.register_worker("", "n", [])
    task = hub.transport.claim(hub.transport.worker_id, set())
    assert task is not None and task.id == task_id

    root = tmp_path / "node" / "job"
    root.mkdir(parents=True)
    (root / "frames").mkdir()
    (root / "frames" / "big.bin").write_bytes(video.read_bytes())
    node._before[task.id] = {}
    reports: list[str] = []
    real = hub.transport.progress
    hub.transport.progress = lambda *args, **kwargs: (reports.append(args[4]), real(*args, **kwargs))[1]

    files = node.upload_outputs(
        task.id,
        root,
        lambda name, done, total: hub.transport.progress(
            task.id, "w", "上传", 0.3, f"{name} {done}/{total}", done / total
        ),
    )
    assert list(files) == ["frames/big.bin"]
    assert reports and reports[-1].endswith(f"{SIZE}/{SIZE}")
