"""加载并校验《AI 朝廷宪章》的机器可读配置。"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping

import yaml


class ConfigError(ValueError):
    """配置缺失或违反已公开的规则。"""


EXPECTED_DIMENSIONS = {"creativity": 35, "fit": 30, "communication": 20, "safety": 15}
EXPECTED_TIERS = {"head", "deputy", "officer"}


@dataclass(frozen=True)
class Position:
    id: str
    title: str
    tier: str
    rank: str
    capacity: int
    summary: str
    department_id: str
    department_name: str
    department_mission: str

    def as_target(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "title": self.title,
            "tier": self.tier,
            "rank": self.rank,
            "department_id": self.department_id,
            "department": self.department_name,
            "department_mission": self.department_mission,
            "capacity": self.capacity,
            "summary": self.summary,
        }

    def as_vacancy(self, remaining: int) -> dict[str, Any]:
        data = self.as_target()
        data.pop("capacity")
        data["remaining"] = remaining
        return data


def _read_yaml(path: Path) -> dict[str, Any]:
    if not path.is_file():
        raise ConfigError(f"缺少配置文件：{path}")
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:  # pragma: no cover - message depends on parser
        raise ConfigError(f"YAML 解析失败：{path}: {exc}") from exc
    if not isinstance(data, dict):
        raise ConfigError(f"配置文件顶层必须是映射：{path}")
    return data


class BotConfig:
    """一次加载的全部公开规则。实例应视为只读。"""

    def __init__(self, root: Path):
        self.root = root
        self.positions = _read_yaml(root / "config" / "positions.yml")
        self.rubric = _read_yaml(root / "config" / "rubric.yml")
        self.honors = _read_yaml(root / "config" / "honors.yml")
        self.gazette = _read_yaml(root / "config" / "gazette.yml")
        self.moderation = _read_yaml(root / "config" / "moderation.yml")
        self.snapshot = _read_yaml(root / "config" / "snapshot.yml")
        self.issue_form = _read_yaml(root / ".github" / "ISSUE_TEMPLATE" / "apply.yml")
        self._positions_by_id: dict[str, Position] = {}
        self._positions_by_title: dict[str, Position] = {}
        self._load_positions()
        self._validate()

    @classmethod
    def load(cls, root: str | Path | None = None) -> "BotConfig":
        base = Path(root).resolve() if root is not None else Path(__file__).resolve().parent.parent
        return cls(base)

    def _load_positions(self) -> None:
        departments = self.positions.get("departments")
        if not isinstance(departments, list):
            raise ConfigError("positions.yml 缺少 departments 列表")
        for dept in departments:
            try:
                dept_id = dept["id"]
                dept_name = dept["name"]
                mission = dept["mission"]
                raw_positions = dept["positions"]
            except (KeyError, TypeError) as exc:
                raise ConfigError(f"部门定义不完整：{dept!r}") from exc
            for raw in raw_positions:
                try:
                    position = Position(
                        id=str(raw["id"]),
                        title=str(raw["title"]),
                        tier=str(raw["tier"]),
                        rank=str(raw["rank"]),
                        capacity=raw["capacity"],
                        summary=str(raw["summary"]),
                        department_id=str(dept_id),
                        department_name=str(dept_name),
                        department_mission=str(mission),
                    )
                except (KeyError, TypeError) as exc:
                    raise ConfigError(f"职位定义不完整：{raw!r}") from exc
                if not isinstance(position.capacity, int) or isinstance(position.capacity, bool) or position.capacity < 1:
                    raise ConfigError(f"职位容量必须是正整数：{position.id}")
                if position.tier not in EXPECTED_TIERS:
                    raise ConfigError(f"未知职级 tier：{position.id} -> {position.tier}")
                if position.id in self._positions_by_id:
                    raise ConfigError(f"职位 id 重复：{position.id}")
                if position.title in self._positions_by_title:
                    raise ConfigError(f"职位名称重复：{position.title}")
                self._positions_by_id[position.id] = position
                self._positions_by_title[position.title] = position

    def _validate(self) -> None:
        for name, data in {
            "positions": self.positions,
            "rubric": self.rubric,
            "honors": self.honors,
            "gazette": self.gazette,
            "moderation": self.moderation,
            "snapshot": self.snapshot,
        }.items():
            if data.get("schema_version") != 1:
                raise ConfigError(f"{name}.yml 的 schema_version 必须为 1")

        # ---- positions ----
        departments = self.positions["departments"]
        summary = self.positions["summary"]
        kinds = len(self._positions_by_id)
        seats = sum(p.capacity for p in self._positions_by_id.values())
        if summary.get("department_count") != len(departments):
            raise ConfigError("positions.yml summary.department_count 与部门数不符")
        if summary.get("position_kinds") != kinds:
            raise ConfigError("positions.yml summary.position_kinds 与职位种类数不符")
        if summary.get("total_seats") != seats:
            raise ConfigError("positions.yml summary.total_seats 与编制总数不符")
        if (len(departments), kinds, seats) != (9, 27, 36):
            raise ConfigError("当前宪章固定为 9 个部门、27 种职位、36 个实职席位")
        for dept in departments:
            if sum(int(p["capacity"]) for p in dept["positions"]) != 4:
                raise ConfigError(f"部门 {dept['name']} 必须恰好 4 席")
        if self.adjustment_option in self._positions_by_title:
            raise ConfigError("调剂选项不能与真实职位同名")

        # ---- issue form ----
        form_fields = [b for b in self.issue_form.get("body", []) if b.get("type") != "markdown"]
        ids = [b["id"] for b in form_fields if "id" in b]
        if ids != ["life_story", "sincere_request", "acknowledgements"]:
            raise ConfigError("Issue Form 只保留 life_story、sincere_request、acknowledgements 三个字段")
        if len(ids) != len(set(ids)):
            raise ConfigError("Issue Form 字段 id 重复")
        if [f.get("type") for f in form_fields] != ["textarea", "textarea", "checkboxes"]:
            raise ConfigError("Issue Form 必须是两段 textarea（来者何人、所为何事）加一个确认项")
        # GitHub 的 URL 预填 Issue Form 字段目前会被还原、无法编辑。意向官职改由可编辑的 Issue 标题携带。
        if self.adjustment_option not in str(self.issue_form.get("title", "")):
            raise ConfigError("Issue Form 默认标题必须包含调剂选项")
        self.form_fields = form_fields

        # ---- rubric ----
        dims = self.rubric.get("dimensions", [])
        actual = {d["id"]: d["max_score"] for d in dims}
        if actual != EXPECTED_DIMENSIONS:
            raise ConfigError(f"评分维度必须为 {EXPECTED_DIMENSIONS}，实际为 {actual}")
        if self.rubric["review"]["dimensions_total"] != sum(actual.values()):
            raise ConfigError("rubric.yml 维度满分之和必须等于 dimensions_total")
        limits = self.rubric["limits"]
        for key in (
            "max_life_story_chars",
            "max_sincere_request_chars",
            "max_application_total_chars",
        ):
            if not isinstance(limits.get(key), int) or limits[key] <= 0:
                raise ConfigError(f"rubric.yml limits.{key} 必须为正整数")

        # ---- honors ----
        founding = self.honors["founding_titles"]
        honorary = self.honors["honorary_titles"]
        policy = self.honors["title_policy"]
        if founding.get("quota") != 100:
            raise ConfigError("开国封号名额必须为 100")
        if not isinstance(policy.get("min_chars"), int) or not isinstance(policy.get("max_chars"), int):
            raise ConfigError("title_policy 字符数上下限必须为整数")
        if not 1 <= policy["min_chars"] < policy["max_chars"] <= 32:
            raise ConfigError("title_policy 字符数范围不合法")
        probability = honorary.get("probability")
        if not isinstance(probability, (int, float)) or isinstance(probability, bool) or not 0 <= probability <= 1:
            raise ConfigError("honorary_titles.probability 必须在 0..1 之间")
        if honorary.get("eligible_outcomes") != ["reject", "waitlist"]:
            raise ConfigError("虚衔彩蛋只适用于未获实职的 reject / waitlist")
        if honorary.get("consumes_real_office_seat") is not False:
            raise ConfigError("虚衔不得占用实职编制")

        # ---- gazette ----
        schedule = self.gazette["schedule"]
        if schedule.get("timezone") != "Asia/Shanghai" or schedule.get("publish_hour") != 8:
            raise ConfigError("邸报默认时区/发布时间被改动，请同步更新宪章与提示词")
        section_ids = [s.get("id") for s in self.gazette.get("sections", []) if isinstance(s, dict)]
        if section_ids != ["surrenders", "defections", "personnel_changes", "memorials", "honors", "tally", "commentary"]:
            raise ConfigError("邸报必须按顺序包含 7 个栏目：归降、叛逃、职位变更、奏折摘选、恩荣、盘点、按语")
        memorial_cfg = self.gazette.get("memorials", {})
        if memorial_cfg.get("enabled") and (
            int(memorial_cfg.get("max_items", 0)) < 1
            or int(memorial_cfg.get("excerpt_max_chars", 0)) < 20
            or int(memorial_cfg.get("edict_max_chars", 0)) < 20
        ):
            raise ConfigError("gazette.yml memorials 配置不合法")

        # ---- snapshot ----
        snapshot_cfg = self.snapshot
        if snapshot_cfg["defection"].get("confirmation_snapshots") != 2:
            raise ConfigError("snapshot.yml 叛逃确认快照数必须为 2（连续两次缺失才判定）")
        if snapshot_cfg["numbering"].get("start_at") != 1:
            raise ConfigError("臣民编号必须从 1 开始")
        if snapshot_cfg["succession"].get("requires_active_star") is not True:
            raise ConfigError("候补递补必须要求当前仍在 Star")

    # ------------------------------------------------------------------ helpers
    @property
    def adjustment_option(self) -> str:
        return str(self.positions["adjustment_option"])

    @property
    def all_positions(self) -> list[Position]:
        return list(self._positions_by_id.values())

    @property
    def total_seats(self) -> int:
        return sum(p.capacity for p in self._positions_by_id.values())

    def position_by_id(self, position_id: str) -> Position:
        try:
            return self._positions_by_id[position_id]
        except KeyError as exc:
            raise ConfigError(f"未知职位 id：{position_id}") from exc

    def position_by_title(self, title: str) -> Position:
        try:
            return self._positions_by_title[title]
        except KeyError as exc:
            raise ConfigError(f"未知职位名称：{title}") from exc

    def resolve_target(self, position_raw: str) -> dict[str, Any] | None:
        """返回发给模型的 TARGET_POSITION_JSON；未知职位返回 None。"""
        if position_raw == self.adjustment_option:
            return {"adjustment": True}
        if position_raw in self._positions_by_title:
            return self.position_by_title(position_raw).as_target()
        return None

    def vacancy_snapshot(self, occupied: Mapping[str, int] | None = None, *, generated_at: str) -> dict[str, Any]:
        occupied = occupied or {}
        vacant: list[dict[str, Any]] = []
        for pos in self.all_positions:
            used = int(occupied.get(pos.id, 0))
            if used < 0:
                raise ConfigError(f"已占用名额不能为负：{pos.id}")
            remaining = pos.capacity - used
            if remaining > 0:
                vacant.append(pos.as_vacancy(remaining))
        return {"generated_at": generated_at, "vacant_positions": vacant}

    def load_prompt(self, relative: str) -> str:
        path = self.root / relative
        if not path.is_file():
            raise ConfigError(f"缺少提示词模板：{path}")
        return path.read_text(encoding="utf-8")

    @property
    def title_policy(self) -> dict[str, Any]:
        return self.honors["title_policy"]

    @property
    def founding_config(self) -> dict[str, Any]:
        return self.honors["founding_titles"]

    @property
    def honorary_config(self) -> dict[str, Any]:
        return self.honors["honorary_titles"]


def load_config(root: str | Path | None = None) -> BotConfig:
    return BotConfig.load(root)
