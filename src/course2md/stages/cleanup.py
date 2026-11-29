"""整理完成后清理下载的视频：Hub 上的与各计算节点上缓存的，由两个选项分别控制。

- :class:`CleanupStage` 清理 Hub 任务目录里的视频，由 Hub 直接在本机执行（``hub_only``）。
- :class:`NodeCleanupStage` 清理某台计算节点上缓存的视频，由 Hub 派给下载、转写或抽帧用过这个视频的节点。
  节点不在线时任务等它上线再执行，不阻塞课次完成；没有清理的节点上，视频在缓存期结束后由节点自己回收
  （``COURSE2MD_WORKER_CACHE_DAYS``）。
"""

from typing import ClassVar

from .artifacts import MediaOutput
from .base import BaseStage, StageContext


class CleanupStage(BaseStage[MediaOutput, None]):
    name: ClassVar[str] = "cleanup"
    label: ClassVar[str] = "清理 Hub 视频"
    hub_only: ClassVar[bool] = True

    def run(self, ctx: StageContext, inputs: MediaOutput) -> None:
        media_dir = (ctx.options.out_dir / "media").resolve()
        for item in inputs.files:
            ctx.check()
            if item.remote and item.path.resolve().is_relative_to(media_dir):
                item.path.unlink(missing_ok=True)
        if media_dir.is_dir():
            try:
                media_dir.rmdir()
            except OSError:
                pass


class NodeCleanupStage(BaseStage[None, None]):
    """在节点上运行：``ctx.options.out_dir`` 已是节点本机的任务目录，只清理其中的 ``media/``。"""

    name: ClassVar[str] = "node_cleanup"
    label: ClassVar[str] = "清理节点视频"

    def run(self, ctx: StageContext, inputs: None = None) -> None:
        media_dir = ctx.options.out_dir / "media"
        if not media_dir.is_dir():
            return
        for entry in media_dir.iterdir():
            ctx.check()
            if entry.is_file() or entry.is_symlink():  # 符号链接只删链接本身，不跟随
                entry.unlink(missing_ok=True)
        try:
            media_dir.rmdir()
        except OSError:
            pass
