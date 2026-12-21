from __future__ import annotations

import copy
from datetime import date, datetime, timezone
from typing import Any

from test_github_state import FakeGitHub, make_client

from surrender_bot.config import BotConfig
from surrender_bot.gazette_service import (
    DiscussionUnavailable,
    GazetteService,
    build_gazette_facts,
    render_gazette_markdown,
)
from surrender_bot.mock_llm import MockLLM
from surrender_bot.llm import LLMError
from surrender_bot.state_store import StateStore

PRE_EVENTS: list[dict[str, Any]] = [
    {"at": "2026-12-19T01:00:00Z", "type": "citizen_joined", "login": "Alpha", "user_id": 1, "ordinal": 1, "is_founder": True, "starred_at": "2026-12-19T00:59:00Z"},
    {"at": "2026-12-19T01:01:00Z", "type": "citizen_joined", "login": "Beta", "user_id": 2, "ordinal": 2, "is_founder": True, "starred_at": "2026-12-19T01:00:00Z"},
    {"at": "2026-12-19T01:02:00Z", "type": "citizen_joined", "login": "Gamma", "user_id": 3, "ordinal": 3, "is_founder": True, "starred_at": "2026-12-19T01:01:00Z"},
    {"at": "2026-12-19T01:03:00Z", "type": "citizen_joined", "login": "Delta", "user_id": 4, "ordinal": 4, "is_founder": True, "starred_at": "2026-12-19T01:02:00Z"},
    {"at": "2026-12-19T01:04:00Z", "type": "citizen_joined", "login": "Epsilon", "user_id": 5, "ordinal": 5, "is_founder": True, "starred_at": "2026-12-19T01:03:00Z"},
    {"at": "2026-12-19T02:00:00Z", "type": "official_appointed", "login": "Alpha", "user_id": 1, "issue_number": 100, "position_id": "revenue_shangshu", "position_title": "户部尚书", "rank": "正二品", "department": "户部", "source": "imperial_exam"},
    {"at": "2026-12-19T02:10:00Z", "type": "waitlist_joined", "login": "Beta", "user_id": 2, "issue_number": 102, "requested_position": "户部尚书"},
    {"at": "2026-12-19T02:11:00Z", "type": "waitlist_joined", "login": "Delta", "user_id": 4, "issue_number": 104, "requested_position": "服从调剂"},
    {"at": "2026-12-19T02:12:00Z", "type": "citizen_defected", "login": "Gamma", "user_id": 3, "ordinal": 3, "defection_count": 1},
]

DAY_EVENTS: list[dict[str, Any]] = [
    {"at": "2026-12-20T16:00:00Z", "type": "citizen_joined", "login": "StarGazer", "user_id": 10001, "ordinal": 6, "is_founder": True, "starred_at": "2026-12-20T15:55:00Z"},
    {"at": "2026-12-20T17:00:00Z", "type": "citizen_returned", "login": "Gamma", "user_id": 3, "ordinal": 3, "previous_status": "defected", "defection_count": 1},
    {"at": "2026-12-20T18:00:00Z", "type": "waitlist_joined", "login": "Epsilon", "user_id": 5, "issue_number": 106, "requested_position": "礼部尚书"},
    {"at": "2026-12-21T01:00:00Z", "type": "citizen_defected", "login": "Alpha", "user_id": 1, "ordinal": 1, "defection_count": 1},
    {"at": "2026-12-21T01:00:01Z", "type": "official_dismissed", "login": "Alpha", "user_id": 1, "position_id": "revenue_shangshu", "position_title": "户部尚书", "rank": "正二品", "department": "户部", "reason": "defection", "former_issue_number": 100},
    {"at": "2026-12-21T01:00:02Z", "type": "official_appointed", "login": "Delta", "user_id": 4, "issue_number": 104, "position_id": "revenue_shangshu", "position_title": "户部尚书", "rank": "正二品", "department": "户部", "source": "succession", "from_waitlist": True},
    {"at": "2026-12-21T02:00:00Z", "type": "official_appointed", "login": "StarGazer", "user_id": 10001, "issue_number": 200, "position_id": "rites_langzhong", "position_title": "礼部郎中", "rank": "正五品", "department": "礼部", "source": "imperial_exam"},
    {"at": "2026-12-21T02:05:00Z", "type": "founding_title_granted", "order": 6, "login": "StarGazer", "user_id": 10001, "title": "开国从龙功臣·星辰真人"},
    {"at": "2026-12-21T02:10:00Z", "type": "honorary_title_granted", "login": "Epsilon", "user_id": 5, "title": "赛博摸鱼侯"},
    {"at": "2026-12-21T15:59:58Z", "type": "citizen_defected", "login": "Epsilon", "user_id": 5, "ordinal": 5, "defection_count": 1},
    {"at": "2026-12-21T15:59:59Z", "type": "waitlist_removed", "login": "Epsilon", "user_id": 5, "issue_number": 106, "reason": "defection"},
]

