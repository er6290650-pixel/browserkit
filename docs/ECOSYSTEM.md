# Ecosystem: Unified Management & Site Adaptation Rules / 统一管理与站点适配规则生态（v1.15）

> 中文简介：v1.15 在 v1.14 插件生态（Plugin Ecosystem + Marketplace + Chrome/Edge 扩展 + Userscripts）之上，新增 **统一管理系统**（`bk manage` / MCP `browser_manage`）与 **生态优化闭环**（本地非隐私反馈 → 站点规则提案 → 审核 → 本地启用 → 导出/投稿 → 社区 Feed 一键更新，`bk eco` / `bk site` / MCP `browser_ecosystem`）。所有相似生态能力收敛在 `browserkit/ecosystem/`，避免散落成屎山。
>
> English summary: v1.15 adds a **unified management system** and an **ecosystem optimization loop** on top of the v1.14 plugin/extension/userscript ecosystem. Everything is declarative, local-first, auditable, and bilingual (Chinese + English). Rules are pure metadata used for UI compatibility and authorized automation workflow hints — they never bypass login, CAPTCHA, access controls, paywalls, rate limits or anti-abuse systems.

---

## 1. Architecture at a glance / 架构总览

```text
                                       ┌─────────────────────────────────────────────┐
                                       │            CLI / MCP Entry                   │
                                       │ bk manage | bk eco | bk site                 │
                                       │ browser_manage | browser_ecosystem           │
                                       └─────────────────────┬───────────────────────┘
                                                             │ (thin adapters only)
                                       ┌─────────────────────▼───────────────────────┐
                                       │        browserkit/ecosystem/ (v1.15)         │
                                       │                                               │
  browserkit/plugins.py ──────────────▶│  manager.py    unified view: plugin /         │
  (existing engine: plugin +           │                extension / userscript /       │
   extension + userscript +            │                site-rule; health; HTML report  │
   marketplace + hooks)                │                                               │
                                       │  sites.py      declarative site rules,        │
                                       │                matcher, runtime apply,       │
  browserkit/journal.py ──────────────▶│                feeds/packs/rollback          │
  (local full logs)                    │                                               │
                                       │  feedback.py   non-private hostname signals,  │
  browserkit/session.py ──────────────▶│                proposals, review, export     │
  (auto context + after-nav hooks)     │                                               │
                                       │  common.py     paths, atomic JSON, sha256,   │
                                       │                fetch guard, matching,        │
                                       │                canonical bilingual disclaimer │
                                       │  cli.py        argparse + dispatch           │
                                       └─────────────────────┬───────────────────────┘
                                                             │
                  ┌──────────────────────────────────────────┴──────────────────────────┐
                  ▼                                                                     ▼
        data/ecosystem/ (local state)                                 site_rules/ (repo builtin pack)
        ├── site_rules/state.json                                     ├── index.json
        ├── site_rules/rules/<id>.json                                └── packs/starter.json
        ├── feedback/signals.json
        ├── feedback/manual.jsonl
        ├── proposals/<pid>.json
        ├── backups/<tag>-<ts>/
        ├── feeds_cache/
        └── reports/manage-<ts>.html
```

Design rule / 架构红线：**new ecosystem capabilities belong in `browserkit/ecosystem/` and reuse existing engines instead of creating parallel stores**. `plugins.py` remains the single engine for plugins/extensions/userscripts; `sites.py` is the single engine for site rules; `manager.py` only composes views/actions. See [`ARCHITECTURE.md`](ARCHITECTURE.md).

---

## 2. Unified management system / 统一管理系统（`bk manage`）

One command surface for every ecosystem asset / 一个入口管理所有生态资产：

| Type / 类型 | Storage & engine / 存储与引擎 | Enable/disable | Attach to profile | Remove |
|---|---|---|---|---|
| `plugin`（含 script / hook / adapter / builtin） | `browserkit/plugins.py`（`data/plugins/`, `config/plugins.json`） | 支持 | 不适用 | `--yes`，带备份 |
| `extension`（Chrome/Edge MV2/MV3） | `browserkit/plugins.py` + profile 配置 | 支持 | 支持（`--load-extension` 会话内加载） | `--yes`，带备份 |
| `userscript`（`.user.js`） | `browserkit/plugins.py` + profile 配置 | 支持 | 支持（`add_init_script` + `@match`/`@run-at` 守卫） | `--yes`，带备份 |
| `site-rule`（声明式站点规则） | `browserkit/ecosystem/sites.py`（`data/ecosystem/site_rules/` + 内置 `site_rules/`） | 支持 | 不适用（按域名全局匹配） | `--yes`，带备份；内置规则移除本地覆盖后恢复内置启用 |

