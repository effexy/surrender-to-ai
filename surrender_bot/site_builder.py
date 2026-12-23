"""从 state 快照生成 GitHub Pages 静态站点（观礼台数据、邸报存档页、资源拷贝）。"""

from __future__ import annotations

import html
import json
import re
import shutil
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlencode

from .application_service import _iso, _parse_dt
from .config import BotConfig, Position
from .state_store import StateSnapshot

REVIEW_STATUSES = {"approve", "waitlist", "waitlist_honorary", "reject", "honorary"}
WEEKDAYS_CN = ["星期一", "星期二", "星期三", "星期四", "星期五", "星期六", "星期日"]

def build_position_title(position: Position) -> str:
    """意向官职放在可自由编辑的 Issue 标题里，避免 URL 预填 Issue Form 字段被锁死。"""
    return f"[求官] 臣自荐为{position.title}"


def build_position_apply_url(repository: str, position: Position) -> str:
    """只预填标准 title 与模板名；两段正文由申请人自由书写，不被 URL 字段预填锁住。"""
    params = {"template": "apply.yml", "title": build_position_title(position)}
    return f"https://github.com/{repository}/issues/new?" + urlencode(params, quote_via=quote, safe="")


def _inline_md(text: str) -> str:
    """已转义文本上的极简内联 Markdown：**粗体**、`代码`。"""
    text = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", text)
    text = re.sub(r"`([^`\n]+)`", r"<code>\1</code>", text)
    return text


def markdown_to_safe_html(markdown: str) -> str:
    """为邸报这类受控 Markdown 提供安全渲染：先转义全部 HTML，再识别有限语法。"""
    out: list[str] = []
    list_open = False
    quote_open = False
    para: list[str] = []

    def close_para() -> None:
        nonlocal para
        if para:
            out.append("<p>" + _inline_md(html.escape(" ".join(para), quote=True)) + "</p>")
            para = []

    def close_list() -> None:
        nonlocal list_open
        if list_open:
            out.append("</ul>")
            list_open = False

    def close_quote() -> None:
        nonlocal quote_open
        if quote_open:
            out.append("</blockquote>")
            quote_open = False

    for raw in markdown.replace("\r\n", "\n").split("\n"):
        line = raw.rstrip()
        if not line:
            close_para()
            close_list()
            close_quote()
            continue
        if line.startswith("## "):
            close_para(); close_list(); close_quote()
            out.append("<h2>" + _inline_md(html.escape(line[3:], quote=True)) + "</h2>")
            continue
        if line.startswith("# "):
            close_para(); close_list(); close_quote()
            out.append("<h1>" + _inline_md(html.escape(line[2:], quote=True)) + "</h1>")
            continue
        if line.strip() == "---":
            close_para(); close_list(); close_quote()
            out.append("<hr>")
            continue
        if line.startswith(">"):
            close_para(); close_list()
            if not quote_open:
                out.append("<blockquote>")
                quote_open = True
            content = line[1:].lstrip()
            if content:
                out.append("<p>" + _inline_md(html.escape(content, quote=True)) + "</p>")
            continue
        if line.startswith("- "):
            close_para(); close_quote()
            if not list_open:
                out.append("<ul>")
                list_open = True
            out.append("<li>" + _inline_md(html.escape(line[2:], quote=True)) + "</li>")
            continue
        close_list(); close_quote()
        para.append(line.strip())
    close_para(); close_list(); close_quote()
    return "\n".join(out)


def _joined_time(value: Any) -> str:
    dt = _parse_dt(value)
    if dt is None:
        return ""
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")


def _parse_events(text: str) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []
    for line in text.splitlines():
        if not line.strip():
            continue
        try:
            value = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(value, dict):
            events.append(value)
    return events


def _excerpt(edict: str, limit: int = 230) -> str:
    text = re.sub(r"\*\*(.+?)\*\*", r"\1", edict or "")
    text = text.replace("——吏部尚书·AI（朱批）", "").replace("——吏部尚书·AI", "")
    text = re.sub(r"\s+", " ", text).strip()
    if len(text) > limit:
        text = text[: limit - 1].rstrip() + "…"
    return text


APPLICATION_DISPLAY_LIMIT = 500


