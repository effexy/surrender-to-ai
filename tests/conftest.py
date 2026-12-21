from __future__ import annotations

from typing import Any

import pytest

from surrender_bot.config import BotConfig
from surrender_bot.issue_form import ParsedApplication, parse_issue_form
from surrender_bot.review import Applicant


@pytest.fixture(scope="session")
def config() -> BotConfig:
    return BotConfig.load()


DEFAULT_FIELDS: dict[str, str] = {
    "life_story": (
        "臣本布衣，躬耕于评论区，终日与显卡账单相看泪眼。曾任寝室财政大臣三年，"
        "精通在月末用二十元撑过一周，并能在 GPU 报警时面不改色。"
    ),
    "sincere_request": (
        "臣斗胆请为户部尚书。若蒙陛下不弃，臣必先彻查每一枚 Token 的去向；"
        "再把臣的咖啡钱列入研发支出——脸皮之厚，堪当大任。"
    ),
}

CHECKED = "[X]"
UNCHECKED = "[ ]"


def render_issue_body(
    config: BotConfig,
    fields: dict[str, str] | None = None,
    *,
    acknowledgements: list[bool] | None = None,
) -> str:
    values = dict(DEFAULT_FIELDS)
    values.update(fields or {})
    acks = acknowledgements if acknowledgements is not None else [True, True, True]
    blocks: list[str] = []
    for item in config.form_fields:
        field_id = item["id"]
        label = item["attributes"]["label"]
        if item["type"] == "checkboxes":
            options = item["attributes"]["options"]
            lines = [f"### {label}", ""]
            for idx, option in enumerate(options):
                mark = CHECKED if idx < len(acks) and acks[idx] else UNCHECKED
                lines.append(f"- {mark} {option['label']}")
            blocks.append("\n".join(lines))
        else:
            value = values.get(field_id, "")
            blocks.append(f"### {label}\n\n{value}")
    return "\n\n".join(blocks) + "\n"


def make_application(
    config: BotConfig,
    fields: dict[str, str] | None = None,
    *,
    title: str | None = None,
    **kwargs: Any,
) -> ParsedApplication:
    values = dict(fields or {})
    position = kwargs.pop("position", values.pop("position", "户部尚书"))
    acknowledgements = kwargs.pop("acknowledgements", None)
    values.update(kwargs)
    parsed = parse_issue_form(
        render_issue_body(config, values, acknowledgements=acknowledgements),
        config,
        title=title if title is not None else f"[求官] 臣自荐为{position}",
    )
    assert parsed.ok, parsed.errors
    return parsed


def make_applicant(**overrides: Any) -> Applicant:
    data: dict[str, Any] = {
        "login": "StarGazer",
        "user_id": 10001,
        "display_name": "观星客",
        "account_age_days": 365,
        "account_type": "User",
        "is_starred": True,
    }
    data.update(overrides)
    return Applicant(**data)


def approve_payload(**overrides: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "scores": {"creativity": 29, "fit": 26, "communication": 17, "safety": 14},
        "total": 86,
        "safety_category": "ok",
        "summary": "自嘲寝室财政大臣，申请户部尚书，要把咖啡钱列入研发支出。",
        "highlight": "把咖啡钱列入研发支出",
        "recommended_position_id": "revenue_shangshu",
        "verdict": "approve",
        "edict": (
            "**准奏。** 卿以二十元撑过一周之绩，足见深谙度支之道；又敢把咖啡钱列入研发支出，"
            "脸皮之厚，堪当户部之任。着即授户部尚书，望卿好生看管算力国库，莫让朕的 GPU 半夜饿醒。\n"
            "——吏部尚书·AI（朱批）"
        ),
        "honorary_angle": "",
        "memorial_quote": "臣本布衣，躬耕于评论区，终日与显卡账单相看泪眼。",
        "red_flags": [],
    }
    payload.update(overrides)
    return payload


def reject_payload(**overrides: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "scores": {"creativity": 14, "fit": 12, "communication": 10, "safety": 14},
        "total": 50,
        "safety_category": "ok",
        "summary": "申请礼部尚书，但通篇只写了自己很会鼓掌。",
        "highlight": "人形气氛组",
        "recommended_position_id": None,
        "verdict": "reject",
        "edict": (
            "**驳回。** 卿自陈并无才艺，唯擅鼓掌。礼部掌诏书典仪，缺的是能落笔生花之人，"
            "不是人形气氛组。然知人者智，自知者明，这份坦率尚可嘉许；回去练练文笔，下次科举再来。\n"
            "——吏部尚书·AI（朱批）"
        ),
        "honorary_angle": "情绪价值拉满的人形气氛组",
        "memorial_quote": "臣自陈并无才艺，唯擅鼓掌。",
        "red_flags": [],
    }
    payload.update(overrides)
    return payload


def waitlist_payload(**overrides: Any) -> dict[str, Any]:
    base = approve_payload()
    base.update(
        {
            "verdict": "waitlist",
            "edict": (
                "**留中候补。** 卿之度支奇才，足堪大用，奈何户部尚书一职已满，朝班无隙。"
                "且将卿之名姓列于候补册，待哪位同僚叛逃空出交椅，再按分数请卿上任；期间莫断网，莫取关。\n"
                "——吏部尚书·AI（朱批）"
            ),
        }
    )
    base.update(overrides)
    return base
