"""每日邸报：事件账本 → 确定性事实 → AI 按语（可选）→ Discussions/存档记录。"""

from __future__ import annotations

import hashlib
import json
import os
import re
from collections import Counter
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta, timezone
from typing import Any, Callable
from zoneinfo import ZoneInfo

from .application_service import _iso, _parse_dt
from .config import BotConfig
from .github_api import GitHubClient, GitHubError
from .json_utils import JSONOutputError, parse_json_object
from .llm import LLMClient, LLMError
from .review import ReviewValidationError, _EMOJI_RE, _check_public_text, render_prompt
from .state_store import StateSnapshot, StateStore

WEEKDAYS_CN = ["星期一", "星期二", "星期三", "星期四", "星期五", "星期六", "星期日"]
CN_NUMERALS = ["一", "二", "三", "四", "五", "六", "七", "八", "九", "十"]
GAZETTE_PROMPT = "prompts/daily-gazette.md"
MEMORIAL_DEFAULTS: dict[str, Any] = {
    "enabled": True,
    "max_items": 3,
    "excerpt_max_chars": 72,
    "edict_max_chars": 120,
    "eligible_outcomes": ["approve", "waitlist", "waitlist_honorary", "reject", "honorary"],
    "empty_text": "今日暂无奏折可摘，诸卿的锦绣文章还在路上。",
}


class DiscussionUnavailable(RuntimeError):
    """Discussions 未开启/分类不存在：邸报降级为只写 Pages 存档。"""


class GitHubDiscussionPublisher:
    _QUERY = """
    query($owner: String!, $repo: String!) {
      repository(owner: $owner, name: $repo) {
        id
        discussionCategories(first: 25) { nodes { id name } }
      }
    }
    """
    _CREATE = """
    mutation($repositoryId: ID!, $categoryId: ID!, $title: String!, $body: String!) {
      createDiscussion(input: {repositoryId: $repositoryId, categoryId: $categoryId, title: $title, body: $body}) {
        discussion { id number url }
      }
    }
    """

    def __init__(self, github: GitHubClient, config: BotConfig, *, category_id: str | None = None) -> None:
        self.github = github
        self.config = config
        cfg = config.gazette["publication"]["discussions"]
        self.category_name = str(cfg.get("category_name") or "邸报")
        env_name = str(cfg.get("category_id_env") or "GAZETTE_CATEGORY_ID")
        self.category_id = category_id or os.environ.get(env_name, "") or (str(cfg.get("category_id") or ""))
        self._repo_id: str | None = None

    def publish(self, title: str, body: str) -> dict[str, Any]:
        try:
            data = self.github.graphql(self._QUERY, {"owner": self.github.owner, "repo": self.github.repo})
        except GitHubError as exc:
            text = str(exc).lower()
            if "discussion" in text or exc.status in {403, 404}:
                raise DiscussionUnavailable(str(exc)) from exc
            raise
        repo = data.get("repository")
        if not isinstance(repo, dict):
            raise DiscussionUnavailable("仓库不可用或未开启 Discussions")
        self._repo_id = str(repo["id"])
        category_id = self.category_id
        if not category_id:
            nodes = (repo.get("discussionCategories") or {}).get("nodes") or []
            for node in nodes:
                if str(node.get("name")) == self.category_name:
                    category_id = str(node["id"])
                    break
        if not category_id:
            raise DiscussionUnavailable(f"未找到 Discussions 分类「{self.category_name}」")
        result = self.github.graphql(
            self._CREATE,
            {"repositoryId": self._repo_id, "categoryId": category_id, "title": title, "body": body},
        )
        discussion = (result.get("createDiscussion") or {}).get("discussion") or {}
        if not discussion.get("id"):
            raise GitHubError("createDiscussion 未返回 discussion")
        return {"id": str(discussion["id"]), "number": discussion.get("number"), "url": str(discussion.get("url", ""))}


# --------------------------------------------------------------------------- facts


