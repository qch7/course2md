"""开关类环境变量的统一解析。

配置校验（``config.schema.validate_value``）接受 ``on/off``、大小写不限，读取处也必须按同一套规则，
否则 ``COURSE2MD_DETAIL=off`` 能通过校验却关不掉开关。放在基础层，``resolvers`` 等低层模块也能用。
"""

from __future__ import annotations

import os

TRUE_WORDS = ("1", "true", "yes", "on")
FALSE_WORDS = ("0", "false", "no", "off", "")


def parse_flag(raw: str | None, default: bool) -> bool:
    """开关文本 → 布尔值；未设置或无法识别时取默认值（无法识别的值由配置校验另行提示）。"""
    text = (raw or "").strip().lower()
    if not text:
        return default
    if text in TRUE_WORDS:
        return True
    if text in FALSE_WORDS:
        return False
    return default


def env_flag(name: str, default: bool) -> bool:
    return parse_flag(os.environ.get(name), default)


__all__ = ["FALSE_WORDS", "TRUE_WORDS", "env_flag", "parse_flag"]
