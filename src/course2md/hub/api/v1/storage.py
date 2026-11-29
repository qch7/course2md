"""存储管理：各课次中间产物的占用统计与按类型清理。"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Request

from ... import responses as r
from ... import service
from ...schemas import StorageCleanupRequest
from .deps import CurrentUser, get_manager

router = APIRouter()


@router.get("/storage", tags=["存储"], summary="各课次的磁盘占用", response_model=r.StorageOverview)
def storage_overview(request: Request, user: CurrentUser) -> dict[str, Any]:
    return service.storage_overview(get_manager(request), user)


@router.post(
    "/storage/cleanup",
    tags=["存储"],
    summary="清理所选课次的视频、截图或中间音频（保留转写与笔记）",
    response_model=r.StorageCleanupResponse,
)
def storage_cleanup(body: StorageCleanupRequest, request: Request, user: CurrentUser) -> dict[str, Any]:
    return service.cleanup_storage(get_manager(request), user, body.job_ids, body.kinds, body.dry_run)
