#!/usr/bin/env python3
"""GitHub Actions 入口：处理 issues(opened/edited) 事件。

真实模式需要环境变量：GITHUB_TOKEN、GITHUB_REPOSITORY、GITHUB_EVENT_PATH、DEEPSEEK_API_KEY。
SURENDER_LLM_MODE=mock 时使用 SURENDER_MOCK_RESPONSES 指定的 JSON 数组（本地演练，不调用付费 API）。
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from surrender_bot.application_service import ApplicationService  # noqa: E402
from surrender_bot.config import BotConfig  # noqa: E402
from surrender_bot.github_api import GitHubClient  # noqa: E402
from surrender_bot.llm import DeepSeekClient, LLMError  # noqa: E402
from surrender_bot.mock_llm import MockLLM  # noqa: E402
from surrender_bot.state_store import StateStore  # noqa: E402


def main() -> int:
    token = os.environ.get("GITHUB_TOKEN", "")
    repository = os.environ.get("GITHUB_REPOSITORY", "")
    event_path = os.environ.get("GITHUB_EVENT_PATH", "")
    if not token or not repository or not event_path:
        print("缺少 GITHUB_TOKEN / GITHUB_REPOSITORY / GITHUB_EVENT_PATH（应在 GitHub Actions 中运行）", file=sys.stderr)
        return 2
    event = json.loads(Path(event_path).read_text(encoding="utf-8"))
    mode = (os.environ.get("SURENDER_LLM_MODE") or "deepseek").strip().lower()
    roll_source = None
    if mode == "mock":
        responses_path = os.environ.get("SURENDER_MOCK_RESPONSES", "")
        if not responses_path:
            print("mock 模式需要 SURENDER_MOCK_RESPONSES 指向 JSON 数组文件", file=sys.stderr)
            return 2
        responses = json.loads(Path(responses_path).read_text(encoding="utf-8"))
        llm = MockLLM(responses if isinstance(responses, list) else [responses])
        mock_roll = int(os.environ.get("SURENDER_MOCK_ROLL", "99"))
        roll_source = lambda _n: mock_roll  # noqa: E731
    else:
        try:
            llm = DeepSeekClient.from_env()
        except LLMError as exc:
            print(f"无法初始化 DeepSeek 客户端：{exc}。请在仓库 Actions Secrets 配置 DEEPSEEK_API_KEY。", file=sys.stderr)
            return 2
    config = BotConfig.load(ROOT)
    github = GitHubClient(token, repository, api_url=os.environ.get("GITHUB_API_URL") or "https://api.github.com")
    store = StateStore(github)
    service = ApplicationService(config, github, store, llm, roll_source=roll_source)
    outcome = service.handle_issue_event(event)
    summary = {"status": outcome.status, "issue_number": outcome.issue_number, "detail": outcome.detail}
    if outcome.result is not None:
        summary.update(
            {
                "outcome": outcome.result.outcome,
                "label": outcome.result.label,
                "total": outcome.result.total,
                "honorary": outcome.result.honorary.status,
                "model": outcome.result.raw.model,
            }
        )
    print(json.dumps(summary, ensure_ascii=False))
    # 非预期错误让工作流标红；AI 暂不可用返回 1 以便人工/后续重跑重试。
    return 1 if outcome.status == "ai_unavailable" else 0


if __name__ == "__main__":
    raise SystemExit(main())
