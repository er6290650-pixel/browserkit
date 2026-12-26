# browserkit Architecture / 架构说明（v1.27.0）

> 目标：在功能持续增长（双引擎 + 多运行模式 + 隐私库 + 插件/扩展/用户脚本 + 站点规则 + 生态闭环）的情况下，保持**单一职责、单向依赖、单一事实来源**，避免散乱和屎山。
>
> Goal: keep browserkit understandable and maintainable as capabilities grow by enforcing single responsibilities, one-way dependencies, and single sources of truth.

---

## 1. Layered view / 分层视图

```text
┌────────────────────────────────────────────────────────────────────────────┐
│ Entry layer / 入口层                                                        │
│  cli.py (bk ...)     mcp_server.py (MCP tools / stdio)    daemon.py HTTP     │
└───────────────┬──────────────────┬─────────────────────────────┬───────────┘
                │ thin dispatch    │ thin adapters               │
┌───────────────▼──────────────────▼─────────────────────────────▼───────────┐
│ Orchestration / 编排层                                                      │
│  session.py (browser session, navigation, auto-context, after-nav hooks)   │
│  ecosystems adapters: ecosystem/cli.py, ecosystem/manager.py facade        │
└───────┬──────────────────────┬───────────────────────┬──────────────────────┘
        │                      │                       │
┌───────▼──────────┐  ┌────────▼──────────┐  ┌─────────▼─────────────────────┐
│ Plugin engine    │  │ Ecosystem layer   │  │ Local learning & privacy       │
│  plugins.py      │  │  ecosystem/       │  │  journal.py  preferences.py    │
│  (v1.13/1.14)    │  │  common/sites/    │  │  privacy_vault.py  trust.py    │
│  plugin+ext+     │  │  feedback/manager │  │  (v1.10–1.12)                  │
│  userscript+     │  │  cli.py           │  │                                │
│  marketplace+    │  └────────┬──────────┘  └────────────────────────────────┘
│  hooks           │           │
└───────┬──────────┘           │
        │                      │
┌───────▼──────────────────────▼─────────────────────────────────────────────┐
│ Foundation / 基础层                                                         │
│  engines.py (Camoufox/Patchright)  paths.py  config.py  modes.py            │
│  axtree.py  adaptive.py  captcha.py  downloader.py  media_sniff.py          │
│  humanize / agent/  ...                                                     │
└────────────────────────────────────────────────────────────────────────────┘
```

Dependency direction / 依赖方向：**Entry → Orchestration → Domain engines (plugins / ecosystem / journal / preferences) → Foundation**. Lower layers never import upper layers. `ecosystem/*` imports `plugins`, `journal`, `paths`; `plugins` does not import `ecosystem`. `session.py` imports `ecosystem.sites` for runtime hooks (one-way).

---

## 2. Module map / 模块地图

### 2.1 Core package (`browserkit/`)