### CLI

```bash
bk manage overview                  # 总览：数量、健康分、策略、免责声明
bk manage list [--type plugin|extension|userscript|site|all] [--status enabled|disabled|installed] [--query Q] [--all]
bk manage show <id>                 # 详情（含风险提示、来源、复用/引擎信息）
bk manage enable <id> | disable <id>
bk manage remove <id> --yes         # 移除受管项（需显式确认）
bk manage attach <ext-or-userscript-id> -p <profile>
bk manage detach <ext-or-userscript-id> -p <profile>
bk manage health | doctor           # 健康检查：score = 100 - 15*errors - 5*warnings
bk manage report [--out FILE]       # 单文件离线 HTML 仪表盘（无脚本/无外链/无网络请求）
bk manage disclaimer                # 完整中英免责声明
```

MCP equivalent: `browser_manage` with `action` = `overview | status | list | show | enable | disable | remove | attach | detach | health | doctor | report | disclaimer`.

### Risk labels / 风险标签

`high / review / medium / low` are **advisory hints only — not a sandbox**. A `review` label (e.g. executable plugin scripts or high-permission extensions) means “read the source before enabling”, not “verified safe”. 风险标签只做提醒，不是安全沙箱；`high/review` 项启用前请自行审阅源码。

### Health checks / 健康检查

`manager.health()` checks:

1. `plugins.doctor()` issues from the existing plugin engine;
2. local site-rule schema validity (declarative-only; forbidden executable fields);
3. extensions/userscripts attached to profiles: missing files, disabled state, engine compatibility, high-permission hints;
4. feeds that have never been synced / packs out of date (warning only).

### Offline dashboard / 离线仪表盘

`bk manage report` renders a **self-contained HTML** (inline CSS only, no `<script>`, no external links or network calls) containing counts, health, managed items, site rules, proposals, feeds and the complete bilingual disclaimer. Default path: `data/ecosystem/reports/manage-<timestamp>.html`.

---

## 3. Site adaptation rules / 声明式站点适配规则

### 3.1 What they are — and are not / 定位与边界

- **Are / 是**：plain JSON metadata describing *how to wait politely and interact predictably with an authorized site* — ready selectors, bounded settle delays, workflow hints, extraction/download hints, pacing caps and read-only DOM/text probes.
- **Are not / 不是**：scripts, code, eval, injected JS, commands, shell entries, executable plugins, anti-detection/bot-evasion logic, or anything designed to bypass login, CAPTCHA, access controls, paywalls, rate limits or anti-abuse/risk-control systems.

Validator hard rules (`validate_site_rule`):

- Forbidden keys anywhere in the rule tree: `script, scripts, js, javascript, init_script, init_scripts, inject, inject_script, eval, code, exec, command, shell, entry, require, resource, userscript, extension, html, css_js`.
- Selectors must not contain `javascript:`, `<script`, `</script`, or `expression(`.
- Unknown fields are rejected (`additionalProperties: false` at every level); a malformed rule never installs.
- Rule IDs: `^[a-z0-9][a-z0-9._-]{1,63}$`; version: semver-like; domains: 1–20 hostname patterns (`example.com`, `*.example.com`, `*` is fallback-only).

### 3.2 Schema summary / 字段说明

Full JSON Schema: [`site_rules/schema.json`](../site_rules/schema.json). 字段速查：

