"""「服务器 Hub + 个人电脑节点」：Hub 没有转写能力，远程节点经 HTTP 领取任务并回传文件。"""

from __future__ import annotations

import time
from types import SimpleNamespace

import pytest
import requests

from course2md.asr.formats import Segment
from course2md.core.queue import LeaseLost
from course2md.frames.sampling import Frame
from course2md.hub.app import create_app
from course2md.jobs import manager as server
from course2md.refine.lesson import NotePair
from course2md.resolvers.base import MediaRef
from course2md.stages import download as download_stage
from course2md.stages import media as media_stage
from course2md.storage import file_digest
from course2md.util.job_refs import from_job_refs, to_job_refs
from course2md.worker.client import HttpTransport, HubError, RemoteWorker
from live_server import LiveServer


@pytest.fixture
def deployment(tmp_path, monkeypatch):
    from course2md.frames import sampling as frames
    from course2md.refine import lesson

    node_dir = tmp_path / "node"
    seen = {}

    def resolve(*args):
        return [MediaRef("https://cdn.example/lecture.mp4", "lecture.mp4", view=1)]  # 远程来源：由节点下载

    def fetch(ref, dest, **kwargs):
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(b"video")
        return dest

    def extract(media, out_dir, prefix, **kwargs):
        path = out_dir / f"{prefix}00-00-05.jpg"
        path.write_bytes(b"jpeg-from-node")
        return [Frame(5, path)]

    def build_notes(segments, title, *args, frames=None, workspace=None, **kwargs):
        seen["frames"] = [frame.path for frame in frames]
        seen["workspace"] = workspace
        return NotePair("# 详细版\n", "# 缩略版\n")

    monkeypatch.setattr("course2md.agents.dsh.dsh_prefix", list)
    monkeypatch.setattr("course2md.agents.codex.codex_prefix", list)
    monkeypatch.setattr(download_stage, "get_resolver", lambda source: SimpleNamespace(resolve=resolve))
    monkeypatch.setattr(download_stage, "download", fetch)
    monkeypatch.setattr(
        media_stage,
        "WhisperBackend",
        lambda cfg: SimpleNamespace(cfg=cfg, transcribe=lambda samples: [Segment(0, 2, "节点上转写。")]),
    )

    def prepare(path, wav):
        assert path.read_bytes() == b"video"  # 转写节点从 Hub 取回了下载阶段保存的视频
        return wav, 60

    monkeypatch.setattr(media_stage.audio_mod, "prepare", prepare)
    monkeypatch.setattr(media_stage.audio_mod, "read_wav", lambda path: [])
    monkeypatch.setattr(frames, "extract", extract)
    monkeypatch.setattr(
        frames, "write_index", lambda frames, target, title: target.write_text("索引", encoding="utf-8") and target
    )
    monkeypatch.setattr(lesson, "build_note_pair", build_notes)
    monkeypatch.setenv("COURSE2MD_OUT_DIR", str(tmp_path / "hub"))

    # 纯 Hub（无内置节点）：output 由 Hub 自身落盘，全部重计算由远程节点完成
    manager = server.JobManager(tmp_path / "hub" / ".course2md" / "workspace.sqlite3", builtin_worker=False)
    live = LiveServer(create_app(manager, bind_host="127.0.0.1"))
    base = f"http://127.0.0.1:{live.port}"
    worker_id, token = manager.queue.create_worker_token("个人电脑")
    node = RemoteWorker(
        HttpTransport(base, token),
        {"asr", "frames", "llm-api", "resolver:fakeclass"},
        node_dir,
        name="个人电脑",
        poll_interval=0.02,
    )
    node.start()
    yield SimpleNamespace(
        manager=manager,
        base=base,
        node=node,
        worker_id=worker_id,
        token=token,
        seen=seen,
        hub_dir=tmp_path / "hub",
        node_dir=node_dir,
    )
    node.stop()
    live.stop()
    manager.close()


def _wait(base, job_id, timeout=30):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        job = requests.get(f"{base}/api/v1/jobs/{job_id}", timeout=5).json()
        if job["status"] in ("done", "failed", "cancelled"):
            return job
        time.sleep(0.05)
    raise AssertionError("任务未结束")


