"""对象库的分块暂存：收块、续传列表、拼接校验与残留清理。"""

from __future__ import annotations

import io
import os
import time

import pytest

from course2md.storage import LocalFileStore, MissingParts, digest_bytes

DATA = bytes(range(256)) * 40  # 10240 字节
PARTS = [DATA[i : i + 4096] for i in range(0, len(DATA), 4096)]  # 4096 + 4096 + 2048


@pytest.fixture
def store(tmp_path):
    return LocalFileStore(tmp_path / "objects")


def _put_all(store, digest, parts=PARTS, skip=()):
    for index, chunk in enumerate(parts):
        if index not in skip:
            store.put_part(digest, index, io.BytesIO(chunk), digest_bytes(chunk))


def test_parts_are_assembled_into_one_verified_object(store):
    digest = digest_bytes(DATA)
    _put_all(store, digest)
    assert store.list_parts(digest) == {0: 4096, 1: 4096, 2: 2048}
    assert store.assemble(digest, 3) == digest
    assert store.get_bytes(digest) == DATA
    assert not store.part_dir(digest).exists()  # 拼好之后暂存分块立即清掉


def test_parts_can_be_assembled_into_a_file_outside_the_object_store(store, tmp_path):
    digest = digest_bytes(DATA)
    _put_all(store, digest, skip={2})
    with pytest.raises(MissingParts):
        store.assemble_to(digest, 3, tmp_path / "out.bin")
    assert store.list_parts(digest) == {0: 4096, 1: 4096}  # 缺块时保留已收到的分块，供续传

    store.put_part(digest, 2, io.BytesIO(PARTS[2]), digest_bytes(PARTS[2]))
    assert store.assemble_to(digest, 3, tmp_path / "out.bin") == digest
    assert (tmp_path / "out.bin").read_bytes() == DATA
    assert not store.exists(digest)  # 不进对象库
    assert not store.part_dir(digest).exists()


def test_missing_parts_are_reported_so_the_uploader_can_resume(store):
    digest = digest_bytes(DATA)
    _put_all(store, digest, skip={1})
    assert store.list_parts(digest) == {0: 4096, 2: 2048}
    with pytest.raises(MissingParts) as raised:
        store.assemble(digest, 3)
    assert raised.value.missing == [1]
    assert not store.exists(digest)

    store.put_part(digest, 1, io.BytesIO(PARTS[1]), digest_bytes(PARTS[1]))  # 补传后继续
    assert store.assemble(digest, 3) == digest


def test_a_corrupted_part_is_rejected_and_leaves_nothing_behind(store):
    digest = digest_bytes(DATA)
    with pytest.raises(ValueError, match="分块内容"):
        store.put_part(digest, 0, io.BytesIO(b"x" * 4096), digest_bytes(PARTS[0]))
    assert store.list_parts(digest) == {}
    assert not [item.name for item in store.part_dir(digest).iterdir() if item.name.startswith(".part-")]


def test_assembling_tampered_content_reports_the_real_digest_and_drops_the_parts(store):
    digest = digest_bytes(DATA)
    tampered = [PARTS[0], b"y" * 4096, PARTS[2]]
    _put_all(store, digest, parts=tampered)  # 没带分块摘要：分块层放行，整体摘要不符
    actual = store.assemble(digest, 3)
    assert actual != digest
    assert not store.part_dir(digest).exists()  # 下一次上传必须重传，不会拿坏分块再拼一遍


def test_partial_temp_files_do_not_count_as_received(store):
    digest = digest_bytes(DATA)
    directory = store.part_dir(digest)
    directory.mkdir(parents=True)
    (directory / ".part-abc").write_bytes(b"half")
    (directory / "0").write_bytes(b"x" * 10)
    assert store.list_parts(digest) == {0: 10}


def test_the_staging_directory_is_never_mistaken_for_an_object(store):
    digest = digest_bytes(DATA)
    _put_all(store, digest)
    assert store.iter_digests() == []


def test_abandoned_uploads_are_pruned_but_active_ones_are_kept(store):
    old_digest, fresh_digest = digest_bytes(b"old"), digest_bytes(b"fresh")
    store.put_part(old_digest, 0, io.BytesIO(b"old"))
    store.put_part(fresh_digest, 0, io.BytesIO(b"fresh"))
    old_dir = store.part_dir(old_digest)
    past = time.time() - 3 * 86400
    for path in (old_dir / "0", old_dir):
        os.utime(path, (past, past))

    assert store.prune_uploads(86400) == 1
    assert not old_dir.exists() and store.part_dir(fresh_digest).exists()
    assert store.prune_uploads(86400) == 0


def test_the_object_gc_also_prunes_abandoned_uploads(tmp_path):
    from course2md.core import Database, TaskQueue

    db = Database.at(tmp_path / "db.sqlite3")
    try:
        store = LocalFileStore(tmp_path / "objects")
        queue = TaskQueue(db, store)
        digest = digest_bytes(b"stale")
        store.put_part(digest, 0, io.BytesIO(b"stale"))
        past = time.time() - 3 * 86400
        for path in (store.part_dir(digest) / "0", store.part_dir(digest)):
            os.utime(path, (past, past))
        queue.prune_unreferenced_objects(grace_seconds=0)
        assert not store.part_dir(digest).exists()
    finally:
        db.dispose()
