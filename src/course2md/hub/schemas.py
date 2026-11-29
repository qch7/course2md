"""接口请求体。

字段类型刻意放宽到「能被解析」的程度，具体取值由 :mod:`.service` 校验并给出中文提示，
这样网页收到的错误信息与旧接口一致。未列出的字段也会原样交给服务层（extra="allow"）。
"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class _Body(BaseModel):
    model_config = ConfigDict(extra="allow")

    def payload(self) -> dict[str, Any]:
        return self.model_dump(exclude_unset=True)


class ResolveRequest(_Body):
    source: str = Field("", description="课程链接或本地路径")
    out_dir: str | None = Field(None, description="输出根目录，留空使用配置中的默认值")
    term_start: str | None = Field(None, description="学期第 1 周起始日 YYYY-MM-DD")
    course_id: str | None = Field(None, description="已保存课程的编号，用于更新同一课程")


class RefreshRequest(_Body):
    term_start: str | None = None


class CreateJobRequest(_Body):
    source: str = Field("", description="课程链接或本地路径")
    session_ids: list[str] | None = Field(None, description="要整理的课次，每个课次一个任务")
    session_id: str | None = None
    course_id: str | None = None
    course: str | None = None
    title: str | None = None
    out_dir: str | None = None
    term_start: str | None = None
    formats: list[str] | str | None = Field(None, description="转写输出格式：srt、vtt、txt、md、json")
    views: list[int | str] | None = Field(None, description="机位编号")
    ai: bool | None = Field(None, description="是否进行 AI 校对与整理")
    proofread: bool | None = None
    detail: bool | None = Field(None, description="首选详细版笔记")
    frames: bool | None = Field(None, description="筛选课件画面")
    frame_interval: float | str | None = Field(None, description="画面采样间隔（秒）")
    frame_selector: str | None = Field(None, description="画面筛选策略：classroom、general 或已安装的插件名")
    device: str | None = Field(None, description="转写设备：cuda 或 cpu")
    model: str | None = Field(None, description="Whisper 模型")
    compute_type: str | None = None
    llm_base: str | None = Field(None, description="OpenAI 兼容接口地址")
    llm_model: str | None = None
    agent: str | None = Field(None, description="整理后端：dsh、codex、none 或自定义命令")
    agent_provider: str | None = None
    agent_model: str | None = None
    keep_audio: bool | None = None
    delete_video: bool | None = Field(None, description="整理完成后清理 Hub 上本任务下载的视频")
    delete_node_video: bool | None = Field(None, description="整理完成后清理各计算节点上缓存的视频")
    overwrite: bool | None = Field(None, description="确认覆盖已有的整理结果")
    until: str | None = Field(
        None,
        description="运行到哪个阶段为止（含该阶段）：download、media、frames、proofread、output、organize；默认跑完",
    )


class MessageRequest(_Body):
    text: str | None = Field(None, description="提问或修改要求")
    id: str | None = Field(None, description="客户端生成的请求编号，用于去重")


class RerunRequest(_Body):
    from_stage: str = Field(
        "organize", description="从哪个阶段重新运行：download、media、frames、proofread、output、organize"
    )
    agent: str | None = Field(None, description="换用的整理后端")
    agent_provider: str | None = None
    agent_model: str | None = None
    llm_model: str | None = Field(None, description="换用的内置整理 / 校对模型")
    detail: bool | None = None
    until: str | None = Field(
        None,
        description="运行到哪个阶段为止（含该阶段）；不填沿用课次保存的设置（早于 from_stage 时跑到整理）",
    )


class RestartRequest(_Body):
    force: bool = Field(False, description="有任务正在运行时仍然重启（会中断它们，重启后自动接续）")


class StorageCleanupRequest(_Body):
    job_ids: list[str] = Field(default_factory=list, description="要清理的课次任务编号")
    kinds: list[str] = Field(default_factory=list, description="要清理的产物类型：video、audio、frames")
    dry_run: bool = Field(False, description="只统计会释放多少空间，不删除")


class WorkerTokenRequest(_Body):
    name: str = Field("", description="节点名称，便于在计算服务页识别")
    personal: bool | None = Field(None, description="管理员创建只处理自己任务的个人节点；默认创建共享节点")


class PluginInstallRequest(_Body):
    source: str = Field(
        ..., min_length=1, max_length=4096, description="GitHub 仓库 HTTPS 链接或本机插件项目/安装包路径"
    )
    kind: str = Field("github", description="安装来源：github 或 local")


class HubLinkCreateRequest(_Body):
    hub_url: str = Field("", description="外部 Hub 地址，例如 https://course.example.com")
    token: str = Field("", description="在外部 Hub 计算服务页生成的节点令牌")
    name: str = Field("", description="上报给该 Hub 的节点名称，留空使用本机主机名")
    work_dir: str = Field("", description="该连接的工作目录，留空使用默认工作目录")
    auto_connect: bool = Field(True, description="启动服务时是否自动连接")
    no_agents: bool = Field(False, description="不向该 Hub 承担 DSH / Codex 整理任务")
    without: list[str] = Field(default_factory=list, description="不向该 Hub 承担的能力，例如 asr")
    connect_now: bool = Field(True, description="保存后立即开始连接")


class HubLinkUpdateRequest(_Body):
    hub_url: str | None = Field(None, description="外部 Hub 地址")
    token: str | None = Field(None, description="新的节点令牌，留空则沿用已保存令牌")
    name: str | None = Field(None, description="上报给该 Hub 的节点名称")
    work_dir: str | None = Field(None, description="工作目录")
    auto_connect: bool | None = Field(None, description="启动服务时是否自动连接")
    no_agents: bool | None = Field(None, description="不向该 Hub 承担 DSH / Codex 整理任务")
    without: list[str] | None = Field(None, description="不向该 Hub 承担的能力列表")


class LocalNodeCreateRequest(_Body):
    name: str = Field("", description="节点名称，留空自动编号")
    auto: bool = Field(False, description="随本机检测结果自动获得全部能力；为 true 时忽略 capabilities")
    capabilities: list[str] = Field(default_factory=list, description="节点承担的能力，只能是本机具备能力的子集")
    enabled: bool = Field(True, description="创建后立即启用")


class LocalNodeUpdateRequest(_Body):
    name: str | None = Field(None, description="节点名称")
    auto: bool | None = Field(None, description="是否随本机检测结果自动获得全部能力")
    capabilities: list[str] | None = Field(None, description="节点承担的能力")
    enabled: bool | None = Field(None, description="停用后节点离线，不再领取任务")


class TransferPeerCreateRequest(_Body):
    hub_url: str = Field("", description="对端 Hub 地址，例如 https://course.example.com")
    token: str = Field("", description="对端 Hub 的 API 令牌（本地应用可留空）")
    name: str = Field("", description="便于识别的对端名称，留空使用主机名")


class TransferPeerUpdateRequest(_Body):
    hub_url: str | None = Field(None, description="对端 Hub 地址")
    token: str | None = Field(None, description="新的 API 令牌，留空保持不变；传空串可清除")
    name: str | None = Field(None, description="对端名称")


class RemoteCatalogRequest(_Body):
    peer_id: str | None = Field(None, description="已保存的对端 Hub 编号")
    hub_url: str | None = Field(None, description="临时指定的对端 Hub 地址")
    token: str | None = Field(None, description="临时指定的对端 API 令牌")


class TransferPushRequest(_Body):
    peer_id: str | None = Field(None, description="已保存的目标 Hub 编号")
    hub_url: str | None = Field(None, description="临时指定的目标 Hub 地址")
    token: str | None = Field(None, description="临时指定的目标 API 令牌")
    course_id: str | None = Field(None, description="要推送的课程编号")
    job_ids: list[str] | None = Field(None, description="要推送的课次任务编号列表")
    conflict: str = Field("skip", description="冲突处理：skip（跳过）、overwrite（覆盖）、copy（另存副本）")
    include_cache: bool = Field(False, description="同时带上各阶段缓存，对端导入后可从中间阶段重新运行")


class TransferPullRequest(_Body):
    peer_id: str | None = Field(None, description="已保存的来源 Hub 编号")
    hub_url: str | None = Field(None, description="临时指定的来源 Hub 地址")
    token: str | None = Field(None, description="临时指定的来源 API 令牌")
    course_id: str | None = Field(None, description="要拉取的对端课程编号")
    job_ids: list[str] | None = Field(None, description="要拉取的对端课次任务编号列表")
    conflict: str = Field("skip", description="冲突处理：skip（跳过）、overwrite（覆盖）、copy（另存副本）")
    include_cache: bool = Field(False, description="同时带回对端的各阶段缓存，导入后可从中间阶段重新运行")
    out_dir: str | None = Field(None, description="本地模式可选输出根目录")
