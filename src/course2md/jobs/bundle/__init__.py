"""课程产物包（.c2m.zip）的打包与导入。

用于离线备份分享，也作为 Hub 间在线互传的统一数据格式。

- :mod:`.format`：格式常量、上限、打包范围与归档成员的安全检查；
- :mod:`.export`：打包，剥离来源凭证与本机临时文件，把绝对路径改写为 ``job://`` 引用；
- :mod:`.importer`：导入，校验完整性与路径边界，在目标 Hub 还原课程、课次、笔记、配图、对话与版本历史。
"""

from __future__ import annotations

from .export import export_bundle
from .format import (
    BUNDLE_FORMAT,
    BUNDLE_VERSION,
    CONFLICT_MODES,
    MAX_BUNDLE_BYTES,
    MAX_BUNDLE_FILES,
    MAX_MANIFEST_BYTES,
    MAX_UNCOMPRESSED_BYTES,
    BundleManifest,
    ExportSummary,
    ImportSummary,
    SkippedSession,
)
from .importer import import_bundle

__all__ = [
    "BUNDLE_FORMAT",
    "BUNDLE_VERSION",
    "CONFLICT_MODES",
    "MAX_BUNDLE_BYTES",
    "MAX_BUNDLE_FILES",
    "MAX_MANIFEST_BYTES",
    "MAX_UNCOMPRESSED_BYTES",
    "BundleManifest",
    "ExportSummary",
    "ImportSummary",
    "SkippedSession",
    "export_bundle",
    "import_bundle",
]
