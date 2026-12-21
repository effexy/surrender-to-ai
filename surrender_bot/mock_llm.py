"""Mock LLM：不访问网络、不消耗额度，用于本地演示与确定性测试。"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any, Callable, Iterable

from .llm import LLMError, LLMResponse


@dataclass
class MockCall:
    messages: list[dict[str, str]]
    temperature: float
    max_tokens: int
    json_mode: bool


@dataclass
class MockLLM:
    script: list[Any] = field(default_factory=list)
    model: str = "mock-deepseek"
    calls: list[MockCall] = field(default_factory=list)

    def __init__(
        self,
        script: Iterable[Any] | None = None,
        *,
        model: str = "mock-deepseek",
    ) -> None:
        self.script = list(script or [])
        self.model = model
        self.calls = []

    def queue(self, *items: Any) -> "MockLLM":
        self.script.extend(items)
        return self

    def complete(
        self,
        messages: list[dict[str, str]],
        *,
        temperature: float = 0.7,
        max_tokens: int = 1200,
        json_mode: bool = True,
    ) -> LLMResponse:
        self.calls.append(
            MockCall(
                messages=[dict(m) for m in messages],
                temperature=temperature,
                max_tokens=max_tokens,
                json_mode=json_mode,
            )
        )
        if not self.script:
            raise LLMError("MockLLM 脚本已用尽（不会访问真实模型）")
        item = self.script.pop(0)
        if isinstance(item, BaseException):
            raise item
        if callable(item) and not isinstance(item, (dict, list, str)):
            item = item(messages)
        if isinstance(item, (dict, list)):
            content = json.dumps(item, ensure_ascii=False, indent=2)
        elif isinstance(item, str):
            content = item
        elif isinstance(item, LLMResponse):
            return item
        else:
            raise TypeError(f"不支持的 Mock 响应类型：{type(item)!r}")
        prompt_chars = sum(len(m.get("content", "")) for m in messages)
        return LLMResponse(
            content=content,
            model=self.model,
            prompt_tokens=prompt_chars // 2,
            completion_tokens=len(content) // 2,
            latency_ms=1,
            raw_usage={"mock": True},
        )

    @property
    def call_count(self) -> int:
        return len(self.calls)
