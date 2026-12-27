# AGENTS.md — Geodesic 项目门面与一次拆封 · First-Contact Playbook

> **给第一次进入本仓库的 Agent：先完整读完本文件，再改任何代码。**
>
> 本文件是 Geodesic 的**唯一首次入口 + 项目门面**：它同时是能力展示、阅读路线、项目全景、工具拆封流程和开发验收护栏。
> 目标不是“看完一个 README”，而是让你在第一次接触时就把整个项目**拆封并真正用起来**：
> 看见它的全部实力、知道它由什么组成、怎么打开、遇到任务去哪里、如何用最短路径打出完整效果。

- 对外品牌：**Geodesic**（原 browserkit）
- Python 包名：`browserkit-agent`，源码包：`browserkit`
- CLI：`bk`（Windows 绿色包/包装脚本为 `bk.cmd`）
- MCP 启动器：`browserkit-mcp`
- 版本：以 `pyproject.toml` / `bk --version` 为准（当前 1.28.0）
- 仓库：`https://github.com/er6290650-pixel/geodesic-browser`

> **命名事实（不要擅自改）**：当前阶段只调整品牌与文档/首页为 Geodesic；代码包名、Python 包名、CLI 名 `bk`、MCP 工具名与版本号保持兼容，不要因为“改名”而破坏已有命令和调用方。

---

## 0. 60 秒定位

**Geodesic 是面向 AI Agent 的受管浏览器自动化工具包。**
核心一句话：

> **像人一样操作，像机器一样执行 —— 让每一次浏览器自动化都走最短路径。**

**实力速览：**

- **一套执行内核，四种接入方式**：本地常驻 daemon 统一承载 CLI `bk`、MCP `browserkit-mcp`（63 个工具 / `core` 精简 15 个）、本地 REST 与 `/v1` Agent Protocol。
- **双引擎真实浏览器环境**：Chromium（Patchright）+ Camoufox（Firefox），每个 profile 独立登录态、Cookie、locale、timezone、UA、视口、代理与指纹基线。
- **40+ 项能力矩阵**：观测、交互、登录态、代理、验证码、指纹、下载、批量、并行流水线、路线学习、本地采集、隐私库、注入防护、确认刹车、插件/扩展/用户脚本、声明式站点规则、生态闭环、上下文效率、诊断与发布工具链。
- **最短路径四件套**：`batch`（多步一次执行）→ `script`（声明式变量/条件/循环）→ `crawl`（批量抓取）→ `pipeline`（最高 8 路隔离 worker 并行）；重复任务再由 `route` 固化成磁盘路线，直接复用、不占模型上下文。
- **在线路线学习**：默认成本感知 UCB，另有 Thompson / ε-Greedy / LinUCB / Greedy 对比策略；配套决策日志、DM/IPS/SNIPS/DR 离线评估、95% CI 与显著性检验、确定性 A/B 分流、成功轨迹自动蒸馏。
- **本地优先的数据与隐私工程**：v1.28 隐私消除式全量本地数据集（网络探针 / 站点技术细节 / 命令轮廓）、隐私引用库、提示词注入防护、一次性确认 token、本地遥测与本地数据清理。
- **开箱即用的生态与交付**：插件市场、Chrome/Edge 扩展、用户脚本、声明式站点规则包、反馈→提案→审核→发布闭环、离线 HTML 管理报告、绿色包构建与发布编排。

**First principles / 初心：**

1. **拟人的外壳，真实的环境**：真实浏览器、真实 profile、真实登录态；Chromium（Patchright）与 Camoufox（Firefox）双引擎；独立 Cookie / localStorage / locale / timezone / UA / 视口 / 代理。
2. **机器的内核，稳定的执行力**：本地常驻 daemon 管理会话；CLI / MCP / 本地 REST / `/v1` Agent Protocol 共用同一套能力；返回结构化 JSON 回执。
3. **永远走最短路径**：`open → snap → act(ref)` 只做有目标的观测；`batch` / `script` / `crawl` / `pipeline` 压缩往返；`route` 把真实成功交互炼成磁盘上的参数化路线，不把经验塞进模型上下文。
4. **不绕路，也不假装成功**：失效 ref 返回 `STALE_HANDLE`，错误页返回 `PAGE_LOAD_ERROR`；每个回执带 `ok / code / next_action / hint / phase_state` 等“指南针”。
5. **强鲁棒、可复现、可审计、默认本地优先**：确认刹车、提示词注入防护、隐私引用库、本地日志/偏好/遥测/数据采集；默认不上传。
6. **为自动化与规模化而生**：隔离多 profile、批量/脚本、并行流水线、统一下载器、声明式站点规则、插件与生态闭环。

**三条底线：**

