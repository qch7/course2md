"""整理阶段：用主音轨转写与全部截图生成课程记录，写出详细版与缩略版笔记。"""

from __future__ import annotations

import json
import uuid
from typing import TYPE_CHECKING, ClassVar

from ..util.job_refs import to_job_refs
from ..util.note_files import new_note_paths, note_base, note_title
from ..util.text import ensure_dir
from .artifacts import Notes, OrganizeInput
from .base import ArtifactRef, BaseStage, StageContext, agent_model, agent_requires

if TYPE_CHECKING:
    from .options import JobOptions


class OrganizeStage(BaseStage[OrganizeInput, Notes]):
    """整理后端（内置模型或 Agent 预设）由任务选项决定，所需能力随之不同。"""

    name: ClassVar[str] = "organize"
    label: ClassVar[str] = "整理"
    cache_options: ClassVar[tuple[str, ...] | None] = ("out_dir", "llm", "agent", "frame_selector")

    @classmethod
    def requires(cls, options: JobOptions, inputs: OrganizeInput | None = None) -> list[str]:
        requires = agent_requires(options)
        # 多张截图时整理阶段要再次筛选，节点须能运行同一策略
        if isinstance(inputs, OrganizeInput) and sum(len(item.frames) for item in inputs.frames) > 1:
            requires.append(f"frame-selector:{options.frame_selector}")
        return requires

    @classmethod
    def model(cls, options: JobOptions) -> str:
        return agent_model(options)

    @classmethod
    def summarize(cls, output: Notes) -> str:
        return "已生成详细版与缩略版笔记"

    @classmethod
    def artifacts(cls, output: Notes) -> list[ArtifactRef]:
        refs = [
            ArtifactRef("详细版笔记", "notes", (output.detailed,)),
            ArtifactRef("缩略版笔记", "notes", (output.brief,)),
        ]
        if output.workspace is not None:
            refs.append(ArtifactRef("整理工作区", "workspace", (output.workspace,)))
        return refs

    def run(self, ctx: StageContext, inputs: OrganizeInput) -> Notes:
        from ..refine import lesson

        options = ctx.options
        primary = inputs.transcript
        notes_dir = ensure_dir(options.out_dir / "notes")
        workspace = notes_dir / "agent-workspace" / uuid.uuid4().hex
        # 标题与文件名都取课程名与日期而不是主音轨名：后者带机位（如“教室全景”），多机位时也只有一份笔记
        title = note_title(options.course, options.session_date, primary.stem)
        pair = lesson.build_note_pair(
            primary.segments,
            title,
            primary.meta,
            options.llm,
            options.agent,
            workspace,
            frames=[frame for item in inputs.frames for frame in item.frames],
            frame_selector=options.frame_selector,
            progress=lambda f, m: ctx.progress("整理", 0.70 + f * 0.28, m, f),
            cancel=ctx.cancel,
            on_output=ctx.on_output,
        )
        ctx.check()
        context = workspace / "context.json"
        if context.is_file():
            data = json.loads(context.read_text(encoding="utf-8"))
            data["figures"] = to_job_refs(data["figures"], options.out_dir)
            context.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        # 笔记放课次目录顶层
        base = note_base(options.course, options.session_date, primary.stem)
        detailed, brief = lesson.save_note_pair(pair, new_note_paths(options.out_dir, base).detailed)
        return Notes(detailed=detailed, brief=brief, workspace=workspace)
