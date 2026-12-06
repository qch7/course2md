"""从 Hub 下载大文件：传到一半断开后用 Range 续传，不必从头再来；Hub 不再每次请求都哈希整个文件。"""

from __future__ import annotations

import hashlib
import os

import pytest

from course2md.hub.api import worker as hub_worker
from course2md.hub.app import create_app
from course2md.jobs import manager as server
from course2md.worker import client as worker_client
from course2md.worker.client import HttpTransport, HubError
from live_server import LiveServer

SIZE = 1024 * 1024 + 4321  # 约 1 MB，FileResponse 按 64 KB 分片发送，足够在中途截断


class CutMidStream:
    """放在 Hub 前面：前 cuts 次文件下载响应只发出 limit 字节就断开连接，模拟读超时 / 代理断流。"""

    def __init__(self, app, log: list[dict], cuts: int = 0, limit: int = 300 * 1024) -> None:
        self.app, self.log, self.cuts, self.limit = app, log, cuts, limit

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or not scope["path"].endswith("/files"):
            return await self.app(scope, receive, send)
        headers = {key.decode().lower(): value.decode() for key, value in scope["headers"]}
        self.log.append({"range": headers.get("range"), "if_range": headers.get("if-range")})
        cut = self.cuts > 0
        if cut:
            self.cuts -= 1
        sent = 0

        async def limited(message):
            nonlocal sent
            if cut and message["type"] == "http.response.body":
                sent += len(message.get("body", b""))
                if sent > self.limit:
                    raise ConnectionResetError("模拟断流")
            await send(message)

        await self.app(scope, receive, limited)


@pytest.fixture
def hub(tmp_path, monkeypatch):
    monkeypatch.setattr(worker_client.time, "sleep", lambda _seconds: None)
    monkeypatch.setenv("COURSE2MD_OUT_DIR", str(tmp_path / "hub"))
    manager = server.JobManager(tmp_path / "hub" / ".course2md" / "workspace.sqlite3", builtin_worker=False)
    _, token = manager.queue.create_worker_token("下载测试")
    root = tmp_path / "hubjob"
    (root / "media").mkdir(parents=True)
    video = root / "media" / "lecture.mp4"
    video.write_bytes(os.urandom(SIZE))
    manager.queue.enqueue("job", "frames", {"options": {"out_dir": str(root)}, "inputs": None})
    log: list[dict] = []
    middleware = CutMidStream(create_app(manager, bind_host="127.0.0.1"), log)
    live = LiveServer(middleware)
    transport = HttpTransport(f"http://127.0.0.1:{live.port}", token)
    transport.register_worker("", "n", [])
    task = transport.claim(transport.worker_id, set())
    assert task is not None
    yield type(
        "Hub",
        (),
        {"manager": manager, "transport": transport, "task": task, "video": video, "log": log, "mid": middleware},
    )
    live.stop()
    manager.queue.db.dispose()
    manager.close()


def _get(hub, target):
    return hub.transport.download(hub.task.id, "media/lecture.mp4", target)


@pytest.mark.integration
def test_an_interrupted_download_resumes_from_where_it_stopped(hub, tmp_path):
    hub.mid.cuts = 2
    target = tmp_path / "node" / "media" / "lecture.mp4"
    assert _get(hub, target) is True

    assert target.read_bytes() == hub.video.read_bytes()
    assert not target.with_name(f".{target.name}.part").exists()
    assert len(hub.log) == 3  # 断了两次，第三次收完
    assert hub.log[0]["range"] is None
    assert hub.log[1]["range"] and hub.log[2]["range"]  # 之后都是续传，只取剩下的
    assert hub.log[1]["if_range"] and hub.log[2]["if_range"]  # 带上 If-Range，Hub 上的文件换过就整个重发
    starts = [int(entry["range"].removeprefix("bytes=").rstrip("-")) for entry in hub.log[1:]]
    assert 0 < starts[0] < starts[1] < SIZE


