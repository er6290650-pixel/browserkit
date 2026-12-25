# browserkit Site Adaptation Rules / 声明式站点适配规则（Starter Pack）

This directory is the **offline builtin starter feed** for browserkit v1.15+ ecosystem optimization. It ships declarative, local-first site rules that help agents wait politely and interact predictably with authorized sites.

本目录是 browserkit v1.15 生态闭环的**离线内置起步 Feed**：只包含声明式、本地优先的站点适配规则，用于在已授权站点上更稳定地等待页面就绪与遵循建议流程。

> **关键边界 / Key boundary**: rules are pure JSON metadata (selectors, workflow hints, pacing caps, read-only probes). They are **not** scripts and never bypass login, CAPTCHA, access controls, paywalls, rate limits or anti-abuse/risk-control systems. 完整免责声明见 [`docs/ECOSYSTEM.md`](../docs/ECOSYSTEM.md) 第 8 节与 `browserkit/ecosystem/common.py`。

---

## Directory layout / 目录结构

```text
site_rules/
├── index.json            # feed index (browserkit-site-index, schema 1), sha256 per pack
├── packs/
│   └── starter.json      # starter pack (browserkit-site-pack, schema 1) with 5 rules
├── schema.json           # JSON Schema for a single rule (strict declarative contract)
├── README.md             # this file
└── CONTRIBUTING.md       # contribution & review checklist + disclaimer
```

Runtime state (enabled overrides, local/feed rules, backups, feedback, proposals, reports) lives in `data/ecosystem/` on the user's machine, **not** in this directory. 运行态数据在用户本机的 `data/ecosystem/`，不会写回仓库。

---

## Starter rules / 内置起步规则

| ID | Domains | What it does |
|---|---|---|
| `generic-web` | `*` (priority −50) | Generic guidance fallback only; **never auto-applied at runtime** (`include_generic=True` for lookup). |
| `generic-docs` | `*.readthedocs.io`, `*.readthedocs.org`, `*.gitbook.io` | Bounded ready wait for docs content + article extraction hint. |
| `wikipedia-org` | `wikipedia.org`, `*.wikipedia.org` | Bounded wait for article content + read-only consent/login probes. |
| `github-com` | `github.com`, `*.github.com` | Bounded wait + read-only `login_wall` / `rate_limit` probe hints; agent stops and reports if hit. |
| `example-docs-demo` | `example.com`, `*.example.com`; `url_patterns: ["/docs", "/documentation"]` | Demonstration rule for docs/tests (cookie consent probe, content selector). |

Every rule includes a note that it is for authorized access and UI compatibility only; the pack includes the canonical bilingual disclaimer.

---

## Using the starter pack / 使用方式

The starter pack is loaded automatically from this repo directory (or the portable lite bundle). Common commands:

```bash
bk site list                         # list builtin + installed local/feed rules
bk site show github-com              # inspect a rule (full declarative JSON)
bk site match https://github.com/a/b # preview matching rule + specificity
bk site disable wikipedia-org        # disable locally (builtin override)
bk site remove wikipedia-org --yes   # clear local override -> restores builtin enabled
bk site validate site_rules/packs/starter.json   # schema + declarative safety validation
bk eco feed list                     # builtin feed + any added community feeds
```

- Builtin rules are enabled by default; local/feed/proposal/imported rules are **disabled by default** until explicitly enabled (`bk site enable <id>` or `--enable`).
- Edits to builtin rules from the UI/CLI create a local override; the repo files are never modified by runtime commands.
- Runtime match applies only concrete hostname rules; wildcard `*` is lookup fallback only.

See [`docs/ECOSYSTEM.md`](../docs/ECOSYSTEM.md) for the full manual (schema, runtime caps per mode, feedback loop, feed sync/rollback, MCP tools, troubleshooting, full bilingual disclaimer).

---

## Creating your own local rule or pack / 创建本地规则或 Pack

1. Start from a local proposal (recommended; auto-validates and captures non-private evidence):

```bash
bk eco feedback collect
bk eco propose --site docs.example.com \
  --set wait.settle_ms=200 \
  --set 'wait.ready_selectors=["main","article"]' \
  --set 'workflow.steps=["等待 main/article", "snapshot 后按需操作"]'
bk eco show <pid>
bk eco approve <pid>
bk eco publish <pid> --out my-pack.json
```

2. Or write a rule JSON by hand following [`schema.json`](schema.json); validate with `bk site validate rule.json` and install with `bk site install rule.json --enable`.
3. Export approved rules as a pack: `bk eco export --out pack.json --ids id1,id2`; publish to a community feed (index + pack + sha256).

Contribution process and review rubric: [`CONTRIBUTING.md`](CONTRIBUTING.md).

---

## Disclaimer (short) / 免责声明摘要

站点适配规则仅用于用户本人拥有或明确授权的站点访问、可访问性适配与自动化测试；不提供、不包含也不得用于绕过登录认证、访问控制、付费墙、验证码、反滥用/风控或限流。社区规则仅经结构校验，不构成安全、法律或可用性担保；使用前请自行审阅，远程同步需显式确认，远程规则默认禁用。反馈与统计默认仅保存在本机且不含 URL 路径/查询串/页面正文/凭据。使用本工具即表示您理解并自行承担全部责任。

DISCLAIMER: Site Adaptation Rules are local-first declarative compatibility metadata for sites you own or are explicitly authorized to access. They do NOT include or enable bypassing authentication, access controls, paywalls, CAPTCHAs, anti-abuse/risk-control systems or rate limits. Community rules are third-party data validated for structure only, with no security, legal or availability warranty; review before use. Remote sync requires explicit confirmation and remote rules are disabled by default. Feedback and statistics stay local and exclude URL paths/queries, page text and credentials. By using this software you accept full responsibility for your own use.

**Full canonical bilingual disclaimer**: `docs/ECOSYSTEM.md` §8 and `browserkit/ecosystem/common.py` (`DISCLAIMER_ZH` / `DISCLAIMER_EN`).