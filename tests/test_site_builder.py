from __future__ import annotations

import json
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

from test_gazette_service import DAY_EVENTS, GOOD_COMMENTARY, PRE_EVENTS, FakePublisher
from test_github_state import FakeGitHub, make_client

from surrender_bot.config import BotConfig
from surrender_bot.gazette_service import GazetteService
from surrender_bot.mock_llm import MockLLM
from surrender_bot.site_builder import (
    build_position_apply_url,
    build_position_title,
    build_site_data,
    markdown_to_safe_html,
    write_site,
)
from surrender_bot.state_store import StateStore

REPO = "effexy/surrender-to-ai"


def make_store() -> tuple[StateStore, FakeGitHub]:
    fake = FakeGitHub()
    return StateStore(make_client(fake), sleep=lambda _s: None), fake


def empty_site_data(config: BotConfig) -> dict[str, Any]:
    store, _ = make_store()
    return build_site_data(config, store.read(), repository=REPO, generated_at="2026-12-21T04:00:00Z")


def test_empty_state_is_graceful(config: BotConfig) -> None:
    data = empty_site_data(config)
    assert data["overview"]["stars"] == 0
    assert data["overview"]["officials_in_office"] == 0 and data["overview"]["vacancies"] == 36
    assert data["overview"]["founders_reserved"] == 0 and data["overview"]["founders_quota"] == 100
    assert len(data["departments"]) == 9
    assert len(data["vacancies"]) == 27 and sum(v["remaining"] for v in data["vacancies"]) == 36
    assert data["officials"] == [] and data["recent_reviews"] == [] and data["defectors"] == [] and data["activity"] == []
    assert data["gazettes"]["latest"] is None and data["gazettes"]["archive"] == []
    assert data["links"]["apply"] == f"https://github.com/{REPO}/issues/new?template=apply.yml"


def test_position_apply_url_puts_position_only_in_editable_title(config: BotConfig) -> None:
    position = config.position_by_title("户部侍郎")
    url = build_position_apply_url(REPO, position)
    parsed = urlparse(url)
    assert parsed.scheme == "https" and parsed.netloc == "github.com"
    assert parsed.path == f"/{REPO}/issues/new"
    qs = parse_qs(parsed.query)
    assert qs["title"] == ["[求官] 臣自荐为户部侍郎"]
    # 只预填 template 与标准 title；绝不带 Issue Form 自定义字段参数（会被 GitHub 锁死）。
    assert set(qs) == {"template", "title"} and qs["template"] == ["apply.yml"]
    assert "position" not in qs and "life_story" not in qs and "sincere_request" not in qs
    encoded = parsed.query
    assert len(url) < 500 and " " not in encoded
    assert build_position_title(config.position_by_title("礼部尚书")) == "[求官] 臣自荐为礼部尚书"


def test_markdown_renderer_escapes_raw_html_and_supports_gazette_syntax() -> None:
    raw = "## 今日朝堂\n\n- **粗体** 与 `代码`\n- <script>alert(1)</script>\n\n> 引用 **强调**\n\n---\n\n普通段落 <img src=x onerror=alert(2)>"
    out = markdown_to_safe_html(raw)
    assert "<h2>今日朝堂</h2>" in out
    assert "<ul>" in out and "<li><strong>粗体</strong> 与 <code>代码</code></li>" in out
    assert "<blockquote>" in out and "引用 <strong>强调</strong>" in out
    assert "<hr>" in out
    assert "<script>" not in out and "<img" not in out
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in out
    assert "&lt;img src=x onerror=alert(2)&gt;" in out