| Module | Responsibility | Notes / Boundaries |
|---|---|---|
| `cli.py` | argparse for all `bk` commands, local command log writer, dispatch | Only registers/dispatches; `manage/hub/eco/ecosystem/site` delegate to `ecosystem.cli`. |
| `mcp_server.py` | MCP JSON-RPC stdio server, tool schemas + `call_tool` dispatch | `browser_manage` / `browser_ecosystem` call `ecosystem.*`; `browser_telemetry` calls `telemetry.*`; no business logic in schema handlers. |
| `daemon.py` | background HTTP daemon, session lifecycle | v1.16: `safety` confirmation brake before execution; `engine_health.record_report` on fingerprint actions; read-only `engine_health/engine_matrix/engine_history` and independent `confirm/confirm_list` actions (no open required). v1.17: after journal write in `open` / `handle_action` / `handle_v1`, calls `telemetry.observe_action()` (fast no-op when disabled; never records `note` text or `confirm_token`; exceptions swallowed). v1.18: `POST /batch` → `handle_batch()` → `_execute_batch_step()` re-enters `handle_open`/`handle_close`/`handle_action` per step (so privacy/export guard/confirmation brake/journal/telemetry/site rules/plugin hooks all still apply); writes only one safe summary journal/telemetry record (`action=batch_run|script_run`, no raw spec/params/URLs); never executes local Python. |
| `session.py` | Playwright session abstraction: navigation, snapshot/actions, auto context, downloads/media/network, adaptive/ax, site-rule hook | `_finalize_nav` calls `ecosystem.sites.apply_after_nav`; `context_summary` adds static `site_rule` context; v1.23: auto-context `delta/full/off` (`BK_CONTEXT_MODE` > runtime), snapshot `text_offset`/`text_total`/`next_text_offset`, paginated `text` + local `result_id`. Failures are non-fatal. |
| `plugins.py` | **Single engine** for plugins (script/hook/adapter/builtin), Chrome/Edge extensions (MV2/MV3), user scripts (`.user.js`, minimal GM layer), marketplace index, registry aggregation, hook bus | v1.13/v1.14 engine retained as-is; v1.15 consumes it via `ecosystem.manager`. |
| `journal.py` | Local full-log journal (JSONL by day) for audit/optimization | v1.15 feedback aggregation and v1.17 telemetry `journal_fallback` read it incrementally/read-only; telemetry writes no journal data. |
| `preferences.py` | Local non-private behavior profile (`pref`) | Independent from feedback; both use non-private signals but different purposes (auto runtime mode vs site rules). |
| `privacy_vault.py`, `trust.py`, `private_refs` | Trust mode (default off) privacy vault + salted hashes + runtime placeholder substitution | v1.10/v1.11; v1.24: Windows DPAPI default, non-Windows/keyfile/passphrase via `vault_crypto.scrypt-hmac`; reads legacy `enc:"none"` and migrates on next write; locked state never falls back to plaintext. |
| `vault_crypto.py` (v1.24) | Cross-platform portable vault crypto (stdlib only): scrypt/PBKDF2 KDF, HMAC-SHA256 keystream + Encrypt-then-MAC, key-file creation (0600) and passphrase/keyfile status | Local-at-rest protection for the private vault; not HSM/secure-erase/anti-exfiltration; key file and vault are separate files on the same machine. |
| `data_clean.py` (v1.24) | Read-only local data footprint/status, retention-policy summary and guarded deletion of old regular files under `data/` (`results/journal/logs/screenshots/downloads/exports/health/telemetry`) | Dry-run by default; `--yes` required; refuses to touch `data/privacy_vault.json`, `data/privacy_vault.key`, `data/profiles`, `config`, `data/plugins`; not a secure-erase tool. |
| `engines.py`, `modes.py`, `axtree.py`, `adaptive.py`, `captcha.py`, `downloader.py`, `media_sniff.py`, `down` tools | Foundation capabilities | Exposed through session/CLI; ecosystem must not duplicate them. |
| `engine_health.py` (v1.16) | Local engine/dependency inventory, mode×engine matrix, fingerprint summary history + trend, explicit health advice | Only reads local deps + `data/health/fingerprints.jsonl`; never stores URLs/titles/signals; never switches engines mid-session. |
| `safety.py` (v1.16) | Irreversible-action heuristic + local confirmation store (pending/one-time token bound to profile/action/payload digest) | Protocol guardrail only (not sandbox/anti-exfiltration); daemon calls it before env-brake/execution; trust mode never bypasses it. |
| `telemetry.py` (v1.17) | Local-only, opt-in policy telemetry + self-tuning report (efficiency, failure codes, stale site-rule candidates, fingerprint trend) | Uses stdlib local modules only (no network imports); default off; writes whitelist-only `data/telemetry/events.jsonl`; never stores URL paths/queries, titles, page text, inputs, cookies, credentials; falls back to read-only journal projection when no events file; no upload/repo sync path. |
| `batch.py` (v1.18) | Batch mode + declarative script workflow (`mode=batch|script`): spec validation/normalization, redacted plan, template/condition evaluator (no `eval`), bounded execution engine (`repeat`/`foreach`/`if`/`when`/`set`/`as`), compact receipt whitelist, aggregate result, bilingual disclaimer constants | Pure stdlib (`copy/json/re/time/typing`; no subprocess/socket/urllib/eval); each step is executed by an injected executor (daemon calls the existing pipeline), so no duplicated action logic; never allows `confirm` inside steps; confirmation brake always stops the flow even under `on_error=continue`; `dry_run` echoes no params/vars. |
| `lightpanda.py` (v1.19) | Optional external Lightpanda backend for read-only `fetch`: local binary discovery (`BK_LIGHTPANDA_BIN` > PATH > sibling `lightpanda/`), capability/AGPL metadata, subprocess call to `lightpanda fetch --dump html --wait-until ... --wait-ms ... [--http-proxy ...] [--obey-robots] URL`, HTML result + error codes | Pure stdlib (no network/download imports); never bundled or auto-downloaded; AGPL-3.0 external process only (no code copied/linked); only GET fetch (no render/screenshot/layout/interactive/cookies/extensions/fingerprint); not imported by `engines.py`/`modes.py`/`session.py`; `adaptive.py` calls it only when `engine=lightpanda` (default remains http), `engine_health.py` registers `external_engines.lightpanda`; not a session engine and not a sandbox. |
| `script.py` (v1.18) | Explicit opt-in local Python script runner (`bk script run <file.py> --allow-code`) + thin `Browser` wrapper over `client.api_*` | Not reachable from MCP or daemon `/batch`; runs code in a separate Python subprocess with total timeout (default 120s, max 900s); envelope explicitly reports `allow_code=true, sandbox=false`; browser actions still go through daemon pipelines. Not a sandbox. |
| `browserkit/prompt_guard.py` (v1.22/v1.23) | Local deterministic prompt-injection mitigation: untrusted-content spotlighting with random nonce and delimiter escaping, text/DOM/hidden-input/comment/attribute scanners, fetch/extract field scanning, per-session taint state, and confirmation-brake action gating (`off`/`warn`/`strict`). v1.23: scan caps follow runtime mode (`snapshot.max_text/max_frames`), compact per-result guard meta, hidden-node WeakMap cache, profile-aware fetch mode. | Pure stdlib + local config/session state; never calls an LLM, never uploads content, never auto-network; `warn` gates risky actions only on high-risk/tainted state, `strict` gates all guarded actions; not a sandbox and no 100% guarantee. |
| `browserkit/result_store.py` (v1.23) | Local large-result handle store under `data/results`: atomic JSON write, size cap (2 MB), bounded retention (200 files), paginated `get` by `result_id`/`offset`, metadata `list`; path-traversal-safe ID validation | Local-only stdlib; no network/upload; files may contain page text and are treated as local sensitive data; used by paginated `text` and `result_get/result_list` actions. |
| `browserkit/fp_audit.py` (v1.21) | Opt-in external benchmark audit helpers: public test-page list, redacted extraction JS/summary, IP masking, offline/online report builder; no full-page/screenshot/Cookie retention, no uploads, local-first. |
| `browserkit/hostinfo.py` (v1.20.1) | Local host screen/DPR baseline probe for headless Chromium alignment and `bk fp check` comparison; Windows per-monitor-v2 thread DPI + `BK_HOST_SCREEN` override; returns `None` when unavailable; local/offline. |
| `scripts/release.py` (v1.20) | Local release orchestrator: version preflight, compileall/pytest, lite-bundle build, bundle smoke, truth/release/Skill/board sync, optional commit, `gh` Git Data API push with retries + local hash align, optional CI wait | Pure stdlib; paths/GitHub repo come from git-ignored `release.local.json` or CLI; default local, `--dry-run` performs no writes/network; never reads/stores/prints tokens (uses local `gh` auth); sync overwrites tracked files only and preserves runtime dirs; push rejects dirty tree/non-ff; not a sandbox or signing/approval system. |
| `scripts/smoke_bundle.py` (v1.20) | Safe zip/dir extraction, isolated-`BK_PORT` temporary daemon smoke for version/help/fetch-help/batch-validate/`LIGHTPANDA_MISSING`, optional chromium `profile → open → snap → close` on a local `file://` page | Pure stdlib; no network; cleans temp dirs/sessions; `--browser` requires local Chrome/Edge; smoke scope is intentionally minimal and not a sandbox. |