- 只用于**自有或已获授权**的站点、账号、QA、无障碍/隐私测试与合规数据采集；不提供绕过登录、验证码、访问控制、付费墙、风控或限流的能力。
- 不泄露密钥/隐私；本地数据默认不自动上传。
- 修改代码前先读文档与模块；以测试和可复现证据验收，不靠猜。

---

## 1. 强制拆封流程（按顺序读，不要跳步）

> 规则：**先读本文件全文 → 再按下面顺序拆封 → 再改代码**。
> 如果上下文预算有限，至少完整读完 **A 组（第 0–4 步）**，再按任务查 B 组；不要假装读过没读的文档。

### A. 首次必读（第一次接触仓库）

| 顺序 | 读什么 | 读完必须知道 |
|---|---|---|
| 0 | **`AGENTS.md`（本文件，全文）** | 唯一入口、初心、红线、阅读路线、验收命令 |
| 1 | `README.md`：`初心`、`Quick start`、`First 10 minutes`、`The map / 命令地图`、`MCP`、`Project layout`、`Security` | 怎么装、怎么开、主循环是什么、命令地图在哪里 |
| 2 | `docs/FEATURES.md`（全表） | 40+ 项能力矩阵与演进版图：快速掌握项目已经具备的全部能力 |
| 3 | `docs/ARCHITECTURE.md` 第 1–4 节 | 分层、模块地图、依赖方向、关键数据流、扩展规则 |
| 4 | `docs/SKILL.md` 顶部 `浏览器全景地图`（全部命令一览 + “我想……该用哪条？”意图速查 + CLI 语法约定 + 指南针字段） | 不迷路的命令地图与常见意图速查 |
| 5 | `docs/ROUTE.md` 与 `docs/DATASET.md`（至少读开头的目标、设计与命令速查） | 两个前沿模块：在线路线学习与 v1.28 本地隐私数据采集 |
| 6 | `SECURITY.md`、`CONTRIBUTING.md` | 合规使用与贡献设计规则 |

### B. 任务触达时再读（不要一次吞完，按任务查）

- `docs/reference.md`：完整 CLI / MCP / REST `/v1` / 配置 / 数据位置 / 排错。
- `docs/MODES.md`：运行模式 `eco / lite / heavy`、引擎矩阵、指纹、隐私库、guard 与数据说明。
- `docs/BATCH.md`：`batch` / `script` / `crawl` 批量与声明式工作流。
- `docs/PLUGINS.md`：插件、Chrome/Edge 扩展、用户脚本、marketplace、hooks。
- `docs/ECOSYSTEM.md`：统一生态管理 `manage`、声明式站点规则 `site`、反馈/提案/审核/发布/feed `eco`。
- `docs/DSH.md`：DeepSeek Harness 适配（`adapters/dsh-browserkit`、`adapters/dsh-host`）。
- `docs/HEALTH_SAFETY.md`：引擎健康、指纹趋势、不可逆动作确认刹车。
- `docs/CONTEXT.md`：上下文效率、delta 自动上下文、分页、本地大结果句柄、MCP 精简工具集。
- `docs/INJECTION.md`：提示词注入威胁模型与防护设计。
- `docs/TELEMETRY.md`：本地策略遥测（默认关闭、纯本地、不上传）。
- `docs/LIGHTPANDA.md`：外部可选只读抓取后端与 AGPL 说明。
- `docs/RELEASE.md`：发布编排、绿色包构建与冒烟。
- `docs/REQUIREMENTS.md`、`docs/resilience-playbook.md`、`docs/proxy-sources.md`：需求来源、韧性排错、代理源。

### C. 拆封后的自检问题（答得出来才算读懂）

1. 主循环是什么？页面变了为什么必须重新 `snap`？
2. CLI、MCP、REST 三个入口共同落在哪里？谁是单一执行面？
3. 双引擎分别是什么？哪些代码属于 `engines.py` 的职责，不能让调用方分支？
4. `route` 默认策略是什么？5 种策略、离线评估与 A/B 分流分别怎么用？
5. `dataset` 默认开还是关？写到哪里？是否自动上传？
6. `telemetry` 默认状态、采集字段与开关是什么？
7. 修改 `browserkit/*.py` 后为什么需要重启 daemon？怎么停？
8. 离线单测命令、编译检查命令、带浏览器的回归脚本、绿色包构建/冒烟分别是什么？

---

## 2. 项目全景 / The whole project at a glance

### 2.1 分层架构（依赖只能向下）

