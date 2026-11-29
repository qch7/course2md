"""转写阶段：从下载好的视频抽音频并转写。

输入为下载阶段产出的每一路本地视频（:class:`MediaFile`），输出这些视频与转写
（:class:`Transcript`）。音频过短的媒体只保留视频记录，不产生转写。
视频由 Hub 保存，任何具备语音识别能力的节点都可以领取本阶段。
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Any, ClassVar

from ..asr import audio as audio_mod
from ..asr.whisper import WhisperBackend
from ..util.text import hhmmss, safe_name
from .artifacts import MediaFile, MediaOutput, Transcript
from .base import BaseStage, StageContext
from .download import legacy_media_key, needs_hub

if TYPE_CHECKING:
    from .options import JobOptions


class MediaStage(BaseStage[list[MediaFile], MediaOutput]):
    """backend 可由调用方传入复用；配置不一致时换成新模型，运行后保存在 self.backend。"""

    name: ClassVar[str] = "media"
    label: ClassVar[str] = "转写"
    # 来源与机位已经体现在输入的视频列表里，这里只需关心转写参数；out_dir 决定音频临时文件的位置。
    cache_options: ClassVar[tuple[str, ...] | None] = ("out_dir", "asr")
    needs_media: ClassVar[bool] = True

    def __init__(self, backend: WhisperBackend | None = None) -> None:
        self.backend = backend

    @classmethod
    def create(cls, **resources: Any) -> MediaStage:
        return cls(resources.get("backend"))

    def resources(self) -> dict[str, Any]:
        return {"backend": self.backend} if self.backend is not None else {}

    @classmethod
    def requires(cls, options: JobOptions, inputs: list[MediaFile] | None = None) -> list[str]:
        # 本地视频只存在于 Hub 所在电脑；下载的视频存放在 Hub，任何节点都能取回
        return ["asr", "hub"] if inputs and needs_hub(inputs) else ["asr"]

    @classmethod
    def summarize(cls, output: MediaOutput) -> str:
        segments = sum(len(item.segments) for item in output.transcripts)
        text = f"已转写 {len(output.transcripts)} 路，共 {segments} 段"
        skipped = len(output.files) - len(output.transcripts)
        return text + (f"，{skipped} 路音频过短已跳过" if skipped > 0 else "")

    @classmethod
    def legacy_cache_key(cls, options: dict[str, Any]) -> str | None:
        return legacy_media_key(options)

    @classmethod
    def model(cls, options: JobOptions) -> str:
        return f"faster-whisper {options.asr.model}"

    def run(self, ctx: StageContext, inputs: list[MediaFile]) -> MediaOutput:
        options = ctx.options
        output = MediaOutput(files=list(inputs))

        if self.backend is None or self.backend.cfg != options.asr:
            self.backend = WhisperBackend(options.asr)
        backend = self.backend
        total = len(output.files)
        for index, media in enumerate(output.files, 1):
            ctx.check()
            transcript = _transcribe_media(ctx, backend, media, index, total)
            if transcript is not None:
                output.transcripts.append(transcript)
        _remove_empty_audio_dir(options.out_dir / "audio", options.keep_audio)
        return output


def _transcribe_media(
    ctx: StageContext, backend: WhisperBackend, media: MediaFile, index: int, total: int
) -> Transcript | None:
    """抽音频并转写一路媒体；音频过短时返回 None。"""
    options = ctx.options
    progress = ctx.progress
    base = (index - 1) / total
    span = 1.0 / total
    progress("音频", 0.30 + base * 0.04, f"抽取音频：{media.path.name}", None)
    wav_path = options.out_dir / "audio" / f"{safe_name(media.path.stem)}.wav"
    wav: Path | None = None
    try:
        wav, duration = audio_mod.prepare(media.path, wav_path)
        if duration < 5:
            ctx.warn(f"{media.path.name} 音频过短（{duration:.1f}s），跳过")
            return None

        def on_backend(fraction: float, message: str, base: float = base, span: float = span) -> None:
            progress("转写", 0.34 + base * 0.22 + fraction * span * 0.22, message, fraction)

        backend.progress = on_backend
        backend.check_cancel = ctx.check
        try:
            segments = backend.transcribe(audio_mod.read_wav(wav))
        finally:
            backend.check_cancel = None
    finally:
        if wav is not None and not options.keep_audio:
            wav.unlink(missing_ok=True)
    stem = safe_name(media.path.stem)
    return Transcript(
        stem=stem,
        media=media,
        duration=duration,
        segments=segments,
        meta={
            "课程": str(media.meta.get("subject") or stem),
            "节次": str(media.meta.get("begin") or media.path.stem),
            "时长": hhmmss(duration),
            "机位": str(media.view or 1),
            "转写": f"faster-whisper {options.asr.model}（{options.asr.device}）",
        },
    )


def _remove_empty_audio_dir(audio_dir: Path, keep_audio: bool) -> None:
    """清掉转写后留下的空 audio 目录；目录非空（保留了 WAV）时 rmdir 会失败，忽略即可。"""
    if not keep_audio and audio_dir.is_dir():
        try:
            audio_dir.rmdir()
        except OSError:
            pass


def select_primary(transcripts: list[Transcript]) -> Transcript:
    """笔记主音轨：解析器标记的主音轨，其次机位 1，最后第一路有讲话的媒体。"""
    if not transcripts:
        raise RuntimeError("没有得到任何转写内容")
    audible = [item for item in transcripts if item.segments]
    if not audible:
        raise RuntimeError("没有识别到讲话内容，请检查音轨或转写参数")
    return next((item for item in audible if item.primary), None) or next(
        (item for item in audible if item.meta["机位"] == "1"), audible[0]
    )
