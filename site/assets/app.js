/* AI 朝廷观礼台：读取 data.js 中的公开 state 快照并渲染 8 个模块。所有动态文本均转义后插入。 */
(function () {
  "use strict";

  const DATA = window.__SURRENDER_DATA__;
  const $ = (selector) => document.querySelector(selector);
  const esc = (value) =>
    String(value === null || value === undefined ? "" : value).replace(/[&<>"']/g, (ch) => ({
      "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
    }[ch]));
  const num = (value) => (Number.isFinite(Number(value)) ? Number(value) : 0);
  const toneClass = (tone) => "tone-" + (["gold", "jade", "red", "blue", "purple", "gray"].includes(tone) ? tone : "gray");

  function fmtDate(value) {
    if (!value) return "—";
    const d = new Date(value);
    if (Number.isNaN(d.getTime())) return String(value);
    try {
      return new Intl.DateTimeFormat("zh-CN", { timeZone: "Asia/Shanghai", year: "numeric", month: "2-digit", day: "2-digit" }).format(d);
    } catch (_e) { return d.toISOString().slice(0, 10); }
  }
  function fmtDateTime(value) {
    if (!value) return "—";
    const d = new Date(value);
    if (Number.isNaN(d.getTime())) return String(value);
    try {
      const parts = new Intl.DateTimeFormat("zh-CN", { timeZone: "Asia/Shanghai", month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", hour12: false }).formatToParts(d);
      const pick = (type) => (parts.find((p) => p.type === type) || {}).value || "";
      return `${pick("month")}-${pick("day")} ${pick("hour")}:${pick("minute")}`;
    } catch (_e) { return d.toISOString().slice(5, 16).replace("T", " "); }
  }
  function empty(text) { return `<div class="empty">${esc(text)}</div>`; }

  function boot() {
    if (!DATA) {
      document.body.insertAdjacentHTML("afterbegin", '<div class="noscript">未能载入朝廷账本 data.js。</div>');
      return;
    }
    const ov = DATA.overview || {};
    document.querySelectorAll("[data-link]").forEach((a) => {
      const url = DATA.links && DATA.links[a.dataset.link];
      if (url) a.href = url;
    });
    const updated = $("#updated-at");
    if (updated) updated.textContent = `账本更新于 ${fmtDateTime(DATA.generated_at)}（北京时间） · 快照 ${fmtDateTime(ov.last_snapshot_at)}`;

    // 今日朝堂
    const stats = [
      { label: "GitHub Star 总数", value: num(ov.stars), unit: "★", foot: "当前公开 Star 快照", cls: "gold" },
      { label: "已登记臣民", value: num(ov.registered_citizens), unit: "人", foot: `仍在册活跃 ${num(ov.active_citizens)} 人`, cls: "" },
      { label: "在朝官员", value: num(ov.officials_in_office), unit: `/ ${num(ov.total_seats)} 席`, foot: `候补队列 ${num(ov.waitlist_count)} 人`, cls: "jade" },
      { label: "空缺职位", value: num(ov.vacancies), unit: "席", foot: "招贤榜虚位以待", cls: "" },
      { label: "累计叛逃", value: num(ov.cumulative_defections), unit: "人次", foot: `当前在逃 ${num(ov.current_defectors)} 人`, cls: "accent" },
      { label: "开国元勋", value: num(ov.founders_reserved), unit: `/ ${num(ov.founders_quota)} 席`, foot: `已封号 ${num(ov.founders_sealed)} 人 · 天降虚衔 ${num(ov.honorary_titles)} 枚`, cls: "gold" },
    ];
    $("#stats").innerHTML = stats.map((s) => `
      <article class="stat-card ${s.cls}">
        <span class="stat-label">${esc(s.label)}</span>
        <div class="stat-value">${esc(s.value)}<small>${esc(s.unit)}</small></div>
        <p class="stat-foot">${esc(s.foot)}</p>
      </article>`).join("");

    // 招贤榜
    const vacancies = DATA.vacancies || [];
    const openSeats = vacancies.reduce((sum, v) => sum + num(v.remaining), 0);
    $("#vacancy-count").textContent = `空缺 ${openSeats} 席 · ${vacancies.length} 种职位`;
    $("#vacancy-grid").innerHTML = vacancies.length ? vacancies.map((v) => `
      <article class="vacancy-card">
        <div class="vacancy-top"><span class="vacancy-dept">${esc(v.department)}</span><span class="seats-left">余 ${num(v.remaining)} 席</span></div>
        <h3 class="vacancy-title">${esc(v.title)}</h3>
        <p class="vacancy-desc">${esc(v.summary)}</p>
        <div class="vacancy-foot"><span class="vacancy-rank">${esc(v.rank)} · ${esc(v.tier === "head" ? "主官" : v.tier === "deputy" ? "副官" : "属官")}</span><a class="mini-btn" href="${esc(v.apply_url || DATA.links.apply)}" target="_blank" rel="noopener">申请此职 →</a></div>
      </article>`).join("") : empty("朝班已满，三十六席俱在；仍可通过招贤申请，优异者入候补。");

    // 官员名录
    const officials = DATA.officials || [];
    const depts = DATA.departments || [];
    $("#official-count").textContent = `${officials.length} 人在朝`;
    let deptFilter = "all";
    let searchText = "";
    const filterButtons = [{ id: "all", name: "全部" }].concat(depts);
    $("#dept-filters").innerHTML = filterButtons.map((d) => `<button class="chip ${d.id === "all" ? "active" : ""}" data-dept="${esc(d.id)}">${esc(d.name)}</button>`).join("");

    function renderOfficials() {
      const q = searchText.trim().toLowerCase();
      const shown = officials.filter((o) => (deptFilter === "all" || o.department_id === deptFilter) && (!q || `${o.login} ${o.title} ${o.department} ${o.rank}`.toLowerCase().includes(q)));
      $("#official-grid").innerHTML = shown.length ? shown.map((o) => `
        <article class="official-card">
          <div class="official-head">${o.profile_url ? `<a class="login official-login" href="${esc(o.profile_url)}" target="_blank" rel="noopener" title="打开 @${esc(o.login)} 的 GitHub 主页">@${esc(o.login)}</a>` : `<span class="login">@${esc(o.login)}</span>`}<span class="tag ${o.source === "succession" ? "tone-gold" : "tone-jade"}">${o.source === "succession" ? "候补递补" : "科举授官"}</span></div>
          <h3 class="official-title">${esc(o.title)}</h3>
          <p class="official-dept">${esc(o.department)} · ${esc(o.rank)} · ${esc(o.tier === "head" ? "主官" : o.tier === "deputy" ? "副官" : "属官")}</p>
          <div class="official-meta"><span>授官 ${esc(fmtDate(o.appointed_at))}</span>${o.issue_url ? `<a href="${esc(o.issue_url)}" target="_blank" rel="noopener">原旨 Issue #${esc(o.issue_number)} →</a>` : "<span>名录在册</span>"}</div>
        </article>`).join("") : empty("此范围内暂无人任职，虚位以待后来者。");
    }
    $("#dept-filters").addEventListener("click", (event) => {
      const button = event.target.closest("[data-dept]");
      if (!button) return;
      deptFilter = button.dataset.dept;
      document.querySelectorAll("#dept-filters .chip").forEach((c) => c.classList.toggle("active", c === button));
      renderOfficials();
    });
    $("#official-search").addEventListener("input", (event) => { searchText = event.target.value || ""; renderOfficials(); });
    renderOfficials();

    // 荣誉名录
    const honors = DATA.honors || { founders: [], honorary: [], quota: 100, reserved: 0, sealed: 0 };
    $("#founder-count").textContent = `开国元勋 ${num(honors.reserved)} / ${num(honors.quota)}`;
    let honorTab = "founders";
    function renderHonor() {
      const host = $("#honor-panel");
      if (honorTab === "founders") {
        const list = honors.founders || [];
        host.innerHTML = list.length ? `<div class="founder-grid">${list.map((f) => {
          const sealed = f.status === "sealed";
          return `<article class="founder-card ${sealed ? "sealed" : "pending"}">
            <div class="founder-order"><span>No.${String(num(f.order)).padStart(3, "0")}</span><span class="tag ${toneClass(f.person_status === "defected" || f.person_status === "vanished" ? "gray" : "gold")}">${esc(f.person_status_text)}</span></div>
            <h3 class="founder-title"${f.reason ? ` title="${esc(f.reason)}"` : ""}>${sealed ? esc(f.title) : "封号待翰林院拟订……"}</h3>
            <div class="founder-login"><span class="login">@${esc(f.login)}</span><span>${sealed ? esc(fmtDate(f.sealed_at || f.joined_at)) : "名额已锁定"}</span></div>
          </article>`; }).join("")}</div>` : empty("开国元勋席位虚悬，等待第一位点亮 Star、递上降表的义士。");
      } else {
        const list = honors.honorary || [];
        host.innerHTML = list.length ? `<div class="honorary-list">${list.map((h) => `
          <article class="honorary-card">
            <div class="founder-order"><span class="tag tone-purple">天降彩蛋 · 特赐虚衔</span><span class="tag ${toneClass(h.person_status === "defected" ? "gray" : "purple")}">${esc(h.person_status_text)}</span></div>
            <h3 class="honorary-title">「${esc(h.title)}」</h3>
            <div class="founder-login"><span class="login">@${esc(h.login)}</span><span>${esc(fmtDate(h.granted_at))}${h.issue_url ? ` · <a href="${esc(h.issue_url)}" target="_blank" rel="noopener">查看原旨</a>` : ""}</span></div>
            <p class="honorary-reason">${esc(h.reason)}</p>
          </article>`).join("")}</div>` : empty("彩蛋尚未砸中任何人。新朝初立，虚衔可遇不可求。");
      }
    }
    document.querySelectorAll(".honor-tabs .tab").forEach((tab) => tab.addEventListener("click", () => {
      honorTab = tab.dataset.tab;
      document.querySelectorAll(".honor-tabs .tab").forEach((t) => { const on = t === tab; t.classList.toggle("active", on); t.setAttribute("aria-selected", on ? "true" : "false"); });
      renderHonor();
    }));
    renderHonor();

    // 吏部朱批
    const reviews = DATA.recent_reviews || [];
    const tones = ["gold", "jade", "red", "blue", "purple", "gray"];
    $("#review-list").innerHTML = reviews.length ? reviews.map((r) => {
      const verdictTone = tones.includes(r.tone) ? r.tone : "gray";
      const requested = r.requested_position || r.position_title || "未填志愿";
      const award = r.department ? `${r.department} · ${r.position_title}${r.rank ? `（${r.rank}）` : ""}` : "";
      const petition = String(r.application_text || r.application_excerpt || "").trim();
      const edict = String(r.edict_text || r.edict_excerpt || "").trim();
      const score = r.total !== null && r.total !== undefined ? `<span class="memorial-score">吏部评分 <strong>${esc(r.total)}</strong><span>/100</span></span>` : "";
      return `
      <article class="memorial-card verdict-${verdictTone}">
        <div class="memorial-topline">
          <span class="memorial-case">吏部案卷 · Issue #${esc(r.issue_number)}</span>
          <span class="memorial-date">${esc(fmtDateTime(r.decided_at))}</span>
        </div>
        <div class="memorial-spread">
          <section class="memorial-side memorial-petition" aria-label="申请方的奏折">
            <div class="memorial-kicker"><span class="memorial-seal" aria-hidden="true">奏</span><span>申请人 · 奏折</span></div>
            <div class="memorial-person"><span class="memorial-login">@${esc(r.login)}</span><span class="memorial-intent">求 · ${esc(requested)}</span></div>
            <div class="memorial-application">${petition ? esc(petition) : '<span class="memorial-muted">原折未存原文，请展开 Issue 阅卷。</span>'}</div>
            ${r.application_truncated ? '<div class="memorial-cut">原文超过 500 字 · 已摘选保留最搞笑的一段</div>' : ""}
            <div class="memorial-side-foot">${score}</div>
          </section>
          <div class="memorial-fold" aria-hidden="true"><span>批</span></div>
          <section class="memorial-side memorial-edict" aria-label="吏部尚书的朱批答复">
            <div class="memorial-kicker"><span class="memorial-seal is-edict" aria-hidden="true">朱</span><span>吏部尚书·AI · 朱批</span><span class="badge ${toneClass(r.tone)}">${esc(r.label)}</span></div>
            ${award ? `<div class="memorial-award">着授 <strong>${esc(award)}</strong></div>` : ""}
            <p class="review-text">${esc(edict)}</p>
            <div class="memorial-side-foot">${r.issue_url ? `<a class="review-link" href="${esc(r.issue_url)}" target="_blank" rel="noopener">查看原案卷 · Issue #${esc(r.issue_number)} →</a>` : '<span class="memorial-muted">案卷在册</span>'}</div>
          </section>
        </div>
      </article>`;
    }).join("") : empty("吏部尚未开堂。第一份求官申请将在这里留下它的朱批。");

    // 叛逃榜
    const defectors = DATA.defectors || [];
    $("#defector-count").textContent = `${defectors.length} 条记录 · 当前在逃 ${num(ov.current_defectors)} 人`;
    $("#defector-list").innerHTML = defectors.length ? defectors.map((d) => `
      <div class="defector-row">
        <span class="defector-no">No.${String(num(d.ordinal)).padStart(3, "0")}</span>
        <div><span class="defector-name">@${esc(d.login)}</span><span class="defector-sub">叛逃 ${num(d.defection_count)} 次${d.former_office ? ` · 曾任 ${esc(d.former_office)}，已革职` : ""}${d.last_defection_text ? ` · 最近 ${esc(d.last_defection_text)}` : ""}</span></div>
        <div class="defector-right"><span class="badge ${toneClass(d.tone)}">${esc(d.state)}</span></div>
      </div>`).join("") : empty("叛逃榜空空如也。看来 AI 陛下深得人心——或者大家只是忘了取消 Star。");

    // 朝堂动态
    const activity = DATA.activity || [];
    $("#activity-list").innerHTML = activity.length ? activity.map((a) => `<li class="${toneClass(a.tone)}"><p class="activity-text">${esc(a.text)}</p><span class="activity-time">${esc(fmtDateTime(a.at))} · 北京时间</span></li>`).join("") : '<li class="tone-gray"><p class="activity-text">朝堂初立，四方静默，等待第一位臣民。</p></li>';

    // 每日邸报
    const gaz = DATA.gazettes || { latest: null, archive: [], total: 0 };
    if (gaz.latest) {
      const g = gaz.latest;
      $("#gazette-latest").innerHTML = `
        <div class="gazette-latest-meta"><span>最新一期 · ${esc(g.title)}</span><span>${g.discussion_url ? `<a href="${esc(g.discussion_url)}" target="_blank" rel="noopener">在 Discussions 讨论 →</a>` : "已归档至 Pages"}</span></div>
        <div class="gazette-body">${g.html}</div>`;
    } else {
      $("#gazette-latest").innerHTML = empty("邸报尚未创刊。朝堂初立，第一份朝报正在路上。");
    }
    const archive = gaz.archive || [];
    $("#gazette-archive").innerHTML = archive.length ? `<span class="label">往期存档</span>` + archive.map((a, i) => `<a class="archive-chip ${i === 0 ? "current" : ""}" href="${esc(a.href)}">${esc(a.date)} · 第 ${String(num(a.issue_no)).padStart(3, "0")} 期</a>`).join("") : "";
  }

  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", boot);
  else boot();
})();