| Field | Type / Range | Meaning |
|---|---|---|
| `schema` | `1` | Schema version (`common.SCHEMA_VERSION`). |
| `id` | string (ID regex) | Unique rule id, e.g. `github-com`. |
| `name` | string ≤120 | Human name (bilingual recommended). |
| `version` | semver-like | Rule version; proposal edits auto-bump patch. |
| `updated_at` | string | Update date (YYYY-MM-DD). |
| `author` / `license` / `description` | strings | Provenance and short description (≤800 chars). |
| `domains` | 1–20 patterns | Hostname patterns; exact > wildcard in specificity scoring. |
| `url_patterns` | ≤8 regex strings | Optional regex filters matched against **URL path(+query)** only; patterns starting with `http://`/`https://` match the full URL. Hostnames are never matched by path regexes (prevents `/docs` accidentally matching `docs.example.com`). |
| `category` / `tags` / `priority` / `min_bk_version` | strings / list / int −100..100 / semver | Discovery, ordering and compatibility hints. |
| `wait.ready_selectors` | ≤10 selectors | Bounded wait after navigation (`state="attached"`). |
| `wait.wait_until` | `domcontentloaded` \| `load` \| `networkidle` | Optional load state wait (capped to ≤3000 ms per step). |
| `wait.settle_ms` | int 0..10000 | Extra settle delay after ready. |
| `wait.timeout_ms` | int 100..60000 | Overall wait budget (further capped by runtime mode). |
| `workflow.steps` | ≤12 strings | Suggested step-by-step workflow hints for the agent. |
| `workflow.selectors` | ≤20 `name → selector` | Named selectors for snapshot/click guidance (never auto-clicked). |
| `workflow.pagination` / `download_hint` / `extraction_hint` / `notes` | strings ≤500 | Hints shown in auto context. |
| `probes[]` | ≤10 items | Read-only probe hints: `{id, kind, selectors≤5, text_patterns≤5, hint≤400, severity info/warn/error}`; `kind` ∈ `challenge, login_wall, consent, region_block, empty_state, rate_limit, ready, custom`. Probes only *report* what exists on the page (selector/text match); they never click or solve anything. |
| `pacing.min_interval_ms` | int 0..60000 | Suggested minimum interval between interactions (politeness cap). |
| `pacing.scroll_steps` | int 1..50 | Suggested bounded scroll steps. |
| `guidance.notes` | string ≤800 | Free-form agent guidance. |
| `guidance.recommended_next` | string \| object | Suggested next action names (hints only). |
| `guidance.prefer_tools` | ≤8 strings | Preferred browserkit tools for this site. |
| `disclaimer` | string ≤4000 | Optional custom disclaimer; canonical bilingual disclaimer always applies. |

### 3.3 Example rule / 示例

```json
{
  "schema": 1,
  "id": "example-docs",
  "name": "Example Docs / 示例文档站",
  "version": "1.0.0",
  "updated_at": "2026-12-25",
  "author": "community",
  "license": "MIT (metadata only; see disclaimer)",
  "description": "Bounded wait + read-only consent probe for docs pages.",
  "domains": ["docs.example.com", "*.docs.example.com"],
  "url_patterns": ["^/docs", "^/api"],
  "category": "docs",
  "tags": ["docs", "examples"],
  "priority": 20,
  "wait": {"ready_selectors": ["main", "article"], "wait_until": "domcontentloaded", "settle_ms": 150, "timeout_ms": 4000},
  "workflow": {
    "steps": ["等待 main/article 后就绪", "snapshot 定位正文后按需点击"],
    "selectors": {"content": "main, article"},
    "extraction_hint": "bk extract --css 'main, article'"
  },
  "probes": [
    {"id": "cookie-banner", "kind": "consent", "selectors": ["#cookie-banner", "[aria-label*='cookie' i]"],
     "text_patterns": ["we use cookies"], "hint": "Cookie 横幅：先 snapshot 再决定接受/拒绝", "severity": "info"}
  ],
  "pacing": {"min_interval_ms": 500, "scroll_steps": 3},
  "guidance": {"notes": "仅用于已授权访问与界面兼容；不包含任何绕过逻辑。"}
}
```

### 3.4 Built-in starter pack / 内置起步包

`site_rules/packs/starter.json`（含双语免责声明，`site_rules/index.json` 记录 sha256）包含 5 条规则：

| ID | Domains | Purpose |
|---|---|---|
| `generic-web` | `*`（priority −50，兜底，不自动应用） | Generic guidance only; never applied at runtime automatically (`include_generic=True` for lookup only). |
| `generic-docs` | `*.readthedocs.io`, `*.readthedocs.org`, `*.gitbook.io` | Docs site ready wait + extraction hint. |
| `wikipedia-org` | `wikipedia.org`, `*.wikipedia.org` | Article content ready wait + read-only consent/login probes. |
| `github-com` | `github.com`, `*.github.com` | Repo page ready wait + read-only `rate_limit` / `login_wall` probe hints. |
| `example-docs-demo` | `example.com`, `*.example.com` with `url_patterns: ["/docs", "/documentation"]` | Demo rule used by tests/docs. |

