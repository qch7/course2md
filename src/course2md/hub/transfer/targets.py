"""对端 Hub 地址的安全校验：只允许 http(s)，按解析出的 IP 拒绝本机、链路本地与（服务器形态下普通用户的）内网地址，也不能指向自己。"""

from __future__ import annotations

import ipaddress
import socket
from urllib.parse import urlparse

from ...util.flags import env_flag
from ...worker.link import normalize_hub_url
from .errors import TransferDenied, TransferError


def _origin_key(url: str) -> tuple[str, str, int]:
    parsed = urlparse(url)
    scheme = parsed.scheme.lower()
    host = (parsed.hostname or "").lower()
    port = parsed.port or (443 if scheme == "https" else 80)
    return scheme, host, port


def _check_ip(
    address: ipaddress.IPv4Address | ipaddress.IPv6Address,
    *,
    allow_private: bool,
) -> None:
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped is not None:
        address = address.ipv4_mapped
    if address.is_link_local or address.is_unspecified or address.is_multicast:
        raise TransferError(f"出于安全限制，不允许向该地址发起互传（{address}）")
    if not allow_private and (address.is_loopback or address.is_private or address.is_reserved):
        raise TransferDenied(
            f"服务器形态下普通用户不能向内网或本机地址发起互传（{address}）；"
            "如需允许，请联系管理员开启 COURSE2MD_ALLOW_PRIVATE_TRANSFER=1",
        )


def _reject_self_target(hub_url: str, local_origins: set[str]) -> None:
    """对端与当前 Hub 同源时直接拒绝，避免自己给自己发请求。"""
    target_origin = _origin_key(hub_url)
    for local in local_origins:
        try:
            if _origin_key(normalize_hub_url(local)) == target_origin:
                raise TransferError("不能以当前 Hub 自身作为对端传输目标")
        except ValueError:
            continue


def _check_resolved_host(host: str, port: int, *, allow_private: bool) -> None:
    """域名解析出的每个地址都要过 _check_ip，防止域名指向内网地址绕过限制。"""
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except OSError as exc:
        raise TransferError(f"无法解析对端 Hub 地址（{host}）：{exc}") from None
    if not infos:
        raise TransferError(f"无法解析对端 Hub 地址（{host}）") from None
    for info in infos:
        sockaddr = info[4]
        if not sockaddr:
            continue
        try:
            resolved = ipaddress.ip_address(str(sockaddr[0]).split("%", 1)[0])
        except ValueError:
            continue
        _check_ip(resolved, allow_private=allow_private)


def _check_server_mode_target(hub_url: str, *, is_admin: bool) -> None:
    """服务器形态下的 SSRF 检查：字面 IP 直接校验，域名则校验其全部解析结果。"""
    parsed = urlparse(hub_url)
    host = (parsed.hostname or "").strip()
    allow_private = is_admin or env_flag("COURSE2MD_ALLOW_PRIVATE_TRANSFER", False)
    try:
        literal_ip = ipaddress.ip_address(host)
    except ValueError:
        _check_resolved_host(
            host, parsed.port or (443 if parsed.scheme == "https" else 80), allow_private=allow_private
        )
    else:
        _check_ip(literal_ip, allow_private=allow_private)


def validate_remote_hub_url(
    raw_url: str,
    *,
    server_mode: bool = False,
    is_admin: bool = True,
    local_origins: set[str] | None = None,
) -> str:
    """规范化对端 Hub 地址，并按部署形态执行自环与 SSRF 检查。"""
    try:
        hub_url = normalize_hub_url(raw_url)
    except ValueError as exc:
        raise TransferError(str(exc)) from None

    if local_origins:
        _reject_self_target(hub_url, local_origins)

    if server_mode:
        _check_server_mode_target(hub_url, is_admin=is_admin)

    return hub_url
