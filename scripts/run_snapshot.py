#!/usr/bin/env python3
"""GitHub Actions 入口：定时 Star 快照、臣民状态机、开国封号与候补递补。"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from surrender_bot.config import BotConfig  # noqa: E402
from surrender_bot.github_api import GitHubClient  # noqa: E402
from surrender_bot.llm import DeepSeekClient, LLMError, LLMResponse  # noqa: E402
from surrender_bot.mock_llm import MockLLM  # noqa: E402
from surrender_bot.snapshot_service import StarSnapshotService  # noqa: E402
from surrender_bot.state_store import StateStore  # noqa: E402


class KeylessLLM:
    """快照在缺少 API Key 时仍可运行：不生成封号，保留 pending 名额。"""

    def complete(self, *args: Any, **kwargs: Any) -> LLMResponse:
        raise LLMError("未配置 DEEPSEEK_API_KEY，跳过封号生成并保留 pending")


def main() -> int:
    token = os.environ.get("GITHUB_TOKEN", "")
    repository = os.environ.get("GITHUB_REPOSITORY", "")
    if not token or not repository:
        print("缺少 GITHUB_TOKEN / GITHUB_REPOSITORY（应在 GitHub Actions 中运行）", file=sys.stderr)
        return 2
    mode = (os.environ.get("SURENDER_LLM_MODE") or "deepseek").strip().lower()
    if mode == "mock":
        responses_path = os.environ.get("SURENDER_MOCK_RESPONSES", "")
        if not responses_path:
            print("mock 模式需要 SURENDER_MOCK_RESPONSES 指向 JSON 数组文件", file=sys.stderr)
            return 2
        responses = json.loads(Path(responses_path).read_text(encoding="utf-8"))
        llm: Any = MockLLM(responses if isinstance(responses, list) else [responses])
    else:
        try:
            llm = DeepSeekClient.from_env()
        except LLMError as exc:
            print(f"提示：{exc}；本次快照只登记臣民，不生成封号。", file=sys.stderr)
            llm = KeylessLLM()
    config = BotConfig.load(ROOT)
    github = GitHubClient(token, repository, api_url=os.environ.get("GITHUB_API_URL") or "https://api.github.com")
    store = StateStore(github)
    outcome = StarSnapshotService(config, github, store, llm).run()
    plan = outcome.plan
    summary: dict[str, Any] = {
        "status": outcome.status,
        "snapshot_count": plan.snapshot_count,
        "new_citizens": len(plan.new_citizens),
        "returned": len(plan.returned),
        "defected": len(plan.defected),
        "vanished": len(plan.vanished),
        "pending_confirmation": len(plan.pending_confirmation),
        "dismissed_officials": len(plan.dismissed_officials),
        "waitlist_removed": len(plan.waitlist_removed),
        "successors": [s["login"] + " -> " + s["title"] for s in plan.successors],
        "titles_granted": [f"No.{t['order']:03d} {t['login']} -> {t['title']}" for t in outcome.titles_granted],
        "title_failures": len(outcome.title_failures),
        "notifications_sent": outcome.notifications_sent,
        "notifications_failed": len(outcome.notifications_failed),
    }
    print(json.dumps(summary, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