@pytest.mark.integration
def test_remote_node_transcribes_and_files_return_to_hub(deployment):
    workers = {
        item["id"]: item for item in requests.get(f"{deployment.base}/api/v1/workers", timeout=5).json()["workers"]
    }
    assert workers[deployment.worker_id]["kind"] == "remote" and workers[deployment.worker_id]["online"]
    assert "builtin" not in workers

    response = requests.post(
        f"{deployment.base}/api/v1/jobs",
        timeout=10,
        json={
            "source": "fake://course/1",
            "agent": "none",
            "proofread": False,
            "frames": True,
            "delete_video": False,
            "delete_node_video": False,
        },
    )
    assert response.status_code == 200, response.text
    job = _wait(deployment.base, response.json()["id"])
    assert job["status"] == "done", job["error"] or job["logs"][-5:]

    tasks = {
        task["stage"]: task
        for task in requests.get(f"{deployment.base}/api/v1/jobs/{job['id']}/tasks", timeout=5).json()["tasks"]
    }
    assert tasks["download"]["worker_id"] == tasks["media"]["worker_id"] == deployment.worker_id
    assert tasks["frames"]["worker_id"] == deployment.worker_id
    assert tasks["organize"]["worker_id"] == deployment.worker_id
    assert tasks["output"]["worker_id"] == "hub"

    hub_job = deployment.hub_dir.joinpath(*job["out_dir"].split("hub", 1)[1].strip("\\/").replace("\\", "/").split("/"))
    assert (hub_job / "frames" / "lecture_00-00-05.jpg").read_bytes() == b"jpeg-from-node"
    # 笔记在顶层（没有课程名与日期时用主音轨名兜底），转写稿在 transcripts/
    assert (hub_job / "lecture_详细笔记.md").read_text(encoding="utf-8") == "# 详细版\n"
    assert (hub_job / "lecture_缩略笔记.md").is_file()
    assert "节点上转写" in (hub_job / "transcripts" / "lecture.srt").read_text(encoding="utf-8")
    # 下载的视频由 Hub 保存，节点上的副本是临时的
    assert (hub_job / "media" / "lecture.mp4").read_bytes() == b"video"
    # 小文件的上传副本留给定时回收；视频这类大文件发布后立即删除，不在对象库里再占一份
    assert deployment.manager.queue.store.exists(file_digest(hub_job / "media" / "lecture.mp4"))
    node_job = deployment.node_dir / job["id"]
    assert (node_job / "media" / "lecture.mp4").read_bytes() == b"video"  # 节点上缓存到缓存期结束
    assert all(str(path).startswith(str(node_job)) for path in deployment.seen["frames"])
    # 节点完成并回传后，临时下载/生成的 frames 与 notes 应立即清理，不长期堆积在节点上
    assert not (node_job / "frames").exists()
    assert not (node_job / "notes").exists()
    assert not list(node_job.glob("*.md"))  # 顶层的两份笔记同样已清理


@pytest.mark.integration
def test_worker_endpoints_require_valid_token(deployment):
    bad = HttpTransport(deployment.base, "c2m_wrong")
    with pytest.raises(HubError, match="令牌"):
        bad.register_worker("", "x", [])
    assert requests.post(f"{deployment.base}/api/v1/worker/claim", json={}, timeout=5).status_code == 401
    requests.delete(
        f"{deployment.base}/api/v1/workers/{deployment.worker_id}",
        timeout=5,
        headers={"Content-Type": "application/json"},
    )
    with pytest.raises(HubError):
        HttpTransport(deployment.base, deployment.token).touch_worker("")


@pytest.mark.integration
def test_token_api_creates_usable_tokens(deployment):
    response = requests.post(f"{deployment.base}/api/v1/workers", json={"name": "GPU 服务器"}, timeout=5)
    assert response.status_code == 200
    data = response.json()
    transport = HttpTransport(deployment.base, data["token"])
    transport.register_worker("", "GPU 服务器", ["asr"])
    assert transport.worker_id == data["worker_id"]
    assert data["token"] not in str(deployment.manager.queue.workers())