def _application_text_for_display(rec: dict[str, Any]) -> tuple[str, bool]:
    """观礼台左侧：≤500 字直接展示完整两段；超过才用 AI 选出的搞笑摘句。"""
    life = str(rec.get("life_story") or "").strip()
    sincere = str(rec.get("sincere_request") or "").strip()
    quote = str(rec.get("memorial_quote") or "").strip()
    if life or sincere:
        if len(life) + len(sincere) <= APPLICATION_DISPLAY_LIMIT:
            sections = []
            if life:
                sections.append(f"来者何人\n{life}")
            if sincere:
                sections.append(f"所为何事\n{sincere}")
            return "\n\n".join(sections), False
        # 超过 500 字才节选；优先保留 AI 从原文里选出的搞笑金句。
        if quote and (quote in life or quote in sincere):
            return f"……{quote}……", True
        return f"……{quote}……" if quote else (life + "\n\n" + sincere)[:APPLICATION_DISPLAY_LIMIT].rstrip() + "…", True
    # 兼容尚未回填原文的旧记录：仍可展示已存的 AI 摘句。
    if quote:
        return quote, True
    return ("原候补者依序递补，无须再上奏折。" if rec.get("appointment_source") == "succession" else "原折未存原文，请展开 Issue 阅卷。"), True


def _activity_entry(event: dict[str, Any]) -> tuple[str, str] | None:
    kind = str(event.get("type", ""))
    login = str(event.get("login", ""))
    if kind == "citizen_joined":
        extra = "，位列开国元勋" if event.get("is_founder") else ""
        return f"No.{int(event.get('ordinal', 0)):03d} {login} 归降{extra}", "gold"
    if kind == "citizen_returned":
        return f"No.{int(event.get('ordinal', 0)):03d} {login} 浪子回头，重新归队（累计叛逃 {int(event.get('defection_count', 0))} 次）", "jade"
    if kind == "citizen_defected":
        return f"No.{int(event.get('ordinal', 0)):03d} {login} 取消 Star，叛逃在案（累计 {int(event.get('defection_count', 0))} 次）", "red"
    if kind == "citizen_vanished":
        return f"{login} 销号失踪（不计叛逃）", "gray"
    if kind == "official_appointed":
        if event.get("source") == "succession":
            return f"{login} 获候补递补，授 {event.get('department', '')} · {event.get('position_title', '')}", "jade"
        return f"{login} 金榜题名，授 {event.get('department', '')} · {event.get('position_title', '')}", "gold"
    if kind == "official_dismissed":
        why = "因叛逃被革去" if event.get("reason") == "defection" else "因账号失踪离任"
        return f"{login} {why} {event.get('position_title', '')}", "red"
    if kind == "waitlist_joined":
        return f"{login} 进入候补队列（意向：{event.get('requested_position', '—')}）", "blue"
    if kind == "waitlist_removed":
        return f"{login} 候补资格失效（已叛逃/失踪）", "gray"
    if kind == "founding_title_granted":
        return f"开国元勋 No.{int(event.get('order', 0)):03d} {login} 获封「{event.get('title', '')}」", "gold"
    if kind == "honorary_title_granted":
        return f"{login} 蒙天降彩蛋，获赐虚衔「{event.get('title', '')}」", "purple"
    return None


