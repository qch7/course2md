"""笔记文件的命名与路径推导。

课次目录顶层只放两份笔记，配图、ZIP 与整理工作区收在 ``notes/`` 下::

    <课次目录>/编译原理_2026-11-09_详细笔记.md
    <课次目录>/编译原理_2026-11-09_缩略笔记.md
    <课次目录>/notes/assets/…          配图
    <课次目录>/notes/编译原理_2026-11-09_笔记.zip

写入、导出同步、存储统计和已有结果检测都从这里取名字与路径，规则不散落在各处。
前端 ``web/src/utils/noteFiles.ts`` 里有同样的后缀判断，改名时一并改。
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from .text import safe_name

DETAILED_SUFFIX = "_详细笔记.md"
BRIEF_SUFFIX = "_缩略笔记.md"
SUPPORT_DIR = "notes"  # 配图、ZIP 与整理工作区（agent-workspace）所在目录
ASSETS_DIR = "assets"


@dataclass(frozen=True)
class NotePaths:
    """一组笔记涉及的全部路径。"""

    detailed: Path
    brief: Path
    assets: Path  # 配图目录
    bundle: Path  # 两版笔记与配图的 ZIP
    lock: Path


def _identity(course: str, session_date: str) -> list[str]:
    return [part.strip() for part in (course, session_date) if part and part.strip()]


def note_base(course: str, session_date: str, fallback: str) -> str:
    """笔记名的主体：``课程名_日期``，缺哪项就省哪项，都没有时用 fallback（通常是主音轨文件名）。

    不取主音轨名是因为它带机位（如“教室全景”），多机位时也只有一份笔记。
    """
    parts = _identity(course, session_date)
    return safe_name("_".join(parts) if parts else fallback)


def note_title(course: str, session_date: str, fallback: str) -> str:
    """笔记一级标题与提示词里的课程名：``课程名 日期``。

    与 :func:`note_base` 同一套取舍，只是不必避开文件名里的非法字符，用空格隔开更好读。
    """
    return " ".join(_identity(course, session_date)) or fallback


def note_paths(detailed: Path) -> NotePaths:
    """由详细版路径推出其余路径。追问改写笔记时只拿得到详细版路径，所以必须能反推。

    ``refine -o`` 可以指定别的文件名：不以 ``_详细笔记.md`` 结尾时，取去掉 ``.md`` 的部分作主体。
    """
    name = detailed.name
    base = name.removesuffix(DETAILED_SUFFIX) if name.endswith(DETAILED_SUFFIX) else name.removesuffix(".md")
    support = detailed.parent / SUPPORT_DIR
    return NotePaths(
        detailed=detailed,
        brief=detailed.with_name(f"{base}{BRIEF_SUFFIX}"),
        assets=support / ASSETS_DIR,
        bundle=support / f"{base}_笔记.zip",
        lock=support / f"{base}.lock",
    )


def new_note_paths(out_dir: Path, base: str) -> NotePaths:
    """课次目录 out_dir 下一组新笔记的路径。"""
    return note_paths(out_dir / f"{base}{DETAILED_SUFFIX}")


def is_note_file(name: str) -> bool:
    """文件名是不是两版笔记之一。转写稿的 ``.md`` 不算。"""
    return name.endswith((DETAILED_SUFFIX, BRIEF_SUFFIX))