def test_job_paths_round_trip_between_directories(tmp_path):
    hub, node = tmp_path / "hub" / "课程" / "第1节", tmp_path / "node" / "abc"
    payload = {
        "options": {"out_dir": str(hub)},
        "inputs": [{"path": str(hub / "frames" / "a.jpg")}, {"path": "D:/elsewhere/x.mp4"}],
    }
    shared = to_job_refs(payload, hub)
    assert shared["options"]["out_dir"] == "job://"
    assert shared["inputs"][0]["path"] == "job://frames/a.jpg"
    assert shared["inputs"][1]["path"] == "D:/elsewhere/x.mp4"
    local = from_job_refs(shared, node)
    assert local["inputs"][0]["path"] == str(node / "frames" / "a.jpg")
    with pytest.raises(ValueError):
        from_job_refs({"x": "job://../escape"}, node)


@pytest.mark.integration
def test_existing_worker_input_is_refreshed_by_digest(deployment, tmp_path):
    root = tmp_path / "input"
    root.mkdir()
    source = root / "frame.jpg"
    source.write_bytes(b"old")
    queue = deployment.manager.queue
    queue.enqueue(
        "sync-job", "frames", {"options": {"out_dir": str(root)}, "inputs": {"path": str(source)}}, requires=["manual"]
    )
    transport = deployment.node.http
    task = transport.claim(deployment.worker_id, {"manual"})
    target = tmp_path / "download.jpg"
    assert transport.download(task.id, "frame.jpg", target)
    assert target.read_bytes() == b"old"
    before = target.stat().st_mtime_ns
    assert transport.download(task.id, "frame.jpg", target)
    assert target.stat().st_mtime_ns == before  # 304 不重复写入
    source.write_bytes(b"new")
    assert transport.download(task.id, "frame.jpg", target)
    assert target.read_bytes() == b"new"
    queue.fail(task.id, deployment.worker_id, "finished")
    with pytest.raises(HubError):
        transport.download(task.id, "frame.jpg", target)


@pytest.mark.integration
def test_followup_runs_on_another_node_with_current_workspace(deployment, tmp_path, monkeypatch):
    import json

    from course2md.agents import AgentConfig
    from course2md.refine.conversation import Reply

    response = requests.post(
        f"{deployment.base}/api/v1/jobs",
        timeout=10,
        json={
            "source": "fake://course/1",
            "agent": "none",
            "proofread": False,
            "frames": True,
        },
    )
    snapshot = _wait(deployment.base, response.json()["id"])
    assert snapshot["status"] == "done"
    job = deployment.manager.get(snapshot["id"])
    job.options.agent = AgentConfig(preset="codex")  # Hub 未安装 Codex，追问必须派到远程节点。
    context = job.result.note_workspace / "context.json"
    context.parent.mkdir(parents=True, exist_ok=True)
    context.write_text(json.dumps({"updated-at-hub": True}), encoding="utf-8")
    deployment.node.stop()
    _worker_id, token = deployment.manager.queue.create_worker_token("第二台电脑")
    second = RemoteWorker(
        HttpTransport(deployment.base, token), {"agent:codex"}, tmp_path / "second", poll_interval=0.02
    )

    def reply(workspace, message, history, detailed, *_args):
        assert workspace.is_relative_to(second.work_dir)
        assert json.loads((workspace / "context.json").read_text(encoding="utf-8"))["updated-at-hub"]
        assert (second.work_dir / job.id / "frames" / "lecture_00-00-05.jpg").read_bytes() == b"jpeg-from-node"
        detailed.write_text("# 第二个节点更新\n", encoding="utf-8")
        return Reply("远程已更新", True)

    monkeypatch.setattr("course2md.refine.conversation.continue_notes", reply)
    second.start()
    try:
        response = requests.post(
            f"{deployment.base}/api/v1/jobs/{job.id}/messages", timeout=5, json={"id": "follow-up", "text": "补充例题"}
        )
        assert response.status_code == 200, response.text
        snapshot = _wait(deployment.base, job.id)
        assert snapshot["messages"][-1]["text"] == "远程已更新", snapshot
        tasks = deployment.manager.queue.tasks_for_job(job.id)
        assert tasks[-1]["stage"] == "chat" and tasks[-1]["worker_id"] == second.worker_id
        assert job.result.detailed_notes.read_text(encoding="utf-8") == "# 第二个节点更新\n"
    finally:
        second.stop()


