# Local Policy Telemetry / 本地策略遥测（v1.17）

> **Default OFF · Local-only · No network · No upload / 默认关闭 · 纯本地 · 不联网 · 不上传**
> 策略遥测只用于**你自己**根据本机数据优化个人自动化流程；不会上传到 browserkit 仓库、GitHub、任何服务器或第三方，模块内没有网络客户端代码路径。

## 1. Positioning & guarantees / 定位与保证

| Guarantee / 保证 | Behavior / 行为 |
|---|---|
| Opt-in, default off / 默认关闭、显式开启 | 只有运行 `bk telemetry on`（MCP `browser_telemetry action=on`）或设置 `BK_TELEMETRY=1` 后，守护进程才追加遥测事件；未开启时 `observe_action()` 立即返回、不创建遥测文件 |
| Strictly local / 纯本地 | 数据只写入本机 `data/telemetry/`（`BK_TELEMETRY_DIR` 可覆盖）；`browserkit/telemetry.py` 只导入标准库本地模块，不导入 `urllib`/`requests`/`httpx`/`socket`/`http` 等网络库（有离线单测约束） |
| No repository upload / 不上传仓库 | 没有遥测上报端点、没有自动提交/上传/同步到 GitHub 或任何 feed 的路径；`status()/report()` 固定返回 `local_only=true, network=false, upload=false, repo_upload=false` |
| Self-tuning only / 仅用于自我优化 | 报告用于帮助你发现自己的失败码、高步数流程、可能失效的站点规则与指纹趋势；不用于对他人画像、监控、预测或自动化决策 |
| Read-only fallback / 无采集也可复盘 | 未开启遥测时，`bk telemetry report` 仍可按需**只读**降维本地 journal（不写遥测文件）；开启后使用紧凑事件文件，避免重复保存原始回执 |
| User control / 用户自主 | `bk telemetry off` 停止采集；`bk telemetry clear --yes` 清理本地事件；是否开启、保留、手动导出与分享完全由你决定 |
| Protocol guardrail, not sandbox / 协议护栏非沙箱 | 遥测不提供反渗透、加密存储、访问控制或对抗恶意本机用户的能力；反渗透/高级泄露防护仍为占位 |

## 2. Quick start / 快速开始

```bash
bk telemetry status            # 默认：显示开关、隐私契约、本地文件与计数（不写盘）
bk telemetry on                # 显式开启：只追加本地紧凑非隐私事件
bk telemetry report            # 最近 14 天报告；可加 --days 7 / --days 30
bk telemetry off               # 关闭采集（保留已有本地遥测文件）
bk telemetry clear --yes       # 清理本地遥测事件（缺 --yes 返回 CONFIRM_REQUIRED）
```

MCP：`browser_telemetry{action: "status" | "on" | "off" | "report" | "clear", days?, yes?}`。

环境变量覆盖（便于临时开关/隔离测试）：

- `BK_TELEMETRY=1|0|on|off`：优先于本地 `config.json`；
- `BK_TELEMETRY_DIR=<dir>`：覆盖遥测目录（默认 `data/telemetry/`）；
- `BK_HEALTH_DIR` / `BK_JOURNAL_DIR`：指纹历史与 journal 目录仍由各自既有环境变量控制。

## 3. Data model / 数据模型

### 3.1 Files / 文件

| Path / 路径 | Content / 内容 |
|---|---|
| `data/telemetry/config.json` | `v`、`enabled`、`updated_at`，以及恒定的 `local_only=true / network=false / upload=false / repo_upload=false`；损坏或非法值回退为默认关闭 |
| `data/telemetry/events.jsonl` | 开启后追加的紧凑白名单事件（JSONL）；>8MB 时原子裁剪保留最近 5000 行；单行损坏读取时跳过 |

`data/telemetry/` 属于本地运行时数据（git-ignored）；不会写入仓库源码目录。

### 3.2 Event whitelist / 事件白名单字段

`ts`, `time`, `kind`（`action|open|close`）, `action`, `ok`, `code`, `duration_ms`, `receipt_bytes`, `step`,
`run`（`run_id` 的 12 位摘要，不存原始 `run_id`/profile 名）, `engine`, `mode`, `host`（仅小写主机名，去 `www.`、端口、路径、查询串）,
`rule_id`, `rule_applied`, `blocked`, `confirmed_irreversible`, `challenge`, `has_next_action`。

**Never stored / 绝不保存**：URL 路径 / 查询串 / fragment、页面标题、正文/HTML、选择器、输入值/表单值、Cookie/localStorage、
凭据/令牌/密码、备注、原始错误信息、文件名/下载路径、profile 名称、原始 `run_id`、完整回执内容。
`receipt_bytes` 只记录回执 JSON 的字节数，作为上下文体积/成本代理，**不是精确 token 计数**。

## 4. Report & insights / 报告与可执行洞察

`bk telemetry report [--days N]` 返回 JSON（默认最近 14 天，范围 1–3650）：