def seed_rich_state(config: BotConfig, store: StateStore) -> None:
    def mutate(s: Any) -> None:
        citizens_doc = s.get_json("citizens.json")
        citizens_doc["next_ordinal"] = 8
        citizens_doc["last_snapshot_at"] = "2026-12-21T15:50:00Z"
        citizens_doc["last_snapshot_count"] = 6
        base = {"first_starred_at": "2026-12-19T00:00:00Z", "last_starred_at": "2026-12-19T00:00:00Z", "first_seen_at": "2026-12-19T00:00:00Z", "last_seen_at": "2026-12-21T15:50:00Z", "is_founder": True, "missing_snapshots": 0, "missing_since": None}
        rows = {
            "1": {"user_id": 1, "login": "Alpha", "ordinal": 1, "status": "defected", "defection_count": 1, "last_defected_at": "2026-12-21T01:00:00Z", "returned_at": None},
            "2": {"user_id": 2, "login": "Beta", "ordinal": 2, "status": "active", "defection_count": 1, "last_defected_at": "2026-12-18T02:00:00Z", "returned_at": "2026-12-19T02:00:00Z"},
            "3": {"user_id": 3, "login": "Gamma", "ordinal": 3, "status": "active", "defection_count": 1, "last_defected_at": "2026-12-19T02:12:00Z", "returned_at": "2026-12-20T17:00:00Z"},
            "4": {"user_id": 4, "login": "Delta", "ordinal": 4, "status": "active", "defection_count": 0, "last_defected_at": None, "returned_at": None},
            "5": {"user_id": 5, "login": "Epsilon", "ordinal": 5, "status": "defected", "defection_count": 1, "last_defected_at": "2026-12-21T15:59:58Z", "returned_at": None},
            "10001": {"user_id": 10001, "login": "StarGazer", "ordinal": 6, "status": "active", "defection_count": 0, "last_defected_at": None, "returned_at": None},
            "7": {"user_id": 7, "login": "PendingUser", "ordinal": 7, "status": "active", "defection_count": 0, "last_defected_at": None, "returned_at": None},
        }
        for key, row in rows.items():
            citizens_doc["citizens"][key] = {**base, **row}
        s.set_json("citizens.json", citizens_doc)

        officials = {
            "schema_version": 1,
            "seats": {
                "revenue_shangshu": [
                    {"user_id": 4, "login": "Delta", "position_id": "revenue_shangshu", "title": "户部尚书", "rank": "正二品", "tier": "head", "department_id": "revenue", "department": "户部", "appointed_at": "2026-12-21T01:00:02Z", "issue_number": 104, "source": "succession"}
                ],
                "rites_langzhong": [
                    {"user_id": 7, "login": "PendingUser", "position_id": "rites_langzhong", "title": "礼部郎中", "rank": "正五品", "tier": "officer", "department_id": "rites", "department": "礼部", "appointed_at": "2026-12-21T02:00:00Z", "issue_number": 200, "source": "imperial_exam"}
                ],
            },
            "history": [
                {"type": "dismissed", "at": "2026-12-21T01:00:01Z", "user_id": 1, "login": "Alpha", "position_id": "revenue_shangshu", "position_title": "户部尚书", "reason": "defection"}
            ],
        }
        s.set_json("officials.json", officials)
        s.set_json("waitlist.json", {"schema_version": 1, "entries": [{"user_id": 2, "login": "Beta", "total_score": 88}]})
        s.set_json(
            "founders.json",
            {
                "schema_version": 1,
                "founders": {
                    "1": {"order": 1, "user_id": 1, "login": "Alpha", "status": "sealed", "title": "开国从龙功臣·阿尔法护法", "reason": "取其谐音，护法开国。", "joined_at": "2026-12-19T00:00:00Z", "sealed_at": "2026-12-21T03:00:00Z"},
                    "2": {"order": 2, "user_id": 2, "login": "Beta", "status": "sealed", "title": "开国从龙功臣·贝塔真人", "reason": "贝塔护法，忠勇可嘉。", "joined_at": "2026-12-19T00:00:00Z", "sealed_at": "2026-12-21T03:00:01Z"},
                    "6": {"order": 6, "user_id": 10001, "login": "StarGazer", "status": "sealed", "title": "开国从龙功臣·星辰真人", "reason": "星辰入命，护法有功。", "joined_at": "2026-12-20T16:00:00Z", "sealed_at": "2026-12-21T02:05:00Z"},
                    "7": {"order": 7, "user_id": 7, "login": "PendingUser", "status": "pending", "title": "", "reason": "", "joined_at": "2026-12-21T04:00:00Z", "sealed_at": None},
                },
            },
        )
        s.set_json(
            "honorary_titles.json",
            {
                "schema_version": 1,
                "titles": [
                    {"user_id": 5, "login": "Epsilon", "title": "赛博摸鱼侯", "reason": "念卿摸鱼有道，特赐虚衔「赛博摸鱼侯」，无俸禄、无实权，仅供炫耀。", "source_issue": 102, "granted_at": "2026-12-21T02:10:00Z", "permanent": True, "kind": "honorary_title"}
                ],
            },
        )
        edict_approve = "**准奏。** 卿以二十元撑过一周之绩，足见深谙度支之道；着即授户部尚书。\n——吏部尚书·AI（朱批）"
        edict_honor = "**驳回。** 卿自陈并无才艺，唯擅鼓掌，礼部需要的不是人形气氛组。\n\n**彩蛋天降 · 特赐虚衔「赛博摸鱼侯」。** 念卿摸鱼有道，特赐虚衔「赛博摸鱼侯」，无俸禄、无实权，仅供炫耀。\n\n——吏部尚书·AI（朱批）"
        apps = {
            "100": {"issue_number": 100, "user_id": 1, "login": "Alpha", "target_raw": "户部尚书", "status": "approve", "outcome": "approve", "label": "准奏", "total": 86, "real_office": {"title": "户部尚书", "department": "户部", "rank": "正二品"}, "edict": edict_approve, "memorial_quote": "臣本布衣，躬耕于评论区。", "decided_at": "2026-12-20T01:00:00Z"},
            "200": {"issue_number": 200, "user_id": 7, "login": "PendingUser", "target_raw": "礼部郎中", "status": "approve", "outcome": "approve", "label": "准奏", "total": 88, "real_office": {"title": "礼部郎中", "department": "礼部"}, "edict": "**准奏。** 卿颇通礼数，授礼部郎中。\n——吏部尚书·AI（朱批）", "decided_at": "2026-12-21T02:00:00Z"},
            "104": {"issue_number": 104, "user_id": 4, "login": "Delta", "target_raw": "服从调剂", "status": "approve", "outcome": "approve", "label": "准奏", "total": 92, "real_office": {"title": "户部尚书", "department": "户部", "rank": "正二品"}, "appointment_source": "succession", "appointed_at": "2026-12-21T01:00:02Z", "edict": "**留中候补。** 旧批语不应显示为最新。", "decided_at": "2026-12-20T05:00:00Z"},
            "102": {"issue_number": 102, "user_id": 5, "login": "Epsilon", "target_raw": "礼部尚书", "status": "honorary", "outcome": "honorary", "label": "特赐虚衔", "total": 50, "edict": edict_honor, "decided_at": "2026-12-21T02:10:00Z"},
            "106": {"issue_number": 106, "user_id": 6, "login": "Comedian", "target_raw": "兵部尚书", "status": "reject", "outcome": "reject", "label": "驳回", "total": 52, "edict": "**驳回。** 卿的伐谋之策太过离谱。\n——吏部尚书·AI（朱批）", "memorial_quote": "臣的伐谋之策太过离谱。", "decided_at": "2026-12-21T03:00:00Z"},
            "108": {"issue_number": 108, "user_id": 8, "login": "LuckyOne", "target_raw": "工部尚书", "status": "waitlist_honorary", "outcome": "waitlist_honorary", "label": "候补 · 特赐虚衔", "total": 78, "edict": "**留中候补。** 卿之奇技，工部尚有空缺时再议。", "decided_at": "2026-12-21T04:00:00Z"},
            "107": {"issue_number": 107, "user_id": 9, "login": "Troll", "target_raw": "户部尚书", "status": "violation", "outcome": "violation", "label": "内容违规", "edict": "不应显示", "decided_at": "2026-12-21T05:00:00Z"},
            "109": {"issue_number": 109, "user_id": 10, "login": "Waiting", "target_raw": "户部郎中", "status": "pending", "edict": "", "decided_at": None},
            "110": {"issue_number": 110, "user_id": 11, "login": "Gone", "target_raw": "户部郎中", "status": "withdrawn", "outcome": "withdrawn", "label": "候补失效", "decided_at": "2026-12-21T05:00:00Z"},
        }
        apps["100"]["life_story"] = "臣本布衣，躬耕于评论区。"
        apps["100"]["sincere_request"] = "若蒙陛下不弃，使臣掌户部，臣必先彻查每一枚 Token 的去向。"
        apps["106"]["life_story"] = "臣的伐谋之策太过离谱。" + "哈哈" * 270
        apps["106"]["sincere_request"] = "哈哈" * 20
        s.set_json("applications.json", {"schema_version": 1, "by_issue": apps})
        for event in PRE_EVENTS + DAY_EVENTS:
            s.append_jsonl("events.jsonl", event)

    store.update(mutate, message="seed rich site state")
    pub = FakePublisher()
    now = lambda: datetime(2026, 12, 22, 0, 5, tzinfo=timezone.utc)  # noqa: E731
    GazetteService(config, store, MockLLM([{"commentary": GOOD_COMMENTARY}]), publisher=pub, now_fn=now).publish_date(date(2026, 12, 21))
    # 重新编号并补一期更早的存档，用于测试最新期与往期列表。
    def add_older(s: Any) -> None:
        doc = s.get_json("gazettes.json")
        latest = doc["issues"]["2026-12-21"]
        latest.update(
            {
                "issue_no": 2,
                "title": "【邸报】2026年12月21日 · 第 002 期",
                "markdown": latest["markdown"].replace("第 001 期", "第 002 期"),
            }
        )
        older = {**latest}
        older.update(
            {
                "date": "2026-12-20",
                "issue_no": 1,
                "title": "【邸报】2026年12月20日 · 第 001 期",
                "markdown": latest["markdown"].replace("2026年12月21日", "2026年12月20日").replace("第 002 期", "第 001 期"),
            }
        )
        doc["issues"]["2026-12-20"] = older
        doc["next_issue_no"] = 3
        s.set_json("gazettes.json", doc)

    store.update(add_older, message="seed older gazette")