@pytest.mark.integration
def test_large_uploads_are_dropped_from_the_object_store_once_published(deployment, monkeypatch, tmp_path):
    from course2md.hub.api import worker as hub_worker

    monkeypatch.setattr(hub_worker, "BLOB_DROP_MIN_BYTES", 4)  # 测试里的"视频"只有几个字节
    response = requests.post(
        f"{deployment.base}/api/v1/jobs",
        timeout=10,
        json={
            "source": "fake://course/1",
            "agent": "none",
            "proofread": False,
            "frames": False,
            "delete_video": False,
            "delete_node_video": False,
        },
    )
    job = _wait(deployment.base, response.json()["id"])
    assert job["status"] == "done", job["error"]
    video = next(deployment.hub_dir.rglob("lecture.mp4"))
    assert video.read_bytes() == b"video"
    assert not deployment.manager.queue.store.exists(file_digest(video))


@pytest.mark.integration
def test_complete_retries_after_another_task_removed_the_same_blob(deployment, tmp_path):
    """两个任务上传了相同内容，先发布的那个删掉了对象库副本：后提交的节点重新上传后仍能成功。"""
    node = deployment.node
    root = tmp_path / "job"
    root.mkdir()
    (root / "a.bin").write_bytes(b"shared-content")
    node._before["t"] = {}
    uploads, attempts = [], []
    node.http.upload = lambda path, digest, progress=None: uploads.append(digest)

    def complete(task_id, worker_id, output, warnings, model, files):
        attempts.append(files)
        if len(attempts) == 1:
            raise HubError("Hub 返回 400：文件 a.bin 尚未上传")
        return "result"

    assert node._complete_with_retry(complete, "t", root, "w", {}, [], "") == "result"
    assert len(attempts) == 2 and len(uploads) == 2  # 第二次重新上传了
    attempts.clear()

    def broken(task_id, worker_id, output, warnings, model, files):
        raise HubError("Hub 返回 500：别的错误")

    with pytest.raises(HubError, match="别的错误"):
        node._complete_with_retry(broken, "t", root, "w", {}, [], "")


@pytest.mark.integration
def test_a_downloaded_video_reaches_the_hub_in_parts_when_it_is_large(deployment, monkeypatch):
    """真实任务里视频走分块上传：Hub 上的文件与节点下载的完全一致，暂存分块不留残渣。"""
    from course2md.worker import client as worker_client

    monkeypatch.setattr(worker_client, "UPLOAD_CHUNK_BYTES", 2)  # 测试里的"视频"只有几个字节
    response = requests.post(
        f"{deployment.base}/api/v1/jobs",
        timeout=10,
        json={
            "source": "fake://course/1",
            "agent": "none",
            "proofread": False,
            "frames": False,
            "delete_video": False,
            "delete_node_video": False,
        },
    )
    job = _wait(deployment.base, response.json()["id"])
    assert job["status"] == "done", job["error"]
    video = next(deployment.hub_dir.rglob("lecture.mp4"))
    assert video.read_bytes() == b"video"
    store = deployment.manager.queue.store
    assert not (store.root / ".uploads").exists() or not any((store.root / ".uploads").iterdir())


@pytest.mark.integration
def test_a_failed_upload_keeps_the_video_on_the_node_so_a_retry_does_not_download_it_again(deployment, monkeypatch):
    """上传失败时节点上的视频是唯一的副本：必须留着，重新运行时直接复用而不是再下载几百 MB。"""
    fetched = []
    real_download = download_stage.download
    monkeypatch.setattr(
        download_stage,
        "download",
        lambda ref, dest, **kwargs: (fetched.append(dest), real_download(ref, dest, **kwargs))[1],
    )
    real_upload, state = HttpTransport.upload, {"fail": True}

    def flaky(self, path, digest, progress=None):
        if state["fail"] and path.name == "lecture.mp4":
            state["fail"] = False
            raise HubError("上传中断")
        return real_upload(self, path, digest, progress)

    monkeypatch.setattr(HttpTransport, "upload", flaky)

    response = requests.post(
        f"{deployment.base}/api/v1/jobs",
        timeout=10,
        json={
            "source": "fake://course/1",
            "agent": "none",
            "proofread": False,
            "frames": False,
            "delete_video": False,
            "delete_node_video": False,
        },
    )
    job_id = response.json()["id"]
    failed = _wait(deployment.base, job_id)
    assert failed["status"] == "failed" and "上传中断" in failed["error"]
    node_media = deployment.node_dir / job_id / "media"
    assert (node_media / "lecture.mp4").read_bytes() == b"video"  # 失败后仍在

    rerun = requests.post(f"{deployment.base}/api/v1/jobs/{job_id}/rerun", timeout=10, json={"from_stage": "download"})
    assert rerun.status_code == 200, rerun.text
    done = _wait(deployment.base, job_id)
    assert done["status"] == "done", done["error"]
    assert len(fetched) == 1  # 只下载过一次：重新运行时发现文件已在，直接跳过
    assert (next(deployment.hub_dir.rglob("lecture.mp4"))).read_bytes() == b"video"  # 已上传到 Hub
    assert (node_media / "lecture.mp4").is_file()  # 成功之后也保留在节点上（缓存期内），之后的阶段直接复用


