"""模型客户端：DeepSeek（OpenAI 兼容）与测试用协议。"""

from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from typing import Any, Protocol


class LLMError(RuntimeError):
    """模型服务不可用、超时或返回格式异常。"""


@dataclass
class LLMResponse:
    content: str
    model: str = "unknown"
    prompt_tokens: int = 0
    completion_tokens: int = 0
    latency_ms: int = 0
    raw_usage: dict[str, Any] = field(default_factory=dict)

    @property
    def total_tokens(self) -> int:
        if self.prompt_tokens or self.completion_tokens:
            return self.prompt_tokens + self.completion_tokens
        return int(self.raw_usage.get("total_tokens", 0) or 0)


class LLMClient(Protocol):
    def complete(
        self,
        messages: list[dict[str, str]],
        *,
        temperature: float = 0.7,
        max_tokens: int = 1200,
        json_mode: bool = True,
    ) -> LLMResponse: ...


class DeepSeekClient:
    """最小 DeepSeek Chat Completions 客户端，仅用标准库。"""

    def __init__(
        self,
        api_key: str,
        *,
        base_url: str = "https://api.deepseek.com",
        model: str = "deepseek-chat",
        timeout: float = 90.0,
    ) -> None:
        if not api_key:
            raise LLMError("DEEPSEEK_API_KEY 未设置")
        self._api_key = api_key
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.timeout = timeout

    @classmethod
    def from_env(cls) -> "DeepSeekClient":
        return cls(
            os.environ.get("DEEPSEEK_API_KEY", ""),
            base_url=os.environ.get("DEEPSEEK_BASE_URL") or "https://api.deepseek.com",
            model=os.environ.get("DEEPSEEK_MODEL") or "deepseek-chat",
            timeout=float(os.environ.get("DEEPSEEK_TIMEOUT_SECONDS") or "90"),
        )

    def complete(
        self,
        messages: list[dict[str, str]],
        *,
        temperature: float = 0.7,
        max_tokens: int = 1200,
        json_mode: bool = True,
    ) -> LLMResponse:
        payload: dict[str, Any] = {
            "model": self.model,
            "messages": messages,
            "temperature": temperature,
            "max_tokens": max_tokens,
            "stream": False,
        }
        if json_mode:
            payload["response_format"] = {"type": "json_object"}
        request = urllib.request.Request(
            f"{self.base_url}/chat/completions",
            data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            headers={
                "Authorization": f"Bearer {self._api_key}",
                "Content-Type": "application/json",
                "Accept": "application/json",
                "User-Agent": "surrender-to-ai-bot/0.1",
            },
            method="POST",
        )
        started = time.monotonic()
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                raw = response.read().decode("utf-8", errors="replace")
        except urllib.error.HTTPError as exc:
            detail = ""
            try:
                detail = exc.read().decode("utf-8", errors="replace")[:300]
            except Exception:  # pragma: no cover - defensive
                pass
            raise LLMError(f"DeepSeek API HTTP {exc.code}: {detail or exc.reason}") from exc
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise LLMError(f"DeepSeek API 网络错误：{exc}") from exc
        latency_ms = int((time.monotonic() - started) * 1000)
        try:
            data = json.loads(raw)
            content = data["choices"][0]["message"]["content"]
        except (json.JSONDecodeError, KeyError, IndexError, TypeError) as exc:
            raise LLMError("DeepSeek API 响应结构异常") from exc
        if not isinstance(content, str):
            raise LLMError("DeepSeek API 返回的 content 不是文本")
        usage = data.get("usage") if isinstance(data.get("usage"), dict) else {}
        return LLMResponse(
            content=content,
            model=str(data.get("model") or self.model),
            prompt_tokens=int(usage.get("prompt_tokens", 0) or 0),
            completion_tokens=int(usage.get("completion_tokens", 0) or 0),
            latency_ms=latency_ms,
            raw_usage=usage,
        )


def make_llm_from_env() -> LLMClient:
    """SURENDER_LLM_MODE=mock 时由调用方注入 Mock；这里只构造真实 DeepSeek 客户端。"""
    return DeepSeekClient.from_env()
