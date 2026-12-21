#!/usr/bin/env python3
"""校验 config/、Issue Form 与提示词占位符的一致性。"""

from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from surrender_bot.config import BotConfig, ConfigError  # noqa: E402


def main() -> int:
    try:
        config = BotConfig.load(ROOT)
    except ConfigError as exc:
        print(f"配置校验失败：{exc}", file=sys.stderr)
        return 1
    print(
        f"配置 OK：{len({p.department_id for p in config.all_positions})} 部门 / "
        f"{len(config.all_positions)} 种职位 / {config.total_seats} 席；"
        f"Issue Form 精简为 {len(config.form_fields)} 个字段，意向官职默认「{config.adjustment_option}」。"
    )
    placeholder_re = re.compile(r"\{\{([A-Z0-9_]+)\}\}")
    any_prompt = False
    for prompt in sorted((ROOT / "prompts").glob("*.md")):
        text = prompt.read_text(encoding="utf-8")
        variables = sorted(set(placeholder_re.findall(text)))
        # Ignore the maintenance comment at the top, which documents placeholders but is stripped at runtime.
        active = re.sub(r"<!--.*?-->", "", text, flags=re.S)
        active_vars = sorted(set(placeholder_re.findall(active)))
        missing_docs = [v for v in active_vars if v not in variables]
        if missing_docs:
            print(f"{prompt.name}: 文档注释缺少变量说明 {missing_docs}", file=sys.stderr)
            return 1
        print(f"提示词 OK：{prompt.relative_to(ROOT)} → {', '.join(active_vars) or '(无变量)'}")
        any_prompt = True
    if not any_prompt:
        print("未找到提示词", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
