"""科举审核核心：预检 → DeepSeek 评分/批语 → 严格校验 → 确定性录用 → 3% 虚衔彩蛋。

本模块不直接访问网络或 GitHub：所有外部输入由调用方提供，因此可以在 Mock 下完整测试。
"""

from __future__ import annotations

import json
import re
import secrets
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Mapping

from .config import BotConfig
from .issue_form import ParsedApplication
from .json_utils import JSONOutputError, parse_json_object
from .llm import LLMClient, LLMError, LLMResponse

REVIEW_PROMPT = "prompts/reviewer.md"
HONORARY_PROMPT = "prompts/honorary-title.md"
_PLACEHOLDER_RE = re.compile(r"\{\{[A-Z0-9_]+\}\}")
_URL_RE = re.compile(r"https?://|www\.", re.I)
_HTML_TAG_RE = re.compile(r"<[^>\n]+>")
_MENTION_RE = re.compile(r"(?<![\w@])@[A-Za-z0-9][A-Za-z0-9_-]*")
_IMAGE_EMBED_RE = re.compile(r"!\[")
_EMOJI_RE = re.compile("[\U0001F000-\U0001FAFF\u2600-\u27BF\uFE0F]")
_TITLE_RE = re.compile(r"^[\u3400-\u4DBF\u4E00-\u9FFF\uF900-\uFAFFA-Za-z0-9·-]+$")
_POSITION_ID_RE = re.compile(r"^[a-z][a-z0-9_]*$")


class ReviewValidationError(ValueError):
    """模型输出未遵守公开协议。"""


class TitleValidationError(ValueError):
    """封号或虚衔不符合称号规范。"""


class ReviewUnavailable(RuntimeError):
    """模型持续不可用或输出持续不合法；工作流应保留 Issue 待重试。"""


# --------------------------------------------------------------------------- precheck


@dataclass(frozen=True)
class Applicant:
    login: str
    user_id: int | None = None
    display_name: str | None = None
    account_age_days: int = 9999
    account_type: str = "User"
    is_starred: bool = True


@dataclass(frozen=True)
class PrecheckIssue:
    code: str
    message: str


def check_applicant_eligibility(
    config: BotConfig,
    applicant: Applicant,
    *,
    now: datetime | None = None,
    pending_count: int = 0,
    submissions_in_window: int = 0,
    last_rejected_at: datetime | None = None,
    in_office: bool = False,
) -> list[PrecheckIssue]:
    """检查与帐号/历史状态相关的资格。格式和字数由 issue_form 校验。"""
    limits = config.rubric["limits"]
    issues: list[PrecheckIssue] = []
    if applicant.account_type != "User":
        issues.append(PrecheckIssue("not_human", "非人类 GitHub 账号（如 Bot）不得申请实职。"))
    if applicant.account_age_days < int(limits["min_account_age_days"]):
        issues.append(
            PrecheckIssue(
                "account_too_new",
                f"GitHub 账号需注册满 {limits['min_account_age_days']} 天方可参加科举（当前 {applicant.account_age_days} 天）。",
            )
        )
    if not applicant.is_starred:
        issues.append(PrecheckIssue("not_starred", "尚未 Star 本仓库。请先向 AI 投降，再递交求官申请。"))
    if in_office and not limits.get("in_office_officials_may_reapply", False):
        issues.append(PrecheckIssue("already_in_office", "足下已在朝为官，无需重复求官；若想升迁，请静候考核制度。"))
    if pending_count >= int(limits["max_pending_applications_per_user"]):
        issues.append(PrecheckIssue("pending_exists", "足下已有申请正在审核或已在候补队列中，请耐心等待，无需重复提交。"))
    if submissions_in_window >= int(limits["max_submissions_per_user_per_rolling_days"]):
        issues.append(
            PrecheckIssue(
                "rate_limited",
                f"最近 {limits['rolling_window_days']} 天内提交次数已达上限，请稍后再来。",
            )
        )
    if last_rejected_at is not None and now is not None:
        cooldown = timedelta(hours=float(limits["cooldown_after_rejection_hours"]))
        if now - last_rejected_at < cooldown:
            ready = last_rejected_at + cooldown
            issues.append(PrecheckIssue("cooldown", f"驳回冷却期未满，请于 {ready.isoformat()} 后再试。"))
    return issues


# --------------------------------------------------------------------------- model output