def test_cleanup_keeps_the_requested_directories_and_removes_the_rest(tmp_path):
    root = tmp_path / "job"
    for name in ("media", "audio", "frames"):
        (root / name).mkdir(parents=True)
        (root / name / "f.bin").write_bytes(b"x")
    (root / "stray.txt").write_text("x", encoding="utf-8")

    RemoteWorker._cleanup_temp(root, keep=("media",))
    assert sorted(item.name for item in root.iterdir()) == ["audio", "media"]  # 音频只留在节点本地，视频按 keep 保留
    RemoteWorker._cleanup_temp(root)
    assert sorted(item.name for item in root.iterdir()) == ["audio"]


def _run_job(deployment, **options):
    response = requests.post(
        f"{deployment.base}/api/v1/jobs",
        timeout=10,
        json={"source": "fake://course/1", "agent": "none", "proofread": False, "frames": False, **options},
    )
    assert response.status_code == 200, response.text
    job = _wait(deployment.base, response.json()["id"])
    assert job["status"] == "done", job["error"]
    return job


@pytest.mark.integration
def test_a_complete_lost_on_the_way_is_retried_instead_of_failing_the_stage(deployment, monkeypatch):
    """提交在半路丢了（代理 502、连接重置），Hub 没收到：节点退避重试，而不是把做完的阶段判为失败。"""
    real_complete, lost = HttpTransport.complete, []

    def drop_first_request(self, task_id, *args, **kwargs):
        if not lost:
            lost.append(task_id)
            raise requests.ConnectionError("Connection reset by peer")
        return real_complete(self, task_id, *args, **kwargs)

    monkeypatch.setattr(HttpTransport, "complete", drop_first_request)
    response = requests.post(
        f"{deployment.base}/api/v1/jobs",
        timeout=10,
        json={"source": "fake://course/1", "agent": "none", "proofread": False, "frames": False},
    )
    done = _wait(deployment.base, response.json()["id"])
    assert done["status"] == "done", done["error"]
    assert lost


def _wait_for_task(deployment, job_id, stage, timeout=15):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        tasks = deployment.manager.queue.tasks_for_job(job_id)
        found = [task for task in tasks if task["stage"] == stage and task["status"] == "done"]
        if found:
            return found[0]
        time.sleep(0.05)
    raise AssertionError(f"{stage} 任务没有在限定时间内完成")


def _hub_video(deployment):
    return next(iter(deployment.hub_dir.rglob("lecture.mp4")), None)


@pytest.mark.integration
def test_both_videos_are_cleaned_after_organize_when_both_options_are_on(deployment):
    job = _run_job(deployment, delete_video=True, delete_node_video=True)
    cleanup = _wait_for_task(deployment, job["id"], "node_cleanup")
    assert cleanup["worker_id"] == deployment.worker_id
    assert _hub_video(deployment) is None  # Hub 上的视频已清理
    assert not (deployment.node_dir / job["id"] / "media").exists()  # 节点上缓存的视频也清理了
    stages = [task["stage"] for task in deployment.manager.queue.tasks_for_job(job["id"])]
    assert "cleanup" in stages and "node_cleanup" in stages