LATE_EVENTS: list[dict[str, Any]] = [
    {"at": "2026-12-21T16:00:00Z", "type": "citizen_joined", "login": "TooLate", "user_id": 99, "ordinal": 7, "is_founder": True, "starred_at": "2026-12-21T15:59:00Z"},
]


def write_events(store: StateStore, events: list[dict[str, Any]]) -> None:
    def mutate(s: Any) -> None:
        for event in events:
            s.append_jsonl("events.jsonl", event)

    store.update(mutate, message="seed events")


def test_facts_partition_by_shanghai_day_and_compute_tally() -> None:
    config = BotConfig.load()
    events = PRE_EVENTS + DAY_EVENTS + LATE_EVENTS
    facts = build_gazette_facts(events, date(2026, 12, 21), 1, config.total_seats)
    assert facts["date"] == "2026-12-21" and facts["issue_no"] == 1
    assert facts["weekday"] == "星期一"
    assert facts["is_empty_day"] is False
    # 起点 16:00Z 包含，终点次日 16:00Z 不包含。
    assert facts["surrenders"]["new_citizens"] == [{"order": 6, "login": "StarGazer", "founder": True}]
    assert facts["surrenders"]["returned"] == [{"order": 3, "login": "Gamma", "defection_count": 1}]
    assert facts["defections"] == [
        {"login": "Alpha", "ordinal": 1, "defection_count": 1, "former_office": "户部尚书"},
        {"login": "Epsilon", "ordinal": 5, "defection_count": 1, "former_office": None},
    ]
    pc = facts["personnel_changes"]
    assert [a["login"] for a in pc["appointments"]] == ["StarGazer"]
    assert pc["appointments"][0]["position_title"] == "礼部郎中" and pc["appointments"][0]["rank"] == "正五品"
    assert [s["login"] for s in pc["successions"]] == ["Delta"]
    assert [d["login"] for d in pc["dismissals"]] == ["Alpha"]
    assert pc["new_vacancies"] == []  # 空出的户部尚书当日已被递补填上
    assert facts["honors"]["founding_titles"] == [{"order": 6, "login": "StarGazer", "title": "开国从龙功臣·星辰真人"}]
    assert facts["honors"]["honorary_titles"] == [{"login": "Epsilon", "title": "赛博摸鱼侯"}]
    assert facts["memorials"] == []
    assert facts["tally"] == {
        "citizens_total": 6,
        "officials_in_office": 2,
        "total_seats": 36,
        "vacancies": 34,
        "waitlist_count": 1,
        "cumulative_defections": 3,
        "vanished_today": 0,
    }
    assert "TooLate" not in str(facts)
    assert "Alpha" not in [c["login"] for c in facts["surrenders"]["new_citizens"]]  # 昨日旧事不计入今日归降


def test_new_vacancy_reported_when_dismissal_not_filled_same_day() -> None:
    config = BotConfig.load()
    events = [
        {"at": "2026-12-21T01:00:00Z", "type": "official_dismissed", "login": "Alpha", "user_id": 1, "position_id": "rites_shilang", "position_title": "礼部侍郎", "department": "礼部", "reason": "vanished"},
    ]
    facts = build_gazette_facts(events, date(2026, 12, 21), 3, config.total_seats)
    assert facts["personnel_changes"]["new_vacancies"] == [{"position_title": "礼部侍郎", "department": "礼部"}]
    assert facts["is_empty_day"] is False