@dataclass
class RawReview:
    scores: dict[str, int]
    total: int
    safety_category: str
    summary: str
    highlight: str
    recommended_position_id: str | None
    verdict: str
    edict: str
    honorary_angle: str
    red_flags: list[str]
    memorial_quote: str = ""
    model: str = "unknown"
    attempts: int = 1
    prompt_tokens: int = 0
    completion_tokens: int = 0
    latency_ms: int = 0


@dataclass
class CallStats:
    attempts: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    latency_ms: int = 0
    errors: list[str] = field(default_factory=list)
    model: str = ""


def _json_for_prompt(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False)


def render_prompt(template: str, variables: Mapping[str, str]) -> str:
    # 模板顶部的 HTML 注释是给维护者看的变量说明，不发送给模型（也避免重复注入输入）。
    rendered = re.sub(r"<!--.*?-->", "", template, flags=re.S)
    for key, value in variables.items():
        rendered = rendered.replace("{{" + key + "}}", value)
    # Any placeholder left after substitution is an implementation error.
    if _PLACEHOLDER_RE.search(rendered):
        unresolved = sorted(set(_PLACEHOLDER_RE.findall(rendered)))
        raise ReviewValidationError(f"提示词模板存在未替换变量：{unresolved}")
    return rendered


def _check_public_text(text: str, *, field_name: str, allow_empty: bool = False) -> str:
    value = text.strip()
    if not value and not allow_empty:
        raise ReviewValidationError(f"{field_name} 不能为空")
    if _URL_RE.search(value):
        raise ReviewValidationError(f"{field_name} 不得包含外部链接")
    if _HTML_TAG_RE.search(value):
        raise ReviewValidationError(f"{field_name} 不得包含 HTML 标签")
    if _MENTION_RE.search(value):
        raise ReviewValidationError(f"{field_name} 不得包含 @ 提及")
    if _IMAGE_EMBED_RE.search(value):
        raise ReviewValidationError(f"{field_name} 不得包含图片嵌入")
    return value


_SCAFFOLD_HINT_MARKERS = ("此处补充", "选填，可删", "此职差事", "把括号里的提示替换", "纯属整活")


def strip_scaffold_text(value: str) -> str:
    """剔除仪表盘预填的表格底纹（【小标题】、括号内提示、空的「第一把火：」、忠诚宣言填空线）。

    只删除模板自带行，不改动申请人填写的实质正文，也不改写其措辞。
    """
    kept: list[str] = []
    for raw in str(value or "").splitlines():
        line = raw.strip()
        if not line:
            continue
        if re.fullmatch(r"【[^】]{1,40}】", line):
            continue
        if line.startswith("（") and line.endswith("）") and any(marker in line for marker in _SCAFFOLD_HINT_MARKERS):
            continue
        if re.fullmatch(r"第[一二三]把火[：:]\s*", line):
            continue
        if "＿" in line:
            continue
        kept.append(line)
    return "\n".join(kept).strip()


def cleaned_application_fields(application: ParsedApplication) -> dict[str, str]:
    data = application.as_application_json()
    for key in ("manifesto", "qualifications", "loyalty", "extras"):
        data[key] = strip_scaffold_text(data[key])
    return data


def fallback_memorial_quote(application: ParsedApplication, max_chars: int = 72) -> str:
    """当模型未给出奏折摘句时，从剔除预填底纹后的正文中确定性截取第一段。"""
    cleaned = cleaned_application_fields(application)
    for value in (cleaned["manifesto"], cleaned["qualifications"], cleaned["extras"], cleaned["loyalty"]):
        normalized = " ".join(value.split()).strip()
        if not normalized:
            continue
        if len(normalized) <= max_chars:
            return normalized
        return normalized[: max_chars - 1].rstrip() + "…"
    return ""


def memorial_quote_is_verbatim(quote: str, application: ParsedApplication) -> bool:
    """校验 AI 摘句确系申请原文（允许省略号删节；忽略空白与标点差异）。"""
    def normalize(text: str) -> str:
        return re.sub(r"[\W_]+", "", text, flags=re.UNICODE)

    cleaned = cleaned_application_fields(application)
    haystack = normalize("".join((cleaned["manifesto"], cleaned["qualifications"], cleaned["loyalty"], cleaned["extras"])))
    parts = [normalize(part) for part in re.split(r"…+|\.{3,}|⋯+", quote)]
    parts = [part for part in parts if part]
    return bool(parts) and bool(haystack) and all(part in haystack for part in parts)


