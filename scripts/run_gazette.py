#!/usr/bin/env python3
"""GitHub Actions 入口：生成并发布每日邸报（事实必发，AI 按语可选）。"""

from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import date
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from surrender_bot.config import BotConfig  # noqa: E402
from surrender_bot.gazette_service import GazetteService, GitHubDiscussionPublisher  # noqa: E402
from surrender_bot.github_api import GitHubClient  # noqa: E402
from surrender_bot.llm import DeepSeekClient, LLMError  # noqa: E402
from surrender_bot.mock_llm import MockLLM  # noqa: E402
from surrender_bot.state_store import StateStore  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description="发布每日邸报")
    parser.add_argument("--date", default=os.environ.get("GAZETTE_DATE", ""), help="可选：指定补发日期 YYYY-MM-DD")
    args = parser.parse_args()
    token = os.environ.get("GITHUB_TOKEN", "")
    repository = os.environ.get("GITHUB_REPOSITORY", "")
    if not token or not repository:
        print("缺少 GITHUB_TOKEN / GITHUB_REPOSITORY（应在 GitHub Actions 中运行）", file=sys.stderr)
        return 2
    mode = (os.environ.get("SURENDER_LLM_MODE") or "deepseek").strip().lower()
    llm: Any | None = None
    if mode == "mock":
        responses_path = os.environ.get("SURENDER_MOCK_RESPONSES", "")
        if responses_path:
            responses = json.loads(Path(responses_path).read_text(encoding="utf-8"))
            llm = MockLLM(responses if isinstance(responses, list) else [responses])
    else:
        try:
            llm = DeepSeekClient.from_env()
        except LLMError as exc:
            print(f"提示：{exc}；本次邸报将省略翰林院按语，只发事实版。", file=sys.stderr)
            llm = None
    config = BotConfig.load(ROOT)
    github = GitHubClient(token, repository, api_url=os.environ.get("GITHUB_API_URL") or "https://api.github.com")
    store = StateStore(github)
    publisher = GitHubDiscussionPublisher(github, config)
    service = GazetteService(config, store, llm, publisher=publisher)
    if args.date:
        outcomes = [service.publish_date(date.fromisoformat(args.date))]
    else:
        outcomes = service.run_scheduled()
    summary = [
        {
            "status": o.status,
            "date": o.date,
            "issue_no": o.issue_no,
            "title": o.title,
            "commentary_status": o.commentary_status,
            "discussion_url": o.discussion_url,
        }
        for o in outcomes
    ]
    print(json.dumps({"gazettes": summary}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
