"""Star 快照状态机：臣民编号、二次确认叛逃、开国封号、官员革职、候补递补。"""

from __future__ import annotations

import time
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable

from .application_service import _iso, _parse_dt
from .config import BotConfig
from .github_api import GitHubClient, GitHubError, GitHubNotFound
from .labels import LABEL_STYLES
from .llm import LLMClient
from .review import validate_title, TitleValidationError
from .state_store import StateSnapshot, StateStore
from .title_generator import FounderTitleGenerator, TitleGenerationUnavailable


@dataclass
class SnapshotPlan:
    snapshot_count: int = 0
    new_citizens: list[dict[str, Any]] = field(default_factory=list)
    returned: list[dict[str, Any]] = field(default_factory=list)
    defected: list[dict[str, Any]] = field(default_factory=list)
    vanished: list[dict[str, Any]] = field(default_factory=list)
    pending_confirmation: list[dict[str, Any]] = field(default_factory=list)
    dismissed_officials: list[dict[str, Any]] = field(default_factory=list)
    waitlist_removed: list[dict[str, Any]] = field(default_factory=list)
    successors: list[dict[str, Any]] = field(default_factory=list)
    founders_pending: list[int] = field(default_factory=list)


@dataclass
class SnapshotOutcome:
    status: str
    plan: SnapshotPlan
    titles_granted: list[dict[str, Any]] = field(default_factory=list)
    title_failures: list[dict[str, Any]] = field(default_factory=list)
    notifications_sent: list[int] = field(default_factory=list)
    notifications_failed: list[dict[str, Any]] = field(default_factory=list)