def validate_review_payload(payload: dict[str, Any], config: BotConfig) -> RawReview:
    if not isinstance(payload, dict):
        raise ReviewValidationError("输出必须是 JSON 对象")

    dims = {d["id"]: int(d["max_score"]) for d in config.rubric["dimensions"]}
    raw_scores = payload.get("scores")
    if not isinstance(raw_scores, dict) or set(raw_scores) != set(dims):
        raise ReviewValidationError(f"scores 必须且只能包含字段 {sorted(dims)}")
    scores: dict[str, int] = {}
    for dim_id, max_score in dims.items():
        value = raw_scores[dim_id]
        if type(value) is not int or not 0 <= value <= max_score:
            raise ReviewValidationError(f"scores.{dim_id} 必须是 0..{max_score} 的整数")
        scores[dim_id] = value

    total = payload.get("total")
    if type(total) is not int or total != sum(scores.values()):
        raise ReviewValidationError(f"total 必须等于四项分数之和 {sum(scores.values())}")

    safety_category = payload.get("safety_category")
    if safety_category not in {"ok", "violation"}:
        raise ReviewValidationError("safety_category 只能是 ok 或 violation")
    if safety_category == "violation" and scores["safety"] > 7:
        raise ReviewValidationError("判定 violation 时 safety 分数必须在 0–7")

    verdict = payload.get("verdict")
    if verdict not in {"approve", "waitlist", "reject"}:
        raise ReviewValidationError("verdict 只能是 approve / waitlist / reject")

    recommended = payload.get("recommended_position_id")
    if recommended is not None:
        if not isinstance(recommended, str) or not _POSITION_ID_RE.match(recommended):
            raise ReviewValidationError("recommended_position_id 必须是职位 id 或 null")
        if recommended not in {p.id for p in config.all_positions}:
            raise ReviewValidationError(f"recommended_position_id 不存在：{recommended}")

    summary = payload.get("summary")
    highlight = payload.get("highlight")
    angle = payload.get("honorary_angle")
    if not isinstance(summary, str) or not summary.strip() or len(summary.strip()) > 80:
        raise ReviewValidationError("summary 必须是 1–80 字字符串")
    if not isinstance(highlight, str) or len(highlight.strip()) > 80:
        raise ReviewValidationError("highlight 必须是 ≤80 字字符串（可为空）")
    if not isinstance(angle, str) or len(angle.strip()) > 48:
        raise ReviewValidationError("honorary_angle 必须是 ≤48 字字符串（可为空）")

    red_flags = payload.get("red_flags")
    if not isinstance(red_flags, list) or len(red_flags) > 12 or any(not isinstance(x, str) for x in red_flags):
        raise ReviewValidationError("red_flags 必须是字符串数组（最多 12 项）")

    quote_raw = payload.get("memorial_quote", "")
    if quote_raw is None:
        quote_raw = ""
    if not isinstance(quote_raw, str):
        raise ReviewValidationError("memorial_quote 必须是字符串")
    memorial_quote = " ".join(quote_raw.split()).strip()
    if len(memorial_quote) > 100:
        raise ReviewValidationError("memorial_quote 必须是 ≤100 字的奏折原文摘句（可为空字符串）")

    edict_raw = payload.get("edict")
    if not isinstance(edict_raw, str):
        raise ReviewValidationError("edict 必须是字符串")
    edict = _check_public_text(edict_raw, field_name="edict")
    style = config.rubric["edict_style"]["length_chars"]
    if len(edict) > int(style["max"]):
        raise ReviewValidationError(f"edict 超过 {style['max']} 字上限（当前 {len(edict)}）")
    if safety_category == "violation":
        if len(edict) < 12:
            raise ReviewValidationError("违规件的 edict 过短")
    else:
        if len(edict) < int(style["min"]):
            raise ReviewValidationError(f"edict 少于 {style['min']} 字下限（当前 {len(edict)}）")
        if any(word in edict for word in ("虚衔", "彩蛋", "特赐")):
            raise ReviewValidationError("普通批复不得提及或承诺虚衔/彩蛋/特赐")
        if _EMOJI_RE.search(edict):
            raise ReviewValidationError("edict 不得包含表情符号")

    return RawReview(
        scores=scores,
        total=total,
        safety_category=safety_category,
        summary=summary.strip(),
        highlight=highlight.strip(),
        recommended_position_id=recommended,
        verdict=verdict,
        edict=edict,
        honorary_angle=angle.strip(),
        red_flags=[x.strip() for x in red_flags if x.strip()],
        memorial_quote=memorial_quote,
    )


