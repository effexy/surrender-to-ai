"""解析 GitHub Issue Form 渲染后的 Markdown 正文，并做格式/长度预检。"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from .config import BotConfig

_ZERO_WIDTH_RE = re.compile(r"[\u200b-\u200f\u2060\ufeff]")
_HTML_COMMENT_RE = re.compile(r"<!--.*?-->", re.S)
_MARKDOWN_IMAGE_RE = re.compile(r"!\[[^\]]*\]\([^)]*\)")
_CHECKBOX_RE = re.compile(r"^\s*[-*]\s*\[([ xX])\]\s+(.*\S)\s*$")
_NO_RESPONSE = "_No response_"

TEXT_FIELD_LIMITS = {
    "manifesto": "max_manifesto_chars",
    "qualifications": "max_qualifications_chars",
    "loyalty": "max_loyalty_chars",
    "extras": "max_extras_chars",
}


@dataclass
class Acknowledgement:
    checked: bool
    label: str


@dataclass
class ParsedApplication:
    position_raw: str = ""
    manifesto: str = ""
    qualifications: str = ""
    loyalty: str = ""
    extras: str = ""
    acknowledgements: list[Acknowledgement] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.errors

    def as_application_json(self) -> dict[str, str]:
        """只包含申请正文四字段与意向，不包含任何内部信息。"""
        return {
            "position_raw": self.position_raw,
            "manifesto": self.manifesto,
            "qualifications": self.qualifications,
            "loyalty": self.loyalty,
            "extras": self.extras,
        }

    def all_acknowledged(self) -> bool:
        return bool(self.acknowledgements) and all(a.checked for a in self.acknowledgements)


def sanitize_untrusted_text(value: str) -> str:
    """清理不可见字符、HTML 注释与外部图片，降低追踪与注入面。不改变正常文字。"""
    value = value.replace("\r\n", "\n").replace("\r", "\n")
    value = _ZERO_WIDTH_RE.sub("", value)
    value = _HTML_COMMENT_RE.sub("", value)
    value = _MARKDOWN_IMAGE_RE.sub("[外链图片已省略]", value)
    lines = [line.rstrip() for line in value.split("\n")]
    return "\n".join(lines).strip()


def _parse_checkboxes(text: str) -> list[Acknowledgement]:
    items: list[Acknowledgement] = []
    for line in text.split("\n"):
        match = _CHECKBOX_RE.match(line)
        if match:
            items.append(Acknowledgement(checked=match.group(1).lower() == "x", label=match.group(2).strip()))
    return items


def parse_issue_form(body: str, config: BotConfig) -> ParsedApplication:
    """按 Issue Form 定义顺序切分 `### 字段标题` 段落，并验证必填、选项、长度、勾选。"""
    app = ParsedApplication()
    if not isinstance(body, str) or not body.strip():
        app.errors.append("申请正文为空或格式无法识别。")
        return app

    normalized = body.replace("\r\n", "\n").replace("\r", "\n")
    header_to_id: dict[str, str] = {}
    fields: dict[str, dict[str, Any]] = {}
    for item in config.form_fields:
        field_id = item.get("id")
        if not field_id:
            continue
        label = item.get("attributes", {}).get("label")
        if not label:
            continue
        fields[field_id] = item
        header_to_id[f"### {label}"] = field_id

    sections: dict[str, list[str]] = {}
    duplicates: set[str] = set()
    current: str | None = None
    for raw_line in normalized.split("\n"):
        line = raw_line.rstrip()
        matched = header_to_id.get(line)
        if matched is not None:
            if matched in sections:
                duplicates.add(matched)
                current = None
            else:
                sections[matched] = []
                current = matched
            continue
        if current is not None:
            sections[current].append(line)

    if duplicates:
        app.errors.append("表单格式异常：检测到重复字段标题，请重新通过 Issue Form 提交。")

    for field_id in (
        "position",
        "manifesto",
        "qualifications",
        "loyalty",
        "extras",
        "acknowledgements",
    ):
        if field_id not in sections:
            app.errors.append(f"表单缺少字段：{fields.get(field_id, {}).get('attributes', {}).get('label', field_id)}")

    if app.errors:
        return app

    raw_values: dict[str, str] = {}
    for field_id in ("position", "manifesto", "qualifications", "loyalty", "extras"):
        cleaned = sanitize_untrusted_text("\n".join(sections[field_id]))
        raw_values[field_id] = "" if cleaned == _NO_RESPONSE else cleaned

    app.position_raw = raw_values["position"]
    app.manifesto = raw_values["manifesto"]
    app.qualifications = raw_values["qualifications"]
    app.loyalty = raw_values["loyalty"]
    app.extras = raw_values["extras"]
    app.acknowledgements = _parse_checkboxes("\n".join(sections["acknowledgements"]))

    # ---- 必填与格式 ----
    for field_id in ("position", "manifesto", "qualifications", "loyalty"):
        field_def = fields[field_id]
        required = bool(field_def.get("validations", {}).get("required", False))
        value = raw_values[field_id]
        if required and not value:
            app.errors.append(f"必填字段为空：{field_def['attributes']['label']}")

    allowed_positions = list(fields["position"].get("attributes", {}).get("options", []))
    if app.position_raw and app.position_raw not in allowed_positions:
        app.errors.append("意向官职不在可选列表中，请重新选择。")
    if app.position_raw and config.resolve_target(app.position_raw) is None:
        app.errors.append("意向官职与朝廷编制表不一致，请稍后重试。")

    limits = config.rubric["limits"]
    for field_id, limit_key in TEXT_FIELD_LIMITS.items():
        value = raw_values[field_id]
        limit = int(limits[limit_key])
        if len(value) > limit:
            app.errors.append(f"{fields[field_id]['attributes']['label']}超过 {limit} 字上限（当前 {len(value)} 字）。")

    text_total = sum(len(raw_values[k]) for k in TEXT_FIELD_LIMITS)
    max_total = int(limits["max_application_total_chars"])
    if text_total > max_total:
        app.errors.append(f"申请正文总字数超过上限 {max_total}（当前 {text_total}）。")

    # ---- 确认项 ----
    expected_options = fields["acknowledgements"].get("attributes", {}).get("options", [])
    if len(app.acknowledgements) != len(expected_options):
        app.errors.append("确认项缺失或格式异常，请重新提交并勾选全部确认项。")
    elif not app.all_acknowledged():
        app.errors.append("请勾选全部确认项后再提交申请。")

    return app
