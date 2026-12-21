from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from typing import Any

from test_github_state import FakeGitHub, make_client

from surrender_bot.config import BotConfig
from surrender_bot.mock_llm import MockLLM
from surrender_bot.snapshot_service import StarSnapshotService
from surrender_bot.state_store import StateStore


class Clock:
    def __init__(self) -> None:
        self.value = datetime(2026, 12, 21, 3, 0, 0, tzinfo=timezone.utc)

    def now(self) -> datetime:
        return self.value

    def tick(self, **kwargs: float) -> None:
        self.value = self.value + timedelta(**kwargs)


def star(uid: int, login: str, at: str) -> dict[str, Any]:
    return {"user": {"id": uid, "login": login, "type": "User"}, "starred_at": at}


def founder_payload(title: str, reason: str = "取其名中意趣，喻护法开国之功，庄重而不失诙谐。") -> dict[str, str]:
    return {"title": title, "reason": reason}


def make_service(
    config: BotConfig,
    fake: FakeGitHub,
    llm: MockLLM,
    clock: Clock,
) -> tuple[StarSnapshotService, StateStore]:
    client = make_client(fake)
    store = StateStore(client, sleep=lambda _s: None)
    service = StarSnapshotService(config, client, store, llm, now_fn=clock.now)
    return service, store


def test_first_snapshot_numbers_by_starred_at_and_assigns_founding_titles() -> None:
    config = BotConfig.load()
    fake = FakeGitHub()
    # 故意乱序 + 时间不同：应按 starred_at 升序编号。
    fake.stargazers = [
        star(1, "Alpha", "2026-12-21T02:00:00Z"),
        star(2, "Beta", "2026-12-20T00:00:00Z"),
        star(10001, "StarGazer", "2026-12-21T01:00:00Z"),
    ]
    clock = Clock()
    titles = [
        founder_payload("开国从龙功臣·贝塔护法"),
        founder_payload("开国从龙功臣·星辰真人"),
        founder_payload("开国从龙功臣·阿尔法侯"),
    ]
    llm = MockLLM(titles)
    service, store = make_service(config, fake, llm, clock)
    outcome = service.run()
    assert outcome.status == "ok"
    assert [c["login"] for c in outcome.plan.new_citizens] == ["Beta", "StarGazer", "Alpha"]
    assert [c["ordinal"] for c in outcome.plan.new_citizens] == [1, 2, 3]
    assert all(c["is_founder"] for c in outcome.plan.new_citizens)
    assert len(outcome.titles_granted) == 3
    assert [t["order"] for t in outcome.titles_granted] == [1, 2, 3]
    assert outcome.title_failures == []
    assert llm.call_count == 3

    snap = store.read()
    citizens = snap.get_json("citizens.json")
    assert citizens["next_ordinal"] == 4 and citizens["last_snapshot_count"] == 3
    by_uid = citizens["citizens"]
    assert by_uid["2"]["ordinal"] == 1 and by_uid["2"]["status"] == "active"
    assert by_uid["10001"]["ordinal"] == 2 and by_uid["1"]["ordinal"] == 3
    assert by_uid["2"]["first_starred_at"] == "2026-12-20T00:00:00Z"
    founders = snap.get_json("founders.json")["founders"]
    assert set(founders) == {"1", "2", "3"}
    assert founders["1"]["title"] == "开国从龙功臣·贝塔护法" and founders["1"]["status"] == "sealed"
    assert founders["1"]["login"] == "Beta" and founders["1"]["user_id"] == 2
    assert founders["2"]["title"] == "开国从龙功臣·星辰真人"
    assert founders["3"]["title"] == "开国从龙功臣·阿尔法侯"
    events = [json.loads(line) for line in snap.get_text("events.jsonl").splitlines()]
    joined = [e for e in events if e["type"] == "citizen_joined"]
    granted = [e for e in events if e["type"] == "founding_title_granted"]
    assert [e["login"] for e in joined] == ["Beta", "StarGazer", "Alpha"]
    assert [e["title"] for e in granted] == [
        "开国从龙功臣·贝塔护法",
        "开国从龙功臣·星辰真人",
        "开国从龙功臣·阿尔法侯",
    ]
    # 后续提示词已带上先前的封号用于去重。
    third_prompt = llm.calls[2].messages[0]["content"]
    assert "开国从龙功臣·贝塔护法" in third_prompt and "开国从龙功臣·星辰真人" in third_prompt
    # 不存在的空席位不应被写进 officials.json。
    assert snap.get_json("officials.json")["seats"] == {}
    assert snap.get_json("officials.json")["history"] == []