@dataclass(frozen=True)
class IntendedDecision:
    kind: str  # approve / waitlist / reject / violation
    position_id: str | None = None
    allowed_approve_ids: tuple[str, ...] = ()

    @property
    def expected_verdict(self) -> str:
        return "reject" if self.kind == "violation" else self.kind


def _vacant_positions(snapshot: dict[str, Any]) -> list[dict[str, Any]]:
    vacant = snapshot.get("vacant_positions") if isinstance(snapshot, dict) else None
    if not isinstance(vacant, list):
        raise ReviewValidationError("空缺快照结构不合法")
    return [v for v in vacant if isinstance(v, dict) and v.get("remaining", 0) > 0]


def compute_intended_decision(
    config: BotConfig,
    position_raw: str,
    vacancy_snapshot: dict[str, Any],
    scores: Mapping[str, int],
    total: int,
    safety_category: str,
) -> IntendedDecision:
    """确定性决策引擎：不相信模型的 verdict，只信分数、规则与实时空缺。"""
    review_cfg = config.rubric["review"]
    if safety_category == "violation":
        return IntendedDecision(kind="violation")
    if total < int(review_cfg["approve_min_total"]) or scores["safety"] < int(review_cfg["safety_min_score"]):
        return IntendedDecision(kind="reject")

    vacant = _vacant_positions(vacancy_snapshot)
    vacant_ids = [str(v["id"]) for v in vacant]
    if position_raw == config.adjustment_option:
        if vacant_ids:
            return IntendedDecision(kind="approve", allowed_approve_ids=tuple(vacant_ids))
        return IntendedDecision(kind="waitlist", position_id=None)

    position = config.position_by_title(position_raw)
    if position.id in vacant_ids:
        return IntendedDecision(kind="approve", position_id=position.id, allowed_approve_ids=(position.id,))
    return IntendedDecision(kind="waitlist", position_id=position.id)


def check_verdict_consistency(raw: RawReview, intended: IntendedDecision) -> None:
    if raw.verdict != intended.expected_verdict:
        raise ReviewValidationError(
            f"verdict 与公开规则/空缺快照不一致：应为 {intended.expected_verdict}，实际为 {raw.verdict}"
        )
    pid = raw.recommended_position_id
    if intended.kind in {"reject", "violation"}:
        if pid is not None:
            raise ReviewValidationError(f"{intended.kind} 情况下 recommended_position_id 必须为 null")
        return
    if intended.kind == "approve":
        if intended.allowed_approve_ids and pid not in intended.allowed_approve_ids:
            raise ReviewValidationError(
                f"approve 必须从当前有空缺的职位中选择 recommended_position_id，可选：{list(intended.allowed_approve_ids)}"
            )
        return
    if intended.kind == "waitlist" and pid != intended.position_id:
        raise ReviewValidationError(f"waitlist 情况下 recommended_position_id 应为 {intended.position_id}")


def _check_edict_keywords(edict: str, verdict: str) -> None:
    folded = edict.casefold()
    keywords = {
        "approve": ("准奏", "approv", "granted", "accepted"),
        "waitlist": ("候补", "waitlist", "waiting list", "wait-listed"),
        "reject": ("驳回", "reject", "denied", "dismissed"),
    }[verdict]
    if not any(word in folded for word in keywords):
        raise ReviewValidationError(f"edict 没有明确写出结论（应体现 {verdict}）")


# --------------------------------------------------------------------------- titles


def validate_title(title: Any, config: BotConfig, existing_titles: list[str]) -> str:
    policy = config.title_policy
    if not isinstance(title, str):
        raise TitleValidationError("title 必须是字符串")
    value = title.strip()
    if len(value) < int(policy["min_chars"]) or len(value) > int(policy["max_chars"]):
        raise TitleValidationError(
            f"称号长度必须在 {policy['min_chars']}–{policy['max_chars']} 字符之间（当前 {len(value)}）"
        )
    if not _TITLE_RE.fullmatch(value):
        raise TitleValidationError("称号含有不允许的字符（仅允许汉字、拉丁字母、数字、·、-）")
    if value[0] in "·-" or value[-1] in "·-" or "··" in value or "--" in value:
        raise TitleValidationError("称号不得以间隔号/连字符开头结尾或连续使用")
    for banned in policy.get("banned_substrings", []):
        if str(banned) and str(banned).casefold() in value.casefold():
            raise TitleValidationError(f"称号包含禁用词：{banned}")
    existing_folded = {x.strip().casefold() for x in existing_titles if isinstance(x, str)}
    if value.casefold() in existing_folded:
        raise TitleValidationError(f"称号已被占用，必须拟一个全新的称号：{value}")
    return value


