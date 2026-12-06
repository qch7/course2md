"""已保存的对端 Hub：令牌加密存放在状态文件里，按用户隔离。"""

from __future__ import annotations

import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from ...core.crypto import FieldCipher
from ...util.jsonfile import read_json_object, write_json_private
from ...worker.link import normalize_hub_url, token_hint


@dataclass
class TransferPeer:
    """用户保存的对端 Hub 信息（令牌加密存储）。"""

    id: str
    owner: str
    hub_url: str
    token: str = ""
    name: str = ""
    created_at: float = field(default_factory=time.time)

    def public(self) -> dict[str, Any]:
        parsed = urlparse(self.hub_url)
        default_name = parsed.netloc or self.hub_url
        return {
            "id": self.id,
            "name": self.name or default_name,
            "hub_url": self.hub_url,
            "has_token": bool(self.token.strip()),
            "token_hint": token_hint(self.token),
            "created_at": self.created_at,
        }


class TransferPeerStore:
    """持久化用户保存的对端 Hub 列表，按用户隔离并加密令牌。"""

    def __init__(self, state_path: Path, cipher: FieldCipher | None = None) -> None:
        self.state_path = state_path
        self.cipher = cipher or FieldCipher.from_env()
        self._lock = threading.RLock()
        self._peers: dict[str, TransferPeer] = {}
        self._load()

    def _load(self) -> None:
        raw = read_json_object(self.state_path)
        if raw is None:
            return
        for entry in raw.get("peers") or []:
            if not isinstance(entry, dict):
                continue
            raw_url = str(entry.get("hub_url") or "").strip()
            if not raw_url:
                continue
            try:
                hub_url = normalize_hub_url(raw_url)
            except ValueError:
                continue
            raw_token = str(entry.get("token") or "")
            try:
                token = self.cipher.decrypt(raw_token) if raw_token else ""
            except Exception:  # noqa: BLE001  密钥变更时保留条目但清空不可解密的令牌，避免阻断启动
                token = ""
            peer = TransferPeer(
                id=str(entry.get("id") or f"peer-{uuid.uuid4().hex[:12]}"),
                owner=str(entry.get("owner") or "local"),
                hub_url=hub_url,
                token=token,
                name=str(entry.get("name") or ""),
                created_at=float(entry.get("created_at") or time.time()),
            )
            self._peers[peer.id] = peer

    def _save(self) -> None:
        items = [
            {
                "id": peer.id,
                "owner": peer.owner,
                "hub_url": peer.hub_url,
                "token": self.cipher.encrypt(peer.token) if peer.token else "",
                "name": peer.name,
                "created_at": peer.created_at,
            }
            for peer in self._peers.values()
        ]
        write_json_private(self.state_path, {"version": 1, "peers": items}, prefix=".hub-peers-")

    def list_for(self, owner: str) -> list[dict[str, Any]]:
        with self._lock:
            peers = [peer for peer in self._peers.values() if peer.owner == owner]
            peers.sort(key=lambda item: item.created_at)
            return [peer.public() for peer in peers]

    def get_for(self, owner: str, peer_id: str) -> TransferPeer | None:
        with self._lock:
            peer = self._peers.get(peer_id)
            if peer is None or peer.owner != owner:
                return None
            return peer

    def add(self, owner: str, hub_url: str, token: str = "", name: str = "") -> dict[str, Any]:
        normalized = normalize_hub_url(hub_url)
        clean_name = name.strip()[:100]
        clean_token = token.strip()
        with self._lock:
            peer = TransferPeer(
                id=f"peer-{uuid.uuid4().hex[:12]}",
                owner=owner,
                hub_url=normalized,
                token=clean_token,
                name=clean_name,
            )
            self._peers[peer.id] = peer
            self._save()
            return peer.public()

    def update(
        self,
        owner: str,
        peer_id: str,
        *,
        hub_url: str | None = None,
        token: str | None = None,
        name: str | None = None,
    ) -> dict[str, Any]:
        with self._lock:
            peer = self._peers.get(peer_id)
            if peer is None or peer.owner != owner:
                raise KeyError(peer_id)
            if hub_url is not None:
                peer.hub_url = normalize_hub_url(hub_url)
            if token is not None:
                peer.token = token.strip()
            if name is not None:
                peer.name = name.strip()[:100]
            self._save()
            return peer.public()

    def delete(self, owner: str, peer_id: str) -> None:
        with self._lock:
            peer = self._peers.get(peer_id)
            if peer is None or peer.owner != owner:
                raise KeyError(peer_id)
            self._peers.pop(peer_id, None)
            self._save()
