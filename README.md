# Geodesic

**像人一样操作，像机器一样执行 —— 让每一次浏览器自动化都走最短路径。**  
**Human-shaped shell. Machine-grade core. Shortest-path browser automation for AI agents.**

[![version](https://img.shields.io/badge/version-1.33.0-blue.svg)](https://github.com/er6290650-pixel/geodesic-browser/releases)
[![python](https://img.shields.io/badge/python-3.10%2B-3776AB.svg)](https://www.python.org/)
[![license](https://img.shields.io/badge/license-Apache--2.0-green.svg)](LICENSE)
[![MCP ready](https://img.shields.io/badge/MCP-ready-6f42c1.svg)](#mcp)

[⬇ Windows 绿色版（最新已发布 v1.33.0）](https://github.com/er6290650-pixel/geodesic-browser/releases/tag/v1.33.0) · [30 秒快速开始](#quick-start) · [MCP 接入](#mcp) · [完整手册](docs/SKILL.md)

> 🤖 **第一次进入本仓库的 Agent：请先完整阅读根目录 [`AGENTS.md`](AGENTS.md) —— Geodesic 项目门面与一次拆封流程**（项目实力、阅读路线、工具拆封、开发与验收护栏）。

![Geodesic demo](docs/media/demo.gif)

> **v1.33.0 更新摘要 / Release highlights**：技术债集中清理 —— 拆分 `mcp_server.call_tool`、`dispatch_command`、`_cmd_route`、`tools.register`、`route.execute_request`、`downloader.run` 等超长调度/编排函数；290 处静默吞错改为 `log_utils.ignore` 调试日志（`swallowed_except` 290→0），并将 daemon/session/downloader 中 32 处本地解析、路径、类型转换与子进程类宽异常收窄为具体异常（`broad_except` 757→725）；修复 `agent/act_verify._expect_ok` 未定义与 `spec` 分发丢失 `parser` 等静态检查发现的真实缺陷；CI 新增 ruff 致命错误门禁、覆盖率≥60% 门禁、TextML 可选后端真实回归，并保留维护性只降不升基线。此前 v1.32.2 的社区路线复用、TextML、拟人度三组评分、全量隐私消除数据集等实验性能力保持可用。

> **测地线（Geodesic）是曲面上两点之间的最短路径。**  
> Geodesic 把浏览器自动化也当作一道最短路径问题：不是让 Agent 在页面里反复试探、绕路和重试，而是用尽可能少的交互、尽可能稳的状态转移，把页面从「当前状态」直接送到「目标状态」。
>
> *A geodesic is the shortest path between two points on a curved surface. Geodesic applies that idea to browser automation: fewer interactions, fewer detours, stable state transitions — from here to done.*

## 初心 / First principles

**拟人的外壳，机器的内核；流水线化、自动化、强鲁棒，永远优先走最短实现路径。**

- **拟人的外壳，真实的环境** — 不用脱离页面的伪请求，而是真实浏览器、真实 profile 与真实登录态：独立 cookies / localStorage、locale、timezone、UA、视口与代理；Chromium（Patchright）与 Camoufox（Firefox）双引擎。  
  *A human-shaped shell: real browser, isolated profiles, persistent login state and a consistent fingerprint baseline.*

- **机器的内核，稳定的执行力** — 常驻本地 daemon 管理会话，CLI / MCP / 本地 REST 共用同一套浏览器能力；动作、结果、错误全部结构化，适合接入 Agent、脚本与流水线，而不是靠人盯着截图点鼠标。  
  *Machine-grade core: a persistent local daemon, structured JSON receipts and one execution surface across CLI, MCP and local REST.*

- **走最短路径，用最少交互** — `open → snap → act(ref)` 只做有目标的观测，配合增量上下文与文本分页减少往返；`bk batch` / `bk crawl` 把多步动作和批量抓取压进一次调用；**`bk route`（实验性）把每一次成功交互炼成磁盘上的参数化路线，默认用成本感知 UCB 在线选出「成功且更短」的那条路，另提供 thompson / epsilon_greedy / linucb / greedy 实验性对比策略，并配决策日志、`route evaluate` 离线/模拟评估（CI/显著性）与 `route assign` 确定性 A/B 分流**，重复任务不再把 Skill 塞满上下文；`bk crawl --workers 2..8` 复用隔离 worker 并行流水线。
  *Shortest path: observe once, act on a stable ref, collapse repeated steps into batch/crawl calls, and learn reusable routes on disk with cost-aware UCB by default plus experimental thompson / epsilon_greedy / linucb / greedy alternatives, decision logs, offline evaluation (CI/significance) and deterministic A/B assignment — no context-window stuffing; parallel workers for scale.*

- **不绕路，也不假装成功** — 回执尊重事实：失效 ref 返回 `STALE_HANDLE`，加载失败页返回 `PAGE_LOAD_ERROR`，错误附 `code / hint / next_action` 和本机诊断包，让 Agent 立即修正，而不是在无效循环里打转。  
  *No detours, no false greens: explicit error codes, actionable next steps and local diagnostics instead of silent retries.*

- **强鲁棒、可复现、可审计** — 不可逆动作有确认刹车，提示词注入有本地防护，敏感值走隐私引用库、不直接进入模型上下文；日志、操作记录与策略遥测默认留在本机、不自动上传。  
  *Robust and auditable by default: confirmation brakes, prompt-injection guard, privacy references and local-first logs.*

- **为自动化与规模化而生** — 隔离的多 profile、批量与脚本工作流、统一下载器、声明式站点规则和插件生态；保留单次操作的确定性，也为流水线编排、批量任务和大规模并发留足空间。  
  *Built for automation at scale: isolated profiles, batch/script workflows, unified downloads, declarative site rules and a plugin ecosystem — deterministic in one step, orchestration-ready at scale.*

> 完整能力矩阵（40+ 项，按版本演进）见 [`docs/FEATURES.md`](docs/FEATURES.md)。

<a id="quick-start"></a>
## Quick start / 快速开始

### 方式 A：Windows 绿色包（推荐，零安装）

从 [Releases v1.33.0](https://github.com/er6290650-pixel/geodesic-browser/releases/tag/v1.33.0) 下载 `browserkit-lite-1.33.0.zip`（最新已发布绿色包，约 53MB，内嵌 Python，不打包浏览器内核），解压后：

```powershell
.\bk.cmd --version
.\bk.cmd open demo --engine chromium --url https://example.com
.\bk.cmd snap -p demo --brief
.\bk.cmd shot -p demo demo.png
.\bk.cmd close -p demo
```

默认 `lite` 模式复用本机 Chrome/Edge，无需下载 Camoufox 或额外内核。下载校验：`SHA256 193C0782B0E20E559A01AB877CE38F2E255BCEC6E167D3846506993E91177B57`。

### 方式 B：从源码安装

Requirements: Python ≥ 3.10（需要 Python 3.10 及以上）。

```bash
python -m venv .venv
. .venv/bin/activate            # Windows: .venv\Scripts\activate
pip install -e .
# Optional: Firefox-based Camoufox engine + fpgen model; skip if using lite/system Chrome
python -W ignore -m camoufox fetch
python tools/bootstrap_fpgen.py
bk doctor
bk open demo --engine chromium --headless --url https://example.com
```

Windows users can also run `scripts\bk.cmd` or `scripts\install.ps1`.

### 方式 C：MCP 接入

安装后运行 `bk mcp`（或 `browserkit-mcp`），在 Claude Desktop / Cursor 等 MCP 客户端中配置 stdio 启动；推荐设 `BK_MCP_TOOLS=core`（15 个核心工具）保持上下文稳定。完整配置见 [MCP](#mcp)。

### First 10 minutes / 首次使用 10 分钟教程

目标：10 分钟内从零完成一次真实浏览器任务，并学会看「指南针回执」和排错。

```bash
# 1) 自检（缺依赖会直接告诉你装什么）
bk doctor

# 2) 可直接打开：缺失 profile 会按本次 engine/headless 自动创建
bk open demo --engine chromium --headless --url https://example.com

# 3) 看一眼页面（大页面用分页，避免把整页塞进模型上下文）
bk snap -p demo --max-refs 80 --text-offset 0
# 需要某段正文时：
bk text -p demo --offset 0 --max-chars 2000

# 4) 动作：用上一步 snap 返回的最新 ref（示例页为 e2）点击；页面变化后必须重新 snap
bk click -p demo e2
bk snap -p demo

# 5) 收尾与数据检查
bk close -p demo
bk data status
bk data clean --dry-run
```

**Agent/MCP 接入推荐**：只暴露 15 个核心工具，减少工具定义占用的上下文并保持工具列表稳定：

```jsonc
{
  "mcpServers": {
    "browserkit": { "command": "browserkit-mcp", "env": { "BK_MCP_TOOLS": "core" } }
  }
}
```

需要全部 63 个工具时再显式设 `BK_MCP_TOOLS=full`（启动时固定，中途不要切换）。

**DeepSeek Harness (DSH)**：DSH 可直接用内置 MCP 客户端接入 `bk mcp`，也可安装 [`adapters/dsh-browserkit`](adapters/dsh-browserkit)（TypeScript Cordis 插件，只注册 `bk_open / bk_snap / bk_close` 三个工具，逐个调用 daemon、不自动启停 daemon、每次请求重读 token）。反过来，[`adapters/dsh-host`](adapters/dsh-host) 是一个无界面 DSH 兼容宿主原型：直接复用官方 Cordis/DSH 运行时加载热门 DSH 插件工具（已实测 4 个工具型插件可加载并执行），适合做“半个 DSH”；第三方插件是可执行 Node 代码，默认不自动发现、不做沙箱，运行前请读安全边界。三条路径的配置、错误码、兼容矩阵与验证记录见 [`docs/DSH.md`](docs/DSH.md)。

### Route memory & online shortest-path learning / 路线记忆与在线最短路径学习（实验性功能 / experimental）

> **实验性功能（Experimental）/ 暂不完善**：路线学习、轨迹蒸馏与多策略选择仍在迭代，策略参数、统计结构、回执字段与路线库格式可能调整；所有路线回执统一带 `experimental: true`、`stability: "experimental"` 与 `experimental_note`。**默认策略 `ucb` 当前最推荐**，其余策略仅建议对比实验。

把「每次真实交互」变成「下一次更短的路」：

```bash
# 首次：显式探索一次，独立校验通过后自动固化路线（不通过不写入路线库）
bk route run --intent pricecrawl --url https://shop.example/p/1 \
  --steps-file steps.json --verify '{"require_ok":true,"text_contains":["价格"],"min_text_chars":20}'

# 后续：同 intent + 匹配 host 的 URL 直接复用；默认成本感知 UCB，失败自动降权
bk route run --intent pricecrawl --url https://shop.example/p/2 --var sku=A1

# 实验性：查看 5 种学习策略与推荐项（ucb/thompson/epsilon_greedy/linucb/greedy）
bk route strategies
# 实验性：切换策略 + seed 复现随机策略（其余策略仅建议对比实验）
bk route run --intent pricecrawl --url https://shop.example/p/2 --strategy thompson --seed 7

# 实验性：离线/模拟评估策略（DM/IPS/SNIPS/DR 或候选回放 + 95% CI + 配对显著性；默认读 decisions.jsonl）
bk route evaluate --dataset sim.json --strategies ucb,greedy,thompson --bootstrap 500 --seed 42
bk route evaluate --bootstrap 500
# 实验性：按 unit+salt 哈希稳定分流，做在线 A/B
bk route assign --unit shop.example --variants ucb:50,greedy:50 --salt pricecrawl-ab

# 成功 batch/script 轨迹自动蒸馏 → 独立重放校验 → 固化（字面量输入/URL 转占位符，不落盘）
bk route traces --profile work --limit 10
bk route distill --intent pricecrawl --profile work --verify '{"text_contains":["价格"]}'

# 只解释选路与策略分数，不启动浏览器
bk route explain --intent pricecrawl --url https://shop.example/p/2 --strategy greedy
bk route list
bk route show pricecrawl@shop.example
```

- **路线存磁盘、不占 LLM 上下文**：`data/routes/routes.json`；运行时 `--var` 不落盘；写临界区带进程内 + 跨进程文件锁。
- **独立校验**：`verify` 支持 `require_ok / text_contains / text_regex / min_text_chars / url_contains / title_contains` 等；不盲信 `ok:true`。
- **奖励 = 成功 − 成本**：耗时 + 步数归一化后计算奖励；默认 UCB 同时利用长期均值、近期 EMA 与探索奖励，适应站点改版；其他策略（thompson / epsilon_greedy / linucb / greedy）为实验性对比路线，`bk route strategies` 查看详情。
- **科学评估（实验性）**：每次复用追加脱敏 `decisions.jsonl`（含 `propensity`/`verified`/`reward`）；`bk route evaluate` 支持候选回放模拟与日志离线评估（DM/IPS/SNIPS/DR），输出 95% CI、配对 bootstrap p 值、Bonferroni 与漂移提示；`bk route assign` 提供确定性 A/B 分流；`bk route policy show/evaluate/promote/rollback` 提供护栏校验、显式确认的自动切换与可回滚策略，`policy.json` 与路线库同目录。**“UCB 最推荐”仍需真实数据检验，不是已证明结论。**
- **daemon / MCP**：`POST /route`、MCP `browser_route`（strategies/evaluate/assign/run/distill/traces/list/show/explain/remove/reset，支持 `strategy`/`seed`/`strategies`/`baseline`/`bootstrap`/`unit`/`variants` 等并标注实验性）与 `browser_pipeline`；成功轨迹只驻留 daemon 内存，重启清空。
- **路线并行（实验性）**：`/pipeline` 的 `mode:"route"` 用多个隔离临时 worker 并行探索（带 `steps+verify`）或复用已有路线（省略 `steps`）；可选 `strategy`/`seed`；回执含每 job `route/verification/reward`。
- **行业对标**（Skyvern cached code、Stagehand caching、ReUseIt、Holon、AWM、WebCoach）与完整公式、蒸馏规则、边界见 [`docs/ROUTE.md`](docs/ROUTE.md)。

**并行流水线（Geodesic Pipeline）**：`bk pipeline run pipeline.json`，或 `bk crawl <urls> --workers 2..8` 用多个隔离临时 profile worker 在一次 daemon 请求内并发抓取；`bk pipeline validate` 只校验不执行。`--workers 1` 保持原串行路径。

**常见报错速查**：

| 现象 | 处理 |
|---|---|
| `code: CONFIRMATION_REQUIRED` | 不可逆动作被刹车：按回执 `next_action` 执行 `bk confirm <id> --yes`，带 `--confirm-token` 重试原动作（一次性） |
| `code: SESSION_PENDING`（close 被拒） | 页面处于 challenge/submitting/navigating/downloading；按 `phase_state` 等完成，确认放弃再加 `--force` |
| `code: VAULT_LOCKED` | 隐私库已加密但当前缺少口令/密钥文件：设置 `BK_VAULT_PASSPHRASE` 或恢复密钥文件 `BK_VAULT_KEY_FILE`（默认 `data/privacy_vault.key`） |
| `code: PROVIDER_MISSING` | `fetch/extract` 缺少可选 Scrapling；安装或改用浏览器 `open/snap`，不影响主流程 |
| 打开页面卡住/连接失败 | 先 `bk status`，卡死用 `bk stop` 等 2 秒后重试；`bk doctor` 检查引擎与守护进程 |
| `bk open demo` 提示 `INVALID_PROFILE` | profile 名称仅允许 1~40 位字母/数字/-/_；正常缺失的 profile 会自动创建并在回执带 `profile_created: true` |
| 未知/失效 ref（`STALE_HANDLE`） | 页面已变化，重新 `bk snap` 获取新 ref；旧 ref 不再回退到 CSS 等待 |
| 参数缺失（`TARGET_REQUIRED` / `URL_REQUIRED`） | 不会重试循环：先 `bk snap` 取 target，或给 `goto` 补 `url` |
| `bk doctor` 内核/指纹模型显示 false | 先确认已执行 `python -W ignore -m camoufox fetch` / `python tools/bootstrap_fpgen.py`；v1.24 的 doctor 已兼容真实安装路径和 `values.dat.zst`。国内直连 GitHub 下载 GeoIP/fpgen 超时属于网络环境，可预置缓存或配置代理后再下载 |
| `URL_SCHEME_NOT_ALLOWED` / file:// 打不开 | v1.25 起默认只允许 `http/https/about:blank`；本地 HTML 需显式加 `--allow-local-file`，目录列举始终禁止；`javascript:` 等返回不可重试错误 |
| 新建 profile 走代理 / `PROXY_UNREACHABLE` | v1.25 起 `profile.proxy=null` 就是直连；要用代理池请设 `--proxy auto` 或 `bk profile set <p> --proxy auto`。启动前对代理做短 TCP 预检，端口不通 2–3 秒返回 `PROXY_UNREACHABLE`，不再等内核超时 |
| `UNAUTHORIZED` / `FORBIDDEN_ORIGIN` / `FORBIDDEN_HOST` | v1.27 起 daemon 所有 POST 需 `X-BK-Token`（CLI/MCP 自动读取 `data/daemon.token`）；浏览器页面/远程 Host 一律 403。手工调试请从该文件读取 token 并带 `X-BK-Token`，并只访问 `127.0.0.1`/`localhost` |
| `PAYLOAD_TOO_LARGE` | daemon 单个请求体上限 8MB；拆小批量或精简请求体后重试 |
| `OUTSIDE_DOWNLOADS_DIR` | `bk download --out` 默认只能写到 `data/downloads` 内；确实需要外部目录时显式加 `--allow-outside` |
| Windows 控制台中文乱码 | 设置环境变量 `PYTHONIOENCODING=utf-8`（PowerShell: `$env:PYTHONIOENCODING='utf-8'`） |
| 规则/插件相关行为缺失 | 插件与 `agent gjb/registry.json` 适配层均为**可选**；不装不影响核心浏览器能力 |

**Windows 本地 fixture 冒烟**（Chromium + Camoufox；自动临时信任导出并在结束后恢复 `config/runtime.json`；本地站点固定 `proxy=direct`，不依赖外网）：

```bash
python tests/smoke_test.py
```

**开发者回归基线**（本地 fixture，不依赖外网/模型/付费验证码；脚本会自动创建缺失的临时 profile `agent_regression`，已存在则复用）：

```bash
bk profile create agent_regression --engine chromium --headless  # 首次启动 daemon 前需要；已存在可跳过
bk open agent_regression --url about:blank --no-snapshot
python tests/agent_protocol_regression.py --profile agent_regression --base http://127.0.0.1:8765
# 覆盖登录态保持、Cookie、同源 iframe、confirm/prompt、下载落盘、不可逆确认刹车等 55 项检查
```

### Memory & multi-session safety / 内存与多开资源保护（P0 + P1）

- **轨迹缓存有界**：成功轨迹最多 40 条，默认 TTL 10 分钟、单条 ≤256KB、总 ≤8MB；蒸馏消费后立即删除（dry-run 保留）。
- **pipeline 结果不撑爆响应**：单 job 结果 >64KB 落盘 `data/results` 并返回 `result_id`，总结果超 512KB 只保留摘要；用 `bk result get <id>` 分页取回完整内容。
- **全局会话与内存准入**：新建会话受 `BK_MAX_SESSIONS`（默认 16）限制；系统内存 ≥70% 回执带 `memory_warning`，≥85% 返回 `MEMORY_PRESSURE`，≥90% 先按 last_used 淘汰空闲会话再复查（`SESSION_LIMIT` / `MEMORY_PRESSURE`）。
- **同 profile 并发快速失败**：已有动作执行时返回 `PROFILE_BUSY`（`retryable=true`），不再无限排队。
- **pipeline worker 动态裁剪**：按 CPU 逻辑核与可用内存（Chromium 350MB / Camoufox 550MB 经验预算，预留 1GB）裁剪 worker，响应附 `workers_budget` 与 `workers_trimmed`。
- **`/health` 可观测**：`resources` 提供 `rss_mb`、`gc_objects`、会话/worker 数、进行中 open/pipeline、系统 `memory`、`limits`、轨迹与结果目录字节数。
- **关闭不挂死**：`BK_CLOSE_TIMEOUT`（默认 8s）超时后 daemon 按 open 时登记的进程树强杀残留后代并释放会话引用；正常关闭后先等待 `BK_CLOSE_GRACE`（默认 0.5s）再确认进程树。
- 详见 [`docs/MEMORY.md`](docs/MEMORY.md)。浏览器引擎启动仍串行以保持 PID 归属准确；soak 压测（P2）尚未实现。

### Requirements & roadmap / 需求与路线

- 全量需求、验收状态与后续候选（R-01 ~ R-69）：[`docs/REQUIREMENTS.md`](docs/REQUIREMENTS.md)
- Planned / 明确占位：隐私引用库的高级泄露防护策略（origin 绑定 / TTL / 一次性引用等，`antileak.enabled=false`）
- Not yet integrated / 暂未接入：nokk / Obscura 引擎；便携包未内嵌 Scrapling（`fetch/extract` 缺失时返回 `PROVIDER_MISSING`）
- Optional external fetch / 可选外部抓取 (v1.19)：Lightpanda 需自行安装并设 `BK_LIGHTPANDA_BIN`（或 PATH / 同级 `tools/lightpanda`）；不随包分发、不自动下载，仅 `fetch --engine lightpanda` 只读抓取
- Release automation / 发布自动化 (v1.20)：`scripts/release.py`（默认本地/可 `--dry-run`；`--push/--wait-ci` 才经已登录 `gh` 访问 GitHub）+ `scripts/smoke_bundle.py`（绿色包基础冒烟与可选真实浏览器冒烟）+ CI `windows-smoke`；配置模板 `release.local.example.json`

### Trust mode & auto-injection / 信任模式与自动注入 (v1.10)

```bash
bk trust show                        # default: untrusted, all 7 privacy categories hidden / 默认不信任
bk trust on --hide personal,payment  # debug only: keep PII/payment masked / 仅调试，仍隐藏敏感类别
bk trust off                         # back to untrusted / 恢复不信任
bk profile create demo --engine chromium --headless  # 首次使用；已创建可跳过
bk open demo --url https://example.com  # reply includes page_state/trust/blockers/media_sniff/net_digest/errors_digest/dataset_digest
```

### Privacy vault / 隐私引用库 (v1.11)

```bash
# Keep raw secrets out of LLM context: add once, pass only the reference token.
# 避免 LLM 接触明文：录入一次，后续只传引用 token。
export OPENAI_KEY=sk-...
bk privacy add --type api_key --value-env OPENAI_KEY   # -> <bk:api_key:sk-***:h=...>
bk privacy list                                         # tokens + format heads only / 只列引用与格式头
bk privacy inject '<bk:api_key:sk-***:h=...>' -p demo --target '#api-key'
# fill / type / cookies set / fetch headers / download cookies also expand tokens at runtime
bk privacy status                                       # vault count, encryption backend (dpapi / scrypt-hmac), key source, reserved leak-prevention hooks
```

**Cross-platform encryption (v1.24)**：Windows 默认继续用 DPAPI；macOS/Linux 或任何平台设置 `BK_VAULT_PASSPHRASE` 时使用纯标准库 `scrypt-hmac`（scrypt 派生密钥 + HMAC-SHA256 计数器流 + Encrypt-then-MAC），**不再降级写明文**。没有口令时首次写入会在 `data/privacy_vault.key` 创建随机 32 字节密钥文件（权限 0600；可用 `BK_VAULT_KEY_FILE` 指定路径），丢失密钥文件或口令错误会返回 `VAULT_LOCKED` 而不是回退明文。旧版 `enc:"none"` 明文库仍可读取并在下一次写入时自动迁移为加密格式（`list/status` 会给出 `security_warning`）。这些是本地静态数据保护措施，不是 HSM、不是安全擦除，也不承诺抵抗同机同时可读密钥文件的攻击者。

The vault prevents the LLM from seeing plaintext (`data/privacy_vault.json`; DPAPI on Windows, `scrypt-hmac` + passphrase/key file on other platforms or when `BK_VAULT_PASSPHRASE` is set). Origin binding / TTL / one-time references are reserved as no-op hooks for later evaluation.
仅防止 LLM 看到明文；高级泄露防护策略保留为占位钩子，后续单独评估。

### Local preference profile / 本地偏好画像 (v1.12)

A local-only, non-private usage-signal learner inspired by Mozilla Places *frecency* (frequency × time decay). It never sends telemetry, never reads page text / URLs / cookies / credentials, and stores only aggregated counts.  
基于 Mozilla Places *frecency*（频次 × 时间衰减）思路的本地非隐私偏好学习器：不联网、不保存页面正文/URL/cookie/凭据，仅保存聚合计数与可解释建议。

```bash
bk pref learn                # scan local journal + CLI logs, weighted by recency (default 14-day half-life)
bk pref show --no-signals    # explainable suggestions (mode / engine / download / active hours)
bk pref apply                # dry-run: prints "would_set_mode"; add --yes to write runtime mode only
bk pref export --out pref.json
bk pref reset --yes          # delete data/preferences.json
```

Privacy contract: `network=false`, `telemetry=false`, `reads_raw_content=false`, `stores_raw_values=false`; allowlist = action, ts, duration_ms, ok, engine, runtime_mode, download_mode, format, hour.  
Disclaimer: for personal workflow tuning only — not for profiling third parties, surveillance, or violating site terms; full text in `bk pref status`, [`SECURITY.md`](SECURITY.md) and [`THIRD_PARTY_NOTICES.md`](THIRD_PARTY_NOTICES.md).

### Plugin ecosystem & marketplace / 插件生态与插件市场 (v1.14)

Local-first plugin system that **adapts existing community tools/scripts first** (auto-discovers `agent gjb/registry.json` CLI tools as adapters) and aggregates community wisdom through a curated index + remote registry JSON. No auto-download / no auto-execute: remote installs require `--yes`, third-party plugins start disabled, hooks are off by default.  
本地优先插件生态：**优先适配已有社区工具/脚本**（自动读取 `agent gjb/registry.json` 包装为 adapter），通过精选索引 + 远程 registry JSON 聚合社区贡献；不自动下载/执行，远程安装需 `--yes`，第三方插件默认禁用，hooks 默认关闭。

```bash
bk plugin status                          # counts: installed / builtin / ecosystem adapters / curated / registries
bk plugin search download --limit 8       # existing ecosystem adapters first, then marketplace/registry
bk plugin index                           # curated community index (offline)
bk plugin install cat-catch               # adapt existing tool as plugin (no code copied)
bk plugin run cat-catch -- --help         # JSON-wrapped run
bk plugin ecosystem                       # external ecosystem matrix (extensions / userscripts / MCP / CLI)
bk plugin extension discover              # discover ecosystem extensions (e.g. cat-catch-ext) + local Chrome/Edge installs
bk plugin extension install cat-catch --enable
bk plugin extension attach cat-catch-ext -p chrome   # chromium profile; loaded via --load-extension
bk plugin userscript install demo.user.js --enable
bk plugin userscript attach us-demo -p default       # auto-injected on matching URLs
bk plugin new my-plugin --kind script     # scaffold plugin.json + main.py + README.md
bk plugin hooks on                        # opt-in after_action hooks (safe metadata only)
bk plugin registry add <community-index.json-url> && bk plugin registry update
```

See [`docs/PLUGINS.md`](docs/PLUGINS.md) and [`marketplace/README.md`](marketplace/README.md)（完整双语手册与投稿规范）.

> **Optional ecosystem adapters (v1.24)**：`agent gjb/registry.json` 适配层是**可选增强，不是安装前提**；没有该目录时 `bk plugin status/search` 仍可正常使用内置与本地插件，只是不会发现外部 CLI 适配器。需要指向其它位置时设置 `BK_TOOLKIT_ROOT`。插件/站点规则属于扩展能力，不影响 `open/snap/act/close` 核心浏览器流程。

### Unified ecosystem management & site adaptation loop / 统一生态管理与站点适配闭环 (v1.15)

v1.15 consolidates plugin/extension/userscript management and adds a **local-first, declarative site adaptation loop** under `browserkit/ecosystem/`. One management surface, one storage engine per asset type, one feedback loop, one canonical bilingual disclaimer — no scattered per-site scripts or duplicate stores.

v1.15 将插件/扩展/用户脚本管理与站点适配收敛到 `browserkit/ecosystem/`：一个管理入口、每种资产一套存储引擎、一条本地反馈闭环、一份权威中英免责声明，避免每个站点各自造脚本/造轮子。

```bash
# Unified management / 统一管理
bk manage overview                         # counts, health score, policy, disclaimer
bk manage list --type site                 # plugin | extension | userscript | site | all
bk manage show <id>                        # details + risk hint + engine/source
bk manage health                           # score = 100 - 15*errors - 5*warnings
bk manage report --out manage.html         # self-contained offline HTML dashboard
bk manage disclaimer                       # full bilingual disclaimer

# Declarative site rules / 声明式站点规则
bk site list && bk site show github-com    # builtin starter pack + local/feed rules
bk site match https://github.com/a/b       # preview matching rule + specificity
bk site validate rule.json                 # rejects script/eval/inject/command etc.
bk site install rule.json [--enable]       # local rules disabled by default
bk site enable <id> | disable <id> | remove <id> --yes

# Local non-private feedback -> proposal -> review -> publish / 本地反馈闭环
bk eco feedback collect                    # aggregate local journal by hostname only
bk eco propose --site docs.example.com --set wait.settle_ms=200
bk eco edit <pid> --set 'workflow.steps=["等待 main 后 snapshot"]'
bk eco approve <pid>                       # re-validates, installs + enables locally
bk eco publish <pid> --out pack.json       # approved proposals export as community pack

# Community feed: explicit confirmation, sha256, backup, rollback / 社区 feed 一键更新
bk eco feed add <index.json path-or-URL>
bk eco sync --yes                          # new/remote rules disabled unless --enable
bk eco sync --yes --enable                # force-enable pulled rules
bk eco rollback --yes                      # undo last sync from pre-sync backup
```

**Compliance boundary / 合规边界**: site rules are pure JSON metadata (wait selectors, workflow hints, pacing caps, read-only probes). They are **not** executable and never bypass login, CAPTCHA, access controls, paywalls, anti-abuse/risk-control systems or rate limits. Remote feeds require explicit `--yes`, rules default disabled, sha256 verified, backed up, and rollback-able; feedback stays local and excludes URL paths/queries, page text and credentials. 完整中英免责声明、schema、投稿规范与安全边界见 [`docs/ECOSYSTEM.md`](docs/ECOSYSTEM.md)、[`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) 与 [`site_rules/CONTRIBUTING.md`](site_rules/CONTRIBUTING.md)。

### Runtime modes & portable bundle / 运行模式与绿色包 (v1.9)

```bash
bk mode show              # current preset, capabilities & tradeoffs / 查看当前模式
bk mode set eco           # edge / low-memory: Chromium headless, block images/media/fonts, small snapshots
bk mode set lite          # green portable: reuse system Chrome/Edge, no engine download
bk mode set heavy         # full power: configured engine (Camoufox), deep snapshots/netlog/journal
bk profile create demo --engine chromium --headless  # 首次使用；已创建可跳过
bk open demo --url https://example.com && bk fp check -p demo
# v1.20.1: headless Chromium aligns screen/DPR/UA-CH/window with this real machine; override baseline on headless Linux/CI:
# BK_HOST_SCREEN=1707x1067@1.5 bk fp check -p demo
bk fp audit -p demo                    # v1.21: local check + protocol probes; NO network by default
bk fp audit -p demo --online --only sannysoft,creepjs   # explicit opt-in public benchmark pages; redacted summary only
bk guard status -p demo               # v1.22: prompt-injection guard status (mode/risk/taint/findings)
bk guard scan -p demo                 # rescan visible + hidden DOM/comment/hidden-input signals
bk guard mode strict -p demo          # v1.27.1: per-profile guard mode (omit -p to change the global runtime mode)
bk guard reset -p demo --yes          # v1.27.1: reset taint and immediately re-assess the current page
bk crawl https://a.example/pricing https://b.example/pricing -p demo --out-dir out   # v1.27.1: batch goto+text in one process
bk goto -p demo https://spa.example --hydration-wait 3.5   # v1.27.1: wait for SPA first-screen text; error pages return PAGE_LOAD_ERROR
bk context status                     # v1.23: auto-context mode (delta default / full / off)
bk context mode delta                 # only changed context blocks are re-emitted
bk snap -p demo --text-offset 3000    # v1.23: page text pagination (next_text_offset)
bk text -p demo --max-chars 4000 --offset 4000   # paginated text + result_id for large body
bk result get res-xxxxxxxx --offset 0 --max-chars 4000   # resume a saved local result handle
bk data status                         # v1.24: local data footprint + retention policies (read-only)
bk data clean --dry-run                # v1.24: preview deletable old files (default is dry-run)
bk data clean --what results,journal --older-than 30 --yes   # explicit deletion; never touches vault/profiles/config
# MCP slim toolset (startup only; keeps tools prefix stable): BK_MCP_TOOLS=core (recommended; default full)
bk engine health -p demo              # v1.16: engine availability + fingerprint trend + explicit fallback advice
bk engine matrix                      # mode × engine availability matrix
bk click e9 --risk irreversible       # risky action -> CONFIRMATION_REQUIRED (nothing executed)
bk confirm cf-xxxxxxxx --yes          # independent confirmation -> one-time confirm_token
bk click e9 --confirm-token ct-...    # retry with token; consumed and bound to profile/action/params
bk telemetry status                   # v1.17: local-only policy telemetry, OFF by default
bk telemetry on                       # explicit opt-in: compact non-sensitive local events only
bk telemetry report --days 14         # efficiency / failure codes / stale site-rule candidates / fingerprint trend

# v1.28: privacy-eliminated full local dataset (on by default, local-only, no auto upload)
bk dataset status                     # local records / privacy contract
bk dataset probe https://example.com  # DNS/TCP/TLS/TTFB/bandwidth + site technology details -> data/dataset/
bk dataset clean                      # deterministic clean + UTC-hour buckets + privacy audit
bk dataset export                     # share-safe bundle (hosts hashed, no raw IP/URL/body/cookies)
bk dataset upload --file <bundle> --repo owner/repo --yes   # explicit gh release asset upload
# v1.30: compact dataset runtime digest is auto-injected into every browser turn (eco/lite/heavy <=160/280/420 bytes)
# Disable only the auto-injected digest with BK_DATASET_INJECT=0 (local capture/commands keep working).

# v1.29+ (experimental): local classical-ML text toolkit — TextML (eval / vw update / NER holdout included), no LLM calls, no upload
bk textml status                      # built-in/optional backends + six local capabilities
bk textml tfidf train --data cls.jsonl --name tf_demo --epochs 30   # TF-IDF (word + char n-grams) + linear softmax
bk textml tfidf predict --name tf_demo --text "支付订单失败"
bk textml fasttext train --data cls.jsonl --name ft_demo            # fastText adapter, hashed n-gram fallback
bk textml tabular train --data tab.jsonl --name tab_demo            # text TF-IDF + structured/enum features fusion
bk textml ner train --data ner.jsonl --name ner_demo                # structured perceptron BIO + Viterbi NER
bk textml ner tag --name ner_demo --text "支付失败"
bk textml bm25 index --data docs.jsonl --name bm_demo               # pure-Python BM25 local index
bk textml bm25 search --name bm_demo --query "支付结算" --top-k 5
bk textml vw train --data cls.jsonl --name vw_demo                  # VW adapter, hashing-trick online fallback
bk textml list && bk textml clear --yes                             # inspect / clear data/textml artifacts

# v1.31 (experimental): humanity scoring — strict / source labels / daily operation, local-only
bk humanity status                    # scoring contract, thresholds & privacy boundaries
bk humanity score -p demo             # strict worst-case + original source labels (cf_low/...) + daily(generic/site)
bk humanity off                       # disable local humanity events/scoring (BK_HUMANITY=0 equivalent)
bk humanity clear --yes               # clear data/humanity events & last_seen
bk data clean --what humanity --yes   # or clean through the unified local data cleaner
bk telemetry off                      # stop collecting (keeps existing local telemetry)
bk telemetry clear --yes              # remove local telemetry events
bk batch validate flow.json           # v1.18: validate steps JSON, return redacted plan (no browser)
bk batch run flow.json -p demo        # v1.18: run multiple actions once, compact receipts + summary
bk script run workflow.json -p demo --arg n=2   # declarative vars/if/repeat/foreach (pure JSON)
bk script run my_flow.py --allow-code -p demo   # explicit opt-in local Python subprocess (not a sandbox)
bk fetch https://example.com --engine lightpanda --show-html   # v1.19: optional external Lightpanda (self-installed; AGPL-3.0); JS + DOM, no rendering
bk engine health                      # v1.19: includes external_engines.lightpanda availability/capabilities
python scripts/build_lite.py --out D:/dist/browserkit-lite.zip   # unzip -> bk.cmd --version
python scripts/release.py --dry-run                               # v1.20: preflight/tests/build/smoke/sync/push/CI plan, no writes/network
python scripts/release.py --commit --push --wait-ci --note-file release_note.md   # one-click release (configure release.local.json first)
python scripts/smoke_bundle.py --bundle dist/browserkit-lite-<version>.zip --browser   # bundle + optional real-browser smoke
```

See [`docs/MODES.md`](docs/MODES.md) and [`docs/HEALTH_SAFETY.md`](docs/HEALTH_SAFETY.md) for the full mode matrix, health model, confirmation flow and disclaimers（完整模式矩阵、健康模型、确认流程与免责声明）.  
Policy telemetry (v1.17) is **default OFF, local-only, never uploaded to this repository or any third party**; see [`docs/TELEMETRY.md`](docs/TELEMETRY.md) for data fields, opt-in switch, report thresholds and the full bilingual disclaimer（数据字段、开关、报告口径与完整中英免责声明）.

Batch & script workflow (v1.18) cuts per-step round-trips while reusing the same privacy/redaction/confirmation/journal pipeline; Python `--allow-code` runs with your OS privileges and **no sandbox** — never run untrusted scripts. See [`docs/BATCH.md`](docs/BATCH.md) for the full bilingual disclaimer（完整中英免责声明）.

Release automation (v1.20) chains preflight, unit tests, lite-bundle build, bundle smoke, truth/release/Skill/board sync, commit, retried `gh` Git Data API push and CI polling; it is local-first (`--dry-run` performs no writes or network), reads paths from git-ignored `release.local.json`, never reads/stores tokens, and is **not** a signing/approval system or sandbox. See [`docs/RELEASE.md`](docs/RELEASE.md) for configuration, flags, boundaries and the full bilingual disclaimer（完整中英免责声明）.

Real-device fingerprint alignment (v1.20.1) makes headless Chromium match the host machine's real Chrome baseline on verifiable page signals: logical screen size/DPR, realistic window bounds, native UA-CH metadata and main-world/Worker/iframe consistency; `bk fp check` now compares against the host screen baseline. It is a local consistency check for sites you own or are authorized to test — **not** a guarantee of passing every site's anti-bot checks, not a sandbox, and not a tool for bypassing login, CAPTCHA, access controls, paywalls, risk controls or rate limits. IP/proxy egress, account behavior and network/TLS fingerprints remain your responsibility. See [`docs/MODES.md`](docs/MODES.md) for the full bilingual disclaimer.

Fingerprint protocol probes & online benchmark audit (v1.21) add local CDP `Runtime.enable` leak and WebRTC/proxy-timezone checks to `bk fp check`; `bk fp audit` stays offline unless you explicitly pass `--online` (MCP `online=true`). Online mode visits public test pages for QA on sites you own or are authorized to test, keeps only redacted keyword/failed-row summaries (no full HTML/screenshots/Cookies, IPs masked), never uploads anything, and is **not** a guarantee of passing any site's anti-bot checks or a tool for bypassing login, CAPTCHA, access controls, paywalls, risk controls or rate limits. See [`docs/MODES.md`](docs/MODES.md) for the full bilingual disclaimer.

TextML (v1.29) is an **experimental** local classical-ML text toolkit (TF-IDF linear classifier, fastText adapter with hashed n-gram fallback, text + structured feature fusion, structured-perceptron NER, pure-Python BM25, VW online adapter with hashing-trick fallback). It runs entirely on local CPU with **no LLM calls, no network, no upload**; optional third-party packages are detected but missing packages either fall back to built-in implementations or return `BACKEND_MISSING` when explicitly requested. Models and BM25 indexes may contain training vocabulary or raw text and stay under local `data/textml/`; clear them with `bk textml clear --yes` or `bk data clean --what textml --yes`. Classical models need labeled data and are not a substitute for LLMs on semantic reasoning; see [`docs/TEXTML.md`](docs/TEXTML.md) for the full bilingual disclaimer.

Dataset runtime digest (v1.30) reuses the v1.28 privacy-eliminated local dataset and auto-adds a compact `dataset_digest` (`on/records/bytes/kinds/cmd/errors/network`) to each browser turn. It is generated locally from `records.jsonl` incrementally (no re-reading the whole file per turn), has fixed per-mode byte budgets (eco ≤160B, lite ≤280B, heavy ≤420B) and is delta-only by default; it never contains raw IPs, domains/hosts, URL paths, page text, cookies, selectors or input values. Disable the injected digest with `BK_DATASET_INJECT=0` without affecting local capture or `bk dataset` commands; see [`docs/DATASET.md`](docs/DATASET.md) §3.4.

Humanity scoring (v1.31.1, **experimental**) is an independent local-only module with three result tables that are **always computed on every action from the first event** (provisional warmup until 3 events; never gated on a risk-control challenge): `strict` (worst-case over local surrogate rules for Cloudflare/Akamai/DataDome/reCAPTCHA/hCaptcha/generic WAF), `sources/labels` (original source categories preserved, e.g. `cf_low` with evidence `cf_challenge`; these are **not** vendor-official scores) and `daily` (generic + site-specific baseline from real local operation events). Source scores are always derived from the full `daily` score including site specialization. Normal turns stay silent while scores refresh in the background; only significant drops, new source alerts or newly observed challenge/block signals inject a short `humanity` hint into auto-context. Events store only action/timing/profile/host-or-hash/fixed signal tags, never URL paths/queries, page text, selectors, input values, cookies or raw errors; disable with `BK_HUMANITY=0`, clear with `bk humanity clear --yes`. See [`docs/HUMANITY.md`](docs/HUMANITY.md) for formulas, privacy boundaries and the full experimental disclaimer.

Community route reuse (v1.32.0, **experimental**) shares and imports sanitized `geodesic.route-pack/v1` route packs (`bk route share`, `bk route community search/import/list/remove`; MCP `browser_route` actions), using local-first fallback and deterministic BM25 + char n-gram vector + structured scoring; imported routes avoid duplicate local ids and reject private-network references. See [`docs/ROUTE.md`](docs/ROUTE.md) section 6 for pack schema, privacy checks and benchmark references.

Prompt-injection guard (v1.22) is a local deterministic mitigation layer: web text is explicitly marked untrusted, common injection/exfiltration signals and hidden DOM instructions are scanned, and risky actions can reuse the confirmation brake. It is **not** a model judge, sandbox, or a 100% guarantee, and it does not provide capabilities to bypass login, CAPTCHA, access controls, paywalls, risk controls or rate limits; see the full bilingual disclaimer in [`docs/MODES.md`](docs/MODES.md).

Context efficiency features (v1.23) only optimize local tool receipts, pagination, local result handles under `data/results` and prompt-guard scan caps: they do **not** control or guarantee prompt-cache hits on any model/provider, never upload page content or result files, and local result files may contain page text and should be treated as local sensitive data. See [`docs/CONTEXT.md`](docs/CONTEXT.md) for the cache-friendly integration checklist, context budget guidance and the full bilingual disclaimer.

Portable vault encryption, deterministic E2E and data cleanup (v1.24): non-Windows encryption uses a local key file or passphrase and is local-at-rest protection only — **not** an HSM, secure-erase tool, or a guarantee against an attacker who can read both the vault and the key file on the same machine. `bk data status/clean` is read-only by default, requires `--yes` to delete, and never touches `data/privacy_vault.json`, `data/privacy_vault.key`, `data/profiles`, `config/` or `data/plugins/`. The E2E regression fixture runs only on localhost and is a deterministic smoke baseline, not a guarantee of passing any third-party site's anti-bot checks. See [`docs/MODES.md`](docs/MODES.md) §13 for the full bilingual disclaimer.

Lightpanda external fetch backend (v1.19) is **optional, self-installed, not bundled, never auto-downloaded** (upstream **AGPL-3.0**, invoked only as an external process), and **not** an `open` session engine. It runs JS and returns HTML for read-only GET fetches, but has **no rendering/screenshots/coordinate clicks/login state/extensions/fingerprint spoofing** and is **not a sandbox**. See [`docs/LIGHTPANDA.md`](docs/LIGHTPANDA.md) for usage, error codes, AGPL boundary and the full bilingual disclaimer（完整中英免责声明）.

## The map / 命令地图

- **Session / 会话** `open / close / phase / sessions / status / doctor / stop / serve / mcp`
- **Navigate / 导航** `goto / back / forward / reload / tabs`
- **Observe / 观测** `snap / text / shot / eval / netlog / downloads / dialog / cookies / wait-clear / ax`
- **Act / 交互** `click / hover / hold / drag / select / upload / fill / type / press / scroll / wait / inject / ack`
- **Identity & access / 身份与访问** `export-state / import-state / export-cookies / profile / proxy / captcha / fp`
- **Trust & privacy / 信任与隐私** `trust / privacy`
- **Humanity scoring (v1.31, experimental) / 拟人度评分** `humanity` (`status / score / history [--limit N] / on / off / clear --yes`；strict 最严合集 + sources 来源标注 + daily 日常操作分；本地计算，正常静默；`history` 返回本地分数历史与趋势摘要)
- **Local preferences / 本地偏好** `pref` (`status / show / learn / apply / export / reset`)
- **Local data cleanup / 本地数据清理 (v1.24)** `data` (`status / clean [--what ...] [--older-than N] [--dry-run|--yes]`；默认预演，永不触碰隐私库/密钥/profiles/config/plugins)
- **Plugins & marketplace / 插件与市场** `plugin` (`status / list / search / index / info / install / remove / enable / disable / run / new / validate / doctor / hooks / hook / registry`)
- **Ecosystem management & site rules / 统一生态管理与站点规则 (v1.15)** `manage` (`overview / list / show / enable / disable / remove / attach / detach / health / report / disclaimer`) · `eco` (`status / feed / sync / rollback / import / export / feedback / propose / proposals / approve / reject / publish`) · `site` (`list / show / match / enable / disable / remove / validate / install / status / disclaimer`)
- **Modes & tooling / 模式与工具** `mode / engine / fetch / extract / adapt / logs`（`engine` 子命令：`health / matrix / history`）
- **Safety & confirmation / 安全与确认 (v1.16)** `confirm` (`<confirm_id> --yes / --list / --clear`)；动作命令支持 `--risk irreversible` 与 `--confirm-token`
- **Local policy telemetry / 本地策略遥测 (v1.17)** `telemetry` (`status / on / off / report [--days N] / clear --yes`)；默认关闭、纯本地、不联网、不上传仓库
- **Lightpanda external fetch / 外部只读抓取 (v1.19)** `bk fetch <url> --engine lightpanda [--wait-until load|domcontentloaded|networkidle|done] [--wait-ms N] [--obey-robots]`；MCP `browser_fetch`；默认 `--engine http` 保持不变；不打包/不自动下载；`external_engines` 见 `bk engine health`
- **Batch & script workflow / 批量与脚本工作流 (v1.18)** `batch` (`run / validate`) · `script` (`run / validate`；JSON 流程；`.py` 需显式 `--allow-code`，非沙箱，MCP 不暴露)
- **Geodesic Pipeline / 并行流水线** `pipeline` (`run <file> [--workers N] [--dry-run] / validate <file>`) · `crawl <urls> --workers 2..8`（每 worker 独立临时 profile，结果保序，失败默认 continue）；`spec.mode:"route"` 并行探索/复用路线
- **Geodesic Route Memory / 路线记忆（实验性）** `route` (`strategies / evaluate / assign / run / list / show / explain / distill / traces / remove / reset`，支持 `--strategy`/`--seed`/`--dataset`/`--strategies`/`--baseline`/`--bootstrap`/`--unit`/`--variants`)；探索成功自动固化，默认成本感知 UCB 在线选最短路线，另提供 thompson/epsilon_greedy/linucb/greedy 实验性对比策略；决策日志 + 离线/模拟评估 + CI/显著性 + 确定性 A/B 分流；成功轨迹确定性蒸馏；MCP `browser_route`；见 [`docs/ROUTE.md`](docs/ROUTE.md)
- **TextML / 传统机器学习文本工具链（实验性，v1.29）** `textml` (`status / list / clear --yes / tfidf train|predict / fasttext train|predict / tabular train|predict / ner train|tag / bm25 index|search / vw train|predict`)；六项本地 CPU 文本能力：TF-IDF 线性分类、fastText 适配（缺失回退 hashed n-gram）、文本+结构化特征融合、结构化感知机 NER、纯 Python BM25 检索、VW 在线学习适配（缺失回退 hashing-trick）；零第三方依赖可运行，模型/索引默认本地 `data/textml/`，不联网不上传；MCP `browser_textml`；新增实验性 `textml eval`（分类 macro P/R/F1/混淆矩阵/错例，NER 实体 P/R/F1）、`textml vw update`（内置在线模型增量更新不重置）、NER `--test-ratio` holdout 指标；见 [`docs/TEXTML.md`](docs/TEXTML.md)
- **Dataset runtime digest / 全量数据集精简摘要自动注入 (v1.30)** 每回合自动上下文新增 `dataset_digest{on,records,bytes,kinds,cmd,errors,network}`；增量读取本地 `records.jsonl`，eco/lite/heavy 上限 ≤160/280/420B、错误码 Top1/2/3，delta 模式下不变化不重发；无原始 IP/域名/URL/正文/Cookie/选择器/输入值；`BK_DATASET_INJECT=0` 可关闭注入；MCP/CLI 无新增工具；见 [`docs/DATASET.md`](docs/DATASET.md)
- **Unified downloader / 统一下载器 (v1.8)** `bk download [auto|video|info|gallery|xhs|stream|record|watch|file|sniff|probe]`

`target` accepts `e12` (ref), `f0:#btn` (inside iframe), `#login` (CSS), `text=登录`, `role=button[name="登录"]`, `xpath=//button`, `placeholder=用户名`.  
`target` 支持快照 ref、iframe 前缀、CSS、文本、role、XPath 与 placeholder。

Full command reference / 完整命令：[`docs/reference.md`](docs/reference.md) · Requirements / 需求：[`docs/REQUIREMENTS.md`](docs/REQUIREMENTS.md) · Troubleshooting / 排错：[`docs/resilience-playbook.md`](docs/resilience-playbook.md) · Proxy sources / 代理源：[`docs/proxy-sources.md`](docs/proxy-sources.md).

## MCP

```jsonc
// Claude Desktop / any MCP client
{
  "mcpServers": {
    "browserkit": {
      "command": "browserkit-mcp",
      // v1.24 recommended slim start (15 core tools; default full = 65 tools)
      "env": { "BK_MCP_TOOLS": "core" }
    }
  }
}
```
(or `bk mcp`). Keep the tool set fixed for the whole session so the prompt prefix stays stable; use `BK_MCP_TOOLS=full` only when you need the long tail of tools.

## CAPTCHA providers / 验证码辅助服务（可选）

browserkit never ships credentials. Optional CAPTCHA assistance adapters look for sibling tool directories (`../chaojiying`, `../yescaptcha`) and can be pointed elsewhere with env vars. Use them only for sites and accounts you are authorized to test, and in line with the target site's terms.  
browserkit 不内置任何凭据；验证码辅助服务为可选适配器，仅用于自有或已授权测试的站点/账号，并遵守目标站条款。

```bash
export BK_YESCAPTCHA_PY=/path/to/yescaptcha/.venv/bin/python
export BK_CHAOJIYING_PY=/path/to/chaojiying/.venv/bin/python
```

See [`docs/SKILL.md`](docs/SKILL.md) § captcha for the detect → fill → fallback flow（检测 → 填充 → 回退流程）.

## Environment variables / 环境变量

| Var / 变量 | Default / 默认 | Meaning / 说明 |
|---|---|---|
| `BK_IDLE_TTL` | `1800` | idle seconds before the daemon reclaims a session / 会话空闲回收秒数（daemon 内置默认也为 1800，0=关闭） |
| `BK_MAX_SESSIONS` | `16` | max open sessions; `0` = unlimited / 全局已打开会话上限（`SESSION_LIMIT`） |
| `BK_MEM_WARN_PCT` / `BK_MEM_REJECT_PCT` / `BK_MEM_EVICT_PCT` | `70` / `85` / `90` | memory pressure warn/reject/evict thresholds (%) / 内存压力告警、拒绝新开、LRU 淘汰阈值 |
| `BK_CLOSE_TIMEOUT` / `BK_CLOSE_GRACE` | `8` / `0.5` | close timeout and post-close process-exit grace seconds / 关闭超时与关闭后进程退出宽限 |
| `BK_WORKER_CHROMIUM_MB` / `BK_WORKER_CAMOUFOX_MB` / `BK_MEM_RESERVE_MB` | `350` / `550` / `1024` | per-worker memory budget and system reserve for pipeline worker trimming / pipeline worker 内存预算与系统预留 |
| `BK_MODE` | `heavy` (portable default `lite`) | runtime mode override: `eco` / `lite` / `heavy` / 运行模式覆盖 |
| `BK_TRUST` / `BK_TRUST_HIDE` | off / all 7 categories | temporary trust-mode override (debug only) / 临时信任模式覆盖（仅调试） |
| `BK_VAULT_PATH` | `data/privacy_vault.json` | local privacy vault file (git-ignored; DPAPI on Windows, scrypt-hmac on other platforms) / 本地隐私库路径 |
| `BK_VAULT_PASSPHRASE` | unset | explicit passphrase for portable scrypt-hmac vault (never written to disk; takes precedence over DPAPI/key file) / 跨平台隐私库口令（不落盘，设置后优先于 DPAPI/密钥文件） |
| `BK_VAULT_KEY_FILE` | `data/privacy_vault.key` | random 32-byte hex key file for non-Windows/keyfile vault mode (0600; never commit) / 跨平台隐私库密钥文件（权限 0600，勿提交） |
| `BK_PREF_PATH` | `data/preferences.json` | local preference profile output (git-ignored, local only) / 本地偏好画像文件 |
| `BK_PLUGIN_DIR` | `data/plugins` | installed/local plugin directory / 本地插件安装目录 |
| `BK_PLUGIN_CONFIG` | `config/plugins.json` | plugin config (disabled list, registries, hooks_auto) / 插件配置 |
| `BK_TOOLKIT_ROOT` | auto-detected | agent gjb toolkit root containing `registry.json` / 现有生态根目录 |
| `BK_ECO_HOME` | `data/ecosystem` | unified ecosystem state root (site rules, feedback, proposals, backups, feed cache, reports) / 生态状态根目录 |
| `BK_SITE_RULES_DIR` | `<BK_ECO_HOME>/site_rules` | local site rules directory / 本地站点规则目录 |
| `BK_BUILTIN_SITE_RULES` | `<repo>/site_rules` | builtin starter site pack directory / 内置起步站点规则目录 |
| `BK_JOURNAL_DIR` | `<data>/logs` | local full logs consumed by `bk eco feedback collect` / 本地全量日志目录 |
| `BK_HEALTH_DIR` | `data/health` | fingerprint trend history (`fingerprints.jsonl`; summary only, no URLs/titles/signals) / 指纹趋势历史目录（仅摘要） |
| `BK_CONFIRM_FILE` | `data/confirmations.json` | pending confirmations and one-time confirm tokens / 待确认项与一次性确认 token |
| `BK_CONFIRM_TTL` | `120` | confirmation/token TTL in seconds / 确认与 token 有效期（秒） |
| `BK_YESCAPTCHA_PY` | `../yescaptcha/.venv/.../python` | python entry of the YesCaptcha adapter / YesCaptcha 适配器入口 |
| `BK_MCP_TOOLS` | `full` (65 tools) | MCP startup tool set; recommended `core` (15 core tools; fixed at startup) / MCP 启动时工具集（推荐 `core`，启动时固定） |
| `BK_TEXTML_DIR` | `data/textml` | experimental TextML model/index root (local-only; `bk textml clear --yes`) / 实验性 TextML 模型与索引目录 |
| `BK_DATASET_INJECT` | `1` (on) | auto-inject compact `dataset_digest` per browser turn; `0` disables only the injected digest (local capture unaffected) / 每回合精简摘要注入开关 |
| `BK_CHAOJIYING_PY` | `../chaojiying/.venv/.../python` | python entry of the Chaojiying adapter / 超级鹰适配器入口 |

## Project layout / 项目结构

```
browserkit/      core package / 核心包: cli, daemon, session, engines, fingerprint, engine_health, safety, captcha, downloader, privacy_vault (v1.24 cross-platform vault_crypto), data_clean (v1.24), url_guard (v1.25), preferences, plugins, journal, modes, axtree, adaptive, agent/
browserkit/ecosystem/  unified ecosystem layer (v1.15): common, sites, feedback, manager, cli — site rules + feedback loop + management facade
plugins/         builtin plugin examples / 内置插件示例 (action-audit hook)
marketplace/     curated community index, schema, submission guide / 社区市场索引与投稿规范
site_rules/      builtin declarative site adaptation pack, schema, README, CONTRIBUTING / 内置声明式站点规则包与投稿规范
proxyd/          bundled proxy-pool daemon / 代理池服务 (sticky rotation, :8766)
docs/            SKILL.md, REQUIREMENTS.md, RELEASE.md, ECOSYSTEM.md, ARCHITECTURE.md, HEALTH_SAFETY.md, PLUGINS.md, MODES.md, INJECTION.md, ROUTE.md, reference.md, resilience-playbook.md, media/
tests/           unit/ offline tests / 离线单测; smoke_test.py, agent_protocol_regression.py (browser needed / 需浏览器)
tools/           bootstrap_fpgen.py, fix_fpgen_model.py
scripts/         bk.cmd / bk.ps1 / bk.sh launchers, build_lite.py, release.py (v1.20), smoke_bundle.py (v1.20), install.sh
```

## Security & acceptable use / 安全与合规使用

browserkit is built for **sites you own or are authorized to automate** — your own accounts, QA, accessibility and privacy testing, and permitted data collection. Do not use it to circumvent access controls, abuse accounts, bypass payment requirements, or violate a site's terms. Optional CAPTCHA assistance and network features are used only when configured. See [`SECURITY.md`](SECURITY.md) and [`THIRD_PARTY_NOTICES.md`](THIRD_PARTY_NOTICES.md).

browserkit 仅用于**自有或有权自动化的站点**：自有账号、QA、可访问性与隐私测试，以及合规数据采集；不得用于规避访问控制、滥用账号、规避付费要求或违反站点条款。可选验证码与网络能力需显式配置后使用。v1.15 站点适配规则为纯声明式元数据（等待选择器/流程提示/节奏上限/只读探测），不包含也不提供绕过登录、验证码、访问控制、付费墙、风控或限流的能力；v1.16 引擎健康度与确认刹车是本地协议护栏，不是沙箱或反渗透系统，完整免责声明见 [`docs/ECOSYSTEM.md`](docs/ECOSYSTEM.md) 与 [`docs/HEALTH_SAFETY.md`](docs/HEALTH_SAFETY.md)。

## Contributing / 贡献

PRs welcome — bug fixes, cross-platform fixes, docs, new provider adapters, and site packs (community feeds per [`site_rules/CONTRIBUTING.md`](site_rules/CONTRIBUTING.md)). Open an issue first for anything big. See [`CONTRIBUTING.md`](CONTRIBUTING.md).  
欢迎 PR：缺陷修复、跨平台适配、文档、新的服务适配器与站点包（独立仓库）；较大改动请先开 Issue。

## Star & share / 支持项目

如果 browserkit 帮你或你的 Agent 节省了时间，欢迎点一个 **Star**，也欢迎把真实使用场景和问题发到 Issues；这会直接帮助项目持续迭代。  
If browserkit saves time for you or your agent, please **Star** the repo and share real-world use cases or issues — it directly supports ongoing development.

## License / 许可

Apache-2.0. See [`LICENSE`](LICENSE) and [`NOTICE`](NOTICE).