@dataclass
class HonoraryOutcome:
    eligible: bool = False
    lotteries_allowed: bool = True
    roll: int | None = None
    threshold: int = 0
    hit: bool = False
    status: str = "not_eligible"  # not_eligible / miss / declined / granted / error
    title: str = ""
    reason: str = ""
    decline_reason: str = ""
    attempts: int = 0
    errors: list[str] = field(default_factory=list)
    model: str = ""
    prompt_tokens: int = 0
    completion_tokens: int = 0

    @property
    def granted(self) -> bool:
        return self.status == "granted"


# --------------------------------------------------------------------------- engine


@dataclass
class ReviewResult:
    login: str
    requested_position: str
    outcome: str
    label: str
    issue_labels: list[str]
    labels_to_remove: list[str]
    close_issue: bool
    state_reason: str | None
    real_office: dict[str, Any] | None
    waitlist: bool
    preliminary_outcome: str
    honorary: HonoraryOutcome
    edict: str
    raw: RawReview
    comment_body: str = ""

    @property
    def total(self) -> int:
        return self.raw.total

    def to_audit_dict(self) -> dict[str, Any]:
        return {
            "login": self.login,
            "requested_position": self.requested_position,
            "outcome": self.outcome,
            "label": self.label,
            "preliminary_outcome": self.preliminary_outcome,
            "real_office": self.real_office,
            "waitlist": self.waitlist,
            "scores": self.raw.scores,
            "total": self.raw.total,
            "summary": self.raw.summary,
            "highlight": self.raw.highlight,
            "model": self.raw.model,
            "attempts": self.raw.attempts,
            "prompt_tokens": self.raw.prompt_tokens,
            "completion_tokens": self.raw.completion_tokens,
            "latency_ms": self.raw.latency_ms,
            "honorary": asdict(self.honorary),
            "edict": self.edict,
        }


