# browserkit

**Fingerprint-aware browser automation for AI agents.** One command per action, one JSON per command, and every reply carries a compass (`ok / code / next_action / hint / captcha_alert`) so a *stranger* agent can drive a real browser without getting lost.

> 中文简介：browserkit 是给 Agent 用的指纹浏览器工具包 —— 一次命令一个动作、返回体自带“指南针”（下一步建议、错误码、验证码提示），驱动 Camoufox(Firefox 指纹) / Patchright(Chrome)。完整中文文档见 [`docs/SKILL.md`](docs/SKILL.md)。
>
> **当前版本：v1.11.0** · 需求总览与实现状态：[`docs/REQUIREMENTS.md`](docs/REQUIREMENTS.md)

![browserkit map](docs/media/2026-12-24-browserkit-%E5%85%A8%E6%99%AF%E5%9C%B0%E5%9B%BE.png)

## Why another browser tool?

| | browserkit |
|---|---|
| Observation | `snap` → accessible/interactive `refs` (`e1…eN`) + text + frames + captcha alert |
| Loop | `open → snap → act(ref) → snap → close`, one CLI call per step |
| Self-explaining | every response has `ok / code / next_action / hint / phase_state`; `code` ∈ `NOT_OPEN · SESSION_DEAD · SESSION_PENDING` |
| Human-like input | Camoufox driver-level humanize + bezier mouse drag, press-and-hold, per-char typing |
| Anti-detection | engine-level fingerprint (Camoufox/Gecko), per-account profiles, sticky proxy pool (`proxyd`, :8766) |
| Captcha | auto: captcha detection rides on `open/goto/snap/click/press` replies (`captcha_alert`); image captchas auto-fill (pluggable providers) |
| Interfaces | CLI · MCP (stdio) · REST (`127.0.0.1:8765`) · `/v1` Agent Protocol |
| Accessibility tree (v1.7) | `bk ax` / `bk snap --ax`：Chromium CDP `Accessibility.getFullAXTree`，其他引擎 DOM/ARIA 回退 |
| Adaptive relocation (v1.7.1) | `bk adapt save/relocate`（Scrapling 评分门控）、`bk extract`、`bk fetch` |
| Operation journal (v1.7.2) | 本地 JSONL 全量日志 + `bk logs tail/stats/export/note`，复盘优化且永久脱敏 |
| Unified downloader (v1.8) | `bk download` 包装 tbx 引擎，支持路由/登录态默认关闭/嗅探/格式探测 |
| Media sniff (v1.8.2) | `media_sniff.top[].place` 标注位置；`download sniff --candidate <id>` 直下 |
| Runtime modes (v1.9) | `eco` 边缘/低内存节能 · `lite` 绿色复用本机 Chrome/Edge · `heavy` 满配；`bk mode set eco\|lite\|heavy` |
| Fingerprint self-check (v1.9) | `bk fp check -p <profile>`：webdriver/UA/platform/locale/时区/Client Hints/WebGL 一致性 → score |
| Portable lite zip (v1.9) | `python scripts/build_lite.py` → 约 50MB 解压即用包（内嵌 Python，不含浏览器内核） |
| Trust mode (v1.10) | `bk trust show\|on [--hide a,b]\|off`；默认关闭=隐藏全部隐私；MCP `browser_trust` |
| Auto-injection (v1.10) | 每回合自动带 `page_state/trust/blockers/media_sniff.place/net_digest/errors_digest/downloads_digest` |
| Privacy vault (v1.11) | `bk privacy add/list/inject`；LLM 只看 `<bk:type:fmt:h=hash>` 引用，真值只在运行时注入；MCP `browser_privacy` |

## Quick start

Requires Python ≥ 3.10.

```bash
# 1) install
python -m venv .venv
. .venv/bin/activate            # Windows: .venv\Scripts\activate
pip install -e .

# 2) fetch the stealth engine (Firefox-based Camoufox) + fpgen model
python -W ignore -m camoufox fetch
python tools/bootstrap_fpgen.py

# 3) sanity check & first run
bk doctor
bk profile create demo --engine chromium
bk open demo --url https://example.com --headless
bk snap -p demo
bk shot -p demo out.png --full
bk close -p demo
```

Windows users can also run `scripts\bk.cmd` (uses the bundled `.venv`) or `scripts\install.ps1`.

> 只想解压即用？运行 `python scripts/build_lite.py --out D:/dist/browserkit-lite-1.11.0.zip`，解压后直接 `bk.cmd`，不需要安装 Python 或下载 Camoufox 内核（默认 `lite` 模式，复用本机 Chrome/Edge）。

### Requirements & roadmap

- 全量需求、验收状态与后续候选：[`docs/REQUIREMENTS.md`](docs/REQUIREMENTS.md)
- 当前明确占位：隐私库反渗透策略（origin 绑定/TTL/一次性引用等，`antileak.enabled=false`）
- 暂未接入：nokk / Obscura 引擎；便携包未内嵌 Scrapling（`fetch/extract` 缺失时返回 `PROVIDER_MISSING`）

### Trust mode & auto-injection (v1.10)

```bash
bk trust show                       # default: untrusted, all 7 privacy categories hidden
bk trust on --hide personal,payment # allow secrets/cookies for debugging, keep PII masked
bk trust off                        # back to untrusted (recommended after debugging)
bk open demo --url https://example.com # reply includes page_state/trust/blockers/media_sniff.place/net_digest/errors_digest
```

### Privacy vault (v1.11)