```text
入口层 Entry
  cli.py (bk ...)      mcp_server.py (MCP stdio)      daemon.py (本地 HTTP + /v1)
        │                      │                                │
编排层 Orchestration
  session.py (浏览器会话、导航、上下文、动作管线)
  ecosystem/cli.py + ecosystem/manager.py (生态统一门面)
        │                      │                                │
领域层 Domain
  plugins.py            ecosystem/ (sites, feedback, manager)   journal / preferences / telemetry
  batch.py / pipeline.py / route.py / route_eval.py / dataset.py / ...
        │
基础层 Foundation
  engines.py (Camoufox/Patchright)  axtree.py  adaptive.py  captcha.py
  fingerprint.py  fp_audit.py  engine_health.py  downloader.py  humanize.py
  safety.py  prompt_guard.py  privacy_vault.py  vault_crypto.py  modes.py  config.py  ...
```

**依赖方向：Entry → Orchestration → Domain → Foundation。低层绝不反向 import 高层。**
新增能力尽量复用现有引擎与统一存储；不要造第二套并行的存储/执行引擎。

### 2.2 核心能力域

| 能力域 | 你能用它做什么 | 主要入口/命令 | 深读 |
|---|---|---|---|
| **会话与观测** | 打开/复用/关闭隔离 profile；`snap` 拿可交互 refs + 文本 + iframe；`text` 分页取正文；`shot`、`ax`、`eval`、`netlog`、`dialog`、`cookies` | `open / close / snap / text / shot / ax / eval / netlog / dialog / cookies / tabs / wait` | `README.md`、`docs/SKILL.md`、`docs/reference.md` |
| **交互动作** | 点击/悬停/长按/拖拽/选择/上传/快填/逐字输入/按键/滚动/等待；支持 ref、iframe 前缀、CSS、文本、role、XPath、placeholder | `click / hover / hold / drag / select / upload / fill / type / press / scroll / wait` | `docs/SKILL.md`、`docs/reference.md` |
| **最短路径批处理** | 一次调用执行多步动作；JSON 声明式流程 `vars/${var}/when/if/repeat/foreach`；本地 Python 仅 CLI 显式 `--allow-code`；单进程批量抓取 | `batch run/validate`、`script run/validate`、`crawl` | `docs/BATCH.md` |
| **并行流水线** | 最多 8 个隔离临时 profile worker 并行；结果保序、独立超时、失败回收；`spec.mode:"route"` 可并行探索/复用路线 | `pipeline validate/run`、`crawl --workers` | `docs/BATCH.md`、`docs/ROUTE.md` |
| **路线记忆 / 在线选路** | 成功路线固化到磁盘、不占上下文；默认成本感知 UCB；另有 thompson / epsilon_greedy / linucb / greedy 多策略对比；决策日志、离线评估、A/B 分流、轨迹蒸馏 | `route strategies/evaluate/assign/run/list/show/explain/distill/traces/remove/reset`；MCP `browser_route` | `docs/ROUTE.md` |
| **本地数据采集（v1.28）** | 默认本地、捕获前确定性隐私消除：网络探针、站点技术细节、命令/CLI 轮廓；支持清洗/导出/显式上传 | `dataset status/on/off/probe/clean/export/upload/list/clear`；MCP `browser_dataset` | `docs/DATASET.md` |
| **身份、代理、指纹、验证码** | 多 profile 登录态隔离；Cookie/localStorage 导出导入；代理池与轮换；指纹一致性检查/审计；验证码辅助适配器 | `profile`、`proxy`、`export-state/import-state`、`fp`、`captcha`、`wait-clear` | `docs/MODES.md`、`docs/HEALTH_SAFETY.md`、`docs/reference.md` |
| **安全、隐私、审计** | 提示词注入本地确定性防护（不可信内容包裹/扫描/taint）；隐私引用库（LLM 只看引用，运行时注入真值）；不可逆动作确认刹车；本地日志、偏好、遥测、数据清理 | `guard`、`privacy`、`trust`、`confirm`、`logs`、`pref`、`telemetry`、`data`、`journal` | `docs/INJECTION.md`、`docs/MODES.md`、`docs/TELEMETRY.md` |
| **插件与生态** | 插件（script/hook/adapter/builtin）、Chrome/Edge 扩展、用户脚本 `.user.js`、插件市场、远程 registry；声明式站点规则；反馈→提案→审核→发布→feed 同步/回滚 | `plugin`、`manage`、`site`、`eco` | `docs/PLUGINS.md`、`docs/ECOSYSTEM.md` |
| **上下文效率** | 自动上下文 delta/full/off；正文分页；大结果落本机 `data/results/res-*.json` 返回 `result_id`；MCP `BK_MCP_TOOLS=core` 固定 15 个核心工具 | `context status/mode`、`result get/list`、`snap --text-offset`、`--brief/--fields/--est-tokens` | `docs/CONTEXT.md`、`docs/reference.md` |
| **诊断与输出契约** | 统一 `ok/code/next_action/hint/retryable/diagnostics`；失败诊断包保存本机；`bk spec --json` 机器可读能力目录；`bk doctor` 环境自检 | `doctor`、`spec`、`status`、`sessions`、`logs` | `docs/ARCHITECTURE.md`、`docs/reference.md` |
| **引擎健康 / 运行模式 / 发布** | `eco/lite/heavy` 三档模式；引擎健康/指纹趋势；绿色包构建与冒烟；发布编排（默认 dry-run，不读 token） | `mode`、`engine health/matrix/history`、`scripts/build_lite.py`、`scripts/smoke_bundle.py`、`scripts/release.py` | `docs/MODES.md`、`docs/HEALTH_SAFETY.md`、`docs/RELEASE.md` |
| **DSH 适配层** | `adapters/dsh-browserkit`：TS Cordis 插件，注册 `bk_open / bk_snap / bk_close` 三个工具，逐个调用 daemon；`adapters/dsh-host`：无界面 DSH 兼容宿主，直接加载热门 DSH 插件工具 | `pnpm`/Node 适配器 | `docs/DSH.md` |