def build_site_data(
    config: BotConfig,
    state: StateSnapshot,
    *,
    repository: str,
    generated_at: str | None = None,
) -> dict[str, Any]:
    generated = generated_at or _iso(datetime.now(timezone.utc))
    repo_url = f"https://github.com/{repository}"
    links = {
        "repo": repo_url,
        "star": repo_url,
        "apply": f"{repo_url}/issues/new?template=apply.yml",
        "issues": f"{repo_url}/issues",
        "discussions": f"{repo_url}/discussions",
        "constitution": f"{repo_url}/blob/main/constitution/CONSTITUTION.md",
        "declaration": f"{repo_url}/blob/main/DECLARATION.md",
        "positions": f"{repo_url}/blob/main/config/positions.yml",
    }

    citizens_doc = state.get_json("citizens.json")
    citizens: dict[str, Any] = citizens_doc.get("citizens", {}) or {}
    officials_doc = state.get_json("officials.json")
    seats: dict[str, list[dict[str, Any]]] = officials_doc.get("seats", {}) or {}
    history: list[dict[str, Any]] = officials_doc.get("history", []) or []
    founders: dict[str, Any] = state.get_json("founders.json").get("founders", {}) or {}
    honorary: list[dict[str, Any]] = state.get_json("honorary_titles.json").get("titles", []) or []
    apps: dict[str, Any] = state.get_json("applications.json").get("by_issue", {}) or {}
    waitlist: list[dict[str, Any]] = state.get_json("waitlist.json").get("entries", []) or []
    events = _parse_events(state.get_text("events.jsonl"))

    # ---- offices ----
    official_user_ids: set[int] = set()
    officials: list[dict[str, Any]] = []
    for pos in config.all_positions:
        for member in seats.get(pos.id, []) or []:
            uid = int(member.get("user_id", -1))
            official_user_ids.add(uid)
            login = str(member.get("login", ""))
            officials.append(
                {
                    "user_id": uid,
                    "login": login,
                    "profile_url": f"https://github.com/{quote(login, safe='')}" if login else None,
                    "title": pos.title,
                    "rank": pos.rank,
                    "tier": pos.tier,
                    "department_id": pos.department_id,
                    "department": pos.department_name,
                    "appointed_at": member.get("appointed_at"),
                    "issue_number": member.get("issue_number"),
                    "source": member.get("source", "imperial_exam"),
                    "issue_url": f"{repo_url}/issues/{member.get('issue_number')}" if member.get("issue_number") else None,
                }
            )
    officials_in_office = len(officials)
    vacancies: list[dict[str, Any]] = []
    for pos in config.all_positions:
        remaining = pos.capacity - len(seats.get(pos.id, []) or [])
        if remaining > 0:
            vacancies.append(
                {
                    "id": pos.id,
                    "title": pos.title,
                    "rank": pos.rank,
                    "tier": pos.tier,
                    "department_id": pos.department_id,
                    "department": pos.department_name,
                    "mission": pos.department_mission,
                    "summary": pos.summary,
                    "capacity": pos.capacity,
                    "remaining": remaining,
                    "apply_url": build_position_apply_url(repository, pos),
                }
            )

    # ---- honors ----
    def person_status(uid: int) -> tuple[str, str]:
        rec = citizens.get(str(uid))
        if not rec:
            return "unknown", "籍册未录"
        status = rec.get("status")
        if status == "defected":
            return "defected", "已叛逃"
        if status == "vanished":
            return "vanished", "销号失踪"
        if uid in official_user_ids:
            return "official", "在朝"
        return "active", "在野"

    founders_list: list[dict[str, Any]] = []
    for item in sorted(founders.values(), key=lambda x: int(x.get("order", 0))):
        uid = int(item.get("user_id", -1))
        status_key, status_text = person_status(uid)
        founders_list.append(
            {
                "order": int(item.get("order", 0)),
                "login": str(item.get("login", "")),
                "title": str(item.get("title", "")),
                "status": str(item.get("status", "pending")),
                "reason": str(item.get("reason", "")),
                "joined_at": item.get("joined_at"),
                "sealed_at": item.get("sealed_at"),
                "person_status": status_key,
                "person_status_text": status_text,
            }
        )
    honorary_list: list[dict[str, Any]] = []
    for item in sorted(honorary, key=lambda x: str(x.get("granted_at", "")), reverse=True):
        uid = int(item.get("user_id", -1))
        status_key, status_text = person_status(uid)
        honorary_list.append(
            {
                "login": str(item.get("login", "")),
                "title": str(item.get("title", "")),
                "reason": str(item.get("reason", "")),
                "granted_at": item.get("granted_at"),
                "source_issue": item.get("source_issue"),
                "issue_url": f"{repo_url}/issues/{item.get('source_issue')}" if item.get("source_issue") else None,
                "person_status": status_key,
                "person_status_text": status_text,
            }
        )
    sealed_founders = sum(1 for f in founders_list if f["status"] == "sealed")
    reserved_founders = len(founders_list)
    founders_quota = int(config.founding_config["quota"])

    # ---- recent reviews ----
    reviews: list[dict[str, Any]] = []
    label_map = {
        "approve": "准奏",
        "waitlist": "候补",
        "waitlist_honorary": "候补 · 特赐虚衔",
        "reject": "驳回",
        "honorary": "特赐虚衔",
    }
    for rec in apps.values():
        status = rec.get("status")
        if status not in REVIEW_STATUSES:
            continue
        office = rec.get("real_office") or {}
        succession = rec.get("appointment_source") == "succession"
        if succession:
            label = "递补授官"
            tone = "jade"
            excerpt = f"原候补者经自动递补，授 {office.get('department', '')} · {office.get('title', '')}（{office.get('rank', '')}）。"
            decided_at = rec.get("appointed_at") or rec.get("decided_at")
        else:
            label = label_map.get(str(status), str(rec.get("label", "")))
            tone = {
                "approve": "jade",
                "waitlist": "blue",
                "waitlist_honorary": "purple",
                "reject": "red",
                "honorary": "gold",
            }.get(str(status), "gray")
            excerpt = _excerpt(str(rec.get("edict", "")))
            decided_at = rec.get("decided_at")
        application_excerpt = str(rec.get("memorial_quote") or "").strip()
        if not application_excerpt:
            application_excerpt = (
                "原候补者依序递补，无须再上奏折。"
                if succession
                else "原折未存摘句，请展开 Issue 阅卷。"
            )
        application_text, application_truncated = _application_text_for_display(rec)
        edict_text = excerpt if succession else _excerpt(str(rec.get("edict", "")), limit=100000)
        reviews.append(
            {
                "issue_number": rec.get("issue_number"),
                "login": str(rec.get("login", "")),
                "label": label,
                "status": str(status),
                "tone": tone,
                "requested_position": str(rec.get("target_raw", "")),
                "position_title": str(office.get("title") or rec.get("target_raw") or ""),
                "department": str(office.get("department", "")),
                "rank": str(office.get("rank", "")),
                "total": rec.get("total"),
                "decided_at": decided_at,
                "application_excerpt": application_excerpt,
                "application_text": application_text,
                "application_truncated": application_truncated,
                "edict_excerpt": excerpt,
                "edict_text": edict_text,
                "issue_url": f"{repo_url}/issues/{rec.get('issue_number')}" if rec.get("issue_number") else None,
            }
        )
    reviews.sort(key=lambda r: _parse_dt(r.get("decided_at")) or datetime.min.replace(tzinfo=timezone.utc), reverse=True)
    recent_reviews = reviews[:10]

    # ---- defectors ----
    former_office: dict[int, str] = {}
    for item in history:
        if item.get("type") == "dismissed" and item.get("reason") == "defection":
            former_office[int(item.get("user_id", -1))] = str(item.get("position_title", ""))
    defectors: list[dict[str, Any]] = []
    for key, rec in citizens.items():
        uid = int(rec.get("user_id", key))
        count = int(rec.get("defection_count", 0))
        status = rec.get("status")
        if count <= 0 and status != "defected":
            continue
        if status == "defected":
            state_text, tone = "在逃", "red"
        elif status == "active":
            state_text, tone = "已归队", "jade"
        else:
            state_text, tone = "已销号", "gray"
        defectors.append(
            {
                "user_id": uid,
                "login": str(rec.get("login", "")),
                "ordinal": int(rec.get("ordinal", 0)),
                "defection_count": count,
                "last_defected_at": rec.get("last_defected_at"),
                "last_defection_text": _joined_time(rec.get("last_defected_at")),
                "former_office": former_office.get(uid),
                "state": state_text,
                "tone": tone,
                "returned_at": rec.get("returned_at"),
            }
        )
    defectors.sort(key=lambda r: _parse_dt(r.get("last_defected_at")) or datetime.min.replace(tzinfo=timezone.utc), reverse=True)

    # ---- activity ----
    activity: list[dict[str, Any]] = []
    for event in reversed(events):
        mapped = _activity_entry(event)
        if mapped is None:
            continue
        text, tone = mapped
        activity.append({"at": event.get("at"), "type": event.get("type"), "text": text, "tone": tone})
        if len(activity) >= 20:
            break

    # ---- overview ----
    active_count = sum(1 for r in citizens.values() if r.get("status") == "active")
    cumulative_defections = sum(int(r.get("defection_count", 0)) for r in citizens.values())
    overview = {
        "stars": int(citizens_doc.get("last_snapshot_count", active_count)),
        "registered_citizens": len(citizens),
        "active_citizens": active_count,
        "officials_in_office": officials_in_office,
        "total_seats": config.total_seats,
        "vacancies": max(0, config.total_seats - officials_in_office),
        "current_defectors": sum(1 for d in defectors if d["state"] == "在逃"),
        "cumulative_defections": cumulative_defections,
        "founders_reserved": reserved_founders,
        "founders_sealed": sealed_founders,
        "founders_quota": founders_quota,
        "honorary_titles": len(honorary_list),
        "waitlist_count": len(waitlist),
        "last_snapshot_at": citizens_doc.get("last_snapshot_at"),
    }

    # ---- gazettes ----
    gaz_doc = state.get_json("gazettes.json")
    gaz_issues = gaz_doc.get("issues", {}) or {}
    gaz_records = sorted(
        (r for r in gaz_issues.values() if isinstance(r, dict) and r.get("status") == "published"),
        key=lambda r: str(r.get("date", "")),
        reverse=True,
    )
    archive = [
        {
            "date": r.get("date"),
            "issue_no": r.get("issue_no"),
            "title": r.get("title"),
            "commentary_status": r.get("commentary_status"),
            "discussion_url": (r.get("discussion") or {}).get("url"),
            "published_at": r.get("published_at"),
            "href": f"daily/{r.get('date')}.html",
        }
        for r in gaz_records
    ]
    latest = None
    if gaz_records:
        r = gaz_records[0]
        latest = {
            "date": r.get("date"),
            "issue_no": r.get("issue_no"),
            "title": r.get("title"),
            "published_at": r.get("published_at"),
            "commentary_status": r.get("commentary_status"),
            "discussion_url": (r.get("discussion") or {}).get("url"),
            "href": f"daily/{r.get('date')}.html",
            "html": markdown_to_safe_html(str(r.get("markdown", ""))),
        }

    return {
        "schema_version": 1,
        "generated_at": generated,
        "repository": repository,
        "links": links,
        "departments": [
            {"id": d["id"], "name": d["name"], "mission": d.get("mission", "")}
            for d in config.positions["departments"]
        ],
        "overview": overview,
        "vacancies": vacancies,
        "officials": officials,
        "honors": {
            "founders": founders_list,
            "honorary": honorary_list,
            "quota": founders_quota,
            "reserved": reserved_founders,
            "sealed": sealed_founders,
        },
        "recent_reviews": recent_reviews,
        "defectors": defectors,
        "activity": activity,
        "gazettes": {"latest": latest, "archive": archive, "total": len(archive)},
    }