def test_second_snapshot_no_changes_no_duplicate_titles_or_numbers() -> None:
    config = BotConfig.load()
    fake = FakeGitHub()
    clock = Clock()
    llm = MockLLM([founder_payload("开国从龙功臣·测试护法甲"), founder_payload("开国从龙功臣·测试护法乙"), founder_payload("开国从龙功臣·测试护法丙")])
    service, store = make_service(config, fake, llm, clock)
    first = service.run()
    assert len(first.titles_granted) == 3
    clock.tick(minutes=10)
    second = service.run()
    assert second.plan.new_citizens == []
    assert second.plan.returned == [] and second.plan.defected == []
    assert second.titles_granted == []
    assert llm.call_count == 3
    snap = store.read()
    assert snap.get_json("citizens.json")["next_ordinal"] == 4
    assert len(snap.get_json("founders.json")["founders"]) == 3
    assert snap.get_json("citizens.json")["last_snapshot_at"] == "2026-12-21T03:10:00Z"


def test_defection_requires_two_consecutive_missing_snapshots_and_return_keeps_history() -> None:
    config = BotConfig.load()
    fake = FakeGitHub()
    fake.extra_users["Alpha"] = {"login": "Alpha", "id": 1, "type": "User"}
    fake.extra_users["Beta"] = {"login": "Beta", "id": 2, "type": "User"}
    clock = Clock()
    llm = MockLLM([founder_payload("开国从龙功臣·阿尔法护法"), founder_payload("开国从龙功臣·贝塔真人"), founder_payload("开国从龙功臣·星辰侯")])
    # 初始顺序：Alpha, Beta, StarGazer -> 编号 1,2,3
    service, store = make_service(config, fake, llm, clock)
    service.run()

    # 第一次缺席：仅记嫌疑，状态仍 active，不产生叛逃事件。
    fake.stargazers = [s for s in fake.stargazers if s["user"]["login"] != "Alpha"]
    clock.tick(minutes=10)
    second = service.run()
    assert second.plan.defected == []
    assert [p["login"] for p in second.plan.pending_confirmation] == ["Alpha"]
    snap = store.read()
    rec = snap.get_json("citizens.json")["citizens"]["1"]
    assert rec["status"] == "active" and rec["missing_snapshots"] == 1
    assert rec["defection_count"] == 0 and rec["missing_since"] is not None
    events = [json.loads(x) for x in snap.get_text("events.jsonl").splitlines()]
    assert not any(e["type"] == "citizen_defected" for e in events)

    # 第二次连续缺席：确认叛逃。
    clock.tick(minutes=10)
    third = service.run()
    assert [d["login"] for d in third.plan.defected] == ["Alpha"]
    assert third.plan.defected[0]["ordinal"] == 1 and third.plan.defected[0]["defection_count"] == 1
    snap = store.read()
    rec = snap.get_json("citizens.json")["citizens"]["1"]
    assert rec["status"] == "defected" and rec["defection_count"] == 1
    assert rec["last_defected_at"] == "2026-12-21T03:20:00Z" and rec["missing_snapshots"] == 0
    events = [json.loads(x) for x in snap.get_text("events.jsonl").splitlines()]
    defected_events = [e for e in events if e["type"] == "citizen_defected"]
    assert len(defected_events) == 1 and defected_events[0]["login"] == "Alpha"
    assert defected_events[0]["at"] == "2026-12-21T03:20:00Z"

    # 继续缺席不会重复计数。
    clock.tick(minutes=10)
    fourth = service.run()
    assert fourth.plan.defected == []
    assert store.read().get_json("citizens.json")["citizens"]["1"]["defection_count"] == 1

    # 归队：保留编号与叛逃历史，不重新编号。
    fake.stargazers.append(star(1, "AlphaRenamed", "2026-12-21T03:45:00Z"))
    clock.tick(minutes=10)
    fifth = service.run()
    assert [r["login"] for r in fifth.plan.returned] == ["AlphaRenamed"]
    assert fifth.plan.returned[0]["ordinal"] == 1 and fifth.plan.returned[0]["defection_count"] == 1
    snap = store.read()
    rec = snap.get_json("citizens.json")["citizens"]["1"]
    assert rec["status"] == "active" and rec["login"] == "AlphaRenamed"
    assert rec["ordinal"] == 1 and rec["defection_count"] == 1
    assert rec["returned_at"] == "2026-12-21T03:40:00Z"
    assert snap.get_json("citizens.json")["next_ordinal"] == 4
    events = [json.loads(x) for x in snap.get_text("events.jsonl").splitlines()]
    returned_events = [e for e in events if e["type"] == "citizen_returned"]
    assert len(returned_events) == 1 and returned_events[0]["previous_status"] == "defected"


