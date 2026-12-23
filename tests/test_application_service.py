from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any

from conftest import approve_payload, make_applicant, make_application, reject_payload, render_issue_body, waitlist_payload
from test_github_state import FakeGitHub, make_client

from surrender_bot.application_service import ApplicationService, SeatRace
from surrender_bot.config import BotConfig
from surrender_bot.llm import LLMError
from surrender_bot.mock_llm import MockLLM
from surrender_bot.state_store import StateStore

NOW = datetime(2026, 12, 21, 3, 0, 0, tzinfo=timezone.utc)


def event_for(
    config: BotConfig,
    *,
    number: int = 7,
    login: str = "StarGazer",
    action: str = "opened",
    body: str | None = None,
    labels: list[str] | None = None,
    state: str = "open",
    created_at: str = "2026-12-21T02:30:00Z",
    fields: dict[str, str] | None = None,
    title: str | None = None,
) -> dict[str, Any]:
    requested = (fields or {}).get("position", "户部尚书")
    return {
        "action": action,
        "issue": {
            "number": number,
            "state": state,
            "title": title if title is not None else f"[求官] 臣自荐为{requested}",
            "body": body if body is not None else render_issue_body(config, fields),
            "user": {"login": login, "id": 10001, "type": "User"},
            "labels": [{"name": x} for x in (labels if labels is not None else ["application"])],
            "created_at": created_at,
        },
    }


def make_service(
    config: BotConfig,
    fake: FakeGitHub,
    llm: MockLLM,
    *,
    roll: int = 99,
) -> tuple[ApplicationService, StateStore]:
    client = make_client(fake)
    store = StateStore(client, sleep=lambda _s: None)
    service = ApplicationService(
        config,
        client,
        store,
        llm,
        roll_source=lambda _n: roll,
        now_fn=lambda: NOW,
        sleeper=lambda _s: None,
    )
    return service, store


def prepare_issue(fake: FakeGitHub, number: int = 7, labels: list[str] | None = None) -> None:
    fake.issue_active[number] = {"state": "open", "labels": list(labels or ["application"])}


def test_happy_path_updates_state_ledger_and_github() -> None:
    config = BotConfig.load()
    fake = FakeGitHub()
    prepare_issue(fake, 7)
    llm = MockLLM([approve_payload()])
    service, store = make_service(config, fake, llm)

    outcome = service.handle_issue_event(event_for(config))
    assert outcome.status == "processed", outcome.detail
    assert outcome.issue_number == 7
    assert outcome.result is not None and outcome.result.outcome == "approve"
    assert llm.call_count == 1

    # 评论与标签
    assert len(fake.comments[7]) == 1
    body = fake.comments[7][0]["body"]
    assert "**准奏。**" in body and "户部尚书" in body and "surrender-bot:review" in body
    state = fake.issue_active[7]
    assert state["state"] == "closed" and state["state_reason"] == "completed"
    assert "准奏" in state["labels"] and "application" in state["labels"]
    assert "待审" not in state["labels"]

    # state 分支
    snapshot = store.read()
    apps = snapshot.get_json("applications.json")["by_issue"]
    rec = apps["7"]
    assert rec["status"] == "approve" and rec["outcome"] == "approve"
    assert rec["user_id"] == 10001 and rec["login"] == "StarGazer"
    assert rec["position_id"] == "revenue_shangshu"
    assert rec["total"] == 86 and rec["real_office"]["title"] == "户部尚书"
    assert rec["edict"].startswith("**准奏。**")
    assert rec["life_story"] and rec["sincere_request"]
    assert len(rec["body_hash"]) == 64 and f"body={rec['body_hash'][:16]}" in body
    officials = snapshot.get_json("officials.json")
    assert len(officials["seats"]["revenue_shangshu"]) == 1
    incumbent = officials["seats"]["revenue_shangshu"][0]
    assert incumbent["login"] == "StarGazer" and incumbent["issue_number"] == 7
    assert incumbent["source"] == "imperial_exam"
    assert officials["history"][0]["type"] == "appointed"
    assert snapshot.get_json("waitlist.json")["entries"] == []
    events = [json.loads(x) for x in snapshot.get_text("events.jsonl").splitlines()]
    assert [e["type"] for e in events] == ["memorial_reviewed", "official_appointed"]
    memorial = events[0]
    assert memorial["issue_number"] == 7 and memorial["login"] == "StarGazer" and memorial["user_id"] == 10001
    assert memorial["requested_position"] == "户部尚书" and memorial["outcome"] == "approve" and memorial["label"] == "准奏"
    assert memorial["total"] == 86 and memorial["creativity"] == 29 and memorial["communication"] == 17
    assert memorial["memorial_quote"] == "臣本布衣，躬耕于评论区，终日与显卡账单相看泪眼。"
    assert memorial["edict_excerpt"].startswith("准奏。 卿以二十元撑过一周之绩")
    assert "GPU 半夜饿醒" in memorial["edict_excerpt"] and "朱批" not in memorial["edict_excerpt"] and "**" not in memorial["edict_excerpt"]
    assert rec["memorial_quote"] == memorial["memorial_quote"]
    assert events[1] == {
            "at": "2026-12-21T03:00:00Z",
            "issue_number": 7,
            "login": "StarGazer",
            "user_id": 10001,
            "type": "official_appointed",
            "position_id": "revenue_shangshu",
            "position_title": "户部尚书",
            "rank": "正二品",
            "department": "户部",
            "source": "imperial_exam",
        }
    reviews = [json.loads(x) for x in snapshot.get_text("reviews.jsonl").splitlines()]
    assert len(reviews) == 1 and reviews[0]["outcome"] == "approve"
    assert reviews[0]["honorary"]["hit"] is False and reviews[0]["model"] == "mock-deepseek"