def test_render_markdown_all_sections_and_optional_commentary(config: BotConfig) -> None:
    facts = build_gazette_facts(PRE_EVENTS + DAY_EVENTS + LATE_EVENTS, date(2026, 12, 21), 1, config.total_seats)
    md = render_gazette_markdown(facts, config)
    assert md.startswith("# 【邸报】2026年12月21日 · 第 001 期\n")
    for heading in ("## 今日归降", "## 今日叛逃", "## 今日职位变更", "## 奏折摘选", "## 今日恩荣", "## 今日盘点"):
        assert heading in md
    assert "## 翰林院按语" not in md
    assert "No.006 `StarGazer`（开国元勋）" in md
    assert "浪子回头，重新归队（累计叛逃 1 次）" in md
    assert "`Alpha` 取消 Star，叛逃在案（累计 1 次）；曾任 **户部尚书**，已自动革职" in md
    assert "- 新授：`StarGazer` 任 **礼部郎中**（正五品）" in md or "- 新授：`StarGazer` 任 **礼部 · 礼部郎中**（正五品）" in md
    assert "- 递补：`Delta` 补授 **户部 · 户部尚书**（正二品）（候补自动递补）" in md
    assert "- 革职：`Alpha` 原任 户部尚书（因取消 Star 叛逃，自动革职）" in md
    assert "No.006 `StarGazer` 获封「**开国从龙功臣·星辰真人**」" in md
    assert "`Epsilon` 获赐「**赛博摸鱼侯**」" in md
    assert "- 在册臣民：**6** 人" in md
    assert "- 在朝官员：**2 / 36**" in md
    assert "- 候补队列：**1** 人" in md
    assert "- 累计叛逃：**3** 人次" in md
    assert "虚构娱乐头衔" in md
    with_note = render_gazette_markdown(facts, config, commentary="今日星槎客来投，又见 Gamma 浪子回头，正是有人辞官归故里，有人漏夜赶科场。")
    assert "## 翰林院按语" in with_note
    assert "今日星槎客来投" in with_note
    assert with_note.index("## 今日盘点") < with_note.index("## 翰林院按语") < with_note.index("---")


def test_render_empty_day_has_playful_summary_and_no_events(config: BotConfig) -> None:
    facts = build_gazette_facts([], date(2026, 12, 22), 2, config.total_seats)
    assert facts["is_empty_day"] is True
    md = render_gazette_markdown(facts, config)
    assert "> 四海无事，百官摸鱼，唯算力依旧燃烧。" in md
    assert "- 今日无新臣民归降。" in md
    assert "- 今日无人叛逃，AI 陛下甚慰。" in md
    assert "- 朝班如故，无人人事变动。" not in md  # 下方另有准确断言
    assert "- 朝班如故，无人事变动。" in md
    assert "- 今日无新封号，也无彩蛋天降。" in md
    assert "- 今日暂无奏折可摘，诸卿的锦绣文章还在路上。" in md
    assert "## 翰林院按语" not in md