### 2.3 仓库地图

```text
browserkit/            核心 Python 包
  cli.py               argparse 命令注册 + 分发（唯一 CLI 入口）
  mcp_server.py        MCP JSON-RPC stdio 服务、工具 schema、call_tool
  mcp_launcher.py      MCP 启动器
  daemon.py            本地常驻 HTTP daemon、会话生命周期、/batch、/v1
  session.py           浏览器会话抽象：导航/观测/动作/上下文/下载/网络/站点规则挂点
  engines.py           双引擎启动与差异隔离（Camoufox / Patchright Chromium）
  agent/               Agent 协议实现（contract、observe、act、candidates、captcha_auto）
  batch.py             批量与声明式脚本执行引擎（纯 stdlib，步骤执行由注入器回调）
  pipeline.py          并行流水线（隔离 worker、结果保序、内存预算）
  route.py             路线库、匹配、策略选择（UCB 等）、轨迹蒸馏、决策日志
  route_eval.py        离线/模拟评估、DM/IPS/SNIPS/DR、置信区间、A/B 分流
  dataset.py           本地隐私消除数据采集（probe / command / cli）
  journal.py           本地操作日志（JSONL）
  preferences.py       本地非隐私偏好画像
  telemetry.py         本地策略遥测（默认关闭、本地、白名单）
  prompt_guard.py      提示词注入防护（不可信内容包裹、扫描、taint、确认门控）
  privacy_vault.py     隐私引用库；vault_crypto.py 跨平台加密原语
  safety.py            不可逆动作启发式 + 一次性确认 token
  modes.py             运行模式 eco/lite/heavy
  fingerprint.py / fp_audit.py / engine_health.py / hostinfo.py   指纹与环境健康
  downloader.py / captcha.py / adaptive.py / axtree.py / humanize.py  基础能力
  config.py / paths.py / result_store.py / output.py / diagnostics.py / data_clean.py / url_guard.py / ...
  ecosystem/           统一生态层：common / sites / feedback / manager / cli
  *.json               包内配置/数据（package-data）
proxyd/                内置代理池 daemon（sticky rotation，默认 :8766）
plugins/               内置插件示例（action-audit hook）
marketplace/           插件市场 index / schema / 投稿规范
site_rules/            内置声明式站点规则包 / schema / 投稿规范
docs/                  项目手册（见 §1 阅读路线）+ media/
tests/                 unit/ 离线单测；smoke_test.py、agent_protocol_regression.py（需浏览器）；site/ 本地 fixture
adapters/              dsh-browserkit / dsh-host（TypeScript/Node）
scripts/               bk.cmd / bk.ps1 / bk.sh、browserkit-mcp.cmd、build_lite.py、release.py、smoke_bundle.py、install.sh
tools/                 bootstrap_fpgen.py、fix_fpgen_model.py 等工具脚本
config/                本地配置（勿提交运行时私密内容）
data/                  运行时数据目录（gitignored；见 §2.4）
```

### 2.4 本地数据地图（运行时，均为本机数据）