def test_transient_missing_user_who_returns_is_never_marked_defector() -> None:
    config = BotConfig.load()
    fake = FakeGitHub()
    clock = Clock()
    llm = MockLLM([founder_payload("开国从龙功臣·阿尔法侯"), founder_payload("开国从龙功臣·贝塔侯"), founder_payload("开国从龙功臣·星辰侯")])
    service, store = make_service(config, fake, llm, clock)
    service.run()
    beta = next(s for s in fake.stargazers if s["user"]["login"] == "Beta")
    fake.stargazers = [s for s in fake.stargazers if s["user"]["login"] != "Beta"]
    clock.tick(minutes=10)
    service.run()
    fake.stargazers.append(beta)
    clock.tick(minutes=10)
    outcome = service.run()
    assert outcome.plan.defected == []
    snap = store.read()
    rec = snap.get_json("citizens.json")["citizens"]["2"]
    assert rec["status"] == "active" and rec["missing_snapshots"] == 0
    assert rec["missing_since"] is None and rec["defection_count"] == 0
    events = [json.loads(x) for x in snap.get_text("events.jsonl").splitlines()]
    assert not any(e["type"] in {"citizen_defected", "citizen_returned"} for e in events)


def test_deleted_account_becomes_vanished_not_defector() -> None:
    config = BotConfig.load()
    fake = FakeGitHub()
    clock = Clock()
    llm = MockLLM([founder_payload("开国从龙功臣·阿尔法侯"), founder_payload("开国从龙功臣·贝塔侯"), founder_payload("开国从龙功臣·星辰侯")])
    service, store = make_service(config, fake, llm, clock)
    service.run()
    # 移除 Alpha，且 Fake 对 Alpha 的 /users 返回 404（未登记 extra_users）。
    fake.stargazers = [s for s in fake.stargazers if s["user"]["login"] != "Alpha"]
    clock.tick(minutes=10)
    service.run()
    clock.tick(minutes=10)
    outcome = service.run()
    assert outcome.plan.defected == []
    assert [v["login"] for v in outcome.plan.vanished] == ["Alpha"]
    snap = store.read()
    rec = snap.get_json("citizens.json")["citizens"]["1"]
    assert rec["status"] == "vanished" and rec["defection_count"] == 0
    events = [json.loads(x) for x in snap.get_text("events.jsonl").splitlines()]
    assert [e["type"] for e in events].count("citizen_vanished") == 1
    assert not any(e["type"] == "citizen_defected" for e in events)