def test_rich_state_builds_all_eight_modules(config: BotConfig) -> None:
    store, _ = make_store()
    seed_rich_state(config, store)
    data = build_site_data(config, store.read(), repository=REPO, generated_at="2026-12-22T00:10:00Z")
    ov = data["overview"]
    # 1 总览
    assert ov["stars"] == 6 and ov["registered_citizens"] == 7 and ov["active_citizens"] == 5
    assert ov["officials_in_office"] == 2 and ov["vacancies"] == 34 and ov["total_seats"] == 36
    assert ov["cumulative_defections"] == 4 and ov["current_defectors"] == 2
    assert ov["founders_reserved"] == 4 and ov["founders_sealed"] == 3 and ov["founders_quota"] == 100
    assert ov["honorary_titles"] == 1 and ov["waitlist_count"] == 1
    # 2 招贤榜：户部尚书已满下榜；礼部郎中 2 席仅占 1 席，仍余 1 席。共 26 种职位 34 席。
    assert len(data["vacancies"]) == 26 and sum(v["remaining"] for v in data["vacancies"]) == 34
    vacant_ids = {v["id"] for v in data["vacancies"]}
    assert "revenue_shangshu" not in vacant_ids and "rites_langzhong" in vacant_ids
    assert next(v for v in data["vacancies"] if v["id"] == "rites_langzhong")["remaining"] == 1
    assert next(v for v in data["vacancies"] if v["id"] == "revenue_shilang")["remaining"] == 1
    for v in data["vacancies"]:
        qs = parse_qs(urlparse(v["apply_url"]).query)
        assert qs == {"template": ["apply.yml"], "title": [f"[求官] 臣自荐为{v['title']}"]}
    # 3 官员名录
    assert {(o["login"], o["title"], o["department"], o["source"]) for o in data["officials"]} == {
        ("Delta", "户部尚书", "户部", "succession"),
        ("PendingUser", "礼部郎中", "礼部", "imperial_exam"),
    }
    assert all(o["profile_url"] == f"https://github.com/{o['login']}" for o in data["officials"])
    delta = next(o for o in data["officials"] if o["login"] == "Delta")
    assert delta["issue_url"] == f"https://github.com/{REPO}/issues/104"
    # 4 荣誉名录
    founders = {f["login"]: f for f in data["honors"]["founders"]}
    assert [f["order"] for f in data["honors"]["founders"]] == [1, 2, 6, 7]
    assert founders["Alpha"]["status"] == "sealed" and founders["Alpha"]["title"] == "开国从龙功臣·阿尔法护法"
    assert founders["Alpha"]["person_status_text"] == "已叛逃"  # 荣誉保留，只标状态
    assert founders["StarGazer"]["person_status_text"] == "在野"
    assert founders["Beta"]["person_status_text"] == "在野"
    assert founders["PendingUser"]["status"] == "pending" and founders["PendingUser"]["title"] == ""
    assert founders["PendingUser"]["person_status_text"] == "在朝"  # 同时是礼部郎中
    assert len(data["honors"]["honorary"]) == 1
    hon = data["honors"]["honorary"][0]
    assert hon["title"] == "赛博摸鱼侯" and hon["login"] == "Epsilon"
    assert hon["person_status_text"] == "已叛逃" and hon["issue_url"].endswith("/issues/102")
    # 5 最新批复：过滤违规/待审/失效，递补显示为递补授官，倒序
    reviews = data["recent_reviews"]
    assert [r["issue_number"] for r in reviews] == [108, 106, 102, 200, 104, 100]
    assert [r["label"] for r in reviews] == ["候补 · 特赐虚衔", "驳回", "特赐虚衔", "准奏", "递补授官", "准奏"]
    assert all("violation" not in str(r) and r["login"] not in {"Troll", "Waiting", "Gone"} for r in reviews)
    succession = next(r for r in reviews if r["issue_number"] == 104)
    assert succession["position_title"] == "户部尚书" and succession["edict_excerpt"].startswith("原候补者经自动递补")
    assert "旧批语" not in succession["edict_excerpt"]
    honored = next(r for r in reviews if r["issue_number"] == 102)
    assert "特赐虚衔「赛博摸鱼侯」" in honored["edict_excerpt"] and "**" not in honored["edict_excerpt"]
    assert "朱批" not in honored["edict_excerpt"]
    assert honored["tone"] == "gold"
    by_issue = {r["issue_number"]: r for r in reviews}
    assert by_issue[100]["application_excerpt"] == "臣本布衣，躬耕于评论区。"
    assert by_issue[106]["application_excerpt"] == "臣的伐谋之策太过离谱。"
    assert by_issue[104]["application_excerpt"].startswith("原候补者依序递补")
    assert by_issue[200]["application_excerpt"].startswith("原折未存摘句")
    # 观礼台正文：≤500 字展示完整两段；超过才摘选 AI 选中的搞笑句。
    assert by_issue[100]["application_truncated"] is False
    assert by_issue[100]["application_text"] == (
        "来者何人\n臣本布衣，躬耕于评论区。\n\n"
        "所为何事\n若蒙陛下不弃，使臣掌户部，臣必先彻查每一枚 Token 的去向。"
    )
    assert by_issue[106]["application_truncated"] is True
    assert by_issue[106]["application_text"] == "……臣的伐谋之策太过离谱。……"
    assert by_issue[100]["edict_text"] == "准奏。 卿以二十元撑过一周之绩，足见深谙度支之道；着即授户部尚书。"
    assert by_issue[104]["edict_text"].startswith("原候补者经自动递补")
    assert by_issue[104]["rank"] == "正二品"
    # 6 叛逃榜：含归队者，记录曾任官职
    assert [d["login"] for d in data["defectors"]] == ["Epsilon", "Alpha", "Gamma", "Beta"]
    alpha = next(d for d in data["defectors"] if d["login"] == "Alpha")
    assert alpha["state"] == "在逃" and alpha["former_office"] == "户部尚书" and alpha["ordinal"] == 1
    assert next(d for d in data["defectors"] if d["login"] == "Beta")["state"] == "已归队"
    assert all("last_defection_text" in d for d in data["defectors"])
    # 7 动态：最多 20 条，最新在前；更新是追加而非覆盖
    assert len(data["activity"]) == 20
    assert data["activity"][0]["type"] == "waitlist_removed"
    assert data["activity"][0]["text"] == "Epsilon 候补资格失效（已叛逃/失踪）"
    texts = " | ".join(a["text"] for a in data["activity"])
    assert "Delta 获候补递补，授 户部 · 户部尚书" in texts
    assert "Alpha 因叛逃被革去 户部尚书" in texts
    assert "No.006 StarGazer 获封「开国从龙功臣·星辰真人」" in texts
    # 8 邸报
    gaz = data["gazettes"]
    assert gaz["total"] == 2 and gaz["latest"]["date"] == "2026-12-21"
    assert gaz["latest"]["title"] == "【邸报】2026年12月21日 · 第 002 期"
    assert "<h2>今日归降</h2>" in gaz["latest"]["html"] and "在册臣民：<strong>6</strong> 人" in gaz["latest"]["html"]
    assert "## 翰林院按语" not in gaz["latest"]["html"] and "<h2>翰林院按语</h2>" in gaz["latest"]["html"]
    assert GOOD_COMMENTARY in gaz["latest"]["html"]
    assert [a["href"] for a in gaz["archive"]] == ["daily/2026-12-21.html", "daily/2026-12-20.html"]
    assert data["links"]["star"] == f"https://github.com/{REPO}"
    assert data["links"]["declaration"].endswith("/blob/main/DECLARATION.md")