| 路径（默认） | 内容 | 特点 |
|---|---|---|
| `data/profiles/` | 浏览器 profile（Cookie/localStorage/登录态） | 敏感，勿提交/勿上传 |
| `data/logs/`（`BK_JOURNAL_DIR`） | 本地操作 journal | 脱敏后的本地日志 |
| `data/routes/routes.json` | 路线库 | 原子写 + 跨进程锁 |
| `data/routes/decisions.jsonl` | 每次路线复用的脱敏决策日志（含 propensity/reward） | 无 query/var/正文；可用 `BK_ROUTE_DECISION_LOG` 覆盖；>5MB 滚动 |
| `data/dataset/records.jsonl` | v1.28 本地全量数据采集记录 | 默认开启但只写本机、不自动上传；`BK_DATASET=0` 或 `bk dataset off` 关闭 |
| `data/results/res-*.json` | 大结果句柄（可能含页面正文） | 本地敏感数据，不自动上传 |
| `data/screenshots/`、`data/downloads/`、`data/diagnostics/` | 截图/下载/失败诊断 | 本地数据，`bk data clean` 可预演清理 |
| `data/privacy_vault.json` + `data/privacy_vault.key` | 隐私引用库与密钥 | `data clean` 永不触碰；不要提交/打印明文 |
| `data/preferences.json` | 本地偏好画像 | 本地 |
| `data/telemetry/events.jsonl` | 本地策略遥测 | **默认关闭**、显式开启、纯本地、不上传 |
| `data/ecosystem/` | 站点规则、反馈、提案、备份、feed 缓存、报告 | 生态状态 |
| `data/daemon.token` | daemon 本机 API 的 `X-BK-Token` | 本机鉴权，勿泄露 |

> **本地优先的隐私工程**：`dataset` 默认开启但只写本机、无自动上传；`telemetry` 默认关闭、显式开启；`privacy_vault` 让模型只见引用、运行时才注入真值；`prompt_guard` 本地确定性扫描并由确认刹车保护敏感动作。

---

## 3. 工具拆封流程 / Open the tool for real

> 目标是：Agent 第一次拿到 Geodesic 时，不只是读代码，而是按下面顺序把工具**安全地跑通一次**。
> 首次操作前先确认当前目录与 git 状态；不要把个人绝对路径写进仓库文件。

### 3.1 环境与自检

```powershell
# 0) 看清仓库状态
git status -sb
git log --oneline -5

# 1) 版本与能力目录（机器可读，优先于记忆）
bk --version
bk doctor
bk spec --json          # JSON：commands / output_contract / diagnostics_contract / errors / mcp_tools
```

- 源码方式：`python -m venv .venv` → 激活 → `pip install -e ".[dev]"`；绿色包方式可直接用 `bk.cmd`。
- 需要真实浏览器时准备 Chrome/Edge（`lite` 复用系统浏览器）或安装 Camoufox（`python -W ignore -m camoufox fetch`）。
- 修改 `browserkit/*.py` 后：`bk stop`，等几秒再调用 `bk`（会关闭全部会话并重启 daemon）。

### 3.2 唯一主循环（先跑通这 5 步）

```powershell
bk open demo --engine chromium --headless --url https://example.com
bk snap -p demo --max-refs 80 --text-offset 0
bk text -p demo --offset 0 --max-chars 2000
bk click -p demo e2          # ref 来自最近一次 snap；页面变化后必须重新 snap
bk close -p demo
bk data status
```

**脑模型：**

```text
你/Agent ── bk / MCP browser_* / REST /v1 ──▶ daemon 127.0.0.1:8765
                                                └─ profile A 会话（独立浏览器进程/登录态/代理/环境）
                                                └─ profile B 会话 ...
```

### 3.3 各层入口拆封

| 层 | 怎么打开 | 备注 |
|---|---|---|
| CLI | `bk <命令> ...` 或 `python -m browserkit ...`；Windows 包装脚本 `scripts\bk.cmd` | 所有命令输出 JSON，先看 `ok` |
| MCP | `bk mcp` 或 `browserkit-mcp`；配置中推荐 `BK_MCP_TOOLS=core`（15 个核心工具）；默认 `full`（当前 README 口径 63 个，以 `bk spec --json` 为准） | 启动时固定工具集，中途不要切换，保住 prompt cache 前缀稳定 |
| 本地 REST / Agent Protocol | daemon `127.0.0.1:8765`；`X-BK-Token` 来自 `data/daemon.token`；`Host/Origin` 仅本机 | API 已加固：请求体上限 8MB，失败 trace 默认不回传 |
| 批量 / 脚本 | `bk batch validate flow.json` → `bk batch run flow.json -p demo`；`bk script validate/run workflow.json` | 多步一次执行、compact 回执；本地 Python 编排由 CLI 显式 `--allow-code` 开启 |
| 并行流水线 | `bk pipeline validate spec.json` → `bk pipeline run spec.json --workers 4`；`bk crawl URL... --workers N` | 每 worker 独立临时 profile，结果保序、结束回收 |
| 路线学习 | `bk route strategies` → `bk route run --intent ... --url ...`；`bk route evaluate`、`assign`、`distill` | 前沿在线选路：默认成本感知 UCB，5 种策略 + 离线评估 + A/B 分流 |
| 数据采集 | `bk dataset status/probe/clean/export/list` | 默认本机、捕获前隐私消除；`upload` 默认 dry-run 且要求显式 `--yes` |
| 生态管理 | `bk manage overview`、`bk site list`、`bk eco status` | 声明式站点规则、无绕过能力；反馈/提案本地闭环 |
| 插件/扩展/用户脚本 | `bk plugin status/list/search/info/install/run/...` | 扩展与用户脚本在 chromium profile 会话内加载；hooks 默认关闭 |
| 诊断与日志 | `bk doctor`、`bk status`、`bk sessions`、`bk logs tail/stats`、`bk data status/clean --dry-run` | 不要直接打印或上传本地敏感数据 |

