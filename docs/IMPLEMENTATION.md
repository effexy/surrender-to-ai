# Phase 1 实现进度与开发指南

> 最后更新：2026-12-21 · 规则版本 v0.3 · 代码版本 0.1.0

## 已完成

- [x] 规则/配置：`constitution/CONSTITUTION.md`、`DECLARATION.md`、`config/*.yml`、Issue Form、四套提示词
- [x] 审核核心 `surrender_bot/review.py`：预检、DeepSeek 评分与批语、严格 JSON 校验、确定性录用/候补/驳回/违规、3% 虚衔彩蛋、标题校验、评论渲染
- [x] GitHub REST/Git Data 客户端 `surrender_bot/github_api.py`
- [x] `state` 分支存储 `surrender_bot/state_store.py`（乐观并发重试）
- [x] Issue 应用服务 `surrender_bot/application_service.py`：幂等评论标记、pending 暂存、落账、标签、关闭
- [x] 入口 `.github/workflows/review-application.yml` + `scripts/run_review.py`
- [x] Star 快照状态机 `surrender_bot/snapshot_service.py`：按 `starred_at` 编号、连续两次缺失才判叛逃、销号失踪区分、归队保留历史、官员自动革职、候补按分数/提交时间递补并通知原 Issue
- [x] 开国封号生成 `surrender_bot/title_generator.py`：前 100 名保底封号、失败保留 pending 下次快照重试、永久封存、全局去重
- [x] 入口 `.github/workflows/snapshot-stargazers.yml` + `scripts/run_snapshot.py`（错峰每 10 分钟 + 新 Star `watch` 即时触发 + 手动触发）
- [x] 每日邸报 `surrender_bot/gazette_service.py`：事件账本按北京时间自然日汇总、七栏目 Markdown（含「奏折摘选」：按创意分遴选当日奏折原句与朱批）、AI 按语数字防幻觉与降级省略、Discussions 发布/降级、`gazettes.json` 幂等账本、漏期自动补发
- [x] 入口 `.github/workflows/daily-gazette.yml` + `scripts/run_gazette.py`（每日 UTC 00:00 = 北京时间 08:00 + 手动指定日期补发）
- [x] 观礼台 `surrender_bot/site_builder.py` + `site/` + `scripts/publish_site.py`：读取 state 生成 `dist/index.html`、`data.js`、静态资源与 `daily/YYYY-MM-DD.html` 存档
- [x] GitHub Pages 部署 `.github/workflows/pages.yml`（push main / 上游工作流完成后自动重建 / 手动触发）
- [x] 剧场化 `README.md`
- [x] CI `.github/workflows/ci.yml`
- [x] 初始里程碑提交 `ca62361` 已推送到 `origin/main`（2026-12-21；正式环境尚未配置 Secrets、未启用定时任务）
- [x] Mock 演示 `scripts/demo_review.py`、`examples/`

## 开发与测试（本地）

```sh
python3.12 -m venv .venv
.venv/bin/python -m pip install -r requirements-dev.txt
.venv/bin/python scripts/validate_config.py
.venv/bin/python -m pytest
.venv/bin/python scripts/demo_review.py
```

测试完全离线：`MockLLM` 按脚本返回预设 JSON，`tests/test_github_state.py` 的 `FakeGitHub` 模拟 GitHub API，不消耗 DeepSeek 额度、不访问真实仓库。

## 审核工作流（`review-application.yml`）

触发：`issues: [opened, edited]`，且 Issue 带有 `application` 标签并处于 open 状态。每个 Issue 独立并发组。

流程：

1. 读取 live 事件 → 表单解析与格式预检（失败则评论退件、打 `表单有误`、关闭）；
2. 拉取用户公开信息、检查是否 Star、结合 `state` 中历史记录检查待审/在朝等资格（失败 → `未受理`）；账号注册天数、滚动提交次数与驳回冷却限制当前暂停启用；
3. 向 `state` 写入 `pending` 记录；
4. 从 `state` 计算实时空缺、已占用封号/虚衔 → 调用 `ReviewEngine`；
5. 落账：`officials.json` / `waitlist.json` / `honorary_titles.json` / `applications.json` / `events.jsonl` / `reviews.jsonl`；
6. 评论批复（隐藏标记 `<!-- surrender-bot:review issue=… body=… -->` 防重复）→ 加结论标签 → 移除 `待审` → 按结论关闭（准奏 completed；驳回/虚衔/违规 not_planned；候补保持 open）。

AI 持续不可用：Issue 保持 open、加 `待审`、只评论一次“吏部暂缓开堂”，`state` 保留 `pending`，重跑同一事件可恢复并完成批复。

### 运行所需 GitHub 设置