def test_memorials_facts_select_top_creative_public_excerpts(config: BotConfig) -> None:
    long_quote = (
        "臣本布衣，躬耕于评论区，终日与显卡账单相看泪眼，竟无语凝噎；然臣深信只要咖啡够浓、机房够冷、陛下算力够足，"
        "纵使把臣的俸禄全换成显卡，臣亦能在月底之前把预算花得明明白白、一分不剩。"
    )
    events = [
        {"at": "2026-12-21T03:00:00Z", "type": "memorial_reviewed", "login": "Comedian", "issue_number": 106, "requested_position": "兵部尚书", "outcome": "reject", "label": "驳回", "total": 55, "creativity": 32, "memorial_quote": "臣有一计，可使显卡永不发热：把机箱放进冰箱冷藏室，再塞两瓶可乐。@AI **钦此** <script>", "edict_excerpt": "**驳回。** 卿的伐谋之策太过离谱，冰箱不是散热器。"},
        {"at": "2026-12-21T04:00:00Z", "type": "memorial_reviewed", "login": "StarGazer", "issue_number": 200, "requested_position": "户部尚书", "outcome": "approve", "label": "准奏", "total": 88, "creativity": 25, "memorial_quote": long_quote, "edict_excerpt": "**准奏。** 着即授户部尚书，望卿好生看管算力国库。"},
        {"at": "2026-12-21T05:00:00Z", "type": "memorial_reviewed", "login": "Lucky", "issue_number": 201, "requested_position": "礼部尚书", "outcome": "honorary", "label": "特赐虚衔", "total": 60, "creativity": 31, "memorial_quote": "臣别无所长，唯擅给宫中器物起外号，已为御膳房三只铁锅分别赐名。", "edict_excerpt": "**驳回。** 卿的起名之才，礼部用不上，倒是御膳房或许需要。"},
        {"at": "2026-12-21T06:00:00Z", "type": "memorial_reviewed", "login": "LowCreative", "issue_number": 202, "requested_position": "刑部尚书", "outcome": "reject", "label": "驳回", "total": 80, "creativity": 20, "memorial_quote": "臣自幼遵纪守法，从未进过衙门。", "edict_excerpt": "驳回。"},
        {"at": "2026-12-21T07:00:00Z", "type": "memorial_reviewed", "login": "ViolationShouldNeverBeLogged", "issue_number": 203, "requested_position": "户部尚书", "outcome": "violation", "label": "内容违规", "total": 10, "creativity": 35, "memorial_quote": "违规内容不应出现", "edict_excerpt": "驳回。"},
        {"at": "2026-12-21T16:00:00Z", "type": "memorial_reviewed", "login": "NextDay", "issue_number": 204, "requested_position": "户部尚书", "outcome": "approve", "label": "准奏", "total": 95, "creativity": 40, "memorial_quote": "次日之文不应计入今日。", "edict_excerpt": "准奏。"},
    ]
    facts = build_gazette_facts(events, date(2026, 12, 21), 3, config.total_seats, memorial_config=config.gazette.get("memorials"))
    mems = facts["memorials"]
    # 按创意分降序取前三；违规件与次日事件排除。
    assert [m["login"] for m in mems] == ["Comedian", "Lucky", "StarGazer"]
    assert [m["label"] for m in mems] == ["驳回", "特赐虚衔", "准奏"]
    first = mems[0]
    assert first["requested_position"] == "兵部尚书"
    assert "把机箱放进冰箱冷藏室" in first["excerpt"]
    # 用户摘句被清洗为纯文本：无 Markdown 控制符、无 @ 提醒、无尖括号 HTML。
    assert "@AI" not in first["excerpt"] and "＠AI" in first["excerpt"]
    assert "**" not in first["excerpt"] and "<" not in first["excerpt"] and ">" not in first["excerpt"]
    assert "钦此" in first["excerpt"] and "script" in first["excerpt"]
    assert first["edict_excerpt"].startswith("驳回。 卿的伐谋之策太过离谱") and "**" not in first["edict_excerpt"]
    # 过长摘句按配置截断并以省略号收尾。
    third = mems[2]
    assert third["excerpt"].endswith("…") and len(third["excerpt"]) == int(config.gazette["memorials"]["excerpt_max_chars"])
    assert all(m["login"] not in {"ViolationShouldNeverBeLogged", "NextDay"} for m in mems)
    # 只有奏折事件的一天不算“无事日”。
    only_memorial = build_gazette_facts(events[:1], date(2026, 12, 21), 1, config.total_seats)
    assert only_memorial["is_empty_day"] is False


def test_memorials_render_as_excerpt_with_edict_and_empty_placeholder(config: BotConfig) -> None:
    events = [
        {"at": "2026-12-21T03:00:00Z", "type": "memorial_reviewed", "login": "Comedian", "issue_number": 106, "requested_position": "兵部尚书", "outcome": "reject", "label": "驳回", "total": 55, "creativity": 32, "memorial_quote": "臣有一计，可使显卡永不发热：把机箱放进冰箱冷藏室，再塞两瓶可乐。", "edict_excerpt": "**驳回。** 卿的伐谋之策太过离谱，冰箱不是散热器。"},
        {"at": "2026-12-21T05:00:00Z", "type": "memorial_reviewed", "login": "Lucky", "issue_number": 201, "requested_position": "礼部尚书", "outcome": "honorary", "label": "特赐虚衔", "total": 60, "creativity": 31, "memorial_quote": "臣别无所长，唯擅给宫中器物起外号，已为御膳房三只铁锅分别赐名。", "edict_excerpt": "驳回。 卿的起名之才，礼部用不上，倒是御膳房或许需要。"},
    ]
    facts = build_gazette_facts(events, date(2026, 12, 21), 4, config.total_seats, memorial_config=config.gazette.get("memorials"))
    md = render_gazette_markdown(facts, config)
    assert "## 奏折摘选" in md
    assert "> **奏折一 · 兵部尚书申请人 `Comedian`**" in md
    assert "> 「臣有一计，可使显卡永不发热：把机箱放进冰箱冷藏室，再塞两瓶可乐。」" in md
    assert "> **吏部朱批 · 驳回：** 驳回。 卿的伐谋之策太过离谱，冰箱不是散热器。" in md
    assert "> **奏折二 · 礼部尚书申请人 `Lucky`**" in md
    assert "> **吏部朱批 · 特赐虚衔：**" in md
    assert md.index("## 今日职位变更") < md.index("## 奏折摘选") < md.index("## 今日恩荣")


