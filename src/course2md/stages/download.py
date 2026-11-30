"""下载阶段：解析来源并把每一路机位下载到任务目录的 ``media/``。

从转写阶段拆出来，是为了让「先把视频都存进 Hub，之后再慢慢转写」成为可能：
下载只需要能解析该来源的节点，不需要语音识别能力；视频随阶段产物上传到 Hub，
后续阶段由任意节点从 Hub 取回，不再绑定下载它的节点。

输出为每一路本地视频（:class:`MediaFile`）。本地文件只引用原路径，不复制，
因此仍然只能由 Hub 所在电脑上的节点读取（见 :func:`needs_hub`）。
"""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import TYPE_CHECKING, Any, ClassVar

from ..resolvers import ResolverError, download, get_resolver, public_source
from ..resolvers.base import MediaRef
from ..storage import canonical_json
from ..util.text import ensure_dir, safe_name
from .artifacts import MediaFile, MediaOutput
from .base import ArtifactRef, BaseStage, StageContext

if TYPE_CHECKING:
    from .options import JobOptions


def needs_hub(files: list[MediaFile]) -> bool:
    """存在非下载的本地视频时，只有 Hub 所在电脑上的节点读得到它们。"""
    return any(not item.remote for item in files)


# 拆分前 media 阶段（下载 + 转写合一）的缓存选项：用来认出旧版本留下的阶段记录
_LEGACY_MEDIA_OPTIONS = ("source", "session_id", "views", "out_dir", "asr")


def legacy_media_key(options: dict[str, Any]) -> str:
    """拆分前 media 阶段的缓存键。已有课次的下载与转写结果登记在这个键下。"""
    relevant = {key: value for key, value in options.items() if key in _LEGACY_MEDIA_OPTIONS}
    return hashlib.sha256(canonical_json({"stage": "media", "options": relevant, "inputs": None})).hexdigest()


class DownloadStage(BaseStage[None, list[MediaFile]]):
    name: ClassVar[str] = "download"
    label: ClassVar[str] = "下载"
    # out_dir 决定视频落在哪个任务目录；asr 等转写选项不影响下载结果。
    cache_options: ClassVar[tuple[str, ...] | None] = ("source", "session_id", "views", "out_dir")
    produces_media: ClassVar[bool] = True

    @classmethod
    def requires(cls, options: JobOptions, inputs: None = None) -> list[str]:
        try:
            name = get_resolver(options.source).name
        except Exception:  # noqa: BLE001  解析器缺失时仍允许排队，执行时报告原因
            return []
        # 本地文件只存在于 Hub 所在电脑，由内置节点处理
        return ["resolver:local", "hub"] if name == "local" else [f"resolver:{name}"]

    @classmethod
    def summarize(cls, output: list[MediaFile]) -> str:
        remote = sum(1 for item in output if item.remote)
        return f"{len(output)} 路机位" + (f"，下载 {remote} 个视频" if remote else "（本地文件，未复制）")

    @classmethod
    def artifacts(cls, output: list[MediaFile]) -> list[ArtifactRef]:
        return [ArtifactRef(item.name, "video", (item.path,)) for item in output]

    @classmethod
    def legacy_cache_key(cls, options: dict[str, Any]) -> str | None:
        return legacy_media_key(options)

    @classmethod
    def from_legacy(cls, output: Any) -> Any:
        """旧 media 阶段的输出里已经包含下载好的视频列表。"""
        return list(output.files) if isinstance(output, MediaOutput) else output

    def run(self, ctx: StageContext, inputs: None = None) -> list[MediaFile]:
        options = ctx.options
        media_dir = ensure_dir(options.out_dir / "media")

        ctx.progress("解析", 0.02, f"解析来源：{public_source(options.source)[:80]}", None)
        resolver = get_resolver(options.source)
        refs = resolver.resolve(options.source, options.session_id, options.views)
        if not refs:
            raise ResolverError("没有解析到任何媒体")
        ctx.progress("解析", 0.06, f"解析到 {len(refs)} 路机位：{', '.join(r.name for r in refs)}", None)

        files: list[MediaFile] = []
        for index, ref in enumerate(refs, 1):
            ctx.check()
            files.append(_fetch_media_file(ctx, media_dir, ref, index, len(refs)))
        return files


def _fetch_media_file(ctx: StageContext, media_dir: Path, ref: MediaRef, index: int, count: int) -> MediaFile:
    """远程机位下载到 media 目录（已存在则跳过），本地机位直接引用原路径。"""
    progress = ctx.progress
    if ref.is_remote:
        dest = media_dir / safe_name(ref.name)
        share = (index - 1) / count
        if dest.exists() and dest.stat().st_size > 0:
            progress("下载", 0.08 + 0.22 * index / count, f"已存在，跳过：{dest.name}", 1.0)
        else:
            progress("下载", 0.08 + 0.22 * share, f"开始下载 {ref.name}", 0.0)

            def on_bytes(have: int, total: int, ref: MediaRef = ref, share: float = share) -> None:
                ratio = min(1.0, have / total) if total else 0.0
                progress(
                    "下载",
                    0.08 + 0.22 * (share + ratio / count),
                    f"{ref.name}  {have / 1048576:.0f} / {total / 1048576:.0f} MB",
                    ratio,
                )

            import requests

            with requests.Session() as http:
                download(ref, dest, progress=on_bytes, session=http)
    else:
        dest = Path(ref.url)
    return MediaFile(
        path=dest,
        name=ref.name,
        remote=ref.is_remote,
        view=ref.view,
        primary=bool(getattr(ref, "primary", False)),
        meta=dict(ref.meta),
    )