1. **Settings → Actions → General → Workflow permissions**：允许 read and write（工作流声明 `contents: write`、`issues: write`）；
2. **Secrets**：`DEEPSEEK_API_KEY`；可选 **Variables**：`DEEPSEEK_MODEL`（默认 `deepseek-chat`）、`DEEPSEEK_BASE_URL`（默认 `https://api.deepseek.com`）；
3. 标签由工作流首次运行时通过 API 自动创建；`application` 需存在以便 Issue Form 自动打标（也可先手动创建）；
4. 仓库需为公开后才会免费使用标准 runner（私有仓库会消耗 Actions 分钟数），未公开前请只用手动触发/Mock 演练，避免定时任务空耗。

## `state` 分支数据

| 文件 | 内容 |
| --- | --- |
| `citizens.json` | 臣民编号、Star 状态、叛逃次数、缺失嫌疑计数、归队/销号记录 |
| `officials.json` | `seats[position_id]` 在任名单；`history` 任命/革职记录 |
| `waitlist.json` | 候补队列（分数、提交时间、意向、是否服从调剂、来源 Issue） |
| `applications.json` | 按 Issue 编号的申请记录：pending/最终结论、评分、批次模型用量、edict |
| `founders.json` | 前 100 开国封号：pending 预约名额 / sealed 永久封存 |
| `honorary_titles.json` | 已授予的 3% 虚衔 |
| `gazettes.json` | 邸报账本：`next_issue_no`、各日期已发布记录的正文/事实/按语/Discussions 链接/内容哈希 |
| `events.jsonl` | 不可变事件账本（appointment / waitlist_joined / honorary_title_granted…），邸报与观礼台的事实源 |
| `reviews.jsonl` | 审核审计日志（模型、分数、token、抽签 roll/hit、结果；无任何密钥） |

## 快照工作流（`snapshot-stargazers.yml`）

触发：`watch`（新增 Star 即时触发，仅 `started`）、错峰 `schedule` 每 10 分钟 + `workflow_dispatch`。权限 `contents: write`、`issues: write`。GitHub 的 `schedule` 是 best-effort，不保证准点或必达；取消 Star 仍需靠定时/手动快照发现。

每次运行：拉取完整 Stargazers → 按 `starred_at`（同刻按 user id）登记新臣民 → 前 100 名预约并调用 DeepSeek 拟封号（缺 Key/失败则 pending，下次重试）→ 在册却缺席者第一次仅记嫌疑，连续第二次且 GitHub 账号仍存在才确认叛逃（账号 404 记销号失踪）→ 叛逃/失踪官员自动革职 → 仅对**本次实际空出的编制**按候补总分降序、提交时间升序递补 → 在原候补 Issue 评论递补批复、加 `准奏`、去 `候补`、关闭 completed。

## 邸报工作流（`daily-gazette.yml`）

触发：每日 UTC 00:00（北京时间 08:00）+ `workflow_dispatch`（可选输入 `date` 补发）。权限 `contents: write`、`discussions: write`。

流程：读取 `events.jsonl` → 按 Asia/Shanghai 前一日 00:00–23:59 分桶生成事实 JSON（名单、数字、职位变动全部来自账本；`memorial_reviewed` 事件按创意分降序取前三则「奏折摘选」，过长截断、清除 Markdown/@ 提醒）→ 渲染七栏目 Markdown → 可选调用 DeepSeek 写 80–120 字翰林院按语（校验 JSON、长度、HTML/链接/@/表情、禁止事实中不存在的新阿拉伯数字；失败重试一次后整段省略）→ 通过 GraphQL 发到 Discussions「邸报」分类（未开启/无分类时自动降级为只写入账本存档）→ 写 `gazettes.json`。

幂等与补发：以自然日为键，已发布直接跳过；首次运行只发昨日；已有历史后若漏发，下一次自动按日期顺序补齐最近 7 天内缺失期数，期号连续递增。

## 观礼台与 Pages（`pages.yml`）

`site/` 为静态前端源码（无框架、无外部 CDN）：`index.html`、`assets/style.css`、`assets/app.js`。`scripts/publish_site.py` 使用 `GITHUB_TOKEN` 读取 `state` 分支，生成：

页面生成为 `data.js` 加构建时间查询串（`data.js?v=…`）以绕过 Pages CDN 对旧账本的缓存。`pages.yml` 在 `deploy-pages` 遇到 GitHub artifact 读取瞬时失败时，等待 20 秒自动重试一次。触发仍为 main push、审核/快照/邸报工作流成功后的 `workflow_run` 与 `workflow_dispatch`。