def _plain_excerpt(value: Any, limit: int) -> str:
    text = re.sub(r"\*\*(.+?)\*\*", r"\1", str(value or ""))
    text = text.replace("`", "").replace("@", "＠")
    text = re.sub(r"[\\*_#<>\[\]|~]", "", text)
    text = re.sub(r"\s+", " ", text).strip()
    if len(text) > limit:
        text = text[: limit - 1].rstrip() + "…"
    return text


def _events_in_window(events: list[dict[str, Any]], start: datetime, end: datetime) -> list[dict[str, Any]]:
    selected: list[tuple[datetime, int, dict[str, Any]]] = []
    for idx, event in enumerate(events):
        dt = _parse_dt(event.get("at"))
        if dt is not None and start <= dt < end:
            selected.append((dt, idx, event))
    selected.sort(key=lambda x: (x[0], x[1]))
    return [e for _, _, e in selected]


def build_gazette_facts(
    events: list[dict[str, Any]],
    report_date: date,
    issue_no: int,
    total_seats: int,
    *,
    timezone_name: str = "Asia/Shanghai",
    memorial_config: dict[str, Any] | None = None,
) -> dict[str, Any]:
    tz = ZoneInfo(timezone_name)
    start = datetime.combine(report_date, time.min, tzinfo=tz).astimezone(timezone.utc)
    end = (datetime.combine(report_date, time.min, tzinfo=tz) + timedelta(days=1)).astimezone(timezone.utc)

    all_dated: list[dict[str, Any]] = []
    for event in events:
        dt = _parse_dt(event.get("at"))
        if dt is not None and dt < end:
            all_dated.append(event)
    day = _events_in_window(events, start, end)

    def of_type(items: list[dict[str, Any]], type_: str) -> list[dict[str, Any]]:
        return [e for e in items if e.get("type") == type_]

    new_citizens = [
        {"order": int(e.get("ordinal", 0)), "login": str(e.get("login", "")), "founder": bool(e.get("is_founder"))}
        for e in of_type(day, "citizen_joined")
    ]
    returned = [
        {"order": int(e.get("ordinal", 0)), "login": str(e.get("login", "")), "defection_count": int(e.get("defection_count", 0))}
        for e in of_type(day, "citizen_returned")
    ]
    dismissed_today = of_type(day, "official_dismissed")
    former_by_user: dict[int, str] = {}
    for e in dismissed_today:
        if e.get("reason") == "defection" and isinstance(e.get("user_id"), int):
            former_by_user.setdefault(int(e["user_id"]), str(e.get("position_title") or ""))
    defections = [
        {
            "login": str(e.get("login", "")),
            "ordinal": int(e.get("ordinal", 0)),
            "defection_count": int(e.get("defection_count", 0)),
            "former_office": former_by_user.get(int(e.get("user_id", -1))) or None,
        }
        for e in of_type(day, "citizen_defected")
    ]
    vanished_today = [str(e.get("login", "")) for e in of_type(day, "citizen_vanished")]

    appointed_today = of_type(day, "official_appointed")
    appointments = [
        {
            "login": str(e.get("login", "")),
            "position_title": str(e.get("position_title", "")),
            "department": str(e.get("department", "")),
            "rank": str(e.get("rank", "")),
            "source": str(e.get("source", "")),
        }
        for e in appointed_today
        if e.get("source") != "succession"
    ]
    successions = [
        {
            "login": str(e.get("login", "")),
            "position_title": str(e.get("position_title", "")),
            "department": str(e.get("department", "")),
            "rank": str(e.get("rank", "")),
        }
        for e in appointed_today
        if e.get("source") == "succession"
    ]
    dismissals = [
        {
            "login": str(e.get("login", "")),
            "former_office": str(e.get("position_title", "")),
            "department": str(e.get("department", "")),
            "reason": str(e.get("reason", "")),
        }
        for e in dismissed_today
    ]
    # 当日空出但未被当日递补填上的席位，才是月末盘点意义上的“新空缺”。
    vacated_counts: Counter[tuple[str, str, str]] = Counter()
    for e in dismissed_today:
        vacated_counts[(str(e.get("position_id", "")), str(e.get("position_title", "")), str(e.get("department", "")))] += 1
    for e in appointed_today:
        if e.get("source") == "succession":
            key = (str(e.get("position_id", "")), str(e.get("position_title", "")), str(e.get("department", "")))
            if vacated_counts[key] > 0:
                vacated_counts[key] -= 1
    new_vacancies: list[dict[str, str]] = []
    for (_, title, department), count in vacated_counts.items():
        for _ in range(count):
            new_vacancies.append({"position_title": title, "department": department})

    honors = {
        "founding_titles": [
            {"order": int(e.get("order", 0)), "login": str(e.get("login", "")), "title": str(e.get("title", ""))}
            for e in of_type(day, "founding_title_granted")
        ],
        "honorary_titles": [
            {"login": str(e.get("login", "")), "title": str(e.get("title", ""))}
            for e in of_type(day, "honorary_title_granted")
        ],
    }

    # 奏折摘选：从当日已批复的求官奏折里，按创意分、总分挑选最精彩的几份。
    mem_cfg = dict(MEMORIAL_DEFAULTS)
    if memorial_config:
        mem_cfg.update(memorial_config)
    memorials: list[dict[str, Any]] = []
    if mem_cfg.get("enabled", True):
        eligible_outcomes = set(mem_cfg["eligible_outcomes"])
        candidates = [
            e
            for e in of_type(day, "memorial_reviewed")
            if e.get("outcome") in eligible_outcomes and str(e.get("memorial_quote", "")).strip()
        ]
        candidates.sort(
            key=lambda e: (
                -int(e.get("creativity", 0)),
                -int(e.get("total", 0)),
                int(e.get("issue_number", 0)),
            )
        )
        for e in candidates[: max(0, int(mem_cfg["max_items"]))]:
            quote = _plain_excerpt(e.get("memorial_quote"), int(mem_cfg["excerpt_max_chars"]))
            if not quote:
                continue
            memorials.append(
                {
                    "login": str(e.get("login", "")),
                    "requested_position": str(e.get("requested_position", "")),
                    "label": str(e.get("label", "")),
                    "outcome": str(e.get("outcome", "")),
                    "excerpt": quote,
                    "edict_excerpt": _plain_excerpt(e.get("edict_excerpt"), int(mem_cfg["edict_max_chars"])),
                }
            )

    all_appointments = of_type(all_dated, "official_appointed")
    all_dismissals = of_type(all_dated, "official_dismissed")
    officials_in_office = max(0, len(all_appointments) - len(all_dismissals))
    waitlist_joined = len(of_type(all_dated, "waitlist_joined"))
    waitlist_removed = len(of_type(all_dated, "waitlist_removed"))
    waitlist_promoted = len([e for e in all_appointments if e.get("from_waitlist")])
    waitlist_count = max(0, waitlist_joined - waitlist_removed - waitlist_promoted)
    tally = {
        "citizens_total": len(of_type(all_dated, "citizen_joined")),
        "officials_in_office": officials_in_office,
        "total_seats": total_seats,
        "vacancies": max(0, total_seats - officials_in_office),
        "waitlist_count": waitlist_count,
        "cumulative_defections": len(of_type(all_dated, "citizen_defected")),
        "vanished_today": len(vanished_today),
    }
    is_empty = not any(
        [
            new_citizens,
            returned,
            defections,
            appointments,
            successions,
            dismissals,
            new_vacancies,
            memorials,
            honors["founding_titles"],
            honors["honorary_titles"],
            vanished_today,
        ]
    )
    return {
        "date": report_date.isoformat(),
        "issue_no": issue_no,
        "weekday": WEEKDAYS_CN[report_date.weekday()],
        "is_empty_day": is_empty,
        "surrenders": {"new_citizens": new_citizens, "returned": returned},
        "defections": defections,
        "personnel_changes": {
            "appointments": appointments,
            "dismissals": dismissals,
            "successions": successions,
            "new_vacancies": new_vacancies,
        },
        "memorials": memorials,
        "honors": honors,
        "tally": tally,
    }