def test_founder_title_failure_keeps_slot_pending_and_retries_next_snapshot() -> None:
    config = BotConfig.load()
    fake = FakeGitHub()
    fake.stargazers = [star(10001, "StarGazer", "2026-12-21T01:00:00Z")]
    clock = Clock()
    llm = MockLLM([])  # 模拟模型持续故障
    service, store = make_service(config, fake, llm, clock)
    first = service.run()
    assert first.titles_granted == []
    assert first.title_failures and first.title_failures[0]["order"] == 1
    assert llm.call_count == 5  # 每轮最多尝试 5 次后保留 pending
    snap = store.read()
    founder = snap.get_json("founders.json")["founders"]["1"]
    assert founder["status"] == "pending" and founder["title"] == ""
    assert founder["login"] == "StarGazer" and founder["order"] == 1
    events = [json.loads(x) for x in snap.get_text("events.jsonl").splitlines()]
    assert not any(e["type"] == "founding_title_granted" for e in events)

    # 下一次快照即便没有新 Star，也会重试 pending 并封存唯一封号。
    clock.tick(minutes=10)
    llm2 = MockLLM([founder_payload("开国从龙功臣·星辰真人")])
    client = make_client(fake)
    service2 = StarSnapshotService(config, client, store, llm2, now_fn=clock.now)
    second = service2.run()
    assert second.plan.new_citizens == []
    assert len(second.titles_granted) == 1 and second.titles_granted[0]["title"] == "开国从龙功臣·星辰真人"
    assert second.title_failures == []
    assert llm2.call_count == 1
    snap = store.read()
    founder = snap.get_json("founders.json")["founders"]["1"]
    assert founder["status"] == "sealed" and founder["title"] == "开国从龙功臣·星辰真人"
    events = [json.loads(x) for x in snap.get_text("events.jsonl").splitlines()]
    granted = [e for e in events if e["type"] == "founding_title_granted"]
    assert len(granted) == 1 and granted[0]["login"] == "StarGazer"
    # 已封存的封号永久不再变化，且不会重复发事件。
    clock.tick(minutes=10)
    service3 = StarSnapshotService(config, client, store, MockLLM([]), now_fn=clock.now)
    third = service3.run()
    assert third.titles_granted == [] and third.title_failures == []
    assert store.read().get_json("founders.json")["founders"]["1"]["title"] == "开国从龙功臣·星辰真人"


def seed_officials_and_waitlist(config: BotConfig, store: StateStore) -> None:
    def mutate(s: Any) -> None:
        citizens = s.get_json("citizens.json")
        created = "2026-12-20T00:00:00Z"
        for uid, login, ordinal in [(1, "Alpha", 1), (2, "Beta", 2), (3, "Gamma", 3), (4, "Delta", 4)]:
            citizens["citizens"][str(uid)] = {
                "user_id": uid,
                "login": login,
                "ordinal": ordinal,
                "status": "active",
                "first_starred_at": created,
                "last_starred_at": created,
                "first_seen_at": created,
                "last_seen_at": created,
                "defection_count": 0,
                "is_founder": False,
                "missing_snapshots": 0,
                "missing_since": None,
                "last_defected_at": None,
                "returned_at": None,
            }
        citizens["next_ordinal"] = 5
        s.set_json("citizens.json", citizens)
        officials = s.get_json("officials.json")
        officials["seats"]["revenue_shangshu"] = [
            {
                "user_id": 1,
                "login": "Alpha",
                "position_id": "revenue_shangshu",
                "title": "户部尚书",
                "rank": "正二品",
                "tier": "head",
                "department_id": "revenue",
                "department": "户部",
                "appointed_at": created,
                "issue_number": 100,
                "source": "imperial_exam",
            }
        ]
        s.set_json("officials.json", officials)
        waitlist = s.get_json("waitlist.json")
        waitlist["entries"] = [
            {"user_id": 2, "login": "Beta", "position_id": "revenue_shangshu", "target_raw": "户部尚书", "accept_adjustment": False, "total_score": 88, "submitted_at": "2026-12-20T01:00:00Z", "issue_number": 102},
            {"user_id": 5, "login": "EpsilonGhost", "position_id": None, "target_raw": "服从调剂", "accept_adjustment": True, "total_score": 99, "submitted_at": "2026-12-20T00:00:00Z", "issue_number": 105},
            {"user_id": 4, "login": "Delta", "position_id": None, "target_raw": "服从调剂", "accept_adjustment": True, "total_score": 92, "submitted_at": "2026-12-20T02:00:00Z", "issue_number": 104},
            {"user_id": 3, "login": "Gamma", "position_id": None, "target_raw": "服从调剂", "accept_adjustment": True, "total_score": 92, "submitted_at": "2026-12-20T03:00:00Z", "issue_number": 103},
        ]
        s.set_json("waitlist.json", waitlist)
        apps = s.get_json("applications.json")
        for uid, login, score, issue, status in [
            (2, "Beta", 88, 102, "waitlist"),
            (3, "Gamma", 92, 103, "waitlist"),
            (4, "Delta", 92, 104, "waitlist"),
            (5, "EpsilonGhost", 99, 105, "waitlist"),
        ]:
            apps["by_issue"][str(issue)] = {
                "issue_number": issue,
                "user_id": uid,
                "login": login,
                "submitted_at": "2026-12-20T01:00:00Z",
                "status": status,
                "outcome": status,
                "label": "候补",
                "total": score,
                "waitlist": True,
                "body_hash": "0" * 64,
            }
        apps["by_issue"]["100"] = {
            "issue_number": 100,
            "user_id": 1,
            "login": "Alpha",
            "submitted_at": "2026-12-20T00:00:00Z",
            "status": "approve",
            "outcome": "approve",
            "label": "准奏",
            "total": 90,
            "body_hash": "1" * 64,
        }
        s.set_json("applications.json", apps)

    store.update(mutate, message="seed officials and waitlist")


