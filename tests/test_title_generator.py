from __future__ import annotations

import pytest

from surrender_bot.config import BotConfig
from surrender_bot.llm import LLMError
from surrender_bot.mock_llm import MockLLM
from surrender_bot.title_generator import FounderTitleGenerator, TitleGenerationUnavailable


def founder(order: int = 7, login: str = "pixel-monk") -> dict:
    return {"order": order, "login": login, "display_name": None, "joined_at": "2026-12-21T01:00:00Z"}


def test_founder_title_duplicate_is_regenerated_with_feedback() -> None:
    config = BotConfig.load()
    llm = MockLLM(
        [
            {"title": "赛博摸鱼侯", "reason": "念其摸鱼有功，特封此侯。"},
            {"title": "开国从龙功臣·像素护法真人", "reason": "取其名中像素与护法之意，庄重里带一点赛博禅味。"},
        ]
    )
    generator = FounderTitleGenerator(config, llm)
    draft = generator.generate(founder(), existing_titles=["赛博摸鱼侯"])
    assert draft.title == "开国从龙功臣·像素护法真人"
    assert draft.attempts == 2
    assert llm.call_count == 2
    assert "已被占用" in llm.calls[1].messages[-1]["content"]
    prompt = llm.calls[0].messages[0]["content"]
    assert "{{" not in prompt
    assert "pixel-monk" in prompt and "赛博摸鱼侯" in prompt
    assert '"order": 7' in prompt


def test_founder_title_invalid_output_and_outage_leave_slot_unsealed() -> None:
    config = BotConfig.load()
    llm = MockLLM([{"title": "菜", "reason": "太短"}, LLMError("down"), LLMError("down"), LLMError("down"), LLMError("down")])
    generator = FounderTitleGenerator(config, llm)
    with pytest.raises(TitleGenerationUnavailable) as exc_info:
        generator.generate(founder(), existing_titles=[])
    assert exc_info.value.attempts == 5
    assert len(exc_info.value.errors) == 5
    assert any("长度必须在" in e for e in exc_info.value.errors)
    assert llm.call_count == 5