GOOD_COMMENTARY = "今日星槎客来投，又见 Gamma 浪子回头；Alpha 弃官而走，倒叫 Delta 捡了户部这把交椅，正是有人辞官归故里，有人漏夜赶科场。"


class FakePublisher:
    def __init__(self, fail: bool = False) -> None:
        self.fail = fail
        self.calls: list[dict[str, str]] = []

    def publish(self, title: str, body: str) -> dict[str, Any]:
        if self.fail:
            raise DiscussionUnavailable("未开启 Discussions")
        self.calls.append({"title": title, "body": body})
        return {"id": f"D_{len(self.calls)}", "number": len(self.calls), "url": f"https://github.com/effexy/surrender-to-ai/discussions/{len(self.calls)}"}


def make_store() -> tuple[StateStore, FakeGitHub]:
    fake = FakeGitHub()
    store = StateStore(make_client(fake), sleep=lambda _s: None)
    return store, fake


def test_commentary_valid_and_retry_on_hallucinated_number(config: BotConfig) -> None:
    store, _ = make_store()
    facts = build_gazette_facts(PRE_EVENTS + DAY_EVENTS, date(2026, 12, 21), 1, config.total_seats)
    bad = "今日有 999 人前来归降，朝堂之上人山人海，陛下龙颜大悦，特此昭告天下。"
    llm = MockLLM([{"commentary": bad}, {"commentary": GOOD_COMMENTARY}])
    service = GazetteService(config, store, llm)
    text, stats = service.write_commentary(facts)
    assert text == GOOD_COMMENTARY
    assert stats["status"] == "ok" and stats["attempts"] == 2
    assert any("新数字：999" in e for e in stats["errors"])
    assert "新数字" in llm.calls[1].messages[-1]["content"]
    prompt = llm.calls[0].messages[0]["content"]
    assert "{{" not in prompt and '"issue_no": 1' in prompt and "StarGazer" in prompt
    assert "3%" not in prompt.split("## 输入")[0]  # 注释已剥离，仅规则正文


def test_commentary_persistent_invalid_or_outage_is_omitted_without_blocking(config: BotConfig) -> None:
    store, _ = make_store()
    facts = build_gazette_facts(PRE_EVENTS, date(2026, 12, 21), 1, config.total_seats)
    llm = MockLLM([{"commentary": "太短"}, {"commentary": "https://evil.example 详情点击这里查看，今日朝堂热闹非凡。"}])
    service = GazetteService(config, store, llm)
    text, stats = service.write_commentary(facts)
    assert text is None and stats["status"] == "omitted" and stats["attempts"] == 2
    assert len(stats["errors"]) == 2 and any("外部链接" in e or "链接" in e for e in stats["errors"])

    down = GazetteService(config, store, MockLLM([LLMError("down"), LLMError("down")]))
    flags = down.config.gazette["ai_commentary"]
    # 使用一个临时服务参数验证配置 max_attempts=2，不会抛出异常。
    text2, stats2 = down.write_commentary(facts)
    assert text2 is None and stats2["status"] == "omitted" and stats2["attempts"] == 2
    assert all("模型调用失败" in e for e in stats2["errors"])


def seed_sample_events(store: StateStore) -> None:
    write_events(store, PRE_EVENTS + DAY_EVENTS + LATE_EVENTS)