### 2.2 Ecosystem layer (`browserkit/ecosystem/`, v1.15)

```text
browserkit/ecosystem/
├── __init__.py     facade exports (DISCLAIMER, disclaimer, common/sites/feedback/manager)
├── common.py       shared primitives: eco_home paths, atomic JSON, canonical JSON, sha256,
│                   safe local/http(s)/file fetch (2MB cap), domain normalization/matching,
│                   domain specificity, url_patterns (path-only regex), deep_merge/deep_set,
│                   slug/clean_text/hostname_of, canonical bilingual DISCLAIMER_*.
├── sites.py        DECLARATIVE SITE RULES engine:
│                   schema validation + forbidden exec keys + selector checks,
│                   builtin pack loader (site_rules/index.json + packs), local install/enable/disable/remove,
│                   backup/restore/rollback, match_site_rule(s), mode caps, site_context,
│                   async apply_after_nav(session,url), feed add/list/remove, validate_pack,
│                   sync_feeds (confirm-before-network, sha256, per-pack atomic install),
│                   pack_import / pack_export, site_status.
├── feedback.py     local non-private feedback aggregator (journal → hostname counters);
│                   manual feedback scrub/list/summary; proposals (create/edit/inspect/list/review);
│                   export approved proposal as pack; eco_status.
├── manager.py      unified management view: all_items() over plugin engine + site rules;
│                   overview/list_all/show/enable/disable/remove/attach/detach/health;
│                   render_report() self-contained offline HTML dashboard.
├── cli.py          argparse registration for `manage/hub`, `eco/ecosystem`, `site` + dispatch.
└── (future)        new ecosystem capabilities go here as modules and are routed through
                    cli.py + mcp_server.py without adding parallel storage engines.
```

### 2.3 Top-level data & community assets

| Path | Kind | Role |
|---|---|---|
| `site_rules/index.json`, `site_rules/packs/starter.json` | Repo-builtin community feed/pack | Offline starter rules; sha256 verified when synced/validated. |
| `site_rules/schema.json` | JSON Schema | Declarative rule contract (strict, no executable fields). |
| `site_rules/README.md`, `CONTRIBUTING.md` | Docs | Usage + contribution/review rubric + disclaimer. |
| `marketplace/` | Curated plugin marketplace index | v1.13/v1.14 plugin ecosystem (unchanged). |
| `plugins/action-audit/` | Builtin hook plugin example | Shown in `bk manage` (hook type normalized to `plugin`). |
| `docs/ECOSYSTEM.md` | Bilingual manual | Commands, schema, workflow, security boundaries, full disclaimer. |
| `data/ecosystem/` (runtime, gitignored) | User state | site rules local dir/state, feedback, proposals, backups, feeds cache, reports. |
| `data/telemetry/` (runtime, gitignored) | User state | v1.17 local policy telemetry config + compact whitelist events only; no network/upload; user may clear via `bk telemetry clear --yes` (or keep disabled). |
| `data/privacy_vault.key` (runtime, gitignored) | User key file | v1.24 random 32-byte hex key for non-Windows/keyfile vault mode (0600); never cleaned by `bk data clean`; must be backed up separately from the vault. |
| `tests/agent_protocol_regression.py` | Deterministic localhost E2E fixture | Requires a browser profile but no external network/model/paid CAPTCHA; covers login state, Cookie flow, same-origin iframe, confirm/prompt dialogs, download-to-disk and irreversible confirmation brake. |

### 2.4 Dual-engine contract / 双引擎抽象契约（v1.24 轻量说明）