Matching: normalized hostname → enabled rules whose domains/url_patterns match → sort by (domain specificity, priority, id). Wildcard `*` is never auto-applied at runtime; it only serves as guidance fallback for lookup. 本地规则默认禁用；内置规则随仓库离线分发并默认启用。

### 3.5 Runtime behavior / 运行时行为

After each successful navigation (`Session._finalize_nav`), `sites.apply_after_nav(session, url)`:

1. Matches an enabled rule for the hostname (no match → no-op, zero overhead).
2. Applies a **bounded** wait (`ready_selectors` + optional `wait_until` + `settle_ms`) capped by runtime mode:
   - `eco`: wait ≤1500 ms, settle ≤150 ms, hints ≤1, probes ≤2
   - `lite`: wait ≤5000 ms, settle ≤500 ms, hints ≤3, probes ≤4
   - `heavy`: wait ≤12000 ms, settle ≤1200 ms, hints ≤8, probes ≤8
3. Runs read-only probes via `page.evaluate` (selector existence / body text substring) — **no clicks, no input, no script execution from rule data**.
4. Attaches a compact `site_rule` object to the navigation result and `Session.last_site_rule`; subsequent `context_summary` injections reuse the applied result for the same host (static context only; no page I/O on context refresh).
5. Failures never block navigation: errors are recorded in `ecosystem_warnings`.

Guidance is advisory. The agent still decides whether to snapshot, click, scroll or stop; pacing values are shown as caps to respect, not enforced background automation. 规则只是建议与只读提示，不会自动点击或绕过任何页面阻断；遇到验证码/登录墙/限流应停止并告知用户。

### 3.6 CLI & MCP

```bash
bk site list [--domain HOST] [--status enabled|disabled]
bk site show <id>                 # 完整声明式 JSON + 来源 + 是否本地覆盖
bk site match <url> [--generic]   # 预览命中（特异性 + 优先级）
bk site validate <file.json>      # 校验单条规则或 pack（拒绝可执行字段）
bk site install <file.json> [--enable] [--force]   # 默认禁用
bk site enable <id> | disable <id>
bk site remove <id> --yes         # 本地规则 -> 删除；内置规则 -> 清本地覆盖并恢复内置启用
bk site status | disclaimer
```

MCP `browser_ecosystem` actions: `status, disclaimer, site_list, site_show, site_match, site_enable, site_disable, site_remove, site_validate, site_install, feed_list, feed_add, feed_remove, sync, rollback, import_pack, export_pack, feedback_collect, feedback_add, feedback_summary, propose, proposals, proposal_show, proposal_edit, approve, reject, publish`.

---

## 4. Ecosystem optimization loop / 生态优化闭环

```text
  local journal (full local logs, never uploaded)
        │  bk eco feedback collect  (aggregate by hostname only)
        ▼
  non-private signals per host  ──►  bk eco propose --site HOST --set k=v ...  (draft / needs_fix)
                                          │
                                          ├─ bk eco edit <pid> --set k=v --patch '{...}'
                                          ├─ bk eco approve <pid>  -> validated, installed, enabled locally
                                          └─ bk eco reject <pid>   -> kept for history
                                                     │
                                                     ▼
                                   bk eco publish <pid> --out pack.json
                                                     │
                              ┌──────────────────────┴───────────────────────┐
                              ▼                                              ▼
                    community feed index.json                   other users: bk eco sync --yes
                    (repo/site_rules/index.json or URL)        download pack(s) -> sha256 verify
                                                               -> backup -> install (default disabled)
                                                               -> bk site enable <id> / --enable
                                                               -> bk eco rollback --yes (undo last sync)
```

### 4.1 Local non-private feedback / 本地非隐私反馈

```bash
bk eco feedback collect [--days 14] [--dry-run]   # incremental aggregation from local journal
bk eco feedback add --site HOST --kind KIND [--note TEXT] [--details JSON]
bk eco feedback summary [--site HOST] [--limit 20]
bk eco feedback list [--site HOST] [--kind KIND] [--limit 50]
```

Privacy design / 隐私设计（默认本地、不自动上传）：