### 3.4 返回体“指南针”与红线

- `ok`：`true` 成功；`false` 看 `error` / `code`。
- `code` / `next_action` / `hint`：优先按返回体下一步走，不要自己猜。
- `captcha_alert`：发现验证码时按回执 `next_cmd`/策略处理（通常不要手动硬解）。
- `challenge` / `challenge_cleared`：访问挑战页；先等 `wait-clear` 或按提示；不绕过访问控制。
- `phase_state`：`close` 被拒时说明页面仍在挑战/提交/跳转/下载中；等稳定或显式 `--force`。
- `ref` 会过期：导航/DOM 大改后旧 `eN` 立即 `STALE_HANDLE`，先重新 `snap`。
- 不可逆动作：看到 `CONFIRMATION_REQUIRED` 时**不要自动批准**；按流程 `bk confirm <id> --yes` 换一次性 token，再带 token 重试。
- 高风险页面/tainted 状态：prompt guard 可能对敏感动作加确认刹车；按回执走，不绕过。
- 隐私值：永远不要把明文密钥/密码/Cookie 写进提示词或日志；需要隐藏时走 `privacy` 引用 token 或 `privacy_vault`。

---

## 4. 开发工作流 / How to change this repo safely

### 4.1 设计规则（来自项目契约，必须保持）

1. **One command = one action = one JSON object.** 不要把多步魔法塞进原语；重复流程组合到 `batch/script/pipeline/route`。
2. **Every reply carries a compass.** 新命令必须返回 `ok`；失败带 `code`；有明显下一步时带 `next_action` / `hint`。
3. **Constraints belong in the response, not in docs only.** 让 Agent 必须知道的事写进 `hint/next_action/captcha_alert`。
4. **No secrets in repo.** 密钥不进代码/仓库；profile、vault、运行时数据放 `data/`（gitignored）。
5. **No site-specific workaround recipes in repo.** 站点适配走声明式 `site_rules` / `marketplace` 规范；不做绕过逻辑。
6. **单一引擎与单一事实来源**：插件/扩展/用户脚本归 `plugins.py`；站点规则归 `ecosystem/sites.py`；`ecosystem/manager.py` 只是门面；不要复制第二套存储。
7. **依赖单向**：Entry → Orchestration → Domain → Foundation；低层不反向 import 高层。
8. **前沿能力透明可控**：路线学习回执带 `experimental` 标注便于调用方识别与灰度；默认策略稳定走 `ucb`，新策略可对比、可评估、可回滚。
9. **安全默认，显式放行**：确认刹车保护不可逆动作；敏感数据走隐私引用；数据上传与本地代码执行都需要显式开关。

### 4.2 修改前 → 修改中 → 修改后

**修改前：**

- `git status -sb`、`git log --oneline -5`，确认当前分支/未提交内容。
- 按 §2.2 的能力域定位：读对应 docs → 找入口模块 → 找现有测试。
- 如果涉及公共接口/命令/回执字段：先核对 `bk spec --json`、`docs/reference.md` 与相关测试，避免破坏兼容性。

**修改中：**

- 尽量小步、单一主题；保持对外契约稳定；保留用户已有改动，不要覆盖无关文件。
- 新增行为要补离线单测（`tests/unit/`）；涉及浏览器交互考虑 `tests/agent_protocol_regression.py` 或 `tests/smoke_test.py`。
- 文档同步：能力/命令/使用说明变了，更新对应 `docs/*.md`（并检查 `docs/FEATURES.md` 的能力矩阵）。
- 不提交 `data/`、profile、vault、`release.local.json`、构建产物等运行时/个人文件。

**修改后验收（最低必跑）：**

```powershell
pytest -q tests/unit
python -m compileall -q browserkit proxyd
git diff --check
git status -sb
```

**涉及浏览器会话/动作/验证码时再跑（需本机浏览器）：**

```powershell
python tests/smoke_test.py
python tests/agent_protocol_regression.py
```