@pytest.mark.integration
def test_a_download_that_keeps_failing_gives_up_but_keeps_the_partial_file(hub, tmp_path, monkeypatch):
    monkeypatch.setattr(worker_client, "DOWNLOAD_ATTEMPTS", 2)
    hub.mid.cuts = 99
    target = tmp_path / "node" / "media" / "lecture.mp4"
    with pytest.raises(HubError, match=r"中断.*保留"):
        _get(hub, target)
    partial = target.with_name(f".{target.name}.part")
    assert partial.is_file() and 0 < partial.stat().st_size < SIZE and not target.exists()

    have = partial.stat().st_size
    hub.mid.cuts = 0  # 重新运行：从已有的部分继续，不再整个下载
    hub.log.clear()
    assert _get(hub, target) is True
    assert target.read_bytes() == hub.video.read_bytes()
    assert [entry["range"] for entry in hub.log] == [f"bytes={have}-"]


@pytest.mark.integration
def test_a_stale_partial_file_from_another_version_is_discarded_and_downloaded_again(hub, tmp_path):
    target = tmp_path / "node" / "media" / "lecture.mp4"
    target.parent.mkdir(parents=True)
    target.with_name(f".{target.name}.part").write_bytes(b"old-version-bytes" * 10)
    assert _get(hub, target) is True
    assert target.read_bytes() == hub.video.read_bytes()  # 续传拼出的内容摘要对不上，丢弃后整个重新下载
    assert [entry["range"] is not None for entry in hub.log] == [True, False]


@pytest.mark.integration
def test_a_partial_file_longer_than_the_hub_file_starts_over(hub, tmp_path):
    target = tmp_path / "node" / "media" / "lecture.mp4"
    target.parent.mkdir(parents=True)
    target.with_name(f".{target.name}.part").write_bytes(b"x" * (SIZE + 100))
    assert _get(hub, target) is True
    assert target.read_bytes() == hub.video.read_bytes()


@pytest.mark.integration
def test_an_unchanged_file_is_not_transferred_again(hub, tmp_path):
    target = tmp_path / "node" / "media" / "lecture.mp4"
    assert _get(hub, target) is True
    mtime = target.stat().st_mtime_ns
    assert _get(hub, target) is True  # 304
    assert target.stat().st_mtime_ns == mtime


@pytest.mark.integration
def test_a_missing_file_reports_false_without_retrying(hub, tmp_path):
    assert hub.transport.download(hub.task.id, "media/none.mp4", tmp_path / "x.mp4") is False
    assert len(hub.log) == 1


@pytest.mark.integration
def test_the_hub_hashes_a_file_once_not_on_every_request(hub, tmp_path, monkeypatch):
    calls = []
    real = hub_worker.file_digest
    monkeypatch.setattr(hub_worker, "file_digest", lambda path: (calls.append(path), real(path))[1])
    hub_worker._DIGESTS.clear()
    for index in range(3):
        _get(hub, tmp_path / f"copy{index}" / "lecture.mp4")
    assert len(calls) == 1


def test_a_changed_file_is_hashed_again(tmp_path):
    path = tmp_path / "a.bin"
    path.write_bytes(b"one")
    first = hub_worker.cached_digest(path)
    assert first == hashlib.sha256(b"one").hexdigest()
    path.write_bytes(b"two!")  # 大小与修改时间都变了
    assert hub_worker.cached_digest(path) == hashlib.sha256(b"two!").hexdigest()


def test_a_published_file_is_registered_so_its_first_download_needs_no_hashing(tmp_path, monkeypatch):
    path = tmp_path / "published.bin"
    path.write_bytes(b"abc")
    hub_worker.remember_digest(path, "f" * 64)
    monkeypatch.setattr(hub_worker, "file_digest", lambda _path: pytest.fail("不应再哈希"))
    assert hub_worker.cached_digest(path) == "f" * 64
