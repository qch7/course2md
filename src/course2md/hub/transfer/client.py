"""访问对端 Hub 的 HTTP 客户端：目录查询、产物包下载与分块推送，拒绝跟随重定向。"""

from __future__ import annotations

import hashlib
import os
import tempfile
import time
from pathlib import Path
from typing import Any
from urllib.parse import quote

import requests

from ...jobs.bundle import CONFLICT_MODES, MAX_BUNDLE_BYTES
from ...jobs.job import ACTIVE_STATUSES
from ...resolvers.base import TLS_HINT, tls_verify
from ...storage import file_digest
from ...util.chunked_upload import ChunkedUploadStalled, ChunkedUploadUnsupported, upload_in_chunks
from ...worker.link import normalize_hub_url
from .errors import PeerHubError, TransferError

_CONNECT_TIMEOUT = 10.0
_CATALOG_TIMEOUT = 20.0
_TRANSFER_TIMEOUT = 180.0
_REDIRECT_CODES = frozenset({301, 302, 303, 307, 308})
# 推送的产物包超过这个大小就改用分块上传，绕开反向代理对单个请求体的限制（例如 Cloudflare 免费版 100 MB）；
# 与节点↔Hub 分块上传（worker/client.py 的 UPLOAD_CHUNK_BYTES）用同一个值，两者各自独立声明
_BUNDLE_CHUNK_BYTES = 32 * 1024 * 1024
_BUNDLE_PART_ATTEMPTS = 3
_BUNDLE_PART_TIMEOUT = 300.0
_BUNDLE_ASSEMBLE_TIMEOUT = 600.0  # 对端拼接并校验整个文件，几百 MB 需要数秒到数十秒


def _error_detail(response: requests.Response) -> str:
    try:
        data = response.json()
        if isinstance(data, dict):
            return str(data.get("error") or data.get("detail") or "").strip()
    except ValueError:
        pass
    return (response.text or "").strip()[:300]