- Only **hostname-level counters**: samples, action ok/fail counts, error/challenge counts, low-adaptive-hit counts, first/last seen. 只按主机名聚合计数。
- Never stored or exported: URL paths, query strings, page text/titles, cookies, credentials, request/response bodies, screenshots. 不存路径、查询串、正文、Cookie、凭据。
- `feedback_add` notes are scrubbed (`https://…` → `[url]`, `password/token/cookie/secret/key/authorization/bearer` values → `[redacted]`); `details` passes a whitelist/scrub filter. 人工反馈也做脱敏。
- Aggregation is incremental by timestamp (`last_collect.last_ts`) so repeated `collect` calls do not double count. 增量聚合不重复计数。
- Nothing is uploaded automatically. Sharing requires explicit user export / publish. 不自动上传；只有用户显式导出/发布才会离开本机。

### 4.2 Proposals / 规则提案与审核

```bash
bk eco propose --site HOST [--title T] [--note N] [--base RULE_ID] \
               [--set path.to.field=JSON_VALUE ...] [--patch '{json}']
bk eco proposals [--status draft|needs_fix|approved|rejected]
bk eco show <pid>
bk eco edit <pid> [--set k=v ...] [--patch '{json}'] [--note N]
bk eco approve <pid> [--note N]      # re-validates, installs & enables locally with backup
bk eco reject <pid> [--note N]
bk eco publish <pid> [--out pack.json]   # only approved proposals can be exported
```

- New proposals start from the existing local/builtin rule for the host if one matches, otherwise from a minimal skeleton; `--set` can write dotted paths (`wait.settle_ms=250`, `workflow.selectors.buy=button.buy`, values parsed as JSON when possible, else string).
- Every proposal is validated against `validate_site_rule` before it can be approved. Invalid proposals become `needs_fix` and cannot be approved/exported; fix via `edit`, or `reject`.
- `approve` installs the rule via the same `install_site_rule` path used by feeds/import, backed up automatically, source = `proposal`, enabled locally.
- Approved proposals are immutable (`edit` → `PROPOSAL_CLOSED`).
- Exported packs are validated `browserkit-site-pack` JSON with full bilingual disclaimer, ready to submit to a community feed.

### 4.3 Feeds / 社区 Feed 与一键更新

```bash
bk eco feed list
bk eco feed add <index.json path|URL> [--name NAME]
bk eco feed remove <id|url> --yes
bk eco sync [--feed URL] [--yes] [--enable] [--force] [--timeout 20]   # 别名 update/pull
bk eco rollback --yes                                                  # 按最近一次 sync 的 pre-sync 备份回滚规则与 pack 元数据
bk eco import <pack.json|URL> --yes [--enable] [--force]
bk eco export --out pack.json [--ids id1,id2]
bk eco status
```

- **Remote requires explicit confirmation**: any `http(s)` source without `yes=True` returns `CONFIRM_REQUIRED` **before any network request** (`sync`, `import`, `rollback` no-network). Remote rules default disabled; `--enable` forces enable; `--force` re-installs even when version is unchanged.
- Index format (`browserkit-site-index`, schema 1): up to 50 packs, each with `id`, `version`, `path` (relative, no `..`, no absolute), optional 64-hex `sha256`.
- Pack format (`browserkit-site-pack`, schema 1): 1–120 rules, each fully validated; pack id must match index; sha256 verified on fetch; max 2 MB per fetch.
- **Update semantics**: updated rules keep their existing enabled state; brand-new rules are disabled unless `--enable`; sync takes a pre-sync backup (including pack metadata) and records new rule IDs in the backup manifest so rollback removes them.
- **Rollback**: `rollback_last_sync --yes` restores rules/pack metadata from the last sync backup and deletes rules newly added by that sync.
- Local feeds (file paths) can be previewed without `--yes` (`dry_run`); local `import` still asks for `--yes` to avoid accidental overwrite.
- `import`/`export` packs: import validates pack, backs up affected rules, and preserves existing enabled state on overwrite (new rules disabled unless `--enable`).

### 4.4 Community governance / 社区治理建议

1. Collect local feedback → draft rule → self-review against schema & conduct rules.
2. Open a PR / share pack with the community feed maintainers; include evidence (symptom counters only, no private URLs/data).
3. Maintainers review for declarative-only compliance, selector freshness, polite pacing, and the restriction checklist below; bump pack/index version + sha256.
4. Users opt in to a feed and run `bk eco sync --yes`; review newly installed rules (`bk site show <id>`), then enable selectively (`bk site enable <id>`).
5. Site changes break rules: users disable/remove stale rules, submit updated version via the same proposal flow. Each user does not have to reinvent selectors alone; the feed distributes reviewed metadata.