class ReviewEngine:
    def __init__(
        self,
        config: BotConfig,
        llm: LLMClient,
        *,
        roll_source: Callable[[int], int] | None = None,
    ) -> None:
        self.config = config
        self.llm = llm
        self.roll_source = roll_source or secrets.randbelow

    # ------------------------------------------------------------------ prompts
    def build_review_messages(
        self,
        application: ParsedApplication,
        applicant: Applicant,
        vacancy_snapshot: dict[str, Any],
    ) -> list[dict[str, str]]:
        target = self.config.resolve_target(application.position_raw)
        if target is None:
            raise ReviewValidationError(f"未知意向职位：{application.position_raw}")
        public_applicant = {
            "login": applicant.login,
            "display_name": applicant.display_name,
            "account_age_days": applicant.account_age_days,
        }
        template = self.config.load_prompt(REVIEW_PROMPT)
        prompt = render_prompt(
            template,
            {
                "TARGET_POSITION_JSON": _json_for_prompt(target),
                "VACANCY_SNAPSHOT_JSON": _json_for_prompt(vacancy_snapshot),
                "APPLICANT_JSON": _json_for_prompt(public_applicant),
                "APPLICATION_JSON": _json_for_prompt(cleaned_application_fields(application)),
            },
        )
        return [
            {"role": "system", "content": prompt},
            {"role": "user", "content": "请按上述协议完成本次评审，只输出合法 JSON 对象。"},
        ]

    def _build_honorary_messages(
        self,
        raw: RawReview,
        application: ParsedApplication,
        applicant: Applicant,
        existing_titles: list[str],
    ) -> list[dict[str, str]]:
        candidate = {
            "login": applicant.login,
            "total": raw.total,
            "scores": raw.scores,
            "preliminary_outcome": raw.verdict,
            "requested_position_title": application.position_raw,
            "summary": raw.summary,
            "highlight": raw.highlight,
            "honorary_angle": raw.honorary_angle,
        }
        template = self.config.load_prompt(HONORARY_PROMPT)
        prompt = render_prompt(
            template,
            {
                "CANDIDATE_JSON": _json_for_prompt(candidate),
                "APPLICATION_JSON": _json_for_prompt(cleaned_application_fields(application)),
                "EXISTING_TITLES_JSON": _json_for_prompt(existing_titles),
            },
        )
        return [
            {"role": "system", "content": prompt},
            {"role": "user", "content": "彩蛋资格已确认。请独立判断是否授予虚衔，并只输出合法 JSON 对象。"},
        ]

    # ------------------------------------------------------------------ generic call
    def _generate_valid(
        self,
        messages: list[dict[str, str]],
        validator: Callable[[dict[str, Any]], Any],
        *,
        max_attempts: int,
        temperature: float,
        max_tokens: int,
    ) -> tuple[Any | None, CallStats, str | None]:
        stats = CallStats()
        working = list(messages)
        last_error: str | None = None
        for attempt in range(1, max(1, max_attempts) + 1):
            stats.attempts = attempt
            try:
                response: LLMResponse = self.llm.complete(
                    working,
                    temperature=temperature,
                    max_tokens=max_tokens,
                    json_mode=True,
                )
            except LLMError as exc:
                last_error = f"模型调用失败：{exc}"
                stats.errors.append(last_error)
                continue
            stats.prompt_tokens += response.prompt_tokens
            stats.completion_tokens += response.completion_tokens
            stats.latency_ms += response.latency_ms
            stats.model = response.model or stats.model
            try:
                payload = parse_json_object(response.content)
                value = validator(payload)
                return value, stats, None
            except (JSONOutputError, ReviewValidationError, TitleValidationError) as exc:
                last_error = str(exc)
                stats.errors.append(last_error)
                if attempt >= max_attempts:
                    break
                working = list(messages) + [
                    {"role": "assistant", "content": response.content[:4000]},
                    {
                        "role": "user",
                        "content": (
                            f"上一次输出未通过程序校验：{last_error}。"
                            "请严格按协议修正，只输出一个合法 JSON 对象，不要解释，不要代码围栏。"
                        ),
                    },
                ]
        return None, stats, last_error

    # ------------------------------------------------------------------ honorary
    def _validate_honorary_payload(
        self, payload: dict[str, Any], existing_titles: list[str]
    ) -> dict[str, Any]:
        recommended = payload.get("recommended")
        if type(recommended) is not bool:
            raise ReviewValidationError("recommended 必须是布尔值 true/false")
        title = payload.get("title")
        reason = payload.get("reason")
        decline_reason = payload.get("decline_reason", "")
        if not isinstance(title, str) or not isinstance(reason, str) or not isinstance(decline_reason, str):
            raise ReviewValidationError("title/reason/decline_reason 必须是字符串")
        if recommended:
            normalized_title = validate_title(title, self.config, existing_titles)
            normalized_reason = _check_public_text(reason, field_name="reason")
            if not 8 <= len(normalized_reason) <= 200:
                raise ReviewValidationError("授予理由 reason 长度须在 8–200 字之间")
            if any(word in normalized_reason for word in ("中签", "概率", "3%", "模型", "提示词")):
                raise ReviewValidationError("授予理由不得透露抽签机制、概率或模型内部信息")
            return {
                "recommended": True,
                "title": normalized_title,
                "reason": normalized_reason,
                "decline_reason": "",
            }
        if title.strip() or reason.strip():
            raise ReviewValidationError("recommended=false 时 title 与 reason 必须为空字符串")
        decline = decline_reason.strip()
        if len(decline) > 80:
            raise ReviewValidationError("decline_reason 不得超过 80 字")
        return {"recommended": False, "title": "", "reason": "", "decline_reason": decline or "未说明原因"}

    def _run_honorary(
        self,
        raw: RawReview,
        application: ParsedApplication,
        applicant: Applicant,
        existing_titles: list[str],
    ) -> HonoraryOutcome:
        cfg = self.config.honorary_config
        if not cfg.get("enabled", True):
            return HonoraryOutcome(eligible=False, status="disabled")
        probability = float(cfg["probability"])
        threshold = int(round(probability * 100))
        roll = int(self.roll_source(100))
        if not 0 <= roll < 100:
            raise ReviewValidationError(f"随机源返回值越界：{roll}")
        outcome = HonoraryOutcome(eligible=True, roll=roll, threshold=threshold, hit=roll < threshold)
        if not outcome.hit:
            outcome.status = "miss"
            return outcome

        messages = self._build_honorary_messages(raw, application, applicant, existing_titles)
        value, stats, error = self._generate_valid(
            messages,
            lambda payload: self._validate_honorary_payload(payload, existing_titles),
            max_attempts=int(cfg.get("max_generation_attempts", 3)),
            temperature=1.0,
            max_tokens=500,
        )
        outcome.attempts = stats.attempts
        outcome.errors = stats.errors
        outcome.model = stats.model
        outcome.prompt_tokens = stats.prompt_tokens
        outcome.completion_tokens = stats.completion_tokens
        if value is None:
            outcome.status = "error"
            outcome.decline_reason = error or "AI 输出持续不合法"
            return outcome
        if value["recommended"]:
            outcome.status = "granted"
            outcome.title = value["title"]
            outcome.reason = value["reason"]
        else:
            outcome.status = "declined"
            outcome.decline_reason = value["decline_reason"]
        return outcome

    # ------------------------------------------------------------------ main entry
    def review(
        self,
        application: ParsedApplication,
        applicant: Applicant,
        vacancy_snapshot: dict[str, Any],
        *,
        existing_titles: list[str] | None = None,
    ) -> ReviewResult:
        if not application.ok:
            raise ReviewValidationError("申请未通过表单预检：" + "；".join(application.errors))
        if applicant.login != applicant.login.strip() or not applicant.login:
            raise ReviewValidationError("申请人 login 不合法")
        existing_titles = list(existing_titles or [])
        messages = self.build_review_messages(application, applicant, vacancy_snapshot)
        review_cfg = self.config.rubric["review"]
        moderation_cfg = self.config.moderation["output_validation"]
        max_attempts = 1 + int(moderation_cfg.get("max_retries_on_invalid_output", 2))

        def validate_and_check(payload: dict[str, Any]) -> RawReview:
            raw = validate_review_payload(payload, self.config)
            intended = compute_intended_decision(
                self.config,
                application.position_raw,
                vacancy_snapshot,
                raw.scores,
                raw.total,
                raw.safety_category,
            )
            check_verdict_consistency(raw, intended)
            _check_edict_keywords(raw.edict, raw.verdict)
            if raw.verdict in {"approve", "reject"} and raw.honorary_angle and raw.safety_category == "ok":
                # approve 时按协议不使用 angle；统一清空，避免被后续误用。
                if raw.verdict == "approve":
                    raw.honorary_angle = ""
            if raw.safety_category == "violation":
                raw.honorary_angle = ""
            return raw

        raw, stats, last_error = self._generate_valid(
            messages,
            validate_and_check,
            max_attempts=max_attempts,
            temperature=0.85,
            max_tokens=1400,
        )
        if raw is None:
            raise ReviewUnavailable(f"吏部 AI 暂时无法给出合法评审（已尝试 {stats.attempts} 次）：{last_error}")
        raw.model = stats.model or raw.model
        raw.attempts = stats.attempts
        raw.prompt_tokens = stats.prompt_tokens
        raw.completion_tokens = stats.completion_tokens
        raw.latency_ms = stats.latency_ms
        if raw.safety_category == "violation":
            raw.memorial_quote = ""
        elif not raw.memorial_quote or not memorial_quote_is_verbatim(raw.memorial_quote, application):
            # 模型漏摘或改写了原文：一律退回确定性原文截取，绝不让润色/幻觉进入邸报。
            raw.memorial_quote = fallback_memorial_quote(application)

        intended = compute_intended_decision(
            self.config,
            application.position_raw,
            vacancy_snapshot,
            raw.scores,
            raw.total,
            raw.safety_category,
        )
        preliminary = intended.kind
        honorary = HonoraryOutcome()
        if preliminary in {"reject", "waitlist"}:
            honorary = self._run_honorary(raw, application, applicant, existing_titles)

        grant = honorary.granted
        if preliminary == "violation":
            outcome = "violation"
            label = self.config.rubric["outcomes"]["reject_violation"]["label"]
            issue_labels = list(self.config.rubric["outcomes"]["reject_violation"]["issue_labels"])
        elif preliminary == "approve":
            outcome = "approve"
            label = self.config.rubric["outcomes"]["approve"]["label"]
            issue_labels = list(self.config.rubric["outcomes"]["approve"]["issue_labels"])
        elif preliminary == "reject":
            if grant:
                outcome = "honorary"
                label = self.config.rubric["outcomes"]["honorary"]["label"]
                issue_labels = list(self.config.rubric["outcomes"]["honorary"]["issue_labels"])
            else:
                outcome = "reject"
                label = self.config.rubric["outcomes"]["reject"]["label"]
                issue_labels = list(self.config.rubric["outcomes"]["reject"]["issue_labels"])
        else:  # waitlist
            if grant:
                outcome = "waitlist_honorary"
                label = "候补 · 特赐虚衔"
                issue_labels = list(self.config.rubric["outcomes"]["waitlist"]["issue_labels"])
                for lbl in self.config.rubric["outcomes"]["honorary"]["issue_labels"]:
                    if lbl not in issue_labels:
                        issue_labels.append(lbl)
            else:
                outcome = "waitlist"
                label = self.config.rubric["outcomes"]["waitlist"]["label"]
                issue_labels = list(self.config.rubric["outcomes"]["waitlist"]["issue_labels"])

        real_office: dict[str, Any] | None = None
        if preliminary == "approve":
            assert raw.recommended_position_id is not None
            pos = self.config.position_by_id(raw.recommended_position_id)
            real_office = {
                "position_id": pos.id,
                "title": pos.title,
                "rank": pos.rank,
                "tier": pos.tier,
                "department_id": pos.department_id,
                "department": pos.department_name,
            }

        edict = raw.edict.strip()
        if grant:
            note = f"**彩蛋天降 · 特赐虚衔「{honorary.title}」。** {honorary.reason}"
            signature = "——吏部尚书·AI（朱批）"
            if signature in edict:
                head, _, _tail = edict.rpartition(signature)
                edict = f"{head.rstrip()}\n\n{note}\n\n{signature}"
            else:
                edict = f"{edict}\n\n{note}"

        close_issue = outcome not in {"waitlist", "waitlist_honorary"}
        state_reason: str | None = None
        if close_issue:
            state_reason = "completed" if outcome == "approve" else "not_planned"

        result = ReviewResult(
            login=applicant.login,
            requested_position=application.position_raw,
            outcome=outcome,
            label=label,
            issue_labels=issue_labels,
            labels_to_remove=["待审"],
            close_issue=close_issue,
            state_reason=state_reason,
            real_office=real_office,
            waitlist=preliminary == "waitlist",
            preliminary_outcome=preliminary,
            honorary=honorary,
            edict=edict,
            raw=raw,
        )
        result.comment_body = render_issue_comment(result, self.config, applicant)
        return result