Camoufox (Firefox) and Patchright/Chromium both implement the same session-level contract; engine-specific code lives in `engines.py` and the `session.py` adapter layer:

| Contract surface / 契约面 | Shared guarantee / 共享约定 | Engine-specific notes / 引擎差异 |
|---|---|---|
| Session lifecycle | `open` / `goto` / `reload` / `tabs` / `close` / `phase` | Launch args, proxy/WebRTC flags and fingerprint injection remain inside `engines.py`; callers never branch on engine for navigation. |
| Observe (`/v1/observe`, `snap`) | Stable snapshot shape (`elements`, `text`, `frames`, `snapshot_id`) and `h:*` handles; iframe refs carry `frame` index | A11y/DOM extraction depth and available frame count follow runtime mode caps; eco mode may omit iframes. |
| Act (`/v1/act`, `click/fill/type/select/hold/drag/press`) | Same action names, expect/verification semantics, stale-handle errors and confirmation-brake pipeline | Humanized pointer timing differs; Chromium uses its own humanize path, Firefox uses Camoufox humanize where available. |
| Screen/read | `shot`, `text`, `ax`, `extract`, `netlog` | Rendering/font metrics differ; fingerprint self-check is the source of truth for real-device claims, not a cross-engine equality guarantee. |
| Privacy/safety | `privacy_vault`, `safety` confirmation, `prompt_guard` and journal/telemetry hooks wrap both engines identically | No engine may bypass the shared confirmation brake or vault expansion path. |

Any new engine must implement this session contract and pass `tests/unit` + the localhost `tests/agent_protocol_regression.py` baseline; engine-specific behavior must not leak into CLI/MCP action schemas.

---

## 3. Why this is not a second spaghetti layer / 为什么不是第二套屎山

**Before v1.15（v1.14）**：插件/扩展/用户脚本引擎集中在 `plugins.py`；管理入口分散在 `bk plugin ...` 的 status/list/info/doctor/extension/userscript/ecosystem 多个子命令，没有统一视图；站点适配需求若直接做，很容易出现“每个站点一个脚本/一份配置”的散乱结构。

**v1.15 design choices / 收敛策略**:

1. **One storage & engine per asset type**: plugins/extensions/userscripts still live in `plugins.py` stores; site rules live in `ecosystem/sites.py`; `manager.py` is a *facade* with no duplicates. 每种资产只有一套引擎和存储。
2. **Unified facade, not unified re-implementation**: `bk manage` and `browser_manage` normalize types (`plugin` includes script/hook/adapter/builtin; `extension`; `userscript`; `site-rule`) and delegate every mutation to the owning engine (`plugins.*` or `sites.*`). 统一入口只做视图与转发。
3. **Declarative-only site rules**: one validator gates *all* entry paths (builtin pack load, local install, proposal approve, feed sync, pack import, MCP inline install). No path bypasses `validate_site_rule`. 单点校验，所有入口复用。
4. **One feedback loop**: journal → `feedback.collect_from_journal` → `propose` → `review_proposal` → `export_proposal` → feed `sync_feeds` → `rollback_last_sync`. Every state change is atomic JSON + optional backup. 单一闭环，无旁路写入。
5. **Single disclaimer source**: canonical `DISCLAIMER_ZH/EN` and `prohibited` list live once in `common.py`; packs, rules, proposals, reports, MCP/CLI responses reuse it. 免责声明单一来源。
6. **Explicit boundaries**: `plugins.py` was intentionally **not split** in v1.15 to avoid risky refactor churn across v1.14-tested extension/userscript/marketplace/hook behavior; its interface is treated as a stable engine contract, and new cross-cutting management goes into `ecosystem/`. If `plugins.py` is later decomposed (e.g. `plugins/` subpackage), the contract functions (`status/info/list_plugins/installed_plugins/extension_*/userscript_*/doctor/overview/...`) must remain stable and `ecosystem.manager` should continue to call them. 不在本轮高风险拆旧引擎；通过稳定契约复用，后续拆分保持接口即可。
7. **Runtime integration is thin & fail-safe**: only two touch points in `session.py` (`_finalize_nav` async hook + `context_summary` static context); rule errors never break navigation; context refresh performs no page I/O. 运行时只有两个薄挂点，失败不影响主流程。

---

## 4. Key flows / 关键数据流

### 4.1 Unified management

```text
bk manage list/show/enable/... (or MCP browser_manage)
  → ecosystem.manager
      → sites.inspect_site_rule(id)?  → sites.{enable,disable,remove}_rule
      → else plugins.info/...           → plugins.{enable_plugin,...}
  → manager.health/render_report: reads plugins.doctor(), sites local rules, profile config, feeds
```

### 4.2 Site rule runtime application

```text
session._finalize_nav(url)
  → sites.apply_after_nav(session, url)
      match_site_rule(url) [enabled only, wildcard * never auto]
      bounded wait_for_load_state / wait_for_selector + settle (mode caps)
      read-only page.evaluate(probes)
      return compact info (wait/applied/matched_probes/hints/pacing/disclaimer)
  → navigation result gets "site_rule"; session.last_site_rule cached (host-scoped)
  → session.context_summary(url, ...) calls sites.site_context(url, mode, applied=last_site_rule)
```

### 4.3 Feedback → proposal → publish → sync/rollback