See [`site_rules/CONTRIBUTING.md`](../site_rules/CONTRIBUTING.md) for the contribution checklist and review rubric.

---

## 5. Security, privacy & compliance boundaries / 安全、隐私与合规边界

**Explicitly prohibited uses / 明确禁止**（also embedded in canonical disclaimer）：

- Bypassing login, authentication, access controls, paywalls, CAPTCHA/verification challenges, anti-abuse/risk-control systems, or rate limits.
- Mass registration, credential stuffing, scalping/sniping, engagement manipulation, traffic/click fraud.
- Harvesting personal data, circumventing copyright protection, violating applicable law, site terms of service, or robots directives.
- Using site rules as an executable plugin system or smuggling code/JS/commands through selectors, text patterns or metadata.

**Controls implemented / 技术约束**：

- Declarative-only validator with forbidden-key recursion + selector script-pattern checks; strict allowlists at every object level.
- No auto-download, no auto-execute; remote sync/import require explicit `--yes`; remote rules default disabled; sha256 verification; 2 MB fetch cap; atomic writes; backups before overwrite; rollback.
- Feedback and signals are local-only, hostname-level, scrubbed, incremental; nothing auto-uploads.
- **Probes and pacing are advisory/read-only** — rules never click, type, submit, solve CAPTCHAs, rotate identity, or alter fingerprints.
- **Residual risk**: community rules are third-party metadata validated for structure only; selectors can become stale or cause mis-clicks. Review before enabling, test in a test account, and monitor behavior. No security, legal or availability warranty is provided.
- The offline report and docs contain no scripts/external resources; `bk manage report` is safe to open locally.

---

## 6. Data locations & environment variables / 数据位置与环境变量

| Path / Env | Default | Meaning |
|---|---|---|
| `BK_ECO_HOME` | `<repo>/data/ecosystem` | Ecosystem state root (site rules local dir, feedback, proposals, backups, feeds cache, reports). |
| `BK_SITE_RULES_DIR` | `<BK_ECO_HOME>/site_rules` | Local site rules directory. |
| `BK_BUILTIN_SITE_RULES` | `<repo>/site_rules` | Builtin starter pack directory. |
| `<BK_ECO_HOME>/site_rules/state.json` | — | Enabled overrides, feeds, packs, last_sync. |
| `<BK_ECO_HOME>/site_rules/rules/<id>.json` | — | Installed local/feed/import/proposal rules. |
| `<BK_ECO_HOME>/feedback/signals.json` | — | Non-private hostname aggregates. |
| `<BK_ECO_HOME>/feedback/manual.jsonl` | — | Scrubbed manual feedback entries. |
| `<BK_ECO_HOME>/proposals/<pid>.json` | — | Proposal drafts/reviews. |
| `<BK_ECO_HOME>/backups/` | — | Pre-overwrite backups (install/sync/import/remove). |
| `<BK_ECO_HOME>/feeds_cache/` | — | Cached downloaded packs. |
| `<BK_ECO_HOME>/reports/` | — | Generated offline HTML dashboards. |
| `BK_JOURNAL_DIR` | `<data>/logs` | Local full logs consumed by `bk eco feedback collect`. |

---

## 7. MCP tools (v1.15)

- `browser_manage` — `action`: `overview | status | list | show | enable | disable | remove | attach | detach | health | doctor | report | disclaimer`. `remove` needs `yes=true`; `report` writes offline HTML under `data/ecosystem/reports/` or `out`.
- `browser_ecosystem` — site rules, feeds, packs, feedback, proposals, publish. `site_validate`/`site_install` accept inline `rule` (single rule or pack) as well as `path`/`source`; remote `source`/`sync` requires `yes=true`; `approve` re-validates and installs; `publish` exports only approved proposals.

All CLI JSON outputs and MCP responses include an `ok` flag, actionable `hint`s, and (where relevant) the bilingual disclaimer / compact disclaimer.

---

## 8. Complete Disclaimer / 完整免责声明（中英对照）

> The canonical strings live in `browserkit/ecosystem/common.py` (`DISCLAIMER_ZH`, `DISCLAIMER_EN`) and are embedded in every pack/proposal/report. Below is the full text for human readers.