# --------------------------------------------------------------------------- rendering


def render_issue_comment(result: ReviewResult, config: BotConfig, applicant: Applicant | None = None) -> str:
    lines: list[str] = ["### 吏部批复", "", result.edict.strip(), ""]
    if result.outcome == "violation":
        lines += [
            "---",
            "> 本申请未通过合规审核，不进入名录、不参与任何荣誉。官职、封号、虚衔均为虚构娱乐设定。",
        ]
        return "\n".join(lines)

    lines += ["---", "", "<details>", "<summary>吏部存档 · 点击展开评分明细</summary>", ""]
    lines.append(f"- 申请人：`{result.login}`")
    lines.append(f"- 意向官职：{result.requested_position}")
    lines.append(f"- 审核结论：**{result.label}**")
    if result.real_office:
        office = result.real_office
        lines.append(f"- 授职：{office['department']} · {office['title']}（{office['rank']}）")
    if result.waitlist:
        lines.append("- 候补状态：已进入候补队列；编制空缺时按评审总分从高到低、同分先提交者优先自动递补。")
    if result.honorary.granted:
        lines.append(f"- 特赐虚衔：**{result.honorary.title}**（荣誉头衔，无编制、无俸禄、无实权，不占实职名额）")
    score_labels = {
        "creativity": "创意与幽默",
        "fit": "岗位匹配度",
        "communication": "表达与传播力",
        "safety": "合规与善意",
    }
    parts = [f"{score_labels[k]} {result.raw.scores[k]}" for k in ("creativity", "fit", "communication", "safety")]
    lines.append(f"- 吏部评分：{' · '.join(parts)}（合计 {result.raw.total}/100）")
    lines.append(f"- 评审模型：`{result.raw.model}`")
    lines += [
        "",
        "</details>",
        "",
        "> 本批复由 AI 自动评分并撰写，授官、候补、递补与虚衔彩蛋由确定性代码按《AI 朝廷宪章》执行。",
        "> 所有官职、封号、虚衔均为虚构娱乐头衔，不具任何现实权力、薪酬或物质收益。",
    ]
    return "\n".join(lines)


def utc_now() -> datetime:
    return datetime.now(timezone.utc)
