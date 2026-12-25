# Contributing Site Adaptation Rules / 站点适配规则投稿与审核指南

Thank you for contributing reviewed site metadata so users do not have to reinvent selectors alone. 欢迎贡献经过审核的站点元数据，让用户不必各自闭门造车。

> **Read first / 先读**: the core boundary is **declarative metadata only**. By submitting a rule, pack, or feed you confirm that it contains no executable code, no private data, no credentials, and no capability intended to bypass authentication, access controls, paywalls, CAPTCHA, anti-abuse/risk-control systems or rate limits. 完整免责声明见 [`docs/ECOSYSTEM.md`](../docs/ECOSYSTEM.md) §8；提交即表示确认遵守。

---

## 1. Acceptable contributions / 可以投稿什么

- Bounded wait selectors / `wait` hints for a site's own layout changes (public pages, authorized test environments, your own sites).
- Read-only `probes` that detect common UI states (consent banner, login wall, empty state, rate-limit notice, region block, challenge notice) **without attempting to solve or bypass them**.
- Workflow hints (`workflow.steps`, named `selectors`, pagination/download/extraction hints) and polite `pacing` caps.
- Corrections when selectors go stale (new version of an existing rule).
- Documentation/translations for existing rules.

## 2. Not acceptable / 禁止投稿

- Any executable or code-like field: `script`, `eval`, `inject`, `command`, `shell`, `entry`, `require`, `html`, `userscript`, `extension`, etc. The validator rejects these recursively and rejects selectors containing `javascript:`, `<script`, `</script`, `expression(`.
- CAPTCHA solving, login bypass, paywall/access-control bypass, anti-bot/fingerprint evasion, proxy rotation tricks, rate-limit bypass, request-flooding pacing.
- Mass registration, credential stuffing, scalping/sniping, click/engagement fraud, scraping personal data, copyright circumvention, or anything violating applicable law, site terms or robots directives.
- Private or sensitive data: real account names, tokens, cookies, internal URLs, personal paths, page content dumps, user identifiers.
- Rules targeting sites you do not own and are not authorized to test.

## 3. Local workflow / 本地流程（推荐）

```bash
# 1) Aggregate your own local, non-private feedback (hostname counters only)
bk eco feedback collect --days 14

# 2) Draft a proposal from a site signal or manual feedback
bk eco propose --site docs.example.com \
  --title "docs.example.com wait for article container" \
  --note "observed slow hydration; own test account" \
  --set wait.settle_ms=250 \
  --set 'wait.ready_selectors=["main.article","article"]' \
  --set 'workflow.selectors={"content":"main.article, article"}' \
  --set 'workflow.extraction_hint="bk extract --css \"main.article, article\""'

# 3) Review / adjust until valid
bk eco show <pid>
bk eco edit <pid> --set wait.timeout_ms=4000

# 4) Approve (installs + enables locally) and export pack
bk eco approve <pid>
bk eco publish <pid> --out exported-pack.json

# 5) Validate standalone file / pack
bk site validate exported-pack.json
```

Hand-written rules: follow [`schema.json`](schema.json), include `schema: 1`, a stable `id`, `name`, `version`, `updated_at`, `author`, `license`, `description`, `domains`, and a note that it is declarative/authorized-use only. Add `"disclaimer"` only if you want a rule-specific notice; the canonical bilingual disclaimer always applies. Validate with `bk site validate rule.json`.

## 4. Pack & feed format / Pack 与 Feed 格式

### Pack (`browserkit-site-pack`, schema 1)

```json
{
  "kind": "browserkit-site-pack",
  "schema": 1,
  "id": "community-docs",
  "name": "Community Docs Pack / 社区文档站规则包",
  "version": "1.0.0",
  "updated_at": "2026-12-25",
  "description": "Reviewed declarative rules for documentation sites.",
  "disclaimer": "<canonical bilingual disclaimer from browserkit/ecosystem/common.py>",
  "rules": [ /* 1..120 validated rules */ ]
}
```

Limits: 1–120 rules per pack; pack fetch cap 2 MB; pack JSON is validated with `validate_pack` (strict rule validation + duplicate id check). 规则超过 120 条请拆包。

### Feed index (`browserkit-site-index`, schema 1)

```json
{
  "kind": "browserkit-site-index",
  "schema": 1,
  "version": "1.0.0",
  "packs": [
    {
      "id": "community-docs",
      "name": "Community Docs Pack",
      "version": "1.0.0",
      "path": "packs/community-docs.json",
      "sha256": "<64-char hex sha256 of the exact pack bytes>"
    }
  ]
}
```