def test_official_defection_dismisses_vacates_and_promotes_best_active_waitlist_candidate() -> None:
    config = BotConfig.load()
    fake = FakeGitHub()
    fake.extra_users["Alpha"] = {"login": "Alpha", "id": 1, "type": "User"}
    fake.extra_users["Beta"] = {"login": "Beta", "id": 2, "type": "User"}
    fake.stargazers = [
        star(2, "Beta", "2026-12-20T00:00:00Z"),
        star(3, "Gamma", "2026-12-20T00:00:00Z"),
        star(4, "Delta", "2026-12-20T00:00:00Z"),
        # Alpha 缺席；EpsilonGhost 不是有效在册臣民（仅候补记录）。
    ]
    for issue in (102, 103, 104):
        fake.issue_active[issue] = {"state": "open", "labels": ["application", "候补"]}
    clock = Clock()
    client = make_client(fake)
    store = StateStore(client, sleep=lambda _s: None)
    seed_officials_and_waitlist(config, store)
    service = StarSnapshotService(config, client, store, MockLLM([]), now_fn=clock.now)

    # 第一次缺失：仅记嫌疑，仍在朝。
    first = service.run()
    assert first.plan.defected == [] and first.plan.dismissed_officials == []
    assert len(store.read().get_json("officials.json")["seats"]["revenue_shangshu"]) == 1

    # 第二次连续缺失：确认叛逃 → 革职 → 空出编制 → 自动递补。
    clock.tick(minutes=10)
    second = service.run()
    assert [d["login"] for d in second.plan.defected] == ["Alpha"]
    assert len(second.plan.dismissed_officials) == 1
    dismissed = second.plan.dismissed_officials[0]
    assert dismissed["position_title"] == "户部尚书" and dismissed["reason"] == "defection"
    # 候补资格：仍 active 且分数最高者。Gamma 与 Delta 同为 92，Delta 更早提交；Beta 88 落选；EpsilonGhost 非 active 排除。
    assert [s["login"] for s in second.plan.successors] == ["Delta"]
    assert second.plan.successors[0]["source"] == "succession"
    assert second.notifications_sent == [104]
    assert second.notifications_failed == []

    snap = store.read()
    # 只有真正空缺的户部尚书被递补；其他 35 个初始空席绝不能被塞人。
    seats = snap.get_json("officials.json")["seats"]
    assert list(seats) == ["revenue_shangshu"]
    assert len(seats["revenue_shangshu"]) == 1
    new_official = seats["revenue_shangshu"][0]
    assert new_official["login"] == "Delta" and new_official["source"] == "succession"
    assert new_official["title"] == "户部尚书" and new_official["user_id"] == 4
    history = snap.get_json("officials.json")["history"]
    assert [h["type"] for h in history] == ["dismissed", "appointed"]
    assert history[0]["login"] == "Alpha" and history[0]["reason"] == "defection"
    assert history[1]["login"] == "Delta" and history[1]["source"] == "succession"

    entries = snap.get_json("waitlist.json")["entries"]
    assert [e["login"] for e in entries] == ["Beta", "EpsilonGhost", "Gamma"]
    apps = snap.get_json("applications.json")["by_issue"]
    delta_app = apps["104"]
    assert delta_app["status"] == "approve" and delta_app["outcome"] == "approve"
    assert delta_app["label"] == "准奏" and delta_app["waitlist"] is False
    assert delta_app["appointment_source"] == "succession"
    assert delta_app["real_office"]["title"] == "户部尚书"
    assert delta_app["succession_notified"] is True
    assert apps["103"]["status"] == "waitlist" and apps["102"]["status"] == "waitlist"

    events = [json.loads(x) for x in snap.get_text("events.jsonl").splitlines()]
    assert [e["type"] for e in events] == ["citizen_defected", "official_dismissed", "official_appointed"]
    assert events[1]["position_title"] == "户部尚书" and events[1]["reason"] == "defection"
    assert events[2]["login"] == "Delta" and events[2]["source"] == "succession" and events[2]["from_waitlist"] is True

    # 原候补 Issue 收到递补批复、加准奏、去候补、关闭完成。
    assert len(fake.comments[104]) == 1
    comment = fake.comments[104][0]["body"]
    assert "吏部递补授官" in comment and "Delta" in comment and "户部尚书" in comment
    assert "surrender-bot:succession issue=104" in comment
    state104 = fake.issue_active[104]
    assert state104["state"] == "closed" and state104["state_reason"] == "completed"
    assert "准奏" in state104["labels"] and "候补" not in state104["labels"]
    assert fake.issue_active[103]["state"] == "open"

    # 再跑一次：不重复递补、不重复评论。
    clock.tick(minutes=10)
    third = service.run()
    assert third.plan.successors == [] and third.plan.defected == []
    assert third.notifications_sent == []
    assert len(fake.comments[104]) == 1