```text
local journal (journal.py)
  → feedback.collect_from_journal(days, dry_run)
      aggregate per hostname only; state last_collect.last_ts (incremental)
  → feedback.propose(site, sets/patch) → validate → proposals/<pid>.json
  → feedback.review_proposal(approve=True) → sites.install_site_rule(enabled=True, source="proposal", force=True)
  → feedback.export_proposal(pid, out) → browserkit-site-pack JSON (approved only)
  → [community feed index.json + packs/ + sha256]
  → sites.sync_feeds(yes=True) → confirm guard → fetch verify sha256 → validate pack
      → backup pre-sync (rules + pack metadata) → install rules (preserve enabled; new disabled)
      → state.last_sync = backup_dir
  → sites.rollback_last_sync(yes=True) → restore rules/pack metadata/state; remove newly added
```

### 4.4 Batch / declarative script / opt-in Python (v1.18)

```text
bk batch run/validate (or MCP browser_batch / REST POST /batch)
  → client.api_batch() → daemon handle_batch()
      → batch.validate_spec() [BATCH_INVALID before any action; mode/profiles/limits/allowlist]
      → batch.run(executor=_execute_batch_step)
          per step: handle_open / handle_close / handle_action (existing pipeline)
                    → privacy.apply_action_result → export guard → confirmation brake
                    → journal / telemetry / site rules / plugin hooks
          pack receipt: batch.compact_receipt() [whitelist over already-redacted receipt] or full receipt
          confirmation required → force stop even if on_error=continue; return confirm_id/next_action
          time budget (between steps) / step budget / control iters / nesting caps → structured error
          optional final_snapshot → appended snapshot step (counted in aggregate + top-level field)
      → daemon writes ONE safe summary journal/telemetry event (no raw spec/params/URLs; dry_run skipped)

bk script run <file.py|-> --allow-code (CLI only)
  → script.run_python_script() → subprocess [python -W ignore -m browserkit.script --child] (timeout)
      → execute_python(): inject bk/browser/args/result/ScriptActionError
      → Browser.* delegates to client.api_open / api_action / api_batch / api_close
  → JSON envelope {ok, code, allow_code:true, sandbox:false, calls, result, stdout, stderr, ...}
```

Design rule: `batch.py` owns orchestration/validation/compaction; `daemon.py` owns the executor adapter and summary
logging; `script.py` owns only the CLI-only subprocess runner and a thin wrapper over existing client APIs. No action
implementation is duplicated in any of them. `batch.py` never calls `script.py`; MCP imports `client.api_batch` only.

### 4.5 Lightpanda external read-only fetch (v1.19)

```text
bk fetch <url> --engine lightpanda [--wait-until ...] [--wait-ms N] [--obey-robots]   (default engine=http unchanged)
  (or MCP browser_fetch / REST action=fetch / batch fetch step with engine=lightpanda)
  → daemon._handle_fetch() [privacy expand on url/headers/params/data/json_body; no open needed]
      → adaptive.fetch(..., engine=lightpanda, wait_until, wait_ms, obey_robots)
          → _fetch_lightpanda(): GET-only guard (reject method/data/json_body/headers)
          → lightpanda.fetch():
              binary() discovery (BK_LIGHTPANDA_BIN > PATH > sibling lightpanda/; local only, never downloads)
              subprocess: [binary, "fetch", "--dump", "html", "--wait-until", wu, "--wait-ms", wms,
                           ("--http-proxy", proxy), ("--obey-robots"), url]   (total timeout max(timeout+30, 45)s)
              → HTML + engine="lightpanda(external)" / license="AGPL-3.0" / external=true / render=false / screenshot=false
          → reuse out/title/show_html/queries:
              Scrapling available → adaptive_helper mode=fetch_html (html_formatter="scrapling")
              missing/failed → basic parse + warning (SCRAPLING_MISSING | SCRAPLING_EXTRACT_FAILED), HTML kept
      → daemon marks engine="lightpanda(external)" + Lightpanda hint; errors LIGHTPANDA_* get hint/next_action
  → engine_health.inventory()/matrix(): external_engines.lightpanda{available,binary,requires,capabilities,reason}
```

Design rule: `lightpanda.py` owns only discovery/CLI invocation/capability metadata and disclaimer; `adaptive.py` owns
the shared fetch post-processing; `daemon.py` owns the existing fetch receipt/hints; `batch.py` already allows `fetch`
and keeps the external markers in compact receipts. No `open`/session/plugin/fingerprint/captcha path imports or calls it.
`lightpanda.py` is pure stdlib with no network/download imports; the repository and lite bundle contain no Lightpanda
binary (AGPL-3.0 boundary: external process invocation only).

### 4.7 Deterministic localhost E2E baseline (v1.24)

`tests/agent_protocol_regression.py` starts an in-process `ThreadingHTTPServer` on `127.0.0.1` (ephemeral port) with fixed HTML fixtures, then drives a real browser profile through `/open`, `/v1/observe`, `/v1/act`, `/action` and `/close`; it auto-creates the profile when missing. It covers the original v1.21 regression scenarios plus v1.24 login/Cookie persistence, same-origin iframe filling/clicking, confirm/prompt dialog modes, download-to-disk verification and the irreversible confirmation brake (blocked → approved → token retry → one-shot replay rejection). `tests/smoke_test.py` serves `tests/site/` fixtures (login/lab/shadow DOM/iframe/dialog/download), temporarily enables trust for raw export/cookie verification and restores `config/runtime.json`, and forces `proxy="direct"` for local fixture sessions. Both are deterministic, offline, localhost-only and clean their downloaded fixtures; they are smoke baselines, not a replacement for site-specific authorized QA.

