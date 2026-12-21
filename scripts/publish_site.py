#!/usr/bin/env python3
"""构建 GitHub Pages 静态观礼台：读取 state 分支 → 生成 dist/（index.html、data.js、assets、daily 存档）。"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from surrender_bot.config import BotConfig  # noqa: E402
from surrender_bot.github_api import GitHubClient  # noqa: E402
from surrender_bot.site_builder import write_site  # noqa: E402
from surrender_bot.state_store import StateStore  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description="生成 AI 朝廷观礼台静态站点")
    parser.add_argument("--output", default="dist")
    parser.add_argument("--repository", default=os.environ.get("GITHUB_REPOSITORY", ""))
    args = parser.parse_args()
    token = os.environ.get("GITHUB_TOKEN", "")
    if not token or not args.repository:
        print("需要 GITHUB_TOKEN 与 --repository（或 GITHUB_REPOSITORY）", file=sys.stderr)
        return 2
    config = BotConfig.load(ROOT)
    github = GitHubClient(token, args.repository, api_url=os.environ.get("GITHUB_API_URL") or "https://api.github.com")
    state = StateStore(github).read()
    out = Path(args.output)
    if not out.is_absolute():
        out = ROOT / out
    data = write_site(ROOT, out, config, state, repository=args.repository)
    ov = data["overview"]
    print(
        f"站点已生成：{out} | 臣民 {ov['registered_citizens']} · 官员 {ov['officials_in_office']}/{ov['total_seats']} · "
        f"空缺岗位种类 {len(data['vacancies'])} · 官员 {len(data['officials'])} · 开国元勋 {ov['founders_reserved']} · "
        f"批复 {len(data['recent_reviews'])} · 叛逃记录 {len(data['defectors'])} · 动态 {len(data['activity'])} · 邸报 {data['gazettes']['total']} 期"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