class RemoteHubClient:
    """与对端 Hub 通信的 HTTP 客户端。"""

    def __init__(
        self,
        hub_url: str,
        token: str = "",
        *,
        session: requests.Session | None = None,
        verify: bool | str | None = None,
    ) -> None:
        self.hub_url = normalize_hub_url(hub_url)
        self.token = token.strip()
        self.session = session or requests.Session()
        self._owns_session = session is None
        self.verify = tls_verify() if verify is None else verify

    def close(self) -> None:
        if self._owns_session:
            self.session.close()

    def __enter__(self) -> RemoteHubClient:
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()

    def _headers(self, extra: dict[str, str] | None = None) -> dict[str, str]:
        headers = {"Accept": "application/json"}
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        if extra:
            headers.update(extra)
        return headers

    def _transport_error(self, exc: requests.RequestException) -> TransferError:
        """把网络层异常转成带中文说明的 TransferError，避免界面上直接露出 requests 的原始英文报错。"""
        if isinstance(exc, requests.exceptions.SSLError):
            return PeerHubError(f"对端 Hub 的 {TLS_HINT}（{exc}）")
        if isinstance(exc, requests.exceptions.Timeout):
            return PeerHubError(f"连接对端 Hub 超时（{self.hub_url}），请检查网络或服务状态")
        return PeerHubError(f"无法连接对端 Hub（{self.hub_url}）：{exc}")

    def _send(
        self,
        method: str,
        path: str,
        *,
        timeout: float | tuple[float, float],
        headers: dict[str, str] | None = None,
        params: dict[str, Any] | None = None,
        data: Any = None,
        json: Any = None,
        stream: bool = False,
    ) -> requests.Response:
        """向对端发一个请求，拒绝重定向；网络错误原样抛出，由调用方决定是否重试。

        对端地址只在保存时做过 SSRF 校验，跟随重定向就可能被带到内网地址，所以所有请求都必须经过这里。
        """
        response = self.session.request(
            method,
            f"{self.hub_url}{path}",
            headers=self._headers(headers),
            params=params,
            data=data,
            json=json,
            timeout=timeout,
            verify=self.verify,
            stream=stream,
            allow_redirects=False,
        )
        if response.status_code in _REDIRECT_CODES:
            location = response.headers.get("location", "")
            response.close()
            hint = f"（重定向目标：{location}）" if location else ""
            raise TransferError(f"对端 Hub 返回了重定向{hint}，请直接填写最终的 http(s) 地址")
        return response

    def _request(
        self,
        method: str,
        path: str,
        *,
        timeout: tuple[float, float],
        headers: dict[str, str] | None = None,
        params: dict[str, Any] | None = None,
        data: Any = None,
        stream: bool = False,
    ) -> requests.Response:
        try:
            response = self._send(
                method, path, timeout=timeout, headers=headers, params=params, data=data, stream=stream
            )
        except requests.RequestException as exc:
            raise self._transport_error(exc) from None

        if response.status_code == 401:
            detail = _error_detail(response)
            response.close()
            raise PeerHubError(
                detail or "对端 Hub 鉴权失败，请填写有效的 API 令牌（在对端「账号」页生成）",
            )
        if response.status_code == 403:
            detail = _error_detail(response)
            response.close()
            raise PeerHubError(
                f"对端 Hub 拒绝了请求：{detail or '请检查权限或对端 COURSE2MD_ALLOWED_HOSTS 配置'}",
            )
        if response.status_code == 404:
            detail = _error_detail(response)
            response.close()
            raise PeerHubError(
                detail or "对端 Hub 未找到对应资源，或对端版本过旧尚未支持课程互传接口",
            )
        if response.status_code >= 400:
            detail = _error_detail(response)
            response.close()
            raise PeerHubError(
                detail or f"对端 Hub 返回错误（HTTP {response.status_code}）",
            )
        return response

    def catalog(self) -> dict[str, Any]:
        """读取对端 Hub 的模式与可传输课程/课次目录。"""
        status_resp = self._request("GET", "/api/v1/auth/status", timeout=(_CONNECT_TIMEOUT, _CATALOG_TIMEOUT))
        try:
            auth_status = status_resp.json()
        except ValueError as exc:
            raise PeerHubError("对端地址不是有效的 course2md Hub 接口") from exc
        mode = str(auth_status.get("mode") or "local")

        courses_resp = self._request("GET", "/api/v1/courses", timeout=(_CONNECT_TIMEOUT, _CATALOG_TIMEOUT))
        jobs_resp = self._request("GET", "/api/v1/jobs", timeout=(_CONNECT_TIMEOUT, _CATALOG_TIMEOUT))
        try:
            raw_courses = list((courses_resp.json() or {}).get("courses") or [])
            raw_jobs = list((jobs_resp.json() or {}).get("jobs") or [])
        except ValueError as exc:
            raise PeerHubError("对端 Hub 返回的数据格式异常") from exc

        groups: dict[str, dict[str, Any]] = {}
        for item in raw_courses:
            cid = str(item.get("id") or "")
            if not cid:
                continue
            groups[cid] = {
                "id": cid,
                "title": str(item.get("title") or item.get("course") or "课程"),
                "course": str(item.get("course") or item.get("title") or "课程"),
                "source": str(item.get("source") or ""),
                "updated_at": float(item.get("updated_at") or 0.0),
                "jobs": [],
            }

        for job in raw_jobs:
            jid = str(job.get("id") or "")
            if not jid:
                continue
            cid = str(job.get("course_id") or "")
            key = cid if cid in groups else f"standalone:{job.get('course') or '未分类'}"
            if key not in groups:
                groups[key] = {
                    "id": "",
                    "title": str(job.get("course") or "未分类"),
                    "course": str(job.get("course") or "未分类"),
                    "source": "",
                    "updated_at": float(job.get("started_at") or 0.0),
                    "jobs": [],
                }
            status = str(job.get("status") or "")
            files = job.get("files") or []
            transferable = status not in ACTIVE_STATUSES and not job.get("pending_messages") and len(files) > 0
            groups[key]["jobs"].append(
                {
                    "id": jid,
                    "title": str(job.get("title") or ""),
                    "course": str(job.get("course") or ""),
                    "course_id": cid,
                    "session_id": str(job.get("session_id") or ""),
                    "session_date": str(job.get("session_date") or ""),
                    "week": job.get("week"),
                    "status": status,
                    "agent": str(job.get("agent") or ""),
                    "agent_model": str(job.get("agent_model") or ""),
                    "started_at": float(job.get("started_at") or 0.0),
                    "file_count": len(files),
                    "transferable": transferable,
                }
            )

        ordered = sorted(groups.values(), key=lambda item: item["updated_at"], reverse=True)
        for group in ordered:
            group["jobs"].sort(key=lambda item: item["started_at"], reverse=True)
        return {
            "hub_url": self.hub_url,
            "mode": mode,
            "courses": [group for group in ordered if group["jobs"]],
        }

    def push_bundle(self, bundle_path: Path, *, conflict: str = "skip") -> dict[str, Any]:
        """将本地打包好的 .c2m.zip 推送导入到对端 Hub。

        超过 ``_BUNDLE_CHUNK_BYTES`` 时先尝试分块上传：绕开反向代理对单个请求体的限制（例如 Cloudflare
        免费版 100 MB），分块上传中断后也只需要补传缺的部分。对端是不支持分块接口的旧版本 Hub 时
        （``/bundles/{digest}/parts`` 返回 404），退回整文件一次性 POST。
        """
        if conflict not in CONFLICT_MODES:
            raise TransferError(f"不支持的冲突策略：{conflict!r}")
        size = bundle_path.stat().st_size
        if size > _BUNDLE_CHUNK_BYTES:
            chunked = self._push_bundle_chunked(bundle_path, size, conflict)
            if chunked is not None:
                return chunked
        with bundle_path.open("rb") as handle:
            response = self._request(
                "POST",
                "/api/v1/bundles/import",
                params={"conflict": conflict},
                headers={
                    "Content-Type": "application/octet-stream",
                    "Content-Length": str(size),
                },
                data=handle,
                timeout=(_CONNECT_TIMEOUT, _TRANSFER_TIMEOUT),
            )
        return _parse_bundle_payload(response)

    def _push_bundle_chunked(self, bundle_path: Path, size: int, conflict: str) -> dict[str, Any] | None:
        """分块上传并让对端拼接导入。返回 None 表示对端不支持分块，调用方应退回整文件上传。"""
        digest = file_digest(bundle_path)
        try:
            return upload_in_chunks(
                bundle_path,
                size,
                _BUNDLE_CHUNK_BYTES,
                fetch_parts=lambda: self._bundle_received_parts(digest),
                put_part=lambda index, data: self._put_bundle_part(digest, index, data),
                assemble=lambda count: self._assemble_bundle(digest, count, conflict),
            )
        except ChunkedUploadUnsupported:
            return None
        except ChunkedUploadStalled as exc:
            raise PeerHubError(str(exc)) from exc

    def _bundle_received_parts(self, digest: str) -> dict[int, int] | None:
        """对端已收到的分块；对端没有分块接口（旧版本 Hub）时返回 None。"""
        try:
            response = self._send(
                "GET", f"/api/v1/bundles/{digest}/parts", timeout=(_CONNECT_TIMEOUT, _CATALOG_TIMEOUT)
            )
        except requests.RequestException as exc:
            raise self._transport_error(exc) from None
        if response.status_code == 404:
            return None
        if response.status_code >= 400:
            detail = _error_detail(response)
            response.close()
            raise PeerHubError(
                f"查询对端已收到的分块失败：{detail}",
            )
        try:
            return {int(index): int(part_size) for index, part_size in response.json()["parts"].items()}
        except (ValueError, KeyError, TypeError, AttributeError) as exc:
            raise PeerHubError("对端 Hub 返回的分块列表格式异常") from exc

    def _put_bundle_part(self, digest: str, index: int, data: bytes) -> None:
        """上传一个分块，网络中断时退避重试；其它错误（鉴权、校验失败）直接抛出。"""
        headers = {"Content-Type": "application/octet-stream", "X-Content-SHA256": hashlib.sha256(data).hexdigest()}
        path = f"/api/v1/bundles/{digest}/parts/{index}"
        for attempt in range(_BUNDLE_PART_ATTEMPTS):
            try:
                # 必须传单个数值而不是 (连接, 读取) 元组：urllib3 2.x 发送请求体时用的是连接超时，
                # 元组里的 10 秒会变成整块 32 MB 的写入时限，上行慢一点就写入超时
                response = self._send("PUT", path, data=data, headers=headers, timeout=_BUNDLE_PART_TIMEOUT)
            except requests.RequestException as exc:
                if attempt == _BUNDLE_PART_ATTEMPTS - 1:
                    raise self._transport_error(exc) from None
                time.sleep(min(2.0**attempt, 10.0))
                continue
            if response.status_code == 200:
                return
            detail = _error_detail(response)
            response.close()
            raise PeerHubError(
                f"上传分块失败（HTTP {response.status_code}）：{detail}",
            )

    def _assemble_bundle(self, digest: str, count: int, conflict: str) -> dict[str, Any] | None:
        """请求对端拼接分块并导入。返回 None 表示对端提示分块不全，调用方会补传后再试一轮。"""
        try:
            response = self._send(
                "POST",
                f"/api/v1/bundles/{digest}/assemble",
                params={"conflict": conflict},
                json={"parts": count},
                timeout=(_CONNECT_TIMEOUT, _BUNDLE_ASSEMBLE_TIMEOUT),
            )
        except requests.RequestException as exc:
            raise self._transport_error(exc) from None
        if response.status_code == 409:
            return None
        if response.status_code >= 400:
            detail = _error_detail(response)
            response.close()
            raise PeerHubError(
                f"拼接产物包失败（HTTP {response.status_code}）：{detail}",
            )
        return _parse_bundle_payload(response)

    def _download_stream(self, path: str, target_path: Path, *, params: dict[str, Any] | None = None) -> Path:
        target_path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(dir=target_path.parent, prefix=".c2m-dl-", suffix=".zip")
        fd_open = True
        total = 0
        try:
            with self._request(
                "GET", path, params=params, timeout=(_CONNECT_TIMEOUT, _TRANSFER_TIMEOUT), stream=True
            ) as response:
                content_length = response.headers.get("content-length", "").strip()
                if content_length.isdecimal() and int(content_length) > MAX_BUNDLE_BYTES:
                    raise TransferError(
                        f"对端产物包超过大小上限（{MAX_BUNDLE_BYTES // (1024 * 1024)} MB）",
                    )
                fd_open = False
                with os.fdopen(fd, "wb") as output:
                    for chunk in response.iter_content(chunk_size=256 * 1024):
                        if not chunk:
                            continue
                        total += len(chunk)
                        if total > MAX_BUNDLE_BYTES:
                            raise TransferError(
                                f"对端产物包超过大小上限（{MAX_BUNDLE_BYTES // (1024 * 1024)} MB）",
                            )
                        output.write(chunk)
            if total == 0:
                raise PeerHubError("对端 Hub 返回了空的产物包")
            os.replace(tmp_name, target_path)
            return target_path
        except BaseException:
            if fd_open:
                os.close(fd)
            if Path(tmp_name).exists():
                Path(tmp_name).unlink(missing_ok=True)
            raise

    def download_course_bundle(
        self,
        course_id: str,
        target_path: Path,
        *,
        job_ids: list[str] | None = None,
        include_cache: bool = False,
    ) -> Path:
        params: dict[str, Any] = {"job_ids": ",".join(job_ids)} if job_ids else {}
        if include_cache:
            params["include_cache"] = "true"
        return self._download_stream(
            f"/api/v1/courses/{quote(course_id, safe='')}/bundle",
            target_path,
            params=params or None,
        )

    def download_job_bundle(self, job_id: str, target_path: Path, *, include_cache: bool = False) -> Path:
        return self._download_stream(
            f"/api/v1/jobs/{quote(job_id, safe='')}/bundle",
            target_path,
            params={"include_cache": "true"} if include_cache else None,
        )


def _parse_bundle_payload(response: requests.Response) -> dict[str, Any]:
    try:
        payload = response.json()
    except ValueError as exc:
        raise PeerHubError("对端 Hub 返回的导入结果不是有效的 JSON") from exc
    if not isinstance(payload, dict):
        raise PeerHubError("对端 Hub 返回的导入结果格式异常")
    return payload