@pytest.mark.integration
def test_the_hub_video_can_be_kept_while_the_node_copy_is_cleaned(deployment):
    job = _run_job(deployment, delete_video=False, delete_node_video=True)
    _wait_for_task(deployment, job["id"], "node_cleanup")
    assert _hub_video(deployment).read_bytes() == b"video"  # 两个选项互相独立
    assert not (deployment.node_dir / job["id"] / "media").exists()
    stages = [task["stage"] for task in deployment.manager.queue.tasks_for_job(job["id"])]
    assert "cleanup" not in stages


@pytest.mark.integration
def test_the_node_copy_is_kept_while_the_hub_video_is_cleaned(deployment):
    job = _run_job(deployment, delete_video=True, delete_node_video=False)
    _wait_for_task(deployment, job["id"], "cleanup")
    assert _hub_video(deployment) is None
    assert (deployment.node_dir / job["id"] / "media" / "lecture.mp4").is_file()  # 留到缓存期结束
    assert "node_cleanup" not in [task["stage"] for task in deployment.manager.queue.tasks_for_job(job["id"])]


@pytest.mark.integration
def test_nothing_is_cleaned_when_the_job_stops_before_organize(deployment):
    job = _run_job(deployment, delete_video=True, delete_node_video=True, until="download")
    # 清理任务在课次标记完成之前同步派出，所以此时的任务清单已是最终结果：没有清理任务，视频就不会被删
    stages = [task["stage"] for task in deployment.manager.queue.tasks_for_job(job["id"])]
    assert "cleanup" not in stages and "node_cleanup" not in stages
    assert _hub_video(deployment).read_bytes() == b"video"  # 还要继续处理，视频都留着
    assert (deployment.node_dir / job["id"] / "media" / "lecture.mp4").is_file()


@pytest.mark.integration
def test_stages_that_do_not_read_the_video_are_not_given_it_as_an_input(deployment, tmp_path):
    """转写结果里带着视频路径，但校对、整理不需要视频：不能为它们把几百 MB 从 Hub 取一遍。"""
    queue = deployment.manager.queue
    root = deployment.hub_dir / "inputs-job"
    (root / "media").mkdir(parents=True)
    (root / "media" / "lecture.mp4").write_bytes(b"video")
    (root / "frames").mkdir()
    (root / "frames" / "a.jpg").write_bytes(b"jpeg")
    inputs = {"video": "job://media/lecture.mp4", "frame": "job://frames/a.jpg"}
    options = {"out_dir": str(root)}
    wanted = {}
    for stage in ("proofread", "media", "frames", "organize"):
        queue.enqueue(f"job-{stage}", stage, {"options": options, "inputs": inputs}, requires=["manual"])
    transport = deployment.node.http
    for _ in range(4):
        task = transport.claim(deployment.worker_id, {"manual"})  # 夹具里在线的节点没有这项能力，不会抢走
        assert task is not None
        wanted[task.stage] = task.payload["input_files"]
    assert "media/lecture.mp4" not in wanted["proofread"] and "media/lecture.mp4" not in wanted["organize"]
    assert "media/lecture.mp4" in wanted["media"] and "media/lecture.mp4" in wanted["frames"]
    assert all("frames/a.jpg" in files for files in wanted.values())


def _node_with_cached_video(tmp_path, monkeypatch):
    from unittest.mock import Mock

    from course2md.worker import client as worker_client

    monkeypatch.setattr(worker_client, "SMALL_FILE_BYTES", 4)  # 测试里的"视频"只有几个字节，按大文件处理
    node = RemoteWorker(Mock(), set(), tmp_path)
    node.http.remote_digest.return_value = None  # 默认 Hub 上没有这个文件
    (tmp_path / "media").mkdir()
    (tmp_path / "media" / "lecture.mp4").write_bytes(b"cached-video")
    (tmp_path / "notes").mkdir()
    node._before["t"] = node._files(tmp_path)
    node._fetched["t"] = set()
    return node


def test_a_cached_video_is_not_uploaded_again_by_later_stages(tmp_path, monkeypatch):
    node = _node_with_cached_video(tmp_path, monkeypatch)
    (tmp_path / "notes" / "a.md").write_text("new note", encoding="utf-8")  # 本阶段新产生的
    video = {"media/lecture.mp4"}

    assert list(node.upload_outputs("t", tmp_path)) == ["notes/a.md"]  # 缓存着的视频没变，不再上传
    # 校对、整理的输出里带着视频路径，但它们不产生视频：不补传，也不必去问 Hub
    assert list(node.upload_outputs("t", tmp_path, referenced=video)) == ["notes/a.md"]
    assert all(call.args[1] != "media/lecture.mp4" for call in node.http.remote_digest.call_args_list)