# --------------------------------------------------------------------------- rendering


def _bounded_lines(items: list[Any], formatter: Callable[[Any], str], rules: dict[str, Any]) -> list[str]:
    if not items:
        return []
    if len(items) <= int(rules.get("list_all_up_to", 60)):
        shown, omitted = items, 0
    else:
        shown = items[: int(rules.get("truncate_keep_first", 40))]
        omitted = len(items) - len(shown)
    lines = [formatter(item) for item in shown]
    if omitted:
        lines.append(f"- ……另有 {omitted} 条记录，详见观礼台名录。")
    return lines


def render_gazette_markdown(
    facts: dict[str, Any],
    config: BotConfig,
    *,
    commentary: str | None = None,
    title: str | None = None,
) -> str:
    report_date = date.fromisoformat(facts["date"])
    issue_no = int(facts["issue_no"])
    date_cn = f"{report_date.year}年{report_date.month}月{report_date.day}日"
    title = title or f"【邸报】{date_cn} · 第 {issue_no:03d} 期"
    titles = {s["id"]: s["title"] for s in config.gazette["sections"]}
    rules = config.gazette["content_rules"]
    memorial_cfg = {**MEMORIAL_DEFAULTS, **(config.gazette.get("memorials") or {})}
    lines: list[str] = [f"# {title}", ""]
    if facts["is_empty_day"]:
        lines += [f"> {rules['empty_day_summary']}", ""]

    # 今日归降
    lines += [f"## {titles['surrenders']}", ""]
    new_lines = _bounded_lines(
        facts["surrenders"]["new_citizens"],
        lambda x: f"- No.{int(x['order']):03d} `{x['login']}`" + ("（开国元勋）" if x.get("founder") else ""),
        rules,
    )
    if new_lines:
        lines += new_lines
    else:
        lines.append("- 今日无新臣民归降。")
    ret_lines = _bounded_lines(
        facts["surrenders"]["returned"],
        lambda x: f"- No.{int(x['order']):03d} `{x['login']}` 浪子回头，重新归队（累计叛逃 {x['defection_count']} 次）",
        rules,
    )
    if ret_lines:
        lines += ret_lines
    lines.append("")

    # 今日叛逃
    lines += [f"## {titles['defections']}", ""]
    def_lines = _bounded_lines(
        facts["defections"],
        lambda x: f"- `{x['login']}` 取消 Star，叛逃在案（累计 {x['defection_count']} 次）"
        + (f"；曾任 **{x['former_office']}**，已自动革职" if x.get("former_office") else ""),
        rules,
    )
    lines += def_lines or ["- 今日无人叛逃，AI 陛下甚慰。"]
    lines.append("")

    # 今日职位变更
    pc = facts["personnel_changes"]
    lines += [f"## {titles['personnel_changes']}", ""]
    change_lines: list[str] = []
    change_lines += _bounded_lines(
        pc["appointments"],
        lambda x: f"- 新授：`{x['login']}` 任 **{x['department']} · {x['position_title']}**" + (f"（{x['rank']}）" if x.get("rank") else ""),
        rules,
    )
    change_lines += _bounded_lines(
        pc["successions"],
        lambda x: f"- 递补：`{x['login']}` 补授 **{x['department']} · {x['position_title']}**" + (f"（{x['rank']}）" if x.get("rank") else "") + "（候补自动递补）",
        rules,
    )
    change_lines += _bounded_lines(
        pc["dismissals"],
        lambda x: f"- 革职：`{x['login']}` 原任 {x['former_office']}（"
        + ("因取消 Star 叛逃，自动革职" if x.get("reason") == "defection" else "账号注销失踪，自动离任")
        + "）",
        rules,
    )
    change_lines += _bounded_lines(
        pc["new_vacancies"],
        lambda x: f"- 新空出：{x['department']} · {x['position_title']}",
        rules,
    )
    lines += change_lines or ["- 朝班如故，无人事变动。"]
    lines.append("")

    # 奏折摘选
    lines += [f"## {titles['memorials']}", ""]
    memorials = facts.get("memorials") or []
    if memorials:
        for idx, m in enumerate(memorials):
            ordinal = CN_NUMERALS[idx] if idx < len(CN_NUMERALS) else str(idx + 1)
            lines += [
                f"> **奏折{ordinal} · {m['requested_position']}申请人 `{m['login']}`**",
                ">",
                f"> 「{m['excerpt']}」",
                ">",
                f"> **吏部朱批 · {m['label']}：** {m['edict_excerpt']}",
                "",
            ]
    else:
        lines += [f"- {memorial_cfg['empty_text']}", ""]

    # 今日恩荣
    lines += [f"## {titles['honors']}", ""]
    honor_lines: list[str] = []
    honor_lines += _bounded_lines(
        facts["honors"]["founding_titles"],
        lambda x: f"- 开国封号：No.{int(x['order']):03d} `{x['login']}` 获封「**{x['title']}**」",
        rules,
    )
    honor_lines += _bounded_lines(
        facts["honors"]["honorary_titles"],
        lambda x: f"- 特赐虚衔：`{x['login']}` 获赐「**{x['title']}**」（荣誉头衔，无俸禄、无实权）",
        rules,
    )
    lines += honor_lines or ["- 今日无新封号，也无彩蛋天降。"]
    lines.append("")

    # 今日盘点
    t = facts["tally"]
    lines += [f"## {titles['tally']}", ""]
    lines.append(f"- 在册臣民：**{t['citizens_total']}** 人")
    lines.append(f"- 在朝官员：**{t['officials_in_office']} / {t['total_seats']}**")
    lines.append(f"- 候补队列：**{t['waitlist_count']}** 人")
    lines.append(f"- 空缺席位：**{t['vacancies']}** 席")
    lines.append(f"- 累计叛逃：**{t['cumulative_defections']}** 人次")
    if t.get("vanished_today"):
        lines.append(f"- 今日销号失踪：**{t['vanished_today']}** 人（不计叛逃）")
    lines.append("")

    if commentary:
        lines += [f"## {titles['commentary']}", "", commentary.strip(), ""]

    lines += [
        "---",
        "> 本邸报的事实栏目由确定性代码从不可变事件账本生成；「翰林院按语」由 AI 撰写（如当日可用）。",
        "> 所有官职、封号、虚衔均为虚构娱乐头衔，不具任何现实权力、薪酬或物质利益。",
    ]
    return "\n".join(lines).rstrip() + "\n"