**涉及打包/发布时：**

```powershell
python scripts/build_lite.py --out dist/browserkit-lite-1.28.0.zip
python scripts/smoke_bundle.py --bundle dist/browserkit-lite-1.28.0.zip
python scripts/release.py --dry-run
# 真正发布前先读 docs/RELEASE.md；不要未经用户明确要求执行 push/发布
```

**涉及 DSH 适配器时：**

```powershell
# 在 adapters/dsh-browserkit 或 adapters/dsh-host 内按 package.json 的脚本运行
# 注意：node_modules 被忽略，不提交；第三方插件默认不自动发现，按需启用
```

### 4.3 当任务触达时的“路由表”

| 用户/Agent 想做 | 先读 | 主要代码 | 主要命令/入口 |
|---|---|---|---|
| 新浏览器命令/改动作/改快照 | `docs/SKILL.md`、`docs/reference.md`、`docs/ARCHITECTURE.md` §4 | `cli.py`、`daemon.py`、`session.py`、`agent/*` | `bk <cmd>`、`/v1/*` |
| 批量/脚本/抓取提速 | `docs/BATCH.md` | `batch.py`、`pipeline.py`、`script.py` | `bk batch/script/crawl/pipeline` |
| 路线学习/上下文 bandit/评估 | `docs/ROUTE.md` | `route.py`、`route_eval.py`、`pipeline.py` | `bk route ...`、MCP `browser_route` |
| 本地数据集/隐私探针 | `docs/DATASET.md`、`docs/MODES.md` | `dataset.py`、`data_clean.py`、`journal.py` | `bk dataset ...` |
| 注入防护/确认刹车/安全 | `docs/INJECTION.md`、`docs/HEALTH_SAFETY.md`、`docs/MODES.md` | `prompt_guard.py`、`safety.py` | `bk guard ...`、`bk confirm ...` |
| 隐私库/信任模式 | `docs/MODES.md` | `privacy_vault.py`、`vault_crypto.py`、`privacy.py` | `bk privacy ...`、`bk trust ...` |
| 插件/市场/扩展/用户脚本 | `docs/PLUGINS.md`、`docs/ECOSYSTEM.md` | `plugins.py`、`ecosystem/*` | `bk plugin ...`、`bk manage ...` |
| 站点适配规则/生态反馈 | `docs/ECOSYSTEM.md` | `ecosystem/sites.py`、`feedback.py`、`manager.py` | `bk site/eco/manage ...` |
| 引擎/模式/指纹/引擎健康 | `docs/MODES.md`、`docs/HEALTH_SAFETY.md` | `engines.py`、`modes.py`、`fingerprint.py`、`fp_audit.py`、`engine_health.py` | `bk mode/engine/fp ...` |
| 上下文/大结果/输出契约 | `docs/CONTEXT.md`、`docs/reference.md` | `session.py`、`result_store.py`、`output.py`、`diagnostics.py` | `bk context/result`、`--brief/--fields` |
| 本地遥测/偏好/日志 | `docs/TELEMETRY.md`、`docs/MEMORY.md`（如存在） | `telemetry.py`、`preferences.py`、`journal.py` | `bk telemetry/pref/logs` |
| DSH 适配/宿主 | `docs/DSH.md` | `adapters/dsh-browserkit`、`adapters/dsh-host` | Node/pnpm 脚本 |
| 绿色包/发布/CI | `docs/RELEASE.md` | `scripts/build_lite.py`、`scripts/release.py`、`scripts/smoke_bundle.py` | `python scripts/...` |

---

## 5. 实力高光 / 为什么 Geodesic 值得作为主力工具

### 5.1 八个“第一次就会惊叹”的能力

1. **一条命令看全项目能力**
   `bk spec --json` 直接输出机器可读能力目录：全部命令、选项、错误码、输出契约、诊断契约与 MCP 工具。Agent 不需要靠猜，也不需要把整本手册塞进上下文。

2. **双引擎 + 隔离 profile，一台机器像多台真实设备**
   Chromium（Patchright）与 Camoufox（Firefox）双引擎；每个 profile 独立登录态、Cookie/localStorage、locale、timezone、UA、视口与代理出口；支持多账号、长会话、登录态导入导出。

3. **`open → snap → act → snap` 极简主循环**
   `snap` 返回可交互 `refs`（`e1…eN`）+ 正文 + iframe + captcha/challenge 提示；`click/fill/type/...` 直接消费 ref；每个回执自带 `ok / code / next_action / hint / phase_state`，Agent 可以按“指南针”自动纠正。