### 4.6 Release orchestration & bundle smoke (v1.20)

```text
python scripts/release.py [--dry-run] [--commit] [--push] [--wait-ci] [--note-file release_note.md]
  → preflight: version check (browserkit/__init__.py == pyproject.toml), git branch/status, target dirs, gh auth (only when push/wait)
  → tests: compileall + pytest -q tests/unit
  → build: scripts/build_lite.py -> dist/browserkit-lite-<version>.zip
  → smoke: scripts/smoke_bundle.py --expect-version <version> [--browser]
      → safe extract (reject absolute/drive/..) -> temp dir
      → isolated BK_PORT daemon: version / help / fetch --help / batch validate / LIGHTPANDA_MISSING
      → optional: profile create (chromium/headless) -> open local file:// page -> snap -> close
  → sync: tracked + non-ignored repo files -> truth_dir / release_dir (preserve data/config/.venv/root launchers)
          docs/SKILL.md -> skill_dir/SKILL.md (description docs/→references/, tool-line paths); docs/*.md -> references/*.md
          optional --note-file -> board (dedupe by first "## " heading)
  → commit (optional) -> push via gh Git Data API: blobs -> tree(base_tree) -> commit -> PATCH ref
      → retries on network errors; fetch + verify tree + `git reset --soft` to align GitHub-normalized hash; no force push
  → ci (optional): poll workflow runs for head_sha until completed/timeout
```

Design rule: `release.py` owns orchestration and GitHub publishing; `smoke_bundle.py` owns bundle extraction and runtime checks;
`build_lite.py` remains the only bundle builder. No personal paths or GitHub owner are stored in the repository: they live in
git-ignored `release.local.json` (template `release.local.example.json`), and all target paths are treated as logical absolute
paths (junctions/symlinks are not resolved into displayed paths). Release tooling is optional developer tooling; the runtime
CLI/MCP/daemon never import it.


---

## 5. Extension rules for future contributors / 后续扩展准则

- Put new ecosystem features in `browserkit/ecosystem/<topic>.py`; export through `ecosystem/cli.py` and `mcp_server.py`; update `docs/ECOSYSTEM.md` + `tests/unit/test_ecosystem.py`.
- Reuse `common.py` primitives (paths, atomic writes, fetch guard, domain matching, disclaimer) instead of copying helpers.
- Reuse `plugins.py` for anything plugin/extension/userscript; do not create another plugin store.
- Any new persisted setting goes into `common.py` path helpers + `.gitignore`-safe `data/ecosystem/...`; never write runtime data into repo source dirs.
- Any new rule field requires: validator allowlist + `site_rules/schema.json` + docs + tests for reject/accept; never add code/eval/exec-like fields.
- Remote-capable operations must default to no network unless explicit `yes`/`--yes`; validate checksum when provided; backup before overwrite; keep rollback path.
- Keep CLI/MCP responses JSON-serializable with `ok`, `code` on errors, actionable `hint`, and compact disclaimer when relevant.
- Keep all new user-facing docs bilingual (Chinese + English) and update the canonical disclaimer only in `common.py` (single source).
- Telemetry (v1.17) must remain opt-in, local-only, and free of network/upload imports; add new event fields only through the `_sanitize_event` whitelist + tests proving sensitive keys are dropped, and never persist raw receipts/URLs/titles/inputs in `telemetry.py`.
- Lightpanda (v1.19): keep it an **optional external fetch-only backend**. Do not import `lightpanda` from `engines.py`/`modes.py`/`session.py`, do not add it to `open` engine selection/plugin/fingerprint/captcha paths, do not bundle or auto-download its binary, and do not add download/network code to `lightpanda.py`. Any new Lightpanda option must be implemented as a strict allowlist (reject rather than silently ignore), reflected in `CAPABILITIES`/README/docs and covered by offline tests using a fake binary. Keep AGPL-3.0 boundary language and the full bilingual disclaimer in `docs/LIGHTPANDA.md` + `lightpanda.py`.
- Release tooling (v1.20): keep `scripts/release.py`/`scripts/smoke_bundle.py` stdlib-only and local-first. Never commit `release.local.json` or machine-specific paths/GitHub owners; keep `--dry-run` free of writes/network; keep `--push` clean-tree, non-force, retried via `gh` Git Data API and hash-aligned only after tree verification; never read/store/print tokens; sync must overwrite tracked files only and preserve runtime dirs; smoke must use an isolated `BK_PORT` and clean up temp sessions/dirs. Keep the full bilingual disclaimer in `docs/RELEASE.md`.
- Batch/script (v1.18): add new batchable actions to `batch.ALLOWED_ACTIONS` + compact `_ACTION_FIELDS` only when the daemon pipeline already handles them (keep `handle_action` as the single implementation). Never add `confirm`/`confirm_list` or nested `batch`/`script` to steps; never auto-approve confirmation inside a batch; never expose local Python execution via MCP or daemon `/batch`. New limits/control nodes require validation caps + runtime guards + tests. New summary logging must remain whitelist-only (no raw spec/params/URLs/variable values).