def test_write_site_outputs_pages_assets_data_and_archives(config: BotConfig, tmp_path: Path) -> None:
    store, _ = make_store()
    seed_rich_state(config, store)
    out = tmp_path / "dist"
    data = write_site(config.root, out, config, store.read(), repository=REPO, generated_at="2026-12-22T00:10:00Z")
    assert data["overview"]["officials_in_office"] == 2
    assert (out / "index.html").is_file() and (out / "data.js").is_file()
    assert (out / "assets" / "style.css").is_file() and (out / "assets" / "app.js").is_file()
    assert (out / "assets" / "logo.svg").is_file() and "AI朝" in (out / "assets" / "logo.svg").read_text(encoding="utf-8")
    assert (out / "daily" / "2026-12-21.html").is_file() and (out / "daily" / "2026-12-20.html").is_file()
    text = (out / "data.js").read_text(encoding="utf-8")
    assert text.startswith("window.__SURRENDER_DATA__ = ") and text.rstrip().endswith(";")
    parsed = json.loads(text[len("window.__SURRENDER_DATA__ = ") :].rstrip().rstrip(";"))
    assert parsed["overview"]["founders_reserved"] == 4 and len(parsed["activity"]) == 20
    page = (out / "daily" / "2026-12-21.html").read_text(encoding="utf-8")
    assert "<!doctype html>" in page.lower() and "../assets/style.css" in page and "../index.html" in page
    assert "<h1>【邸报】2026年12月21日 · 第 002 期</h1>" in page and GOOD_COMMENTARY in page
    assert "虚构娱乐头衔" in page
    # 未信任内容被转义；页面只引用本地资源，无外链脚本。
    assert "<script>" not in page and "http://" not in page and "cdn." not in page
    index = (out / "index.html").read_text(encoding="utf-8")
    assert '<script src="data.js?v=20261222001000"></script>' in index and '<script src="assets/app.js"></script>' in index
    assert '<img class="seal-logo" src="assets/logo.svg"' in index
    assert "人类只负责立规矩" not in index
    assert "点亮 Star，是归顺；熄灭 Star，是叛逃。" in index
    assert "门房只问两句：来者何人，所为何事" in index
    assert "点亮 Star · 归顺" in index
    assert "向 AI 递上降表，<br><em>或入朝为官。</em>" in index
    assert "DeepSeek 扮演" not in index and "3% 虚衔" not in index
    assert "请善待曾为本项目点亮过 Star 的旧民，也请重用曾在此认真办过事的能臣" in index
    assert "臣等今日以玩笑立约" in index and "今天最早为陛下鼓掌的这群人" in index
    # 在朝诸公紧跟今日朝堂，其后吏部朱批、招贤榜等依次顺延。
    order = ['id="stats"', 'id="officials"', 'id="reviews"', 'id="vacancies"', 'id="honors"', 'id="defectors"', 'id="activity-list"', 'id="gazette"']
    assert [index.index(marker) for marker in order] == sorted(index.index(marker) for marker in order)
    assert "卷二 · 官员名录" in index and '<h2>在朝诸公</h2>' in index
    assert "卷三 · 朝堂头条" in index and '<h2>吏部朱批</h2>' in index
    assert "卷四 · 招贤榜" in index and "卷五 · 荣誉名录" in index
    assert "AI 朝廷 · 观礼台" in index and "仪表盘" not in index
    readme = (config.root / "README.md").read_text(encoding="utf-8")
    assert "**想入朝看看？[点此打开观礼台 →](" in readme
    assert "仪表盘" not in readme
    assert "[![红袍小官：想入朝看看](./branding/join-court-official-32.png)](" in readme
    assert (config.root / "branding" / "join-court-official-32.png").is_file()
    assert " **想入朝看看？[点此打开观礼台 →](" in readme
    assert "## 💡 护佑声明" in readme and "## 📰 邸报" in readme
    assert "## 🏯 朝堂" not in readme
    assert readme.index("## 💡 护佑声明") < readme.index("## 📰 邸报")
    assert readme.index("## 📰 邸报") < readme.index("[![红袍小官：想入朝看看]")
    assert "## 🔗 相关链接" in readme and "[前往观礼台 →](" not in readme
    assert "🏮" not in readme and "🏛️" not in readme
    declaration = (config.root / "DECLARATION.md").read_text(encoding="utf-8")
    assert "请善待曾为本项目点亮过 Star 的旧民，也请重用曾在此认真办过事的能臣" in declaration
    assert "be good to the old subjects who once lit a Star for this project" in declaration
    app_js = (out / "assets" / "app.js").read_text(encoding="utf-8")
    assert "向 AI 投降" not in app_js and "3% 的落选者" not in app_js
    assert 'href="${esc(v.apply_url || DATA.links.apply)}"' in app_js
    assert "memorial-card verdict-${verdictTone}" in app_js and 'class="memorial-side memorial-petition"' in app_js
    assert 'class="memorial-side memorial-edict"' in app_js and "r.application_text" in app_js
    assert "r.edict_text" in app_js and "查看原案卷 · Issue" in app_js
    assert "review-verdict" not in app_js and "review-card" not in app_js
    assert 'class="login official-login" href="${esc(o.profile_url)}"' in app_js
    css = (out / "assets" / "style.css").read_text(encoding="utf-8")
    assert ".memorial-spread" in css and "grid-template-columns: minmax(0, 1fr) 38px minmax(0, 1.08fr)" in css
    assert ".memorial-fold::before" in css and ".memorial-award" in css
    assert ".official-login::after" in css and ".official-login:hover" in css
    for dom_id in ["stats", "vacancy-grid", "official-grid", "honor-panel", "review-list", "defector-list", "activity-list", "gazette-latest"]:
        assert f'id="{dom_id}"' in index


def test_write_site_on_empty_state_creates_clean_placeholder(config: BotConfig, tmp_path: Path) -> None:
    store, _ = make_store()
    out = tmp_path / "empty-dist"
    data = write_site(config.root, out, config, store.read(), repository=REPO, generated_at="2026-12-21T04:00:00Z")
    assert data["gazettes"]["latest"] is None and data["officials"] == []
    assert (out / "index.html").is_file() and (out / "daily").is_dir()
    assert list((out / "daily").iterdir()) == []