```bash
# keep raw secrets out of LLM context: add once, pass only the token to the agent
export OPENAI_KEY=sk-...
bk privacy add --type api_key --value-env OPENAI_KEY   # -> <bk:api_key:sk-***:h=...>
bk privacy list                                         # tokens + format heads only, no raw values
bk privacy inject '<bk:api_key:sk-***:h=...>' -p demo --target '#api-key'
# fill/type/cookies set/fetch headers/download cookies also expand tokens at runtime
bk privacy status                                       # vault count, DPAPI encryption, anti-leak placeholders
```

The vault only prevents the LLM from seeing plaintext (`data/privacy_vault.json`, DPAPI-encrypted on Windows). Origin binding / TTL / one-time refs are reserved as no-op hooks for later testing.

### Runtime modes & portable lite zip (v1.9)

```bash
bk mode show              # current preset, capabilities & tradeoffs
bk mode set eco           # edge / low-memory: Chromium headless, block images/media/fonts, small snapshots
bk mode set lite          # green portable: reuse system Chrome/Edge, no engine download
bk mode set heavy         # full power: profile engine (Camoufox), deep snapshots/netlog/journal
bk open demo --url https://example.com && bk fp check -p demo
python scripts/build_lite.py --out D:/dist/browserkit-lite.zip   # unzip -> bk.cmd --version
```

See [`docs/MODES.md`](docs/MODES.md) for the full mode matrix and design notes.

## The map

- **Session** `open / close / phase / sessions / status / doctor / stop / serve / mcp`
- **Navigate** `goto / back / forward / reload / tabs`
- **Observe** `snap / text / shot / eval / netlog / downloads / dialog / cookies / wait-clear / ax`
- **Act** `click / hover / hold / drag / select / upload / fill / type / press / scroll / wait / inject / ack`
- **Identity & anti-bot** `export-state / import-state / export-cookies / profile / proxy / captcha / fp`
- **Trust & privacy (v1.10/v1.11)** `trust / privacy`
- **Modes & tooling** `mode / fetch / extract / adapt / logs`
- **Unified downloader (v1.8)** `bk download [auto|video|info|gallery|xhs|stream|record|watch|file|sniff|probe]`

`target` accepts `e12` (ref), `f0:#btn` (inside iframe), `#login` (CSS), `text=登录`, `role=button[name="登录"]`, `xpath=//button`, `placeholder=用户名`.

Full command reference: [`docs/reference.md`](docs/reference.md) · requirements: [`docs/REQUIREMENTS.md`](docs/REQUIREMENTS.md) · troubleshooting: [`docs/resilience-playbook.md`](docs/resilience-playbook.md) · proxy sources: [`docs/proxy-sources.md`](docs/proxy-sources.md).

## MCP

```jsonc
// Claude Desktop / any MCP client
{
  "mcpServers": {
    "browserkit": { "command": "browserkit-mcp" }
  }
}
```
(or `bk mcp`)

## Captcha providers (optional, bring your own key)

browserkit never ships credentials. The captcha adapter looks for sibling tool directories (`../chaojiying`, `../yescaptcha`) and can be pointed elsewhere with env vars:

```bash
export BK_YESCAPTCHA_PY=/path/to/yescaptcha/.venv/bin/python
export BK_CHAOJIYING_PY=/path/to/chaojiying/.venv/bin/python
```

See [`docs/SKILL.md`](docs/SKILL.md) § captcha for the probe → fill → fallback flow.

## Environment variables

| Var | Default | Meaning |
|---|---|---|
| `BK_IDLE_TTL` | `1800` | idle seconds before the daemon reclaims a session |
| `BK_MODE` | `heavy` (portable default `lite`) | runtime mode override: `eco` / `lite` / `heavy` |
| `BK_TRUST` / `BK_TRUST_HIDE` | off / all 7 categories | temporary trust mode override (debug only) |
| `BK_VAULT_PATH` | `data/privacy_vault.json` | local privacy vault file (git-ignored; DPAPI on Windows) |
| `BK_YESCAPTCHA_PY` | `../yescaptcha/.venv/.../python` | python entry of the YesCaptcha adapter |
| `BK_CHAOJIYING_PY` | `../chaojiying/.venv/.../python` | python entry of the Chaojiying adapter |

## Project layout

```
browserkit/      core package: cli, daemon, session, engines, captcha, downloader, privacy_vault, journal, modes, axtree, adaptive, agent/
proxyd/          bundled proxy-pool daemon (sticky rotation, :8766)
docs/            SKILL.md, REQUIREMENTS.md, MODES.md, INJECTION.md, reference.md, resilience-playbook.md, media/
tests/           unit/ offline tests; smoke_test.py, agent_protocol_regression.py (browser needed)
tools/           bootstrap_fpgen.py, fix_fpgen_model.py
scripts/         bk.cmd / bk.ps1 / bk.sh launchers, build_lite.py, install.sh
```

## Security & acceptable use

browserkit is built for **sites you own or are authorised to automate** — your own accounts, QA, privacy protection, and permitted data collection. Do not use it to bypass paywalls, attack accounts, or violate a site's terms. Captcha and anti-detection features are off by default unless configured. See [`SECURITY.md`](SECURITY.md) and [`THIRD_PARTY_NOTICES.md`](THIRD_PARTY_NOTICES.md).

## Contributing

PRs welcome — bug fixes, cross-platform fixes, docs, new provider adapters, and site packs (separate repo). Open an issue first for anything big. See [`CONTRIBUTING.md`](CONTRIBUTING.md).

## License

Apache-2.0. See [`LICENSE`](LICENSE) and [`NOTICE`](NOTICE).