- `dist/index.html`：8 模块单页壳；顺序为今日朝堂 → 在朝诸公（官员名录） → **吏部朱批** → 招贤榜 → 荣誉名录 → 叛逃榜 → 朝堂动态 → 每日邸报；产品名统一为 **观礼台**；
- `dist/data.js`：`window.__SURRENDER_DATA__` 公开快照（总览、吏部朱批、招贤榜、官员、荣誉、叛逃榜、动态、邸报索引）；每条 `recent_reviews` 带 `application_text`（完整两段原文，≤500 字）或超过 500 字时 AI 摘出的搞笑 `application_excerpt`（`application_truncated=true`），以及完整 `edict_text`（AI 朱批不再截成 230 字节选）、结论、评分和授职，供左右对开奏折卡片使用；
- `dist/daily/YYYY-MM-DD.html`：每期邸报存档页，Markdown 经先转义后渲染的有限语法转换；
- `dist/assets/*`：样式与渲染脚本（所有动态文本经 HTML 转义）。

「吏部朱批」卡片为左右对开奏折：左侧直接展示申请人两段原文（`life_story`/`sincere_request`，≤500 字全文）、用户名、意向与评分；右侧是结论徽章、授职（如准奏）、完整 AI 朱批及原 Issue 链接。中间以折痕虚线和「批」字印记分隔；窄屏自动折叠为上下两栏。

观礼台现直接展示申请人两段原文（≤500 字全文）；只有超过 500 字才摘选，并优先保留 AI 评审时选出的搞笑金句。审核落账时把两段已清洗原文写入 `applications.json`；旧记录由维护者按 Issue 原文回填。

申请表刻意精简为两段自由叙述：`life_story`（来者何人，≤300 字）、`sincere_request`（所为何事，≤300 字，两段合计 ≤500 字），再加 `acknowledgements`（一个确认项）。不再要求自荐书、能力经历、忠诚宣言、才艺展示等多项材料，短小有梗比官样文章更受评分规则鼓励。

**意向职位由可自由编辑的 Issue 标题携带**，不是表单字段：GitHub 目前存在 Issue Form 自定义字段被 URL 预填后约 300ms 被还原、无法编辑的问题，`dropdown` 又不支持 URL 预填。因此招贤榜每个空缺职位的「申请此职」链接只带 `template=apply.yml` 与标准 `title`（`[求官] 臣自荐为某官`），`title` 可随意改；通用申请入口的 YAML 默认标题是 `[求官] 臣自荐为服从调剂`。`parse_issue_form(body, config, title)` 从标题中识别唯一意向官职，无法识别时按表单有误关闭；`scripts/run_review.py` 的事件处理会把 `issue.title` 传入解析。

两段正文不做 URL 预填、不设默认模板；描述与 placeholder 只给灵感示例。`review.py` 的 `cleaned_application_fields` 会分别清洗两段，奏折摘录可来自任一段，复核 `memorial_quote` 时校验它确系两段原文的连续摘录。旧的 `strip_scaffold_text` 仅作历史缓存/旧格式的底纹容错保留。

部署：仓库 **Settings → Pages → Build and deployment → Source 选择 GitHub Actions**，之后 `Deploy dashboard` 会在 push main 或 Review/Snapshot/Gazette 工作流成功后自动构建部署。默认地址 `https://effexy.github.io/surrender-to-ai/`。

## 待实现

- [ ] 测试仓库彩排（真实 DeepSeek 批复质量/通过率校准）
- [ ] 测试仓库配置 Secrets 后验证真实 DeepSeek、Discussions、Pages，再在正式仓库逐项打开上线开关
- [ ] 后续功能：每日朝会（AI 开 Issue 主持科技/体育/游戏等安全话题讨论，评论巡查、当日纪要与邸报联动；详见 `docs/PROJECT_PLAN.md` 2.10，尚未实现）

## 上线安全开关（默认关闭）

代码推送到仓库后不会立即消耗额度或误发内容。以下 **Settings → Secrets and variables → Actions → Variables** 就绪后逐个开启：

| Repository Variable | 设为 `true` 后才启用 | 未开启时 |
| --- | --- | --- |
| `SURRENDER_SNAPSHOT_ENABLED` | 每 10 分钟 Star 快照、臣民登记、封号与递补 | 定时任务空跑跳过；仍可手动 `workflow_dispatch` 测试 |
| `SURRENDER_GAZETTE_ENABLED` | 每日 UTC 00:00 定时邸报 | 定时任务空跑跳过；仍可手动指定日期补发测试 |
| `SURRENDER_PAGES_ENABLED` | push main / 上游工作流完成后构建部署 Pages 观礼台 | 部署跳过 |

`CI` 与 `Review application` 不需要开关：CI 在 push/PR 时跑测试；审核仅在带 `application` 标签的 open Issue 出现时触发，正式开朝前不会产生 Issue。彩排阶段可在测试仓库用 `workflow_dispatch` 手动运行，正式开朝时再在正式仓库打开变量。