---

## 6. Known boundaries / 已知边界（v1.15）

- `plugins.py` remains a monolith by design for compatibility; only ecosystem-layer convergence is done in v1.15.
- Site-rule runtime waits/probes depend on Playwright page methods; unit tests use fakes; no live Chromium E2E for site rules in v1.15 (same caveat as v1.14 extension GUI E2E).
- v1.17 telemetry is a local self-tuning aid, not an anti-exfiltration/encrypted vault; `receipt_bytes` is a context-size cost proxy, not a token count; journal fallback may lack `rule_id` for old/trimmed logs; there is intentionally no upload/share path.
- Builtin `site_rules/` is copied into the portable lite bundle by `scripts/build_lite.py`; pip-installed wheels without the top-level `site_rules/` directory will simply have no builtin rules (local/feed rules still work) — use the lite bundle or repo checkout for builtin starter rules.
- Site rules intentionally do **not** include any bypass/anti-detection capability; requests for CAPTCHA/login/rate-limit bypass are out of scope and rejected by validator/policy.
- v1.19 Lightpanda is an **optional external process** for read-only `fetch` only (AGPL-3.0; not bundled, never auto-downloaded; no rendering/screenshots/coordinate clicks/login state/cookies/extensions/fingerprint spoofing; not a sandbox; not an `open` engine). Its `fetch --dump html` CLI returns `status=null` (no HTTP status); custom headers/request bodies/non-GET are explicitly rejected (`LIGHTPANDA_UNSUPPORTED`) instead of silently ignored. Performance figures quoted upstream come from Lightpanda's own benchmarks and may not hold for every page. Unit tests use a fake local binary and are offline; the lite bundle ships no Lightpanda binary.
- v1.18 batch/script is an orchestration and receipt-compaction layer, **not** a sandbox or anti-exfiltration system. `bk script run --allow-code` executes arbitrary local Python with the user's OS privileges and no isolation; it is CLI-only, opt-in, never exposed via MCP/daemon, and documented as such. Advanced anti-exfiltration policies stay a placeholder. Batch/script unit tests are offline (fake executors/daemons); the portable-bundle smoke test covers `batch validate` / `script --dry-run` / `script run --allow-code` in the lite package.
- v1.20 release tooling is local developer automation, **not** a sandbox, code-signing system, approval workflow or uploader. It relies on local git/gh auth and GitHub API availability (retries may still fail on network outages); `windows-smoke` CI builds a `--no-embed` source bundle and runs the basic smoke only (no embedded Python, no browser); real-browser smoke is run locally through `smoke_bundle.py --browser` and covers only a local `file://` page via chromium. Sync never deletes extra files in target dirs.

### 4.8 v1.25 Safety & daemon negotiation

- `browserkit/url_guard.py` centralizes top-level navigation validation (`http/https/about:blank` only by default; `file://` requires `--allow-local-file` and never permits directory listing) and raises structured `UrlPolicyError` (`URL_SCHEME_NOT_ALLOWED`, `LOCAL_DIRECTORY_NOT_ALLOWED`, `INVALID_URL`).
- `Session` keeps a monotonic `_ref_next` counter and `_snapshot_url`; navigation/reload/tab switch clears `_ref_map`, so stale refs fail immediately with `STALE_HANDLE` instead of CSS waiting. Daemon `/health` exposes `version` + `root`; client restarts mismatched daemons before use.
- Proxy semantics v1.25: `profile.proxy=null` = direct; `auto` = proxyd healthy-only selection; legacy configs migrate once via `proxy_semantics: 2`. Eval privacy is content-based using current cookie/storage values gathered by `Session.privacy_context()`.

### 4.9 v1.26 Output contract, diagnostics & ephemeral profiles

- `browserkit/output.py`: CLI-level response shaping (`shape_output`, `select_fields`, `estimate_tokens`, `parse_fields`). CLI `main()` pre-scans global `--brief`/`--fields`/`--est-tokens` before argparse so command-local flags such as `logs --full` keep working; `out()` attaches `next_action.command` and shapes the JSON only (no change to daemon actions, page state or logs).
- `browserkit/diagnostics.py`: `classify_failure(code, message)` maps errors to a stable `failure_class` + `env_related`; `capture(session, ...)` asynchronously gathers viewport/element screenshots, outerHTML/text/box/matches, page state and top-3 heuristic candidates into local `data/diagnostics/<profile>/`; always best-effort and local-only. Daemon `handle_action` attaches `diagnostics` on exception and `ok:false` browser-action failures while the session is alive.
- `browserkit/ephemeral.py`: registry in `data/ephemeral_profiles.json`; `open --ephemeral` creates `eph_<hex>` (never overwriting a persistent profile; `EPHEMERAL_PROFILE_EXISTS`), cleanup runs on close, idle GC and daemon start; `bk doctor --clean [--orphan] [--yes]` defaults to dry-run and only deletes registered ephemeral profiles and orphan profile/download dirs under `data/`.
- `browserkit/spec.py`: `bk spec --json [--command ...]` reflects the argparse tree and `contract.KNOWN_ERROR_CODES` into a machine-readable `browserkit-spec/v1` capability catalogue (commands, args, error contract, output/next-action/diagnostics/ephemeral contracts, MCP tool names). It is descriptive only, not a dynamic third-party provider registry.
- `next_action.command` is derived by `contract.command_for_next_action` in all response paths (CLI `out()`, daemon `_decorate`, `handle_v1`, exception fallback and `Handler._send`), falling back to the session profile where a legacy response omits top-level `profile`.
- These layers are convenience and observability mechanisms, not security sandboxes or forensic erase: diagnostics are local unencrypted evidence that may contain sensitive page content; ephemeral cleanup is best-effort.