def render_archive_page(record: dict[str, Any], data: dict[str, Any]) -> str:
    title = html.escape(str(record.get("title", "AI 朝廷邸报")), quote=True)
    body = markdown_to_safe_html(str(record.get("markdown", "")))
    repo = html.escape(str(data["repository"]), quote=True)
    discussion = (record.get("discussion") or {}).get("url")
    discussion_link = (
        f'<a href="{html.escape(str(discussion), quote=True)}" target="_blank" rel="noopener">在 GitHub Discussions 查看</a>'
        if discussion
        else ""
    )
    return f"""<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>{title} · AI 朝廷邸报</title>
  <link rel="icon" type="image/svg+xml" href="../assets/logo.svg">
  <link rel="stylesheet" href="../assets/style.css">
</head>
<body class="archive-page">
  <div class="paper">
    <nav class="archive-nav">
      <a href="../index.html">← 返回 AI 朝廷观礼台</a>
      <span class="seal-mini">邸报</span>
      {discussion_link}
    </nav>
    <article class="gazette-body">
      {body}
    </article>
    <footer class="site-footer">
      <p>AI 朝廷 · {repo} · 邸报存档页</p>
      <p>本页面事实由事件账本自动生成；所有官职、封号、虚衔均为虚构娱乐头衔。</p>
    </footer>
  </div>
</body>
</html>
"""