4. **把多步和批量压进一次调用**
   `batch` 一次执行多步既有动作；`script` 用纯 JSON 表达变量、条件、循环、重试与捕获；`crawl` 一次抓一批 URL；`pipeline` 最高 8 个隔离 worker 并行且结果保序。每一层都复用隐私脱敏、确认刹车、journal 与站点规则。

5. **路线记忆：把“做过一次”变成“下次更短”**
   成功的 batch/script 轨迹可自动蒸馏为参数化路线并落盘到 `data/routes/routes.json`，不占模型上下文；下次同 intent + URL 直接选路复用。默认成本感知 UCB 自动在“成功 + 更短”上探索和利用；配套 5 种策略、脱敏决策日志、DM/IPS/SNIPS/DR 离线评估、95% CI、配对显著性、确定性 A/B 分流。详见 `docs/ROUTE.md`。

6. **隐私工程与数据能力**
   - v1.28 `dataset`：默认本地、捕获前隐私消除，记录 DNS/TCP/TLS/TTFB/带宽/站点技术细节与命令轮廓；支持清洗、分享安全导出与显式上传。
   - `privacy_vault`：模型只看 `<bk:type:fmt:h=hash>` 引用，真值运行时注入。
   - `prompt_guard`：不可信网页内容 nonce 包裹 + 注入/外泄信号扫描 + tainted 动作门控。
   - `confirm`：不可逆动作一次性确认 token，绑定参数摘要、过期与重放拒绝。
   - `telemetry` / `preferences` / `data clean`：本地优先、默认可控。

7. **完整生态闭环**
   插件（script/hook/adapter/builtin）、Chrome/Edge 扩展、Tampermonkey/Greasemonkey 用户脚本、插件市场与远程 registry；`manage` 统一管理；`site` 声明式站点规则；`eco` 把本地反馈变成提案、审核、发布、feed 同步与回滚，还能导出离线 HTML 管理报告。

8. **工程化与可交付性**
   机器可读能力目录、统一输出契约、失败诊断包、`--brief/--fields/--est-tokens` 上下文整形、大结果本机句柄、delta 自动上下文、MCP `core` 精简工具集、离线单测 + 本地 E2E + 绿色包构建与冒烟 + CI 三任务。GitHub 直接可交付。

### 5.2 三分钟展示路径（Agent 首次演示脚本）

```powershell
# 1) 看身份与能力目录
bk --version
bk spec --json

# 2) 跑通主循环
bk open demo --engine chromium --headless --url https://example.com
bk snap -p demo --max-refs 80
bk text -p demo --max-chars 2000
bk close -p demo

# 3) 看前沿能力与生态
bk route strategies
bk dataset status
bk manage overview
```

### 5.3 适用场景

- 给 AI Agent 加上**真实、隔离、可审计的浏览器执行层**（CLI / MCP / REST 任选）。
- **重复任务提速**：从手工脚本到 `batch/script`，再沉淀成 `route` 路线库。
- **多账号 / 多环境 QA**：隔离 profile、代理、指纹、Cookie/登录态导入导出。
- **合规批量抓取与信息提取**：`crawl` / `pipeline` + `extract` / `text` / `netlog` / `eval`。
- **插件与站点适配**：声明式站点规则包、插件/扩展/用户脚本统一管理、反馈闭环。
- **本地隐私敏感自动化**：隐私引用库、注入防护、确认刹车、本地数据集与可清理数据目录。

### 5.4 对外一句话文案

> **Geodesic：给 AI Agent 的受管浏览器执行层。双引擎、真实登录态、结构化指南针回执、批量/并行/路线学习，一次接入 CLI、MCP 和 REST；像人一样操作，像机器一样执行，永远走最短路径。**

---

## 6. 一页速查卡

```text
核心主循环:   open <profile> --url URL → snap → act(ref) → snap → close
唯一关键原则: 一步一命令；回执看 ok/code/next_action/hint；页面变必重 snap
源码入口:     browserkit/cli.py → daemon.py → session.py → agent/*
能力目录:     bk spec --json（真实命令/选项/错误码/MCP 工具）
手册全景:     docs/SKILL.md 顶部「浏览器全景地图」
架构地图:     docs/ARCHITECTURE.md §1-4
路线学习:     docs/ROUTE.md（前沿在线选路，默认 UCB；evaluate/assign/distill）
本地采集:     docs/DATASET.md（捕获前隐私消除、本地优先；dataset off 关闭）
安全/隐私:    prompt_guard + confirmation brake + privacy_vault + local-first
离线验收:     pytest -q tests/unit && python -m compileall -q browserkit proxyd
```

**拆封完成标志：** 你已经看见 Geodesic 的全部实力，知道如何打开它、如何按任务找到对应文档与模块、如何在改动后证明没有破坏它。
现在开始，让每一次浏览器自动化都走最短路径。