def test_rerun_same_event_is_idempotent() -> None:
    config = BotConfig.load()
    fake = FakeGitHub()
    prepare_issue(fake, 7)
    llm = MockLLM([approve_payload()])
    service, store = make_service(config, fake, llm)
    event = event_for(config)
    assert service.handle_issue_event(event).status == "processed"
    # 即使事件载荷是旧的（GitHub 手工重跑），state 已有最终记录也不再重复处理。
    second = service.handle_issue_event(event)
    assert second.status == "skipped"
    assert "最终结论" in second.detail
    assert len(fake.comments[7]) == 1
    assert llm.call_count == 1
    assert len(store.read().get_json("officials.json")["seats"]["revenue_shangshu"]) == 1


def test_invalid_form_is_closed_with_helpful_comment_and_no_llm_call() -> None:
    config = BotConfig.load()
    fake = FakeGitHub()
    prepare_issue(fake, 7)
    llm = MockLLM([])
    service, store = make_service(config, fake, llm)
    bad_body = render_issue_body(config, {"sincere_request": ""})
    event = event_for(config, body=bad_body)
    first = service.handle_issue_event(event)
    assert first.status == "form_invalid"
    assert llm.call_count == 0
    assert len(fake.comments[7]) == 1
    assert "表单有误" in fake.comments[7][0]["body"] and "所为何事" in fake.comments[7][0]["body"]
    assert fake.issue_active[7]["state"] == "closed"
    assert "表单有误" in fake.issue_active[7]["labels"]
    assert store.read().get_json("applications.json")["by_issue"] == {}
    # 即使被重跑（labels 仍是旧载荷），隐藏标记保证不重复评论。
    service.handle_issue_event(event)
    assert len(fake.comments[7]) == 1


def test_not_starred_is_rejected_before_ai() -> None:
    config = BotConfig.load()
    fake = FakeGitHub()
    fake.stargazers = [s for s in fake.stargazers if s["user"]["login"] != "StarGazer"]
    prepare_issue(fake, 7)
    llm = MockLLM([])
    service, store = make_service(config, fake, llm)
    outcome = service.handle_issue_event(event_for(config))
    assert outcome.status == "precheck_rejected"
    assert "not_starred" in outcome.detail
    assert llm.call_count == 0
    comment = fake.comments[7][0]["body"]
    assert "先向 AI 投降" in comment and "surrender-bot:precheck" in comment
    assert fake.issue_active[7]["state"] == "closed"
    assert "未受理" in fake.issue_active[7]["labels"]
    assert store.read().get_json("applications.json")["by_issue"] == {}


def test_new_account_is_not_blocked_by_age() -> None:
    config = BotConfig.load()
    fake = FakeGitHub()
    fake.user["created_at"] = "2026-12-20T03:00:00Z"  # 仅 1 天
    prepare_issue(fake, 7)
    service, _ = make_service(config, fake, MockLLM([approve_payload()]))
    outcome = service.handle_issue_event(event_for(config))
    assert outcome.status == "processed", outcome.detail
    assert outcome.result is not None and outcome.result.outcome == "approve"


