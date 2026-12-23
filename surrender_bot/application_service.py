"""Issue 事件应用服务：预检 → AI 审核 → state 分支落账 → 评论/标签/关闭。"""

from __future__ import annotations

import hashlib
import json
import re
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

from .config import BotConfig
from .github_api import GitHubClient
from .issue_form import parse_issue_form
from .labels import FINAL_APPLICATION_LABELS, LABEL_STYLES
from .llm import LLMClient
from .review import (
    Applicant,
    HonoraryOutcome,
    ReviewEngine,
    ReviewResult,
    ReviewUnavailable,
    check_applicant_eligibility,
)
from .state_store import StateSnapshot, StateStore

FINAL_OUTCOMES = {"approve", "reject", "violation", "honorary", "waitlist", "waitlist_honorary"}
ACTIVE_HOLD_STATUSES = {"pending", "waitlist", "waitlist_honorary"}
COOLDOWN_STATUSES = {"reject", "honorary", "violation"}


class SeatRace(RuntimeError):
    """落账瞬间目标编制已满或申请人已在朝，需要基于最新状态重新评审。"""


@dataclass
class ServiceOutcome:
    status: str
    issue_number: int | None = None
    detail: str = ""
    result: ReviewResult | None = None
    data: dict[str, Any] = field(default_factory=dict)


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def _parse_dt(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _body_hash(body: str) -> str:
    normalized = body.replace("\r\n", "\n").replace("\r", "\n").encode("utf-8")
    return hashlib.sha256(normalized).hexdigest()


def _label_names(issue: dict[str, Any]) -> list[str]:
    labels = issue.get("labels") or []
    return [str(item.get("name")) if isinstance(item, dict) else str(item) for item in labels]


def marker_for(kind: str, issue_number: int, body_hash: str) -> str:
    return f"<!-- surrender-bot:{kind} issue={issue_number} body={body_hash[:16]} -->"


def _plain_public_excerpt(value: Any, limit: int) -> str:
    """把将刊入邸报的用户/AI 文本压成单行纯文本：去 Markdown 控制符、去 @ 提醒、截断。"""
    text = str(value or "")
    text = re.sub(r"\*\*(.+?)\*\*", r"\1", text)
    text = text.replace("——吏部尚书·AI（朱批）", "").replace("——吏部尚书·AI", "")
    text = text.replace("`", "").replace("@", "＠")
    text = re.sub(r"[\\*_#<>\[\]|~]", "", text)
    text = re.sub(r"\s+", " ", text).strip()
    if len(text) > limit:
        text = text[: limit - 1].rstrip() + "…"
    return text


class ApplicationService:
    def __init__(
        self,
        config: BotConfig,
        github: GitHubClient,
        store: StateStore,
        llm: LLMClient,
        *,
        roll_source: Callable[[int], int] | None = None,
        now_fn: Callable[[], datetime] | None = None,
        sleeper: Callable[[float], None] = time.sleep,
    ) -> None:
        self.config = config
        self.github = github
        self.store = store
        self.llm = llm
        self.roll_source = roll_source
        self.now_fn = now_fn or (lambda: datetime.now(timezone.utc))
        self.sleeper = sleeper

    # ------------------------------------------------------------------ GitHub side effects
    def _has_marker(self, issue_number: int, marker: str) -> bool:
        for comment in self.github.list_issue_comments(issue_number):
            if marker in str(comment.get("body", "")):
                return True
        return False

    def _comment_once(self, issue_number: int, marker: str, body: str) -> bool:
        if self._has_marker(issue_number, marker):
            return False
        self.github.create_comment(issue_number, body.rstrip() + "\n\n" + marker)
        return True

    def _close_unaccepted(self, issue_number: int, label: str) -> None:
        self.github.add_labels(issue_number, [label])
        self.github.remove_label(issue_number, "待审")
        self.github.set_issue_state(issue_number, "closed", "not_planned")

    # ------------------------------------------------------------------ early exits
    def _handle_form_invalid(self, issue_number: int, login: str, errors: list[str], body_hash: str) -> ServiceOutcome:
        marker = marker_for("form-invalid", issue_number, body_hash)
        lines = [
            "### 吏部退件 · 表单有误",
            "",
            f"足下 `{login}` 的申请表未能通过格式预检，本次未送 AI 评审：",
            "",
        ]
        lines += [f"- {message}" for message in errors]
        lines += ["", "请修正后通过「求官申请」表单重新提交。"]
        self._comment_once(issue_number, marker, "\n".join(lines))
        self._close_unaccepted(issue_number, "表单有误")
        return ServiceOutcome("form_invalid", issue_number, "；".join(errors))

    def _handle_precheck(self, issue_number: int, login: str, issues: list[Any], body_hash: str) -> ServiceOutcome:
        marker = marker_for("precheck", issue_number, body_hash)
        lines = [
            "### 吏部退件 · 暂未受理",
            "",
            f"足下 `{login}` 的求官申请未进入 AI 评审：",
            "",
        ]
        lines += [f"- {item.message}" for item in issues]
        lines += ["", "解决后可重新提交 Issue。所有官职均为虚构娱乐头衔，无任何现实权力。"]
        self._comment_once(issue_number, marker, "\n".join(lines))
        self._close_unaccepted(issue_number, "未受理")
        return ServiceOutcome("precheck_rejected", issue_number, "；".join(i.code for i in issues))

    # ------------------------------------------------------------------ state helpers
    @staticmethod
    def _existing_titles(snapshot: StateSnapshot) -> list[str]:
        titles: list[str] = []
        founders = snapshot.get_json("founders.json").get("founders", {})
        if isinstance(founders, dict):
            for item in founders.values():
                if isinstance(item, dict) and item.get("title"):
                    titles.append(str(item["title"]))
        for item in snapshot.get_json("honorary_titles.json").get("titles", []):
            if isinstance(item, dict) and item.get("title"):
                titles.append(str(item["title"]))
        return titles

    @staticmethod
    def _occupied_seats(snapshot: StateSnapshot) -> dict[str, int]:
        seats = snapshot.get_json("officials.json").get("seats", {})
        return {str(pid): len(members) for pid, members in seats.items() if isinstance(members, list)}

    def _mark_pending(
        self,
        issue_number: int,
        login: str,
        user_id: int,
        application: Any,
        body_hash: str,
        submitted_at: datetime,
        now: datetime,
    ) -> None:
        target = self.config.resolve_target(application.position_raw)
        is_adjustment = bool(target and target.get("adjustment"))
        position_id = None if is_adjustment else self.config.position_by_title(application.position_raw).id

        def mutate(snapshot: StateSnapshot) -> None:
            apps = snapshot.get_json("applications.json")
            existing = apps["by_issue"].get(str(issue_number))
            if existing and existing.get("status") in FINAL_OUTCOMES:
                return
            apps["by_issue"][str(issue_number)] = {
                "issue_number": issue_number,
                "user_id": user_id,
                "login": login,
                "submitted_at": (existing or {}).get("submitted_at", _iso(submitted_at)),
                "recorded_at": (existing or {}).get("recorded_at", _iso(now)),
                "last_pending_at": _iso(now),
                "status": "pending",
                "body_hash": body_hash,
                "target_raw": application.position_raw,
                "accept_adjustment": is_adjustment,
                "position_id": position_id,
                # 保留申请人的完整两段原文，供观礼台直接展示（仍来自已清洗的表单字段）。
                "life_story": application.life_story,
                "sincere_request": application.sincere_request,
            }
            snapshot.set_json("applications.json", apps)

        self.store.update(mutate, message=f"chore(state): application #{issue_number} pending")

    def _finalize_mutation(self, snapshot: StateSnapshot, result: ReviewResult, issue_number: int, now: datetime) -> None:
        apps = snapshot.get_json("applications.json")
        existing = apps["by_issue"].get(str(issue_number))
        if existing and existing.get("status") in FINAL_OUTCOMES:
            return
        record = dict(existing or {})
        now_iso = _iso(now)

        officials = snapshot.get_json("officials.json")
        seats = officials.setdefault("seats", {})
        history = officials.setdefault("history", [])
        waitlist = snapshot.get_json("waitlist.json")
        entries = waitlist.setdefault("entries", [])
        honorary_doc = snapshot.get_json("honorary_titles.json")
        titles = honorary_doc.setdefault("titles", [])

        if result.outcome == "approve":
            assert result.real_office is not None
            office = result.real_office
            pid = str(office["position_id"])
            position = self.config.position_by_id(pid)
            current = seats.setdefault(pid, [])
            if len(current) >= position.capacity:
                raise SeatRace(f"职位 {pid} 在落账时已满")
            for members in seats.values():
                if any(int(m.get("user_id", -1)) == int(record.get("user_id", -2)) for m in members):
                    raise SeatRace("申请人已在朝为官")
            appointment = {
                "user_id": record["user_id"],
                "login": record["login"],
                "position_id": pid,
                "title": office["title"],
                "rank": office["rank"],
                "tier": office["tier"],
                "department_id": office["department_id"],
                "department": office["department"],
                "appointed_at": now_iso,
                "issue_number": issue_number,
                "source": "imperial_exam",
            }
            current.append(appointment)
            history.append({"type": "appointed", "at": now_iso, **{k: v for k, v in appointment.items() if k not in {"appointed_at"}}})

        if result.waitlist and result.outcome in {"waitlist", "waitlist_honorary"}:
            if not any(int(e.get("issue_number", -1)) == issue_number for e in entries):
                target = self.config.resolve_target(result.requested_position)
                accept_adjustment = bool(target and target.get("adjustment"))
                entries.append(
                    {
                        "user_id": record["user_id"],
                        "login": record["login"],
                        "position_id": None if accept_adjustment else self.config.position_by_title(result.requested_position).id,
                        "target_raw": result.requested_position,
                        "accept_adjustment": accept_adjustment,
                        "total_score": result.raw.total,
                        "submitted_at": record.get("submitted_at", now_iso),
                        "issue_number": issue_number,
                    }
                )

        if result.honorary.granted:
            if not any(int(t.get("source_issue", -1)) == issue_number for t in titles):
                titles.append(
                    {
                        "user_id": record["user_id"],
                        "login": record["login"],
                        "title": result.honorary.title,
                        "reason": result.honorary.reason,
                        "source_issue": issue_number,
                        "granted_at": now_iso,
                        "permanent": True,
                        "kind": "honorary_title",
                    }
                )

        # ---- event ledger（邸报/观礼台的唯一事实来源） ----
        base_event = {"at": now_iso, "issue_number": issue_number, "login": record["login"], "user_id": record["user_id"]}
        is_public_review = result.outcome != "violation"
        memorial_quote = _plain_public_excerpt(result.raw.memorial_quote, 100) if is_public_review else ""
        edict_excerpt = _plain_public_excerpt(result.edict, 160) if is_public_review else ""
        if is_public_review and memorial_quote:
            snapshot.append_jsonl(
                "events.jsonl",
                {
                    **base_event,
                    "type": "memorial_reviewed",
                    "requested_position": result.requested_position,
                    "outcome": result.outcome,
                    "label": result.label,
                    "total": result.raw.total,
                    "creativity": result.raw.scores["creativity"],
                    "communication": result.raw.scores["communication"],
                    "memorial_quote": memorial_quote,
                    "edict_excerpt": edict_excerpt,
                },
            )
        if result.outcome == "approve" and result.real_office:
            snapshot.append_jsonl(
                "events.jsonl",
                {
                    **base_event,
                    "type": "official_appointed",
                    "position_id": result.real_office["position_id"],
                    "position_title": result.real_office["title"],
                    "rank": result.real_office["rank"],
                    "department": result.real_office["department"],
                    "source": "imperial_exam",
                },
            )
        if result.waitlist and result.outcome in {"waitlist", "waitlist_honorary"}:
            snapshot.append_jsonl("events.jsonl", {**base_event, "type": "waitlist_joined", "requested_position": result.requested_position})
        if result.honorary.granted:
            snapshot.append_jsonl(
                "events.jsonl",
                {**base_event, "type": "honorary_title_granted", "title": result.honorary.title},
            )

        record.update(
            {
                "status": result.outcome,
                "outcome": result.outcome,
                "label": result.label,
                "preliminary_outcome": result.preliminary_outcome,
                "decided_at": now_iso,
                "scores": result.raw.scores,
                "total": result.raw.total,
                "model": result.raw.model,
                "attempts": result.raw.attempts,
                "prompt_tokens": result.raw.prompt_tokens,
                "completion_tokens": result.raw.completion_tokens,
                "latency_ms": result.raw.latency_ms,
                "real_office": result.real_office,
                "waitlist": result.waitlist,
                "honorary": {
                    "status": result.honorary.status,
                    "hit": result.honorary.hit,
                    "title": result.honorary.title if result.honorary.granted else "",
                },
                "edict": result.edict if result.outcome != "violation" else "",
                "memorial_quote": memorial_quote,
            }
        )
        apps["by_issue"][str(issue_number)] = record

        snapshot.set_json("applications.json", apps)
        snapshot.set_json("officials.json", officials)
        snapshot.set_json("waitlist.json", waitlist)
        snapshot.set_json("honorary_titles.json", honorary_doc)
        snapshot.append_jsonl(
            "reviews.jsonl",
            {
                "at": now_iso,
                "event": "review",
                "issue_number": issue_number,
                "login": record["login"],
                "user_id": record["user_id"],
                "body_hash": record.get("body_hash"),
                "outcome": result.outcome,
                "label": result.label,
                "preliminary_outcome": result.preliminary_outcome,
                "scores": result.raw.scores,
                "total": result.raw.total,
                "model": result.raw.model,
                "attempts": result.raw.attempts,
                "prompt_tokens": result.raw.prompt_tokens,
                "completion_tokens": result.raw.completion_tokens,
                "latency_ms": result.raw.latency_ms,
                "memorial_quote": memorial_quote,
                "honorary": {
                    "eligible": result.honorary.eligible,
                    "hit": result.honorary.hit,
                    "roll": result.honorary.roll,
                    "threshold": result.honorary.threshold,
                    "status": result.honorary.status,
                    "title": result.honorary.title if result.honorary.granted else "",
                },
            },
        )

    # ------------------------------------------------------------------ main handler
    def handle_issue_event(self, event: dict[str, Any]) -> ServiceOutcome:
        issue = event.get("issue")
        if not isinstance(issue, dict):
            return ServiceOutcome("skipped", detail="事件不含 issue")
        action = str(event.get("action") or event.get("__action") or "")
        if action not in {"opened", "edited"}:
            return ServiceOutcome("skipped", issue.get("number"), f"忽略 action={action}")
        issue_number = int(issue["number"])
        labels = _label_names(issue)
        if "application" not in labels:
            return ServiceOutcome("skipped", issue_number, "非 application 标签的 Issue")
        if any(lbl in FINAL_APPLICATION_LABELS for lbl in labels):
            return ServiceOutcome("skipped", issue_number, "已有最终标签，忽略重复事件")
        if issue.get("state") == "closed":
            return ServiceOutcome("skipped", issue_number, "Issue 已关闭")
        author = issue.get("user") or {}
        author_login = str(author.get("login") or "")
        body = issue.get("body") or ""
        hash_ = _body_hash(body)

        # 状态幂等：已落账的 Issue 不再重复审核/评论。
        pre_state = self.store.read()
        existing_record = pre_state.get_json("applications.json")["by_issue"].get(str(issue_number))
        if existing_record and existing_record.get("status") in FINAL_OUTCOMES:
            return ServiceOutcome("skipped", issue_number, "state 中已有最终结论")
        if existing_record and existing_record.get("body_hash") != hash_ and action == "edited":
            return ServiceOutcome("skipped", issue_number, "申请已进入审核/已批复，编辑不改变本次申请")

        self.github.ensure_labels(LABEL_STYLES)
        parsed = parse_issue_form(body, self.config, title=str(issue.get("title") or ""))
        if not parsed.ok:
            return self._handle_form_invalid(issue_number, author_login, parsed.errors, hash_)

        now = self.now_fn().astimezone(timezone.utc)
        try:
            user_info = self.github.get_user(author_login)
        except Exception as exc:  # 网络/限流等由上层工作流重跑，不误判申请人
            raise RuntimeError(f"获取申请人 GitHub 信息失败：{exc}") from exc
        user_id = int(user_info["id"])
        created_at = _parse_dt(user_info.get("created_at"))
        age_days = max(0, (now - created_at).days) if created_at else 0
        is_starred = self.github.get_star(str(user_info["login"])) is not None
        applicant = Applicant(
            login=str(user_info["login"]),
            user_id=user_id,
            display_name=user_info.get("name"),
            account_age_days=age_days,
            account_type=str(user_info.get("type") or "User"),
            is_starred=is_starred,
        )

        apps = pre_state.get_json("applications.json")["by_issue"]
        limits = self.config.rubric["limits"]
        others = {k: v for k, v in apps.items() if int(k) != issue_number and int(v.get("user_id", -1)) == user_id}
        active_holds = [v for v in others.values() if v.get("status") in ACTIVE_HOLD_STATUSES]
        window_start = now - timedelta(days=int(limits["rolling_window_days"]))
        submissions = 0
        for rec in others.values():
            dt = _parse_dt(rec.get("submitted_at"))
            if dt is not None and dt >= window_start:
                submissions += 1
        rejected_times = [
            dt
            for rec in others.values()
            if rec.get("status") in COOLDOWN_STATUSES
            for dt in [_parse_dt(rec.get("decided_at"))]
            if dt is not None
        ]
        last_rejected = max(rejected_times) if rejected_times else None
        officials = pre_state.get_json("officials.json").get("seats", {})
        in_office = any(
            int(member.get("user_id", -1)) == user_id
            for members in officials.values()
            if isinstance(members, list)
            for member in members
        )
        issues = check_applicant_eligibility(
            self.config,
            applicant,
            now=now,
            pending_count=len(active_holds),
            submissions_in_window=submissions,
            last_rejected_at=last_rejected,
            in_office=in_office,
        )
        if issues:
            return self._handle_precheck(issue_number, applicant.login, issues, hash_)

        submitted_at = _parse_dt(issue.get("created_at")) or now
        self._mark_pending(issue_number, applicant.login, user_id, parsed, hash_, submitted_at, now)

        roll_source = self.roll_source
        if roll_source is None:
            import secrets

            roll_source = secrets.randbelow

        for attempt in range(3):
            snapshot = self.store.read()
            vacancy = self.config.vacancy_snapshot(
                self._occupied_seats(snapshot), generated_at=_iso(now)
            )
            existing_titles = self._existing_titles(snapshot)
            engine = ReviewEngine(self.config, self.llm, roll_source=roll_source)
            try:
                result = engine.review(parsed, applicant, vacancy, existing_titles=existing_titles)
            except ReviewUnavailable as exc:
                return self._handle_ai_unavailable(issue_number, applicant.login, hash_, now, str(exc))
            try:
                self.store.update(
                    lambda s: self._finalize_mutation(s, result, issue_number, now),
                    message=f"feat(review): issue #{issue_number} -> {result.label} ({applicant.login})",
                )
                break
            except SeatRace:
                if attempt == 2:
                    raise
                continue
        else:  # pragma: no cover - loop always returns/raises
            raise SeatRace("无法完成落账")

        marker = marker_for("review", issue_number, hash_)
        self._comment_once(issue_number, marker, result.comment_body)
        self.github.add_labels(issue_number, result.issue_labels)
        self.github.remove_label(issue_number, "待审")
        if result.close_issue:
            self.github.set_issue_state(issue_number, "closed", result.state_reason)
        return ServiceOutcome("processed", issue_number, result.label, result=result)

    def _handle_ai_unavailable(self, issue_number: int, login: str, hash_: str, now: datetime, detail: str) -> ServiceOutcome:
        marker = marker_for("unavailable", issue_number, hash_)
        self.github.add_labels(issue_number, ["待审"])
        body = "\n".join(
            [
                "### 吏部暂缓开堂",
                "",
                f"足下 `{login}` 的申请已收到并封存为 `待审`。吏部 AI 今日算力不稳，未能完成批复；申请不会丢，也无需重复提交，稍后将自动复审。",
                "",
                "> 本次申请尚未得出任何录用结论。",
            ]
        )
        self._comment_once(issue_number, marker, body)
        return ServiceOutcome("ai_unavailable", issue_number, detail)