class StarSnapshotService:
    def __init__(
        self,
        config: BotConfig,
        github: GitHubClient,
        store: StateStore,
        llm: LLMClient,
        *,
        now_fn: Callable[[], datetime] | None = None,
    ) -> None:
        self.config = config
        self.github = github
        self.store = store
        self.llm = llm
        self.now_fn = now_fn or (lambda: datetime.now(timezone.utc))
        self.title_generator = FounderTitleGenerator(config, llm)

    # ------------------------------------------------------------------ state helpers
    @staticmethod
    def _existing_titles(snapshot: StateSnapshot) -> list[str]:
        titles: list[str] = []
        founders = snapshot.get_json("founders.json").get("founders", {})
        for item in founders.values():
            if isinstance(item, dict) and item.get("status") == "sealed" and item.get("title"):
                titles.append(str(item["title"]))
        for item in snapshot.get_json("honorary_titles.json").get("titles", []):
            if isinstance(item, dict) and item.get("title"):
                titles.append(str(item["title"]))
        return titles

    @staticmethod
    def _star_key(item: dict[str, Any]) -> tuple[datetime, int]:
        dt = _parse_dt(item.get("starred_at")) or datetime.min.replace(tzinfo=timezone.utc)
        return dt, int(item["id"])

    # ------------------------------------------------------------------ prefetch account deletion
    def _deleted_map(self, state: StateSnapshot, current_ids: set[int]) -> dict[int, bool]:
        confirmation = int(self.config.snapshot["defection"]["confirmation_snapshots"])
        citizens = state.get_json("citizens.json").get("citizens", {})
        result: dict[int, bool] = {}
        for key, rec in citizens.items():
            uid = int(rec.get("user_id", key))
            if rec.get("status") != "active" or uid in current_ids:
                continue
            missing_snapshots = int(rec.get("missing_snapshots", 0)) + 1
            if missing_snapshots < confirmation:
                continue
            try:
                self.github.get_user(str(rec["login"]))
                result[uid] = False
            except GitHubNotFound:
                result[uid] = True
            except GitHubError as exc:
                raise RuntimeError(f"确认账号 {rec['login']} 是否存在时 GitHub API 出错，本次快照放弃：{exc}") from exc
        return result

    # ------------------------------------------------------------------ core deterministic mutation
    def _apply_snapshot(
        self,
        snapshot: StateSnapshot,
        stargazers: list[dict[str, Any]],
        now: datetime,
        deleted_map: dict[int, bool],
    ) -> SnapshotPlan:
        now_iso = _iso(now)
        confirmation = int(self.config.snapshot["defection"]["confirmation_snapshots"])
        founder_max = int(self.config.snapshot["founder_titles"]["trigger_max_ordinal"])
        plan = SnapshotPlan(snapshot_count=len(stargazers))

        citizens_doc = snapshot.get_json("citizens.json")
        citizens: dict[str, Any] = citizens_doc.setdefault("citizens", {})
        next_ordinal = int(citizens_doc.get("next_ordinal", 1))
        officials_doc = snapshot.get_json("officials.json")
        seats: dict[str, list[dict[str, Any]]] = officials_doc.setdefault("seats", {})
        history: list[dict[str, Any]] = officials_doc.setdefault("history", [])
        waitlist_doc = snapshot.get_json("waitlist.json")
        entries: list[dict[str, Any]] = list(waitlist_doc.get("entries", []))
        founders_doc = snapshot.get_json("founders.json")
        founders: dict[str, Any] = founders_doc.setdefault("founders", {})
        apps_doc = snapshot.get_json("applications.json")
        apps: dict[str, Any] = apps_doc.setdefault("by_issue", {})

        current: dict[int, dict[str, Any]] = {}
        for item in sorted(stargazers, key=self._star_key):
            uid = int(item["id"])
            current[uid] = {
                "id": uid,
                "login": str(item["login"]),
                "starred_at": item.get("starred_at"),
            }

        def event(record: dict[str, Any]) -> None:
            snapshot.append_jsonl("events.jsonl", {"at": now_iso, **record})

        # 1) 在册臣民：更新登录名、清缺失标记、处理归队、登记新臣民
        for uid, star in current.items():
            key = str(uid)
            existing = citizens.get(key)
            if existing is None:
                ordinal = next_ordinal
                next_ordinal += 1
                is_founder = ordinal <= founder_max
                existing = {
                    "user_id": uid,
                    "login": star["login"],
                    "ordinal": ordinal,
                    "status": "active",
                    "first_starred_at": star["starred_at"],
                    "last_starred_at": star["starred_at"],
                    "first_seen_at": now_iso,
                    "last_seen_at": now_iso,
                    "defection_count": 0,
                    "is_founder": is_founder,
                    "missing_snapshots": 0,
                    "missing_since": None,
                    "last_defected_at": None,
                    "returned_at": None,
                }
                citizens[key] = existing
                info = {
                    "user_id": uid,
                    "login": star["login"],
                    "ordinal": ordinal,
                    "is_founder": is_founder,
                }
                plan.new_citizens.append(info)
                event(
                    {
                        "type": "citizen_joined",
                        "user_id": uid,
                        "login": star["login"],
                        "ordinal": ordinal,
                        "starred_at": star["starred_at"],
                        "is_founder": is_founder,
                    }
                )
                if is_founder:
                    fkey = str(ordinal)
                    if fkey not in founders:
                        founders[fkey] = {
                            "order": ordinal,
                            "user_id": uid,
                            "login": star["login"],
                            "display_name": None,
                            "joined_at": star["starred_at"] or now_iso,
                            "status": "pending",
                            "title": "",
                            "reason": "",
                            "reserved_at": now_iso,
                            "sealed_at": None,
                            "model": "",
                            "attempts": 0,
                        }
                continue

            existing["login"] = star["login"]
            existing["last_starred_at"] = star["starred_at"]
            existing["last_seen_at"] = now_iso
            if existing.get("status") == "active":
                existing["missing_snapshots"] = 0
                existing["missing_since"] = None
            else:
                previous_status = existing.get("status")
                existing["status"] = "active"
                existing["missing_snapshots"] = 0
                existing["missing_since"] = None
                existing["returned_at"] = now_iso
                info = {
                    "user_id": uid,
                    "login": star["login"],
                    "ordinal": existing["ordinal"],
                    "previous_status": previous_status,
                    "defection_count": existing.get("defection_count", 0),
                }
                plan.returned.append(info)
                event({"type": "citizen_returned", **info})

        # 2) 先前在册但本次缺席：第一次记嫌疑，连续第 N 次确认
        for key, rec in list(citizens.items()):
            uid = int(rec.get("user_id", key))
            if rec.get("status") != "active" or uid in current:
                continue
            absent_count = int(rec.get("missing_snapshots", 0)) + 1
            if absent_count < confirmation:
                rec["missing_snapshots"] = absent_count
                if not rec.get("missing_since"):
                    rec["missing_since"] = now_iso
                plan.pending_confirmation.append(
                    {"user_id": uid, "login": rec["login"], "ordinal": rec["ordinal"], "missing_snapshots": absent_count}
                )
                continue

            vanished = bool(deleted_map.get(uid, False))
            rec["missing_snapshots"] = 0
            rec["missing_since"] = None
            rec["last_seen_at"] = rec.get("last_seen_at")
            login = str(rec["login"])
            if vanished:
                rec["status"] = "vanished"
                rec["vanished_at"] = now_iso
                info = {"user_id": uid, "login": login, "ordinal": rec["ordinal"]}
                plan.vanished.append(info)
                event({"type": "citizen_vanished", **info})
                reason = "vanished"
            else:
                rec["status"] = "defected"
                rec["last_defected_at"] = now_iso
                rec["defection_count"] = int(rec.get("defection_count", 0)) + 1
                info = {
                    "user_id": uid,
                    "login": login,
                    "ordinal": rec["ordinal"],
                    "defection_count": rec["defection_count"],
                }
                plan.defected.append(info)
                event({"type": "citizen_defected", **info})
                reason = "defection"

            # 官员：自动革职并空出编制
            for pid, members in list(seats.items()):
                if not isinstance(members, list):
                    continue
                removed = [m for m in members if int(m.get("user_id", -1)) == uid]
                if not removed:
                    continue
                seats[pid] = [m for m in members if int(m.get("user_id", -1)) != uid]
                for appm in removed:
                    detail = {
                        "user_id": uid,
                        "login": login,
                        "position_id": pid,
                        "position_title": appm.get("title"),
                        "rank": appm.get("rank"),
                        "department": appm.get("department"),
                        "former_issue_number": appm.get("issue_number"),
                        "reason": reason,
                    }
                    history.append({"type": "dismissed", "at": now_iso, **detail})
                    plan.dismissed_officials.append(detail)
                    event({"type": "official_dismissed", **detail})

            # 候补者：取消 Star/销号即移出有效队列，之后归队也不自动恢复顺位
            kept: list[dict[str, Any]] = []
            for entry in entries:
                if int(entry.get("user_id", -1)) == uid:
                    issue_key = str(entry.get("issue_number"))
                    app_rec = apps.get(issue_key)
                    if app_rec and app_rec.get("status") in {"waitlist", "waitlist_honorary"}:
                        app_rec["status"] = "withdrawn"
                        app_rec["outcome"] = "withdrawn"
                        app_rec["label"] = "候补失效（已叛逃）" if reason == "defection" else "候补失效（销号失踪）"
                        app_rec["withdrawn_at"] = now_iso
                        app_rec["withdrawal_reason"] = reason
                    info_w = {
                        "user_id": uid,
                        "login": login,
                        "issue_number": entry.get("issue_number"),
                        "reason": reason,
                    }
                    plan.waitlist_removed.append(info_w)
                    event({"type": "waitlist_removed", **info_w})
                else:
                    kept.append(entry)
            entries = kept

        # 3) 空缺编制：按候补分数、提交时间、Issue 编号自动递补
        def citizen_active(user_id: int) -> bool:
            rec = citizens.get(str(user_id))
            return bool(rec and rec.get("status") == "active")

        if self.config.snapshot["succession"].get("enabled", True):
            # 只有本次因革职/销号实际空出的编制才触发递补；
            # 开服时本就待招的席位由科举正常录取，不在此自动塞人。
            vacancy_counts = Counter(str(item["position_id"]) for item in plan.dismissed_officials)
            for position in self.config.all_positions:
                members = seats.get(position.id, [])
                vacancies = min(vacancy_counts.get(position.id, 0), position.capacity - len(members))
                while vacancies > 0:
                    eligible = [
                        e
                        for e in entries
                        if citizen_active(int(e.get("user_id", -1)))
                        and (bool(e.get("accept_adjustment")) or e.get("position_id") == position.id)
                    ]
                    if not eligible:
                        break

                    def rank_key(e: dict[str, Any]) -> tuple[int, datetime, int]:
                        submitted = _parse_dt(e.get("submitted_at")) or datetime.max.replace(tzinfo=timezone.utc)
                        return (-int(e.get("total_score", 0)), submitted, int(e.get("issue_number", 0)))

                    chosen = min(eligible, key=rank_key)
                    entries = [e for e in entries if e is not chosen]
                    cand_uid = int(chosen["user_id"])
                    issue_no = int(chosen["issue_number"])
                    appointment = {
                        "user_id": cand_uid,
                        "login": chosen["login"],
                        "position_id": position.id,
                        "title": position.title,
                        "rank": position.rank,
                        "tier": position.tier,
                        "department_id": position.department_id,
                        "department": position.department_name,
                        "appointed_at": now_iso,
                        "issue_number": issue_no,
                        "source": "succession",
                    }
                    members.append(appointment)
                    seats[position.id] = members
                    history.append({"type": "appointed", "at": now_iso, **{k: v for k, v in appointment.items() if k != "appointed_at"}})
                    app_rec = apps.get(str(issue_no))
                    if app_rec and app_rec.get("status") in {"waitlist", "waitlist_honorary"}:
                        app_rec["status"] = "approve"
                        app_rec["outcome"] = "approve"
                        app_rec["label"] = "准奏"
                        app_rec["waitlist"] = False
                        app_rec["appointed_at"] = now_iso
                        app_rec["appointment_source"] = "succession"
                        app_rec["succession_notified"] = False
                        app_rec["real_office"] = {
                            "position_id": position.id,
                            "title": position.title,
                            "rank": position.rank,
                            "tier": position.tier,
                            "department_id": position.department_id,
                            "department": position.department_name,
                        }
                    succ = dict(appointment)
                    succ["total_score"] = int(chosen.get("total_score", 0))
                    plan.successors.append(succ)
                    event(
                        {
                            "type": "official_appointed",
                            "issue_number": issue_no,
                            "login": chosen["login"],
                            "user_id": cand_uid,
                            "position_id": position.id,
                            "position_title": position.title,
                            "rank": position.rank,
                            "department": position.department_name,
                            "source": "succession",
                            "from_waitlist": True,
                        }
                    )
                    vacancies -= 1

        # 4) 写回
        citizens_doc["next_ordinal"] = next_ordinal
        citizens_doc["last_snapshot_at"] = now_iso
        citizens_doc["last_snapshot_count"] = len(current)
        officials_doc["seats"] = seats
        officials_doc["history"] = history
        waitlist_doc["entries"] = entries
        apps_doc["by_issue"] = apps
        snapshot.set_json("citizens.json", citizens_doc)
        snapshot.set_json("officials.json", officials_doc)
        snapshot.set_json("waitlist.json", waitlist_doc)
        snapshot.set_json("founders.json", founders_doc)
        snapshot.set_json("applications.json", apps_doc)
        plan.founders_pending = sorted(
            int(item["order"]) for item in founders.values() if isinstance(item, dict) and item.get("status") == "pending"
        )
        return plan

    # ------------------------------------------------------------------ founder titles
    def _generate_pending_founder_titles(self) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        granted: list[dict[str, Any]] = []
        failures: list[dict[str, Any]] = []
        while True:
            snapshot = self.store.read()
            founders = snapshot.get_json("founders.json").get("founders", {})
            pending = sorted(
                (item for item in founders.values() if isinstance(item, dict) and item.get("status") == "pending"),
                key=lambda x: int(x["order"]),
            )
            pending = [f for f in pending if int(f["order"]) not in {x["order"] for x in failures}]
            if not pending:
                break
            founder = pending[0]
            existing = self._existing_titles(snapshot)
            try:
                draft = self.title_generator.generate(founder, existing)
            except TitleGenerationUnavailable as exc:
                failures.append({"order": int(founder["order"]), "login": founder.get("login"), "error": str(exc), "attempts": exc.attempts})
                # 若全部是网络/服务错误，不再继续轰炸 API，剩余 pending 留待下次快照。
                if exc.errors and all(e.startswith("模型调用失败") for e in exc.errors):
                    break
                continue
            now_iso = _iso(self.now_fn().astimezone(timezone.utc))
            sealed_holder: dict[str, Any] = {}

            def seal(snap: StateSnapshot) -> bool:
                doc = snap.get_json("founders.json")
                entry = doc.get("founders", {}).get(str(founder["order"]))
                if not isinstance(entry, dict) or entry.get("status") != "pending":
                    return False
                current_titles = self._existing_titles(snap)
                try:
                    valid_title = validate_title(draft.title, self.config, current_titles)
                except TitleValidationError:
                    return False
                entry.update(
                    {
                        "status": "sealed",
                        "title": valid_title,
                        "reason": draft.reason,
                        "sealed_at": now_iso,
                        "model": draft.model,
                        "attempts": int(entry.get("attempts", 0)) + draft.attempts,
                    }
                )
                doc["founders"][str(founder["order"])] = entry
                snap.set_json("founders.json", doc)
                snap.append_jsonl(
                    "events.jsonl",
                    {
                        "at": now_iso,
                        "type": "founding_title_granted",
                        "order": int(founder["order"]),
                        "user_id": int(founder["user_id"]),
                        "login": founder["login"],
                        "title": valid_title,
                    },
                )
                sealed_holder.update(entry)
                sealed_holder["raw_title"] = draft.title
                return True

            ok = self.store.update(seal, message=f"feat(honors): seal founding title #{int(founder['order']):03d}")
            if not ok:
                # 标题在落账前被别的流程占用：记录失败并让下一轮重拟。
                failures.append(
                    {"order": int(founder["order"]), "login": founder.get("login"), "error": "称号在落账时失效或重复", "attempts": draft.attempts}
                )
                continue
            granted.append(dict(sealed_holder))
        return granted, failures

    # ------------------------------------------------------------------ succession notifications
    def _notify_pending_successions(self) -> tuple[list[int], list[dict[str, Any]]]:
        sent: list[int] = []
        failed: list[dict[str, Any]] = []
        snapshot = self.store.read()
        apps = snapshot.get_json("applications.json").get("by_issue", {})
        pending = [
            rec
            for rec in apps.values()
            if rec.get("appointment_source") == "succession" and not rec.get("succession_notified")
        ]
        if not pending:
            return sent, failed
        self.github.ensure_labels(LABEL_STYLES)
        for rec in sorted(pending, key=lambda r: int(r.get("issue_number", 0))):
            issue_no = int(rec["issue_number"])
            marker = f"<!-- surrender-bot:succession issue={issue_no} at={rec.get('appointed_at')} -->"
            office = rec.get("real_office") or {}
            try:
                already = any(marker in str(c.get("body", "")) for c in self.github.list_issue_comments(issue_no))
                if not already:
                    body = "\n".join(
                        [
                            "### 吏部递补授官",
                            "",
                            f"**准奏。** 原候补者 `{rec.get('login')}` 依《AI 朝廷宪章》获自动递补，授 **{office.get('department', '')} · {office.get('title', '')}**（{office.get('rank', '')}）。",
                            "",
                            f"- 原评审总分：{rec.get('total', '—')}/100",
                            f"- 递补时间：{rec.get('appointed_at')}",
                            "- 递补依据：在朝官员出缺后，候补者按评审总分从高到低、同分先提交者优先自动递补。",
                            "- 原特赐虚衔（如有）继续保留，不占实职编制。",
                            "",
                            "> 所有官职均为虚构娱乐头衔，不具任何现实权力、薪酬或物质利益。",
                            marker,
                        ]
                    )
                    self.github.create_comment(issue_no, body)
                self.github.add_labels(issue_no, ["准奏"])
                self.github.remove_label(issue_no, "候补")
                self.github.set_issue_state(issue_no, "closed", "completed")

                def mark(snap: StateSnapshot) -> None:
                    docs = snap.get_json("applications.json")
                    r = docs["by_issue"].get(str(issue_no))
                    if r is not None:
                        r["succession_notified"] = True
                        r["succession_notified_at"] = _iso(self.now_fn().astimezone(timezone.utc))
                        snap.set_json("applications.json", docs)

                self.store.update(mark, message=f"chore(state): succession notification #{issue_no}")
                sent.append(issue_no)
            except GitHubError as exc:
                failed.append({"issue_number": issue_no, "error": str(exc)})
        return sent, failed

    # ------------------------------------------------------------------ entry
    def run(self) -> SnapshotOutcome:
        now = self.now_fn().astimezone(timezone.utc)
        stargazers = self.github.list_stargazers()
        current_ids = {int(s["id"]) for s in stargazers}
        pre_state = self.store.read()
        deleted_map = self._deleted_map(pre_state, current_ids)
        plan: SnapshotPlan = self.store.update(
            lambda snap: self._apply_snapshot(snap, stargazers, now, deleted_map),
            message=f"chore(state): star snapshot {len(stargazers)} citizen(s)",
        )
        granted: list[dict[str, Any]] = []
        failures: list[dict[str, Any]] = []
        if plan.founders_pending:
            granted, failures = self._generate_pending_founder_titles()
        sent, failed = self._notify_pending_successions()
        return SnapshotOutcome(
            status="ok",
            plan=plan,
            titles_granted=granted,
            title_failures=failures,
            notifications_sent=sent,
            notifications_failed=failed,
        )