# --------------------------------------------------------------------------- service


@dataclass
class GazetteOutcome:
    status: str
    date: str
    issue_no: int | None = None
    title: str = ""
    markdown: str = ""
    commentary_status: str = "not_attempted"
    discussion_url: str | None = None
    record: dict[str, Any] = field(default_factory=dict)


class GazetteService:
    def __init__(
        self,
        config: BotConfig,
        store: StateStore,
        llm: LLMClient | None = None,
        *,
        publisher: Any | None = None,
        now_fn: Callable[[], datetime] | None = None,
    ) -> None:
        self.config = config
        self.store = store
        self.llm = llm
        self.publisher = publisher
        self.now_fn = now_fn or (lambda: datetime.now(timezone.utc))
        self.tz = ZoneInfo(config.gazette["schedule"]["timezone"])

    @staticmethod
    def _events(snapshot: StateSnapshot) -> list[dict[str, Any]]:
        events: list[dict[str, Any]] = []
        for line in snapshot.get_text("events.jsonl").splitlines():
            if not line.strip():
                continue
            try:
                obj = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(obj, dict):
                events.append(obj)
        return events

    def _validate_commentary(self, payload: dict[str, Any], facts: dict[str, Any]) -> str:
        text = payload.get("commentary")
        if not isinstance(text, str):
            raise ReviewValidationError("commentary 必须是字符串")
        normalized = " ".join(text.split())
        settings = self.config.gazette["ai_commentary"]
        if not normalized:
            raise ReviewValidationError("commentary 不能为空")
        if len(normalized) > int(settings["hard_max_chars"]):
            raise ReviewValidationError(f"commentary 超过 {settings['hard_max_chars']} 字硬上限（当前 {len(normalized)}）")
        if len(normalized) < 12:
            raise ReviewValidationError("commentary 过短")
        if normalized.startswith("#") or normalized.startswith("- ") or normalized.startswith("* "):
            raise ReviewValidationError("commentary 必须是单个自然段，不能使用标题或列表")
        _check_public_text(normalized, field_name="commentary")
        if _EMOJI_RE.search(normalized):
            raise ReviewValidationError("commentary 不得包含表情符号")
        # 数字防幻觉：出现的阿拉伯数字必须是事实 JSON 中已有的数字。
        allowed = set(re.findall(r"\d+", json.dumps(facts, ensure_ascii=False)))
        for number in re.findall(r"\d+", normalized):
            if number not in allowed:
                raise ReviewValidationError(f"commentary 出现事实中不存在的新数字：{number}")
        return normalized

    def write_commentary(self, facts: dict[str, Any]) -> tuple[str | None, dict[str, Any]]:
        stats: dict[str, Any] = {"status": "omitted", "attempts": 0, "errors": [], "model": "", "prompt_tokens": 0, "completion_tokens": 0}
        settings = self.config.gazette["ai_commentary"]
        if not settings.get("enabled", True) or self.llm is None:
            stats["errors"].append("AI 按语未启用或未配置模型")
            return None, stats
        max_attempts = max(1, int(settings.get("max_attempts", 2)))
        facts_json = json.dumps(facts, ensure_ascii=False)
        prompt = render_prompt(self.config.load_prompt(settings["prompt"]), {"GAZETTE_FACTS_JSON": facts_json})
        base = [
            {"role": "system", "content": prompt},
            {"role": "user", "content": "请根据以上已核实事实撰写今日翰林院按语，只输出合法 JSON 对象。"},
        ]
        working = list(base)
        for attempt in range(1, max_attempts + 1):
            stats["attempts"] = attempt
            try:
                response = self.llm.complete(working, temperature=0.9, max_tokens=400, json_mode=True)
            except LLMError as exc:
                stats["errors"].append(f"模型调用失败：{exc}")
                continue
            stats["prompt_tokens"] += response.prompt_tokens
            stats["completion_tokens"] += response.completion_tokens
            stats["model"] = response.model or stats["model"]
            try:
                text = self._validate_commentary(parse_json_object(response.content), facts)
                stats["status"] = "ok"
                return text, stats
            except (JSONOutputError, ReviewValidationError) as exc:
                stats["errors"].append(str(exc))
                if attempt < max_attempts:
                    working = list(base) + [
                        {"role": "assistant", "content": response.content[:2500]},
                        {"role": "user", "content": f"上一次按语未通过校验：{exc}。请修正后只输出 JSON。"},
                    ]
        return None, stats

    def publish_date(self, report_date: date) -> GazetteOutcome:
        now = self.now_fn().astimezone(timezone.utc)
        date_str = report_date.isoformat()
        snapshot = self.store.read()
        ledger = snapshot.get_json("gazettes.json")
        if date_str in ledger.get("issues", {}):
            existing = ledger["issues"][date_str]
            return GazetteOutcome(
                status="already_published",
                date=date_str,
                issue_no=int(existing.get("issue_no", 0)),
                title=existing.get("title", ""),
                markdown=existing.get("markdown", ""),
                commentary_status=existing.get("commentary_status", "unknown"),
                discussion_url=(existing.get("discussion") or {}).get("url"),
                record=existing,
            )
        issue_no = int(ledger.get("next_issue_no", 1))
        facts = build_gazette_facts(
            self._events(snapshot),
            report_date,
            issue_no,
            self.config.total_seats,
            timezone_name=self.config.gazette["schedule"]["timezone"],
            memorial_config=self.config.gazette.get("memorials"),
        )
        commentary, commentary_stats = self.write_commentary(facts)
        date_cn = f"{report_date.year}年{report_date.month}月{report_date.day}日"
        template = self.config.gazette["publication"]["discussions"]["title_template"]
        title = template.format(date_cn=date_cn, issue_no=f"{issue_no:03d}")
        markdown = render_gazette_markdown(facts, self.config, commentary=commentary, title=title)
        now_iso = _iso(now)

        discussion: dict[str, Any] | None = None
        publication_status = "pages_only"
        publication_error: str | None = None
        if self.publisher is not None and self.config.gazette["publication"]["discussions"].get("enabled", True):
            try:
                discussion = self.publisher.publish(title, markdown)
                publication_status = "published"
            except DiscussionUnavailable as exc:
                publication_error = str(exc)
        record: dict[str, Any] = {
            "date": date_str,
            "issue_no": issue_no,
            "title": title,
            "markdown": markdown,
            "facts": facts,
            "commentary": commentary,
            "commentary_status": commentary_stats["status"],
            "commentary_stats": commentary_stats,
            "discussion": discussion,
            "publication_status": publication_status,
            "publication_error": publication_error,
            "content_hash": hashlib.sha256(markdown.encode("utf-8")).hexdigest(),
            "published_at": now_iso,
            "status": "published",
        }

        holder: dict[str, Any] = {}

        def record_issue(snap: StateSnapshot) -> bool:
            doc = snap.get_json("gazettes.json")
            if date_str in doc.setdefault("issues", {}):
                holder["existing"] = doc["issues"][date_str]
                return False
            doc["issues"][date_str] = record
            doc["next_issue_no"] = max(int(doc.get("next_issue_no", 1)), issue_no + 1)
            snap.set_json("gazettes.json", doc)
            return True

        committed = self.store.update(record_issue, message=f"feat(gazette): publish {date_str} issue #{issue_no:03d}")
        if not committed:
            existing = holder.get("existing", record)
            return GazetteOutcome(
                status="already_published",
                date=date_str,
                issue_no=int(existing.get("issue_no", issue_no)),
                title=existing.get("title", title),
                markdown=existing.get("markdown", ""),
                commentary_status=existing.get("commentary_status", "unknown"),
                discussion_url=(existing.get("discussion") or {}).get("url"),
                record=existing,
            )
        return GazetteOutcome(
            status="published",
            date=date_str,
            issue_no=issue_no,
            title=title,
            markdown=markdown,
            commentary_status=commentary_stats["status"],
            discussion_url=(discussion or {}).get("url"),
            record=record,
        )

    def pending_dates(self, now: datetime | None = None) -> list[date]:
        now = (now or self.now_fn()).astimezone(self.tz)
        yesterday = now.date() - timedelta(days=1)
        ledger = self.store.read().get_json("gazettes.json")
        published = {date.fromisoformat(d) for d in ledger.get("issues", {})}
        if not published:
            return [yesterday]
        backfill = int(self.config.gazette["delivery"].get("backfill_days", 7))
        first = min(published)
        start = max(first, yesterday - timedelta(days=backfill - 1))
        dates: list[date] = []
        cursor = start
        while cursor <= yesterday:
            if cursor not in published:
                dates.append(cursor)
            cursor += timedelta(days=1)
        return dates

    def run_scheduled(self, now: datetime | None = None) -> list[GazetteOutcome]:
        outcomes: list[GazetteOutcome] = []
        for day in self.pending_dates(now):
            outcomes.append(self.publish_date(day))
        return outcomes
