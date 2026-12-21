"""模型 JSON 输出的严格解析工具。"""

from __future__ import annotations

import json
import re
from typing import Any


class JSONOutputError(ValueError):
    """模型没有返回合法的 JSON 对象。"""


_FENCED_RE = re.compile(r"^```(?:json)?\s*\n(.*?)\n```\s*$", re.S | re.I)


def _reject_constant(value: str) -> Any:
    raise ValueError(f"不允许的 JSON 常量：{value}")


def parse_json_object(raw: str) -> dict[str, Any]:
    if not isinstance(raw, str):
        raise JSONOutputError("模型输出不是文本")
    text = raw.strip()
    if not text:
        raise JSONOutputError("模型输出为空")
    # 容忍模型多包了一层代码围栏，但不容忍前后夹带解释文字。
    fenced = _FENCED_RE.match(text)
    if fenced:
        text = fenced.group(1).strip()
    try:
        value = json.loads(text, parse_constant=_reject_constant)
    except (json.JSONDecodeError, ValueError) as exc:
        raise JSONOutputError(f"JSON 解析失败：{exc}") from exc
    if not isinstance(value, dict):
        raise JSONOutputError("模型输出顶层必须是 JSON 对象")
    return value

