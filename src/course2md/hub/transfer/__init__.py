"""Hub 间课程互传：对端地址的安全校验、已保存的对端 Hub 与访问对端的 HTTP 客户端。

- :mod:`.errors`：互传错误类型，接口层按类型决定状态码；
- :mod:`.targets`：对端地址校验（协议、DNS 解析结果、内网与本机地址、不能指向自己）；
- :mod:`.peers`：加密保存的对端 Hub 列表；
- :mod:`.client`：调用对端接口，拉取目录、下载与分块推送产物包。
"""

from __future__ import annotations

from .client import RemoteHubClient
from .errors import PeerHubError, TransferDenied, TransferError
from .peers import TransferPeer, TransferPeerStore
from .targets import validate_remote_hub_url

__all__ = [
    "PeerHubError",
    "RemoteHubClient",
    "TransferDenied",
    "TransferError",
    "TransferPeer",
    "TransferPeerStore",
    "validate_remote_hub_url",
]
