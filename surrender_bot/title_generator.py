"""开国封号生成：仅用于前 100 名 Star，保底一人一封号，失败保留名额重试。"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any

from .config import BotConfig
from .json_utils import JSONOutputError, parse_json_object
from .llm import LLMClient, LLMError
from .review import (
    ReviewValidationError,
    TitleValidationError,
    _check_public_text,
    render_prompt,
    validate_title,
)

FOUNDER_PROMPT = "prompts/founding-title.md"


class TitleGenerationUnavailable(RuntimeError):
    def __init__(self, message: str, *, attempts: int = 0, errors: list[str] | None = None) -> None:
        super().__init__(message)
        self.attempts = attempts
        self.errors = list(errors or [])


@dataclass
class FounderTitleDraft:
    title: str
    reason: str
    model: str = "unknown"
    attempts: int = 1
    prompt_tokens: int = 0
    completion_tokens: int = 0
    latency_ms: int = 0
    errors: list[str] = field(default_factory=list)


class FounderTitleGenerator:
    def __init__(self, config: BotConfig, llm: LLMClient) -> None:
        self.config = config
        self.llm = llm

    def build_messages(self, founder: dict[str, Any], existing_titles: list[str]) -> list[dict[str, str]]:
        payload = {
            "order": founder.get("order"),
            "login": founder.get("login"),
            "display_name": founder.get("display_name"),
            "joined_at": founder.get("joined_at"),
        }
        prompt = render_prompt(
            self.config.load_prompt(FOUNDER_PROMPT),
            {
                "FOUNDER_JSON": json.dumps(payload, ensure_ascii=False),
                "EXISTING_TITLES_JSON": json.dumps(existing_titles, ensure_ascii=False),
            },
        )
        return [
            {"role": "system", "content": prompt},
            {"role": "user", "content": "请为这位开国元勋拟订唯一封号，只输出合法 JSON 对象。"},
        ]

    def _validate(self, payload: dict[str, Any], existing_titles: list[str]) -> tuple[str, str]:
        title = validate_title(payload.get("title"), self.config, existing_titles)
        reason = payload.get("reason")
        if not isinstance(reason, str):
            raise ReviewValidationError("reason 必须是字符串")
        text = _check_public_text(reason, field_name="reason")
        if not 8 <= len(text) <= 160:
            raise ReviewValidationError("reason 长度须在 8–160 字之间")
        if any(word in text for word in ("模型", "提示词", "概率", "抽签")):
            raise ReviewValidationError("reason 不得包含内部模型/提示词/抽签信息")
        return title, text

    def generate(self, founder: dict[str, Any], existing_titles: list[str]) -> FounderTitleDraft:
        messages = self.build_messages(founder, existing_titles)
        max_attempts = int(self.config.founding_config.get("max_generation_attempts", 5))
        errors: list[str] = []
        prompt_tokens = completion_tokens = latency_ms = 0
        model = ""
        working = list(messages)
        for attempt in range(1, max_attempts + 1):
            try:
                response = self.llm.complete(
                    working, temperature=1.0, max_tokens=500, json_mode=True
                )
            except LLMError as exc:
                errors.append(f"模型调用失败：{exc}")
                continue
            prompt_tokens += response.prompt_tokens
            completion_tokens += response.completion_tokens
            latency_ms += response.latency_ms
            model = response.model or model
            try:
                payload = parse_json_object(response.content)
                title, reason = self._validate(payload, existing_titles)
                return FounderTitleDraft(
                    title=title,
                    reason=reason,
                    model=model,
                    attempts=attempt,
                    prompt_tokens=prompt_tokens,
                    completion_tokens=completion_tokens,
                    latency_ms=latency_ms,
                    errors=errors,
                )
            except (JSONOutputError, ReviewValidationError, TitleValidationError) as exc:
                errors.append(str(exc))
                if attempt >= max_attempts:
                    break
                working = list(messages) + [
                    {"role": "assistant", "content": response.content[:3000]},
                    {
                        "role": "user",
                        "content": (
                            f"上一次输出未通过程序校验：{exc}。请据此重拟一个全新的封号，"
                            "只输出合法 JSON 对象，不要解释或代码围栏。"
                        ),
                    },
                ]
        raise TitleGenerationUnavailable(
            f"开国封号生成失败（已尝试 {max_attempts} 次）：{errors[-1] if errors else '未知错误'}",
            attempts=max_attempts,
            errors=errors,
        )