def test_reject_with_honorary_egg_updates_registry_only_as_honor() -> None:
    config = BotConfig.load()
    fake = FakeGitHub()
    prepare_issue(fake, 8)
    honor = json.loads(
        open("examples/mock_responses/honorary_grant_naming.json", encoding="utf-8").read()
    )
    llm = MockLLM([reject_payload(), honor])
    service, store = make_service(config, fake, llm, roll=0)
    event = event_for(config, number=8, fields={"position": "礼部尚书"})
    outcome = service.handle_issue_event(event)
    assert outcome.status == "processed" and outcome.result is not None
    assert outcome.result.outcome == "honorary"
    body = fake.comments[8][0]["body"]
    assert "**驳回。**" in body and "彩蛋天降 · 特赐虚衔「赛博起名大仙」" in body
    assert "特赐虚衔：**赛博起名大仙**" in body and "无编制、无俸禄、无实权" in body
    assert set(fake.issue_active[8]["labels"]) >= {"application", "特赐虚衔"}
    assert fake.issue_active[8]["state"] == "closed"
    snapshot = store.read()
    officials = snapshot.get_json("officials.json")
    assert officials["seats"] == {} and officials["history"] == []
    assert snapshot.get_json("waitlist.json")["entries"] == []
    titles = snapshot.get_json("honorary_titles.json")["titles"]
    assert len(titles) == 1
    assert titles[0]["title"] == "赛博起名大仙" and titles[0]["source_issue"] == 8
    assert titles[0]["permanent"] is True and titles[0]["kind"] == "honorary_title"
    events = [json.loads(x) for x in snapshot.get_text("events.jsonl").splitlines()]
    assert [e["type"] for e in events] == ["memorial_reviewed", "honorary_title_granted"]
    assert events[0]["outcome"] == "honorary" and events[0]["label"] == "特赐虚衔"
    assert "彩蛋天降" in events[0]["edict_excerpt"] and "赛博起名大仙" in events[0]["edict_excerpt"]
    assert events[1]["title"] == "赛博起名大仙"
    review = json.loads(snapshot.get_text("reviews.jsonl").splitlines()[0])
    assert review["outcome"] == "honorary" and review["honorary"]["status"] == "granted"
    assert review["honorary"]["roll"] == 0 and review["honorary"]["threshold"] == 3
    assert review["preliminary_outcome"] == "reject"


def test_full_target_waitlists_and_keeps_issue_open() -> None:
    config = BotConfig.load()
    fake = FakeGitHub()
    prepare_issue(fake, 7)
    llm = MockLLM([waitlist_payload()])
    service, store = make_service(config, fake, llm, roll=99)
    # 预先占满户部尚书。
    client = make_client(fake)
    store.update(
        lambda s: s.set_json(
            "officials.json",
            {
                "schema_version": 1,
                "seats": {"revenue_shangshu": [{"user_id": 1, "login": "Incumbent", "title": "户部尚书"}]},
                "history": [],
            },
        ),
        message="seed incumbent",
    )
    outcome = service.handle_issue_event(event_for(config))
    assert outcome.status == "processed" and outcome.result is not None
    assert outcome.result.outcome == "waitlist"
    assert len([c for c in fake.calls if c["path"].endswith("/git/commits")]) >= 2
    assert fake.issue_active[7]["state"] == "open"
    assert "候补" in fake.issue_active[7]["labels"]
    snapshot = store.read()
    entries = snapshot.get_json("waitlist.json")["entries"]
    assert len(entries) == 1
    assert entries[0]["login"] == "StarGazer" and entries[0]["position_id"] == "revenue_shangshu"
    assert entries[0]["total_score"] == 86 and entries[0]["accept_adjustment"] is False
    assert entries[0]["issue_number"] == 7
    assert len(snapshot.get_json("officials.json")["seats"]["revenue_shangshu"]) == 1
    apps = snapshot.get_json("applications.json")["by_issue"]
    assert apps["7"]["status"] == "waitlist"
    events = [json.loads(x) for x in snapshot.get_text("events.jsonl").splitlines()]
    assert [e["type"] for e in events] == ["memorial_reviewed", "waitlist_joined"]
    assert events[0]["outcome"] == "waitlist" and events[0]["label"] == "候补"
    assert events[1]["requested_position"] == "户部尚书"