def render_unavailable_page(message: str) -> str:
    safe = html.escape(message, quote=True)
    return f"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>邸报存档不可用</title><link rel="icon" type="image/svg+xml" href="../assets/logo.svg"><link rel="stylesheet" href="../assets/style.css"></head>
<body class="archive-page"><div class="paper"><nav class="archive-nav"><a href="../index.html">← 返回 AI 朝廷观礼台</a></nav>
<h1>邸报存档暂不可用</h1><p>{safe}</p></div></body></html>
"""


def write_site(
    root: Path,
    output_dir: Path,
    config: BotConfig,
    state: StateSnapshot,
    *,
    repository: str,
    generated_at: str | None = None,
) -> dict[str, Any]:
    data = build_site_data(config, state, repository=repository, generated_at=generated_at)
    output_dir.mkdir(parents=True, exist_ok=True)
    assets_src = root / "site" / "assets"
    assets_dst = output_dir / "assets"
    if assets_dst.exists():
        shutil.rmtree(assets_dst)
    shutil.copytree(assets_src, assets_dst)
    template = (root / "site" / "index.html").read_text(encoding="utf-8")
    # GitHub Pages/CDN 会缓存 data.js；用构建时间做查询串，新构建立即拿到新账本。
    build_id = str(data.get("generated_at") or "").replace("-", "").replace(":", "").replace("T", "").replace("Z", "")
    if build_id:
        template = template.replace('src="data.js"', f'src="data.js?v={build_id}"')
    (output_dir / "index.html").write_text(template, encoding="utf-8")
    payload = json.dumps(data, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/")
    (output_dir / "data.js").write_text("window.__SURRENDER_DATA__ = " + payload + ";\n", encoding="utf-8")
    daily_dir = output_dir / "daily"
    daily_dir.mkdir(exist_ok=True)
    for date_str, record in (state.get_json("gazettes.json").get("issues", {}) or {}).items():
        if isinstance(record, dict) and record.get("status") == "published":
            (daily_dir / f"{date_str}.html").write_text(render_archive_page(record, data), encoding="utf-8")
    return data