- `totals`：动作数、成功/失败、成功率、`blocked`、`challenges`、`confirmed_irreversible`、`opens`；
- `efficiency`：`runs`、平均/最大每 run 步数、平均/P95 耗时、平均/最大/总 `receipt_bytes`（成本代理说明）；
- `by_action` / `by_engine` / `failure_codes`：按动作、引擎、错误码聚合；
- `by_host` / `by_rule`：只按主机名与站点规则 id 聚合失败率、平均耗时与失败码（不含路径/查询）；
- `stale_candidates`：站点规则失效候选——阈值：同一 `(host, rule_id)` 至少 2 次动作、至少 2 次失败、失败率 ≥30%；建议命令 `bk site show <id>` / `bk site validate <id>` / `bk eco propose --site <host>`；
- `fingerprint_health`：读本地指纹摘要历史（`engine_health.summarize(None)`：samples/trend/avg/delta/latest 摘要，不含 signals/URL/标题）；趋势 `declining` 或最新分 <60 时建议 `bk engine health --check` / `bk engine matrix`；
- `recommendations` / `insights`：失败复盘、高步数（平均 ≥15 步且至少 2 个 run）与指纹建议；所有建议都是本地启发式，不自动改配置、不自动联网。

### 4.1 Data sources / 数据源选择

1. 若 `events.jsonl` 存在有效事件：`source="telemetry_events"`，使用窗口内紧凑事件；
2. 否则：`source="journal_fallback"`，按需**只读**加载窗口内 daemon journal 并降维为同一事件形状（不创建遥测文件、不写新数据）；该回退依赖 journal 中已保留的摘要字段，若旧日志被裁剪则不保证有 `rule_id`；
3. 指纹摘要始终来自本地 `engine_health` 历史；全程不读页面正文/信号，不调用网络。

## 5. CLI / MCP / daemon integration

- **CLI**：`bk telemetry status|on|off|report [--days N]|clear --yes`（`bk` 为 `bk.cmd` 的既有别名）；`telemetry` 命令本身不写入 CLI 日志；
- **MCP**：`browser_telemetry`（见上）；
- **daemon**：在 `open`、普通动作（`/action`）与 `/v1/*` 包装结束写 journal 后调用 `telemetry.observe_action()`；遥测关闭时零写盘、立即返回；任何遥测异常都被捕获，不影响主流程回执；
- **不记录**：`note` 备注文本、`confirm_token`、URL 细节、页面内容、输入值等。

## 6. Limitations / 限制

- 不是精确 token 计量：`receipt_bytes` 只是回执序列化字节数；不同模型 tokenizer 与上下文裁剪不同，不能冒充真实 token 账单；
- 不是站点规则自动修复器：只给候选与验证/提案命令，规则变更仍需你审核（`bk eco approve`）；
- 不保证指纹/引擎/规则建议准确或适用于所有站点；引擎切换始终显式、不会静默发生；
- 不是加密保险箱：遥测文件为本机普通文件，依赖你的操作系统账户与磁盘权限；敏感机器请自行限制目录权限或保持关闭；
- 不提供网络上传功能；如需分享给社区，请自行导出并先人工审查内容（仓库不接收自动遥测）；
- 反渗透/高级泄露防护策略仍为占位，不在本功能范围内；不得用本功能规避登录、验证码、访问控制、付费墙、风控或限流。

## 7. Verification / 验收

`tests/unit/test_telemetry.py`（12 项离线单测）覆盖：默认关闭、显式开关与环境变量覆盖、损坏配置安全回退、事件白名单与敏感字段丢弃、URL 仅主机名、
`run` 摘要、窗口过滤与坏行跳过、报告效率/失败码/站点规则失效候选、指纹下降建议、journal 只读回退不泄露原文、`clear` 必须 `--yes`、CLI 输出、模块无网络导入约束。v1.18 批量/脚本模式下，daemon 在批量外层额外写一条白名单汇总事件（`action=batch_run|script_run`、`compact`、`steps` 计数，不含原始 spec/参数/URL/变量值）；批量内每一步仍按既有规则单独写入遥测。

## 8. Disclaimer / 免责声明

**中文**：策略遥测默认关闭，只有你在本机显式开启后才记录紧凑的非隐私统计；它只在本机运行和保存，不联网、不上传、不向任何仓库或第三方回传数据，也没有任何自动共享路径。报告仅用于帮助你根据自己的本地数据优化个人自动化流程、排查站点规则与引擎健康度，不构成对任何第三方的画像、监控、预测或自动化决策，也不保证规则/指纹/回执建议一定准确或适用于所有站点。遥测事件不保存 URL 路径/查询串、页面标题、正文、选择器、输入值、Cookie、凭据、备注、文件名或错误原文；你可以随时关闭或清理本地遥测文件。请遵守目标站点条款与适用法律，仅在你拥有或获授权的环境使用 browserkit；不得用本功能规避登录、验证码、访问控制、付费墙、风控或限流机制。是否开启、使用、保留或手动导出完全由你自主决定并自行承担相应责任。

**English**: Policy telemetry is OFF by default and only records compact, non-sensitive counters on your machine after you explicitly enable it. It runs and stays strictly local: no network calls, no upload, no repository or third-party reporting, and no automatic sharing path. Reports exist only to help you tune your own automation workflow and diagnose site-rule and engine health from your own local data; they are not profiling, monitoring, predictive, or automated decisions about others, and suggestions about rules, fingerprints, or receipts are heuristic and not guaranteed to be accurate or suitable for every site. Telemetry events never store URL paths/queries, page titles, page text, selectors, input values, cookies, credentials, notes, filenames, or raw error messages. You may disable or clear local telemetry at any time. Follow target-site terms and applicable law, and use browserkit only on sites and accounts you own or are authorized to automate. Do not use this feature to bypass login, CAPTCHA, access controls, paywalls, risk controls, or rate limits. Enabling, using, retaining, or manually exporting data is entirely your choice and responsibility.