def test_waitlist_candidate_who_defects_is_removed_and_cannot_be_promoted() -> None:
    config = BotConfig.load()
    fake = FakeGitHub()
    fake.extra_users["Alpha"] = {"login": "Alpha", "id": 1, "type": "User"}
    fake.extra_users["Beta"] = {"login": "Beta", "id": 2, "type": "User"}
    # Beta 原本在候补，但本次缺席；Alpha 在位；Gamma/Delta active。
    fake.stargazers = [
        star(3, "Gamma", "2026-12-20T00:00:00Z"),
        star(4, "Delta", "2026-12-20T00:00:00Z"),
    ]
    clock = Clock()
    client = make_client(fake)
    store = StateStore(client, sleep=lambda _s: None)
    seed_officials_and_waitlist(config, store)
    service = StarSnapshotService(config, client, store, MockLLM([]), now_fn=clock.now)
    service.run()
    clock.tick(minutes=10)
    outcome = service.run()
    assert [r["login"] for r in outcome.plan.waitlist_removed] == ["Beta"]
    snap = store.read()
    beta = snap.get_json("citizens.json")["citizens"]["2"]
    assert beta["status"] == "defected" and beta["defection_count"] == 1
    entries = snap.get_json("waitlist.json")["entries"]
    assert "Beta" not in [e["login"] for e in entries]
    beta_app = snap.get_json("applications.json")["by_issue"]["102"]
    assert beta_app["status"] == "withdrawn" and beta_app["outcome"] == "withdrawn"
    assert "候补失效" in beta_app["label"]
    # 空缺席位由仍在册的合格候补递补：Delta（92，早于 Gamma）。
    assert [s["login"] for s in outcome.plan.successors] == ["Delta"]
    events = [json.loads(x) for x in snap.get_text("events.jsonl").splitlines()]
    assert "waitlist_removed" in [e["type"] for e in events]