def test_the_download_stage_backfills_a_cached_video_only_when_the_hub_lacks_it(tmp_path, monkeypatch):
    node = _node_with_cached_video(tmp_path, monkeypatch)
    video = {"media/lecture.mp4"}

    # 重新运行下载阶段：输出引用了这份缓存的视频，它不是从 Hub 取回的，Hub 上也没有，必须上传
    assert "media/lecture.mp4" in node.upload_outputs("t", tmp_path, referenced=video, backfill=True)
    # Hub 上已经有同一份内容：不必再传几百 MB
    node.http.remote_digest.return_value = file_digest(tmp_path / "media" / "lecture.mp4")
    assert "media/lecture.mp4" not in node.upload_outputs("t", tmp_path, referenced=video, backfill=True)
    # Hub 上的是另一份内容（例如来源换过视频）：要传
    node.http.remote_digest.return_value = "0" * 64
    assert "media/lecture.mp4" in node.upload_outputs("t", tmp_path, referenced=video, backfill=True)
    # 如果它是这个任务从 Hub 取回的输入，就不用传回去
    node._fetched["t"] = video
    assert "media/lecture.mp4" not in node.upload_outputs("t", tmp_path, referenced=video, backfill=True)


def test_a_changed_large_file_is_skipped_when_the_hub_already_has_the_same_content(tmp_path, monkeypatch):
    node = _node_with_cached_video(tmp_path, monkeypatch)
    big = tmp_path / "media" / "lecture.mp4"
    big.write_bytes(b"re-downloaded")  # 本阶段重新写出的大文件
    node.http.remote_digest.return_value = file_digest(big)
    assert node.upload_outputs("t", tmp_path) == {}
    node.http.upload.assert_not_called()

    # 小文件不逐个去问 Hub：几百张关键帧每张多一次请求反而更慢，按摘要的对象去重已经足够
    (tmp_path / "notes" / "a.md").write_text("x", encoding="utf-8")
    node.http.remote_digest.reset_mock()
    assert list(node.upload_outputs("t", tmp_path)) == ["notes/a.md"]
    assert [call.args[1] for call in node.http.remote_digest.call_args_list] == ["media/lecture.mp4"]


@pytest.mark.integration
def test_later_stages_do_not_upload_the_video_again(deployment, monkeypatch):
    """转写结果里带着视频路径：校对、整理在缓存着视频的节点上运行时，不能把几百 MB 的视频再传一遍。"""
    from importlib import import_module

    # refine 包把同名函数导出为 refine.proofread，要 patch 的是模块里的定义
    proofread_mod = import_module("course2md.refine.proofread")
    monkeypatch.setattr(
        proofread_mod, "proofread", lambda segments, *args, **kwargs: proofread_mod.ProofreadResult(list(segments), 0)
    )
    uploads: list[str] = []
    real_upload = HttpTransport.upload

    def record(self, path, digest, progress=None):
        uploads.append(path.name)
        return real_upload(self, path, digest, progress)

    monkeypatch.setattr(HttpTransport, "upload", record)
    job = _run_job(deployment, proofread=True, delete_video=False, delete_node_video=False)
    stages = [task["stage"] for task in deployment.manager.queue.tasks_for_job(job["id"])]
    assert "proofread" in stages and "organize" in stages
    assert uploads.count("lecture.mp4") == 1  # 只有下载阶段上传过


