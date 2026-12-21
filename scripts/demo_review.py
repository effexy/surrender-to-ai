#!/usr/bin/env python3
"""本地 Mock 演示：不联网、不调用 DeepSeek，完整跑通审核流水线并打印 Issue 批复。

用法：
    .venv/bin/python scripts/demo_review.py
    .venv/bin/python scripts/demo_review.py --output examples/demo_output.md
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from surrender_bot.config import BotConfig  # noqa: E402
from surrender_bot.issue_form import parse_issue_form  # noqa: E402
from surrender_bot.mock_llm import MockLLM  # noqa: E402
from surrender_bot.review import Applicant, ReviewEngine  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description="Mock 演示审核流水线")
    parser.add_argument("--issue", default="examples/demo_issue_body.md", help="GitHub Issue Form 渲染后的正文")
    parser.add_argument(
        "--mock-response",
        default="examples/mock_responses/reviewer_approve_revenue.json",
        help="MockLLM 的预设评审 JSON（仅演示用，不是真实 DeepSeek 输出）",
    )
    parser.add_argument("--output", default=None, help="将 Issue 批复 Markdown 写入此文件")
    args = parser.parse_args()

    config = BotConfig.load(ROOT)
    body = (ROOT / args.issue).read_text(encoding="utf-8")
    application = parse_issue_form(body, config, title="[求官] 臣自荐为户部尚书")
    if not application.ok:
        print("表单预检失败：", "；".join(application.errors), file=sys.stderr)
        return 2

    applicant = Applicant(
        login="StarGazer",
        user_id=10001,
        display_name="观星客",
        account_age_days=365,
        account_type="User",
        is_starred=True,
    )
    mock_response = json.loads((ROOT / args.mock_response).read_text(encoding="utf-8"))
    llm = MockLLM([mock_response])
    engine = ReviewEngine(config, llm, roll_source=lambda n: 3)
    snapshot = config.vacancy_snapshot(generated_at="2026-12-21T03:00:00Z")
    result = engine.review(application, applicant, snapshot, existing_titles=[])

    print("=" * 72)
    print("MOCK 演示：以下批复由 MockLLM 按预设 JSON 返回，用于验证审核/决策/渲染流水线。")
    print("它【不是】DeepSeek 实时生成的输出；真实输出将在配置 API Key 后由同一代码路径产生。")
    print("=" * 72)
    print(f"申请：{applicant.login} → {application.position_raw}")
    print(f"流水线结果：outcome={result.outcome} label={result.label} score={result.total}/100 attempts={result.raw.attempts}")
    print("-" * 72)
    print(result.comment_body)
    if args.output:
        out = ROOT / args.output
        out.parent.mkdir(parents=True, exist_ok=True)
        banner = (
            "<!-- MOCK DEMO OUTPUT：由 MockLLM 预设响应生成，用于验证流水线；非 DeepSeek 实时输出。 -->\n\n"
        )
        out.write_text(banner + result.comment_body + "\n", encoding="utf-8")
        print(f"\n[written] {out}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