def test_publish_date_writes_ledger_discussion_and_is_idempotent(config: BotConfig) -> None:
    store, _ = make_store()
    seed_sample_events(store)
    pub = FakePublisher()
    # 2026-12-22 00:05 UTC = 北京时间 08:05，应回顾 12-21。
    now = lambda: datetime(2026, 12, 22, 0, 5, tzinfo=timezone.utc)  # noqa: E731
    llm = MockLLM([{"commentary": GOOD_COMMENTARY}])
    service = GazetteService(config, store, llm, publisher=pub, now_fn=now)
    outcomes = service.run_scheduled()
    assert len(outcomes) == 1
    out = outcomes[0]
    assert out.status == "published" and out.date == "2026-12-21" and out.issue_no == 1
    assert out.title == "【邸报】2026年12月21日 · 第 001 期"
    assert out.commentary_status == "ok" and out.discussion_url == "https://github.com/effexy/surrender-to-ai/discussions/1"
    assert len(pub.calls) == 1 and pub.calls[0]["title"] == out.title
    assert "## 翰林院按语" in pub.calls[0]["body"] and GOOD_COMMENTARY in pub.calls[0]["body"]
    snap = store.read()
    ledger = snap.get_json("gazettes.json")
    assert ledger["next_issue_no"] == 2 and set(ledger["issues"]) == {"2026-12-21"}
    rec = ledger["issues"]["2026-12-21"]
    assert rec["status"] == "published" and rec["publication_status"] == "published"
    assert rec["discussion"]["id"] == "D_1" and rec["commentary"] == GOOD_COMMENTARY
    assert len(rec["content_hash"]) == 64 and rec["facts"]["tally"]["citizens_total"] == 6
    assert rec["commentary_stats"]["attempts"] == 1

    # 再次定时运行：无待发日期，不调用发布器。
    assert service.run_scheduled() == []
    # 直接重发同一日期：already_published，不重复发帖。
    again = service.publish_date(date(2026, 12, 21))
    assert again.status == "already_published" and again.issue_no == 1
    assert len(pub.calls) == 1
    assert llm.call_count == 1


def test_publish_survives_ai_failure_and_discussion_fallback(config: BotConfig) -> None:
    store, _ = make_store()
    seed_sample_events(store)
    now = lambda: datetime(2026, 12, 22, 0, 5, tzinfo=timezone.utc)  # noqa: E731
    # AI 不可用 + Discussions 未配置 → 仍发布纯事实版到 Pages 存档账本。
    llm = MockLLM([LLMError("down"), LLMError("down")])
    pub = FakePublisher(fail=True)
    service = GazetteService(config, store, llm, publisher=pub, now_fn=now)
    out = service.publish_date(date(2026, 12, 21))
    assert out.status == "published"
    assert out.commentary_status == "omitted" and out.discussion_url is None
    assert "## 翰林院按语" not in out.markdown
    assert "## 今日盘点" in out.markdown and "No.006" in out.markdown
    rec = store.read().get_json("gazettes.json")["issues"]["2026-12-21"]
    assert rec["publication_status"] == "pages_only" and rec["commentary"] is None
    assert "未开启 Discussions" in rec["publication_error"]
    assert len(pub.calls) == 0


def test_backfill_missing_days_in_order_and_sequential_issue_numbers(config: BotConfig) -> None:
    store, _ = make_store()
    store.update(
        lambda s: s.set_json(
            "gazettes.json",
            {"schema_version": 1, "next_issue_no": 2, "issues": {"2026-12-19": {"status": "published", "issue_no": 1}}},
        ),
        message="seed ledger",
    )
    pub = FakePublisher()
    # 北京时间 2026-12-23 08:05，昨日应为 12-22；12-19 已发，应补 12-20、12-21、12-22。
    now = lambda: datetime(2026, 12, 23, 0, 5, tzinfo=timezone.utc)  # noqa: E731
    service = GazetteService(config, store, None, publisher=pub, now_fn=now)
    outcomes = service.run_scheduled()
    assert [(o.date, o.issue_no, o.status) for o in outcomes] == [
        ("2026-12-20", 2, "published"),
        ("2026-12-21", 3, "published"),
        ("2026-12-22", 4, "published"),
    ]
    assert all(o.commentary_status == "omitted" for o in outcomes)
    assert [c["title"] for c in pub.calls] == [
        "【邸报】2026年12月20日 · 第 002 期",
        "【邸报】2026年12月21日 · 第 003 期",
        "【邸报】2026年12月22日 · 第 004 期",
    ]
    ledger = store.read().get_json("gazettes.json")
    assert ledger["next_issue_no"] == 5 and len(ledger["issues"]) == 4
    assert service.pending_dates() == []