### 中文

免责声明：browserkit 站点适配规则（Site Adaptation Rules）是本地优先的声明式兼容配置，仅用于用户本人拥有或已获得明确授权的站点访问、可访问性适配与自动化测试。规则只提供等待选择器、页面就绪提示、流程建议、节奏上限与只读探测提示，不包含、不提供也不得用于绕过登录认证、访问控制、付费墙、验证码、反滥用/风控机制或限流；不得用于批量注册、撞库、抢购、刷量、抓取个人隐私、规避版权保护或任何违反适用法律、网站服务条款与 robots 约定的行为。社区规则属于第三方数据，仅经结构校验，不构成安全、法律或可用性担保；使用前请自行审阅，远程同步需显式确认，远程规则默认禁用。站点选择器与页面结构随时可能变化，规则可能过期或产生误操作，请先在测试账号与测试环境验证。反馈与统计默认只保存在本机，不自动上传、不包含 URL 路径/查询串/页面正文/凭据；用户主动导出或分享规则即表示其确认内容不含隐私、凭据或受版权保护的素材。使用本工具即表示您理解并自行承担全部责任。

### English

DISCLAIMER: browserkit Site Adaptation Rules are local-first, declarative compatibility metadata intended only for sites you own or are explicitly authorized to access, for accessibility adaptation and authorized automation testing. Rules only describe wait selectors, readiness hints, workflow suggestions, polite pacing caps and read-only probe hints. They do NOT include or enable bypassing authentication, access controls, paywalls, CAPTCHAs, anti-abuse/risk-control systems or rate limits; they must not be used for mass registration, credential stuffing, scalping, engagement manipulation, harvesting personal data, circumventing copyright protection, or any activity that violates applicable law, site terms of service or robots directives. Community rules are third-party data validated for structure only and come with no security, legal or availability warranty; review them before use. Remote sync requires explicit confirmation and remote rules are disabled by default. Selectors and page layouts change frequently; rules may become stale or cause mis-clicks; verify in a test account first. Feedback and statistics stay local by default, are never uploaded automatically and exclude URL paths/queries, page text and credentials. By using this software you accept full responsibility for your own use.

### Prohibited uses (summary) / 禁止用途摘要

- bypassing login, paywalls, access controls, CAPTCHA or anti-abuse systems / 绕过登录、付费墙、访问控制、验证码或反滥用系统
- mass registration, credential stuffing, scalping, engagement manipulation / 批量注册、撞库、抢购、刷量
- harvesting personal data, circumventing copyright protection / 抓取个人隐私、规避版权保护
- violating applicable law, terms of service or robots directives / 违反适用法律、网站条款或 robots 约定
- any attempt to use rules/feeds as an executable code channel / 任何把规则或 feed 当作可执行代码通道的尝试

Remote policy / 远程策略：`explicit --yes required; downloaded rules disabled by default`（远程同步/导入必须显式 `--yes`，下载的规则默认禁用）。

---

## 9. Troubleshooting / 常见问题

| Symptom / 现象 | Check / 处理 |
|---|---|
| `SITE_RULE_INVALID` / `forbidden executable field` | 规则含未知字段或可执行字段；对照 `schema.json`，用 `bk site validate <file>` 查看 `errors`。 |
| `PROPOSAL_INVALID` / `needs_fix` | 用 `bk eco edit <pid> --set ...` 修正，或 `reject`；禁止字段不能写入。 |
| `CONFIRM_REQUIRED` | 远程同步/导入或删除操作需要 `--yes`；先 `--dry-run` 预览或 `bk site show` 审阅。 |
| `sha256 mismatch` | pack 与 index 不一致（可能被篡改或未更新 index）；拒绝本次同步，核对来源后重新发布 index。 |
| Rule never matches | `bk site list` 确认已启用；`bk site match <url>` 检查 domain/url_patterns；通配符 `*` 不会自动应用；`--generic` 可查兜底。 |
| Runtime wait too slow on edge devices | 使用 `eco` 模式（等待/探测上限更小），或关闭不需要的规则；`bk manage health` 查看配置问题。 |
| Report looks empty | 先 `bk eco status` / `bk manage overview`；report 为离线快照，不含实时网络数据。 |
| `PROPOSAL_NOT_APPROVED` on publish | 只有 `approve` 后的提案可导出；`edit` 后需重新 `approve`。 |