### 4.10 v1.27 Local API hardening, path boundaries & build supply chain

- **Daemon boundary**: `daemon.py` generates a per-process random token (`secrets.token_urlsafe(32)`) written atomically to `paths.DATA_DIR/daemon.token` after a successful bind (best-effort 0600). Every POST and `GET /sessions` requires `X-BK-Token`; `GET /health` remains token-less for version negotiation but only includes `sessions` when authenticated. Host is restricted to loopback with the current port (`FORBIDDEN_HOST`), Origin (when present) to same-port loopback HTTP schemes (`FORBIDDEN_ORIGIN`); failures return 401 `UNAUTHORIZED`. POST bodies are capped at `MAX_BODY_BYTES` 8 MiB (`PAYLOAD_TOO_LARGE`, 413, connection closed), malformed JSON/objects/negative Content-Length return 400 `BAD_REQUEST`; response headers add `Cache-Control: no-store` and `X-Content-Type-Options: nosniff`. Stack traces stay in `daemon.log` unless `BK_DEBUG=1`; `_warn_swallow` surfaces previously silent cleanup/journal errors. `_probe_health` + `_same_root` make singleton detection compare `version` and `root`, and startup refuses to clobber a different daemon's token by writing only after bind succeeds.
- **Client protocol**: `client._http` reads the token file per request so a daemon restart rotates the token transparently; `tests/agent_protocol_regression.py` mirrors this via `--token-file`. The token is local capability material, not an OS sandbox: local processes that can read `data/daemon.token` can still call the API.
- **Ecosystem boundary**: `ecosystem/common.py` centralizes local/remote path policy (`_local_path_from_source`, `_path_within`, `allow_local`/`allowed_root` on `fetch_bytes`/`fetch_json`, strict `resolve_relative`). Remote feeds only resolve same-origin relative URLs and cannot reach local files; local feeds stay inside their directory; `sites._validate_index` enforces the same pack path restrictions.
- **Download boundary**: `downloader.py` treats `paths.DOWNLOADS_DIR` as the default allowed root (`OUTSIDE_DOWNLOADS_DIR`, opt-in `--allow-outside`) and replaces unbounded `rglob` scans with bounded `os.walk` helpers (`MAX_SCAN_FILES` 5000, `MAX_ARTIFACT_FILES` 500).
- **Build supply chain**: `scripts/build_lite.py` pins the embedded Python zip SHA256 (`EMBED_PY_SHA256`) for both cached and freshly downloaded archives and extracts through `_safe_extract_zip`, rejecting absolute/drive/`..`/backslash-escape members and symlinks before extraction. This hardens the bundle build path only; it is not a complete build-host or dependency supply-chain guarantee. Full bilingual disclaimer: `docs/MODES.md` §16.

### 4.11 v1.27.1 Real-world feedback fixes

- **Prompt guard**: `prompt_guard.py` adds pricing/billing context exclusions (`_PRICING_CONTEXT_RE`, `_OTHER_SENSITIVE_RE`, `_STRONG_EXFIL_RE`, `_is_secret_exfil_false_positive`) for `secret_exfil`; `set_mode(mode, profile=None)` writes profile override into `data/profiles.json` (or runtime global when no profile); `reset_and_reassess(session, yes)` resets taint then immediately re-runs `inspect_page(force=True)` and returns `reassessed:true` + `guard:{url,risk,tainted,findings}`. `config.DEFAULT_PROFILE` gains `prompt_guard: null`.
- **Navigation truthfulness**: `session.py` detects browser error pages (`about:neterror`, `chrome-error://`, `Problem loading page` / `Origin is unreachable` / `ERR_*` titles/codes) and returns `ok:false, code:"PAGE_LOAD_ERROR", retryable:true, page_error` from `goto`/`back`/`forward`/`reload`/history; `_finalize_nav` skips site rules on error. `_apply_hydration` polls `document.body.innerText` up to `hydration_wait` (default 3.5s) for http(s) pages and reports `hydrated` / `hydration_waited_ms`.
- **Field aliases**: `Session.text` returns both `offset/total_chars/next_offset` and `text_offset/text_total/next_text_offset` (zeros on empty body); `Session.snapshot(include_text=True)` returns both `text_total/next_text_offset` and `total_chars/next_offset`; `batch.py` compact whitelist carries the aliases and new navigation fields.
- **`bk crawl`**: CLI `_cmd_crawl` builds a `mode=script` `foreach` flow (max 50 URLs) and sends one daemon `/batch` request from a single process; `goto` uses `as:"nav"` and `text` runs only when `${nav.ok}`; output aggregates `sites[]` and optional `--out-dir` text files; daemon guard/confirmation/privacy paths remain untouched. Full bilingual disclaimer: `docs/MODES.md` §17.
