"""产物存储：按内容的 SHA-256 保存字节，相同内容只存一份。

目前实现为本地文件系统（:class:`LocalFileStore`）。
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import tempfile
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any, BinaryIO, Protocol

DIGEST_LENGTH = 64
UPLOAD_DIR = ".uploads"  # 分块上传的暂存目录，位于对象库根目录下；iter_digests 只认两位前缀目录，不会把它当对象


def digest_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def file_digest(path: Path) -> str:
    hasher = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            hasher.update(block)
    return hasher.hexdigest()


def canonical_json(value: Any) -> bytes:
    """确定的 JSON 编码，同一内容得到同一摘要。"""
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")


def _check_digest(digest: str) -> str:
    if len(digest) != DIGEST_LENGTH or any(char not in "0123456789abcdef" for char in digest):
        raise ValueError(f"无效的内容摘要：{digest!r}")
    return digest


class MissingParts(Exception):
    """拼接分块时缺少部分分块；missing 为缺少的编号，上传方据此补传。"""

    def __init__(self, missing: list[int]) -> None:
        super().__init__(f"缺少分块：{missing[:10]}")
        self.missing = missing


class _PartsReader:
    """把若干分块文件依次读成一个连续的流，供 put_stream 边读边算摘要。"""

    def __init__(self, paths: list[Path]) -> None:
        self._paths = list(paths)
        self._handle: BinaryIO | None = None

    def read(self, size: int = -1) -> bytes:
        while True:
            if self._handle is None:
                if not self._paths:
                    return b""
                self._handle = self._paths.pop(0).open("rb")
            data = self._handle.read(size)
            if data:
                return data
            self._handle.close()
            self._handle = None

    def close(self) -> None:
        if self._handle is not None:
            self._handle.close()
            self._handle = None


class ArtifactStore(Protocol):
    def put_bytes(self, data: bytes) -> str: ...
    def get_bytes(self, digest: str) -> bytes: ...
    def exists(self, digest: str) -> bool: ...
    def copy_to(self, digest: str, target: Path) -> Path: ...


class StoreMixin:
    def get_json(self, digest: str) -> Any:
        return json.loads(self.get_bytes(digest))  # type: ignore[attr-defined]


class LocalFileStore(StoreMixin):
    """objects/ab/cdef… 的目录布局，写入先落临时文件再原子改名。"""

    def __init__(self, root: Path) -> None:
        self.root = root
        root.mkdir(parents=True, exist_ok=True)

    def path(self, digest: str) -> Path:
        _check_digest(digest)
        return self.root / digest[:2] / digest[2:]

    def exists(self, digest: str) -> bool:
        return self.path(digest).is_file()

    def touch(self, digest: str) -> bool:
        """刷新对象文件的修改时间，避免正在复用或上传中的对象被 GC 误删。"""
        target = self.path(digest)
        if not target.is_file():
            return False
        try:
            os.utime(target, None)
        except OSError:
            return False
        return True

    def iter_digests(self) -> list[tuple[str, float]]:
        """列举存储中全部有效对象的 (摘要, 修改时间)。"""
        if not self.root.is_dir():
            return []
        found: list[tuple[str, float]] = []
        for bucket in self.root.iterdir():
            if not bucket.is_dir() or len(bucket.name) != 2:
                continue
            for entry in bucket.iterdir():
                if not entry.is_file() or entry.name.startswith("."):
                    continue
                digest = bucket.name + entry.name
                try:
                    _check_digest(digest)
                    mtime = entry.stat().st_mtime
                except (ValueError, OSError):
                    continue
                found.append((digest, mtime))
        return found

    def delete(self, digest: str) -> bool:
        """删除对象文件；若前缀目录变空则顺带清理。"""
        target = self.path(digest)
        if not target.is_file():
            return False
        try:
            target.unlink()
        except OSError:
            return False
        try:
            target.parent.rmdir()
        except OSError:
            pass
        return True

    def put_bytes(self, data: bytes) -> str:
        digest = digest_bytes(data)
        target = self.path(digest)
        if not target.is_file():
            self._commit(target, lambda handle: handle.write(data))
        else:
            self.touch(digest)
        return digest

    def put_stream(self, stream: BinaryIO) -> str:
        """边读边算摘要，适合上传。"""
        self.root.mkdir(parents=True, exist_ok=True)
        hasher = hashlib.sha256()
        handle, temp = tempfile.mkstemp(dir=self.root, prefix=".upload-")
        try:
            with os.fdopen(handle, "wb") as output:
                for block in iter(lambda: stream.read(1024 * 1024), b""):
                    hasher.update(block)
                    output.write(block)
            digest = hasher.hexdigest()
            target = self.path(digest)
            target.parent.mkdir(parents=True, exist_ok=True)
            if target.is_file():
                os.unlink(temp)
                self.touch(digest)
            else:
                os.replace(temp, target)
            return digest
        except BaseException:
            Path(temp).unlink(missing_ok=True)
            raise

    # ------------------------------------------------------------ 分块上传
    def part_dir(self, digest: str) -> Path:
        _check_digest(digest)
        return self.root / UPLOAD_DIR / digest

    def list_parts(self, digest: str) -> dict[int, int]:
        """已收到的分块：{编号: 字节数}。只列出完整落盘的分块，写到一半的临时文件不算。"""
        directory = self.part_dir(digest)
        if not directory.is_dir():
            return {}
        found: dict[int, int] = {}
        for entry in directory.iterdir():
            if entry.name.isdecimal() and entry.is_file():
                found[int(entry.name)] = entry.stat().st_size
        return found

    def put_part(self, digest: str, index: int, stream: BinaryIO, expected_sha256: str | None = None) -> int:
        """保存一个分块，返回字节数。给出 expected_sha256 时先校验再落盘，损坏的分块不会留下。"""
        directory = self.part_dir(digest)
        directory.mkdir(parents=True, exist_ok=True)
        hasher = hashlib.sha256()
        handle, temp = tempfile.mkstemp(dir=directory, prefix=".part-")
        try:
            size = 0
            with os.fdopen(handle, "wb") as output:
                for block in iter(lambda: stream.read(1024 * 1024), b""):
                    hasher.update(block)
                    output.write(block)
                    size += len(block)
            if expected_sha256 is not None and hasher.hexdigest() != expected_sha256:
                raise ValueError("分块内容与摘要不符")
            os.replace(temp, directory / str(index))
            return size
        except BaseException:
            Path(temp).unlink(missing_ok=True)
            raise

    def assemble(self, digest: str, count: int) -> str:
        """把分块 0…count-1 依次拼成完整对象，返回实际摘要。

        实际摘要与 digest 不一致说明内容损坏或被篡改：暂存的分块随即清掉，让上传方重新传。
        成功时对象已写入存储，同样清掉分块。
        """
        directory = self.part_dir(digest)
        have = self.list_parts(digest)
        missing = [index for index in range(count) if index not in have]
        if missing:
            raise MissingParts(missing)
        reader = _PartsReader([directory / str(index) for index in range(count)])
        try:
            actual = self.put_stream(reader)  # type: ignore[arg-type]  # 只用到 read()
        finally:
            reader.close()
        shutil.rmtree(directory, ignore_errors=True)
        return actual

    def assemble_to(self, digest: str, count: int, target: Path) -> str:
        """把分块 0…count-1 拼到 target，不写入对象库，返回实际摘要；无论结果如何都清掉分块。

        给只用一次的上传（课程产物包）用：拼好的文件不进对象库，也就不会碰到别人按内容去重
        存进来的同一份对象，调用方处理完 target 自行删除。
        """
        directory = self.part_dir(digest)
        have = self.list_parts(digest)
        missing = [index for index in range(count) if index not in have]
        if missing:
            raise MissingParts(missing)
        hasher = hashlib.sha256()
        reader = _PartsReader([directory / str(index) for index in range(count)])
        try:
            with target.open("wb") as output:
                for block in iter(lambda: reader.read(1024 * 1024), b""):
                    hasher.update(block)
                    output.write(block)
        finally:
            reader.close()
            shutil.rmtree(directory, ignore_errors=True)
        return hasher.hexdigest()

    def prune_uploads(self, max_age_seconds: float, now: float | None = None) -> int:
        """清理长时间没有新分块的暂存目录（上传中断后不再续传的残留），返回清理的个数。"""
        base = self.root / UPLOAD_DIR
        if not base.is_dir():
            return 0
        cutoff = (time.time() if now is None else now) - max_age_seconds
        removed = 0
        for directory in list(base.iterdir()):
            try:
                newest = max((item.stat().st_mtime for item in directory.rglob("*")), default=directory.stat().st_mtime)
            except OSError:
                continue
            if newest < cutoff:
                shutil.rmtree(directory, ignore_errors=True)
                removed += 1
        return removed

    def get_bytes(self, digest: str) -> bytes:
        try:
            return self.path(digest).read_bytes()
        except FileNotFoundError:
            raise KeyError(digest) from None

    def open(self, digest: str) -> BinaryIO:
        try:
            return self.path(digest).open("rb")
        except FileNotFoundError:
            raise KeyError(digest) from None

    def copy_to(self, digest: str, target: Path) -> Path:
        source = self.path(digest)
        if not source.is_file():
            raise KeyError(digest)
        target.parent.mkdir(parents=True, exist_ok=True)
        temp = target.with_name(f".{target.name}.part")
        shutil.copyfile(source, temp)
        os.replace(temp, target)
        return target

    def _commit(self, target: Path, write: Callable[[BinaryIO], object]) -> None:
        target.parent.mkdir(parents=True, exist_ok=True)
        handle, temp = tempfile.mkstemp(dir=target.parent, prefix=".tmp-")
        try:
            with os.fdopen(handle, "wb") as output:
                write(output)
            os.replace(temp, target)
        except BaseException:
            Path(temp).unlink(missing_ok=True)
            raise


__all__ = [
    "ArtifactStore",
    "LocalFileStore",
    "MissingParts",
    "canonical_json",
    "digest_bytes",
    "file_digest",
]