def test_ai_unavailable_keeps_pending_then_recovers_without_duplicate_comment() -> None:
    config = BotConfig.load()
    fake = FakeGitHub()
    prepare_issue(fake, 7)
    event = event_for(config)
    broken = MockLLM([LLMError("DeepSeek down"), LLMError("DeepSeek down"), LLMError("DeepSeek down")])
    service1, store = make_service(config, fake, broken)
    first = service1.handle_issue_event(event)
    assert first.status == "ai_unavailable"
    assert broken.call_count == 3
    assert fake.issue_active[7]["state"] == "open"
    assert "待审" in fake.issue_active[7]["labels"]
    assert len(fake.comments[7]) == 1 and "吏部暂缓开堂" in fake.comments[7][0]["body"]
    snap = store.read()
    rec = snap.get_json("applications.json")["by_issue"]["7"]
    assert rec["status"] == "pending" and rec["user_id"] == 10001
    assert snap.get_json("officials.json")["seats"] == {}

    # 重跑但 AI 仍挂：不重复发“暂缓开堂”评论。
    broken2 = MockLLM([LLMError("still down")] * 3)
    client = make_client(fake)
    service2 = ApplicationService(config, client, store, broken2, roll_source=lambda _n: 99, now_fn=lambda: NOW)
    second = service2.handle_issue_event(event)
    assert second.status == "ai_unavailable"
    assert len(fake.comments[7]) == 1

    # 第三次 AI 恢复：同一 pending 记录转为准奏，旧“暂缓开堂”保留，新批复追加。
    healthy = MockLLM([approve_payload()])
    service3 = ApplicationService(config, client, store, healthy, roll_source=lambda _n: 99, now_fn=lambda: NOW)
    third = service3.handle_issue_event(event)
    assert third.status == "processed"
    assert len(fake.comments[7]) == 2
    assert "**准奏。**" in fake.comments[7][1]["body"]
    assert "待审" not in fake.issue_active[7]["labels"]
    assert "准奏" in fake.issue_active[7]["labels"]
    assert len(store.read().get_json("officials.json")["seats"]["revenue_shangshu"]) == 1

    # 同一用户再开新 Issue：已有在朝记录，应在预检被拦下且不消耗 AI。
    prepare_issue(fake, 9)
    healthy2 = MockLLM([])
    service4 = ApplicationService(config, client, store, healthy2, roll_source=lambda _n: 99, now_fn=lambda: NOW)
    fourth = service4.handle_issue_event(event_for(config, number=9))
    assert fourth.status == "precheck_rejected" and "already_in_office" in fourth.detail
    assert healthy2.call_count == 0


def test_skips_non_application_final_or_closed_events() -> None:
    config = BotConfig.load()
    fake = FakeGitHub()
    prepare_issue(fake, 7, labels=["bug"])
    service, _ = make_service(config, fake, MockLLM([]))
    assert service.handle_issue_event(event_for(config, labels=["bug"])).status == "skipped"
    prepare_issue(fake, 8, labels=["application", "驳回"])
    assert service.handle_issue_event(event_for(config, number=8, labels=["application", "驳回"])).status == "skipped"
    assert service.handle_issue_event(event_for(config, number=7, action="closed")).status == "skipped"
    assert service.handle_issue_event({"action": "opened"}).status == "skipped"
    assert fake.comments == {}


def test_seat_race_is_detected_before_writing_appointment() -> None:
    config = BotConfig.load()
    fake = FakeGitHub()
    client = make_client(fake)
    store = StateStore(client, sleep=lambda _s: None)
    service, _ = make_service(config, fake, MockLLM([]))
    snap = store.read()
    apps = snap.get_json("applications.json")
    apps["by_issue"]["7"] = {"user_id": 10001, "login": "StarGazer"}
    snap.set_json("applications.json", apps)
    officials = snap.get_json("officials.json")
    officials["seats"]["revenue_shangshu"] = [{"user_id": 2, "login": "SomeoneElse"}]
    snap.set_json("officials.json", officials)
    from surrender_bot.review import ReviewResult

    # 构造一个与快照满员冲突的 approve 结果，确认落账前抛 SeatRace 且不覆盖在位者。
    engine_result = None
    llm = MockLLM([approve_payload()])
    from surrender_bot.review import ReviewEngine

    engine = ReviewEngine(config, llm, roll_source=lambda _n: 99)
    engine_result = engine.review(
        make_application(config), make_applicant(), config.vacancy_snapshot(generated_at="2026-12-21T00:00:00Z")
    )
    assert isinstance(engine_result, ReviewResult)
    try:
        service._finalize_mutation(snap, engine_result, 7, NOW)
    except SeatRace as exc:
        assert "已满" in str(exc)
    else:  # pragma: no cover
        raise AssertionError("应当触发 SeatRace")
    assert snap.get_json("officials.json")["seats"]["revenue_shangshu"] == [{"user_id": 2, "login": "SomeoneElse"}]