@pytest.mark.integration
def test_rerunning_the_download_does_not_upload_a_video_the_hub_already_has(deployment, monkeypatch):
    """重新运行下载阶段：节点上缓存着视频要补传，但先问 Hub，已有同一份内容就不传。"""
    from course2md.worker import client as worker_client

    job = _run_job(deployment, delete_video=False, delete_node_video=False)
    monkeypatch.setattr(worker_client, "SMALL_FILE_BYTES", 4)  # 测试里的"视频"只有几个字节，按大文件处理
    uploads: list[str] = []
    real_upload = HttpTransport.upload
    monkeypatch.setattr(
        HttpTransport,
        "upload",
        lambda self, path, digest, progress=None: (
            uploads.append(path.name),
            real_upload(self, path, digest, progress),
        )[1],
    )
    asked: list[str] = []
    real_query = HttpTransport.remote_digest
    monkeypatch.setattr(
        HttpTransport,
        "remote_digest",
        lambda self, task_id, relative: (asked.append(relative), real_query(self, task_id, relative))[1],
    )
    rerun = requests.post(
        f"{deployment.base}/api/v1/jobs/{job['id']}/rerun", timeout=10, json={"from_stage": "download"}
    )
    assert rerun.status_code == 200, rerun.text
    done = _wait(deployment.base, job["id"])
    assert done["status"] == "done", done["error"]
    downloads = [task for task in deployment.manager.queue.tasks_for_job(job["id"]) if task["stage"] == "download"]
    assert len(downloads) == 2  # 下载阶段确实在节点上又执行了一次
    assert "media/lecture.mp4" in asked  # 是问过 Hub 之后才跳过的，不是根本没打算传
    assert "lecture.mp4" not in uploads
    assert _hub_video(deployment).read_bytes() == b"video"


@pytest.mark.integration
def test_the_hub_reports_the_digest_of_a_task_file_without_sending_it(deployment):
    queue = deployment.manager.queue
    root = deployment.hub_dir / "digest-job"
    (root / "media").mkdir(parents=True)
    (root / "media" / "lecture.mp4").write_bytes(b"video")
    queue.enqueue("digest-job", "proofread", {"options": {"out_dir": str(root)}, "inputs": None}, requires=["manual"])
    transport = deployment.node.http
    task = transport.claim(deployment.worker_id, {"manual"})
    assert task is not None

    assert transport.remote_digest(task.id, "media/lecture.mp4") == file_digest(root / "media" / "lecture.mp4")
    assert transport.remote_digest(task.id, "media/missing.mp4") is None
    url = f"{deployment.base}/api/v1/worker/tasks/{task.id}/files"
    auth = {"Authorization": f"Bearer {deployment.token}"}
    found = requests.head(url, params={"rel": "media/lecture.mp4"}, headers=auth, timeout=5)
    assert found.status_code == 200 and not found.content
    assert requests.head(url, params={"rel": "../escape"}, headers=auth, timeout=5).status_code == 400
    assert requests.head(url, params={"rel": "media/lecture.mp4"}, timeout=5).status_code == 401

    queue.fail(task.id, deployment.worker_id, "finished")  # 租约结束后不能再查
    with pytest.raises(LeaseLost):
        transport.remote_digest(task.id, "media/lecture.mp4")


def test_an_old_hub_without_the_digest_query_falls_back_to_uploading(tmp_path):
    """旧 Hub 没有 HEAD 接口（405）或查询出错时返回 None，调用方照常上传，不让阶段因此失败。"""
    from unittest.mock import MagicMock

    transport = HttpTransport("http://hub.invalid", "c2m_x", session=MagicMock())
    for status in (404, 405, 500):
        transport.session.head.return_value = SimpleNamespace(status_code=status, headers={})
        assert transport.remote_digest("t", "media/a.mp4") is None
    transport.session.head.side_effect = requests.ConnectionError("断开")
    assert transport.remote_digest("t", "media/a.mp4") is None


def test_node_cleanup_removes_only_the_media_directory(tmp_path):
    from course2md.stages.base import StageContext
    from course2md.stages.cleanup import NodeCleanupStage
    from course2md.stages.options import JobOptions

    (tmp_path / "media").mkdir()
    (tmp_path / "media" / "a.mp4").write_bytes(b"v")
    (tmp_path / "media" / ".b.mp4.part").write_bytes(b"p")
    (tmp_path / "frames").mkdir()
    (tmp_path / "frames" / "f.jpg").write_bytes(b"j")
    NodeCleanupStage().run(StageContext(JobOptions(source="x", out_dir=tmp_path)))
    assert not (tmp_path / "media").exists()
    assert (tmp_path / "frames" / "f.jpg").is_file()  # 只清理视频
    NodeCleanupStage().run(StageContext(JobOptions(source="x", out_dir=tmp_path)))  # 没有视频目录时什么都不做