- `path` must be relative, no `..`, not absolute; max 50 packs per index.
- Always ship `sha256` (sync refuses a mismatch). Recompute after **every** pack change: for example `sha256sum packs/community-docs.json` (or `Get-FileHash -Algorithm SHA256`), update `index.json` version too.
- Browserkit's builtin starter index is `site_rules/index.json` (pack `packs/starter.json`). Community feeds can mirror this layout in a separate repo or folder.

## 5. Review rubric / 审核清单

Maintainers and users should verify each item:

- [ ] Pure declarative metadata; `bk site validate`/`validate_pack` passes with zero errors (warnings reviewed).
- [ ] No executable/script-like fields or selectors; no attempt to bypass login/CAPTCHA/access control/paywall/risk-control/rate-limit.
- [ ] Only public or authorized pages; selectors are not derived from private accounts or leaked data.
- [ ] No private data: no URLs with tokens/queries, no user identifiers, no page text dumps, no credentials.
- [ ] `domains` are accurate and as specific as possible; avoid broad wildcards; `*` only for guidance fallback with low priority.
- [ ] `url_patterns` (if any) match paths, are anchored where appropriate, and don't misfire on unrelated paths.
- [ ] `wait` values are bounded and modest; `pacing` is polite (no aggressive scraping rhythm).
- [ ] `probes` are read-only hints (consent/login_wall/rate_limit/challenge/etc.) with clear `hint`s; severity appropriate.
- [ ] `workflow` hints are safe suggestions and do not instruct credential entry, CAPTCHA solving, or bypasses.
- [ ] Version/updated_at bumped; pack `disclaimer` present; index `sha256` matches pack bytes.
- [ ] Tested locally with `bk eco sync --yes` / `bk site install`: new rules arrive disabled by default, `bk eco rollback --yes` works.
- [ ] Screenshots/evidence (if shared) contain no personal or account data.

## 6. Updating stale rules / 规则失效与更新

1. Reproduce the issue with local non-private feedback (`bk eco feedback collect`, manual `feedback add` without private URLs).
2. Propose a new version (`bk eco propose --base <existing-rule-id> ...`) — patch version bumps automatically when editing an existing rule.
3. Approve locally, then export/publish the updated pack with bumped pack version + sha256.
4. Users run `bk eco sync --yes`: updated rules keep their existing enabled state; new rules stay disabled by default.

## 7. Review & dispute policy / 审核与争议处理

- Structural validation is automated; human/community review focuses on the rubric above. Passing validation is **not** a security, legal or availability guarantee.
- Rules that violate the prohibited-use list or contain executable/private content will be rejected/removed.
- Report a problematic rule with its id/version and a description of the issue (no private data); include a replacement proposal when possible.
- Site terms/robots/legal requirements always take precedence; users are responsible for how they use rules on each site.

## 8. Disclaimer / 免责声明

Contributors and users acknowledge:

- 规则属于声明式兼容元数据，仅用于用户本人拥有或明确授权的站点访问、可访问性适配与自动化测试；不得用于绕过登录认证、访问控制、付费墙、验证码、反滥用/风控或限流，不得用于批量注册、撞库、抢购、刷量、抓取个人隐私、规避版权保护或违反适用法律、网站条款与 robots 约定的行为。
- 社区规则/Feed 属于第三方数据，仅经结构校验，不构成安全、法律或可用性担保；使用前请自行审阅并先在测试账号/测试环境验证。站点结构随时可能变化，规则可能过期或导致误操作。
- 远程同步/导入必须显式 `--yes`，远程规则默认禁用；安装前自动备份，可用 `bk eco rollback --yes` 回滚最近一次同步。
- 反馈与统计默认只保存在本机、不自动上传、不包含 URL 路径/查询串/页面正文/凭据。主动投稿/分享即表示确认内容不含隐私、凭据或受版权保护的素材。
- By contributing or using community rules, you accept full responsibility for your own use. The complete canonical Chinese/English disclaimer is in [`docs/ECOSYSTEM.md`](../docs/ECOSYSTEM.md) §8 and `browserkit/ecosystem/common.py`.

---

Questions or proposals: open an issue/PR in the browserkit repository or share a validated pack (with disclaimer + sha256) in your community feed. 请在 Issue/PR 中附上规则 id、版本、验证结果与（脱敏后的）问题说明。