# browserkit Requirements & Status / 需求总览与实现状态

> Consolidated from the 2026-12-21 → 2026-12-25 design and implementation rounds. Current version / 当前版本：**v1.15.0**.  
> 本文把「已实现 Done」「预留占位 Placeholder」「暂不做/后续 Planned」分开，避免需求散落在聊天记录里。
>
> **Reading guide / 阅读说明**：section titles and status labels are bilingual; row text keeps Chinese as the primary language with English technical terms inline（标题/状态双语，条目中文为主、关键术语保留英文）.

## 1. Positioning & Scope / 产品定位与边界

- **Goal / 目标**：给 AI Agent 用的受管浏览器自动化工具包（managed browser automation toolkit），让陌生 Agent 只读 SKILL 也能驱动真实浏览器完成登录、填表、点击、授权数据采集、下载与排错。
- **Core shape / 核心形态**：一次命令一个动作、一次一个 JSON；返回体自带「指南针 compass」`ok / code / next_action / hint / captcha_alert / phase_state`。
- **Interfaces / 接口**：CLI（`bk` / `bk.cmd`）、MCP（stdio）、本地 REST（`127.0.0.1:8765`）、`/v1` Agent Protocol、`proxyd`（`127.0.0.1:8766`）。
- **Compliance boundary / 合规边界**：仅用于自有账号、授权站点、QA/隐私测试与合规数据采集；不用于规避访问控制、滥用账号、规避付费要求或违反目标站条款。v1.15 站点适配规则为纯声明式元数据（等待选择器/流程提示/节奏上限/只读探测），禁止 script/eval/inject/command 等可执行字段，不提供也不得用于绕过登录、验证码、访问控制、付费墙、反滥用/风控或限流；远程同步需显式 `--yes` 且默认禁用。
- **Privacy boundary / 隐私边界**：v1.11 只解决「LLM 不看到明文」；高级泄露防护（origin 绑定/TTL/一次性引用等）只保留占位钩子，后续单独测试后再实现。v1.12 本地偏好画像只读取白名单非隐私信号（action/ts/duration_ms/ok/engine/runtime_mode/download_mode/format/hour），不联网、无遥测、不保存 URL/标题/正文/参数/选择器/输入值/cookie/凭据/文件名。

## 2. Functional Requirements & Status / 功能需求与实现状态

Legend / 图例：✅ Done 已实现并测试 ｜ 🟡 Placeholder / optional 占位/可选 ｜ ⏳ Planned / not integrated 后续或未接入

### 2.1 Session, Navigation & Observation / 会话、导航与观测

| ID | Requirement / 需求 | Evidence / 现状 | Status / 状态 |
|---|---|---|---|
| R-01 | 后台常驻守护进程、多 profile 会话、空闲回收（默认 1800s） | `daemon.py`、`session.py`；`BK_IDLE_TTL` 可调 | ✅ Done |
| R-02 | 打开/关闭/阶段探测/标签页/前进后退刷新 | `open/close/phase/tabs/back/forward/reload` | ✅ Done |
| R-03 | 阶段保护：挑战/提交/跳转/下载中拒绝静默关闭 | `SESSION_PENDING` + `phase_state`，`--force` 才强关 | ✅ Done |
| R-04 | 环境变更保护：引擎/代理/模式等关键变更暂停会话 | `HALTED_ENV_CHANGED`，`bk ack` 解除，避免误动作 | ✅ Done |
| R-05 | 快照：可交互 `refs` + 正文 + `frames` + 验证码/挑战提示 | `snap`；ref 支持 `eN`、iframe `fN:`、CSS/text/role/xpath/placeholder | ✅ Done |
| R-06 | 无障碍树（Accessibility Tree, AX）：给 Agent 语义骨架省 token | `bk ax` / `bk snap --ax`；Chromium CDP `Accessibility.getFullAXTree`，其他引擎 DOM/ARIA 回退 | ✅ Done |
| R-07 | 每回合自动注入上下文，不用 Agent 额外调用 | v1.10：`page_state/trust/blockers/media_sniff.place/net_digest/errors_digest/downloads_digest/auto_meta` | ✅ Done |
| R-08 | 注入预算：eco/lite/heavy 逐级裁剪，不注入完整 DOM/原始 netlog/Cookie | `eco` ≤1KB / `lite` ≤2.5KB / `heavy` ≤6KB | ✅ Done |
| R-09 | 会话时钟与环境变更事件流 | `session_clock`、`changes`、`window.__bkClock` | ✅ Done |
| R-10 | 页面错误捕获（console.error / 未捕获异常） | Chromium CDP `Runtime.consoleAPICalled`/`Runtime.exceptionThrown`；`errors_digest` 只报新增 | ✅ Done |

### 2.2 Interaction & Adaptive Relocation / 交互与自适应定位

| ID | Requirement / 需求 | Evidence / 现状 | Status / 状态 |
|---|---|---|---|
| R-11 | 常规交互动作 | `click/hover/hold/drag/drag_to/select/upload/fill/type/press/scroll/wait` | ✅ Done |
| R-12 | 自然交互节拍：逐字输入、平滑轨迹、长按与微抖动 | Camoufox `humanize`、贝塞尔鼠标轨迹、逐字输入、jitter、跨 iframe | ✅ Done |
| R-13 | 暂存注入 `inject stage` | 暂存 cookie/localStorage/init_script，值可用 `env:变量名`，下一动作原子应用并回执 `applied` | ✅ Done |
| R-14 | Scrapling 自适应定位 | `adapt save/relocate`；旧选择器 0 命中时按特征重定位，回执带 `adaptive` | ✅ Done |
| R-15 | 自适应评分门控，低置信不误点 | 唯一候选 + `score≥45%` + `margin≥10`，否则 `ADAPTIVE_LOW_CONFIDENCE`；`adaptive_autosave`；支持 `xpath=` | ✅ Done |
| R-16 | 页面结构化提取 | `bk extract`（CSS/XPath/文本/正则/相似元素） | ✅ Done |
| R-17 | 不启动浏览器的 HTTP 获取（browserless fetch） | `bk fetch`（Scrapling `Fetcher` / `curl_cffi` 兼容模式，可一步 `--extract-*`）；缺失时明确 `PROVIDER_MISSING` | ✅ / 🟡 绿色包未内嵌可选依赖 |

### 2.3 Downloads & Resource Sniffing / 下载与资源嗅探

| ID | Requirement / 需求 | Evidence / 现状 | Status / 状态 |
|---|---|---|---|
| R-18 | 统一包装 agent gjb 下载引擎 | `bk download` / `bk dl` / MCP `browser_download`；yt-dlp/BBDown/lux/gallery-dl/xhs-downloader/N_m3u8DL-RE/streamlink/DouyinLiveRecorder/aria2 | ✅ Done |
| R-19 | 按 URL 自动路由与双后端 | `auto/video/info/gallery/xhs/stream/record/watch/file`；优先 tbx，回退 native；记录 `attempts` | ✅ Done |
| R-20 | 登录态复用默认关闭 | 仅显式 `--use-cookies` 才导出已打开会话 cookies；`--no-cookies` 强制关闭；显式 `--cookies/--cookie` 优先 | ✅ Done |
| R-21 | 页面资源自动嗅探与位置标注 | `bk download sniff` 合并 netlog+DOM+performance+兜底；候选带稳定 `id/format/label/origin/source_label/mode/rank` | ✅ Done |
| R-22 | 候选直下与 Referer | `--candidate <id>` / `--pick N`；回执 `picked`、`media_origin` | ✅ Done |
| R-23 | 每回合 `media_sniff` 注入 | 视频/音频/流/图片/文件计数 + `top[].place{area,selector,playing,duration,size,visible}`，iframe 按模式合并 | ✅ Done |
| R-24 | 本地/产物格式探测 | `bk download probe`：libmagic → puremagic → ffprobe → 后缀兜底；下载产物自动补真实格式 | ✅ Done |
| R-25 | 下载产物与预演 | 默认 `data/downloads/tool/<时间戳>/`；`artifacts(path/bytes/kind/sha256/format...)`；`caps/doctor/--dry-run` | ✅ Done |

### 2.4 Browser Environments, Proxies & CAPTCHA / 浏览器环境、代理与验证码

| ID | Requirement / 需求 | Evidence / 现状 | Status / 状态 |
|---|---|---|---|
| R-26 | 每账号独立的受管浏览器环境（profile isolation） | profile 配置 + 持久化目录；Chromium locale 写入浏览器自身，主世界/Worker/HTTP 头一致 | ✅ Done |
| R-27 | 无头 Chromium 环境一致性 | 自动构造标准 Chrome UA（不含 `HeadlessChrome`）；时区与代理出口对齐 | ✅ Done |
| R-28 | 环境一致性自检（Environment consistency check） | `bk fp check -p <profile>`（MCP `browser_fingerprint`）：webdriver/UA/platform/locale/时区/Client Hints/屏幕/WebGL/canvas → score | ✅ Done |
| R-29 | 代理池独立服务与批量导入/验活/轮换 | `proxyd`；`proxy list/add/import/remove/enable/disable/test/rotate/mode/pull` | ✅ Done |
| R-30 | IP 回退默认关闭，避免账号出口跨国跳变 | `DISABLE_IP_FALLBACK=True`；`fallback=dallas` 落盘归一为 `off` | ✅ Done |
| R-31 | 验证码检测与可选验证码辅助服务 | `captcha_alert`；图片码可走配置的辅助服务（超级鹰免费优先 → YesCaptcha 回退）并回填；token 类给 `next_cmd`；Cloudflare 挑战页用 `wait-clear` | ✅ Done |
| R-32 | 失败自解释与可恢复建议 | 统一 `next_action/hint/retryable`；阶段/死会话/超时/验证码等错误码 | ✅ Done |

### 2.5 Runtime Modes, Portable Bundle & Journal / 运行模式、绿色包与日志

| ID | Requirement / 需求 | Evidence / 现状 | Status / 状态 |
|---|---|---|---|
| R-33 | 三档运行模式 | `eco` 边缘节能 / `lite` 绿色复用本机 Chrome/Edge / `heavy` 满配；`bk mode show/set`，`BK_MODE` 优先 | ✅ Done |
| R-34 | 模式切换保护 | 旧会话 `open` 返回 `MODE_CHANGED`，继续动作触发 `HALTED_ENV_CHANGED`，需 close 重开 | ✅ Done |
| R-35 | 绿色免安装静态包 | `scripts/build_lite.py`：内嵌 Python 3.12.9 + patchright/requests/puremagic/libmagic，不含浏览器内核；约 50MB | ✅ Done |
| R-36 | 全量操作日志本地 JSONL | `data/logs/journal`（daemon）与 `data/logs/cli`（CLI）；按天轮转、可配保留天数、脱敏、单条截断 | ✅ Done |
| R-37 | 日志复盘工具 | `bk logs` tail / stats / export（md/jsonl/json）/ note / path / clear | ✅ Done |

### 2.6 Trust Mode & Privacy Vault (v1.10 / v1.11) / 信任模式与隐私引用库

| ID | Requirement / 需求 | Evidence / 现状 | Status / 状态 |
|---|---|---|---|
| R-38 | 信任模式默认关闭，不信任时隐藏 7 类隐私 | `secrets/cookies/credentials/personal/payment/form/url`；`bk trust show/on --hide/off/set`；MCP `browser_trust` | ✅ Done |
| R-39 | 自定义隐藏类别与环境变量覆盖 | `--hide a,b`；`BK_TRUST` / `BK_TRUST_HIDE` 仅本次进程覆盖 | ✅ Done |
| R-40 | 回执/日志/自动注入统一脱敏 | 所有 CLI/MCP/REST 回执过 `privacy.apply_action_result`；不信任时 `export-state/export-cookies` 返回 `TRUST_REQUIRED` 且不落盘；journal 永久脱敏 | ✅ Done |
| R-41 | `eval` 访问 cookie/storage 的防护 | `result` 整体 `***`，且同回执其余字段（blockers/page_state 等）继续脱敏 | ✅ Done |
| R-42 | 隐私引用格式与加盐哈希 | `<bk:{type}:{fmt}:h={hash}>`；`h=sha256(salt+"\0"+type+"\0"+value)[:12]`；同 type+value 稳定 | ✅ Done |
| R-43 | 本地隐私库与 Windows 加密 | `data/privacy_vault.json`（`BK_VAULT_PATH` 可覆盖）；Windows DPAPI 加密；不提供 `get/reveal` | ✅ Done |
| R-44 | 隐私录入与引用列表 | `bk privacy add --type T --value-env VAR\|--value-file F\|--value-stdin [--fmt F] [--label L]`；`list/status/remove/clear --yes` | ✅ Done |
| R-45 | 运行时注入替换明文 | `fill/type/cookies set/fetch url+headers+params+data+json_body/download cookie_str+headers/staged cookie+storage/privacy inject`；未知引用 `UNKNOWN_REF` | ✅ Done |
| R-46 | MCP 隐私工具 | `browser_privacy`（list/status/add/remove/clear/inject）；结果跳过二次脱敏防止 token 被替换 | ✅ Done |
| R-47 | 高级泄露防护占位（Advanced leak-prevention hooks） | `antileak_snapshot()` 返回 `enabled=false`；hooks：origin_binding/ttl/max_uses/one_time/session_key_rotation/fpe_synthetic；`_antileak_allow()` 为 no-op | 🟡 Placeholder 后续测试 |

### 2.7 Interfaces, Docs & Delivery / 接口、文档与交付

| ID | Requirement / 需求 | Evidence / 现状 | Status / 状态 |
|---|---|---|---|
| R-48 | CLI / MCP / REST / Agent Protocol 四入口 | CLI `bk`；MCP `browser_*`/`profile_*`/`proxy_*`/`browser_privacy`；REST `/action`；`/v1/observe\|candidates\|act\|state` | ✅ Done |
| R-49 | SKILL 顶部全景地图与意图速查，陌生 Agent 不迷路 | `docs/SKILL.md`；真身 `skills/browserkit/SKILL.md`；`references/reference.md` | ✅ Done |
| R-50 | 文档与版本同步 | README、MODES、SKILL、reference、SECURITY、留言板；真身/release/绿色包重建 | ✅ Done |
| R-51 | 离线单测与 E2E 验证 | 全量单测 58 passed；v1.10 E2E 56/56、v1.11 E2E 23/23；日志明文扫描 0 泄漏 | ✅ Done |
| R-52 | GitHub repository & push | 公开仓库 `er6290650-pixel/browserkit`；`main` 跟踪 `origin/main` | ✅ Done |
| R-53 | 本地非隐私偏好画像（Local non-private preference profile） | `browserkit/preferences.py`：Mozilla Places frecency 思路（`0.5 ** (age_days / half_life_days)`，默认 half-life 14d/window 30d）；只读 `data/logs/journal` + `data/logs/cli` 白名单字段；产出 `data/preferences.json`（`BK_PREF_PATH`）含 preferences/signals/suggestions/privacy/disclaimer；CLI `bk pref status\|show\|learn\|apply\|export\|reset`（`apply` 默认 dry-run，`--yes` 才写运行模式）；MCP `browser_preferences`；纯标准库、无网络/遥测；单测 6 项（共 58 passed） | ✅ Done |
| R-55 | 第三方浏览器生态适配（Third-party browser ecosystem bridges） | `browserkit/plugins.py`：`type=extension`（Chromium Manifest V2/V3）与 `type=userscript`；`inspect/install/list/attach/detach`；`extension install` 支持解包目录/zip/crx/生态 id/本机 `chrome:<extid>`，默认禁用；`profile.extensions` 在 chromium 引擎通过 `--load-extension`/`--disable-extensions-except` 仅会话内加载；`profile.userscripts` 通过 `context.add_init_script` + `@match/@exclude/@run-at` 守卫注入（GM_addStyle/GM_log/GM_info/unsafeWindow 兼容层，@require 不自动联网）；`bk plugin ecosystem` 矩阵；CLI `plugin extension/userscript/ecosystem`；MCP `browser_plugin` 新 action；marketplace 增至 30 条；单测 5 项（全量 71 passed） | ✅ Done |
| R-54 | 插件生态 + 本地优先插件市场（Plugin ecosystem & marketplace） | `browserkit/plugins.py`：插件清单 `plugin.json`（type=script/hook/adapter/module，permissions，entry=python/exec/module，hooks）；自动适配 agent gjb `registry.json` 中 active CLI 工具为 adapter（60+ 现有生态工具/脚本，不复制代码）；`marketplace/index.json` 25 条精选社区索引 + `schema.json` + `CONTRIBUTING.md`；远程 registry JSON `registry add/update`（只拉元数据）；本地目录/zip/URL 安装（远程需 `--yes`、zip 路径穿越校验、50MB 限制、sha256 校验、默认禁用）；`bk plugin status/list/search/index/info/install/remove/enable/disable/run/new/validate/doctor/hooks/hook/registry`；MCP `browser_plugin`；daemon `after_action/on_open/on_close` hooks（默认关闭，只传安全元数据，超时 3s 不影响动作）；内置 `plugins/action-audit` 示例；`docs/PLUGINS.md`；单测 8 项（全量 66 passed） | ✅ Done |

| R-56 | 统一生态管理系统（Unified ecosystem management） | `browserkit/ecosystem/manager.py` + `cli.py` + MCP `browser_manage`：统一管理 plugin（含 script/hook/adapter/builtin）、extension、userscript、site-rule；`bk manage overview/list/show/enable/disable/remove/attach/detach/health/report/disclaimer`；风险标签仅提示非沙箱；`health` score=100-15*errors-5*warnings 检查插件 doctor/本地规则/profile 挂接/feed 未同步；`report` 生成无脚本无外链无网络单文件 HTML 仪表盘；复用 `plugins.py` 引擎不建第二存储 | ✅ Done |
| R-57 | 声明式站点适配规则 + 本地反馈优化闭环（Declarative site adaptation loop） | `browserkit/ecosystem/{common,sites,feedback}.py` + `site_rules/`：严格 schema 校验与递归禁止可执行字段；域名特异性+优先级匹配（`url_patterns` 仅匹配 URL path(+query)，通配符 `*` 不自动应用）；运行时 `apply_after_nav` 有界等待+只读 probes（eco/lite/heavy 上限）+ 自动上下文 `site_rule`；内置 starter pack 5 条 + `schema.json`；本地 journal 仅按主机名增量聚合（不含路径/查询/正文/凭据）；`bk eco propose/edit/approve/reject/publish` 提案审核；`bk eco feed add/sync --yes/rollback --yes/import/export`（远程先确认后联网、sha256 校验、同步前备份、新规则默认禁用、更新保留启用状态、回滚删除新增规则）；`bk site` 与 MCP `browser_ecosystem`；完整中英免责声明（canonical 在 `common.py`） | ✅ Done |
| R-58 | 相似生态架构收敛与反屎山（Architecture convergence & anti-spaghetti） | 新增 `browserkit/ecosystem/` 作为统一生态层（common/sites/feedback/manager/cli）；`plugins.py` 保留为唯一插件/扩展/用户脚本引擎并作为稳定契约复用；`session.py` 仅两个薄挂点；`docs/ARCHITECTURE.md` 记录分层/依赖方向/数据流/扩展准则；`docs/ECOSYSTEM.md`、`site_rules/README.md`、`CONTRIBUTING.md` 全双语；`pyproject.toml` 加入 `browserkit.ecosystem`，`build_lite.py` 打包 `site_rules/` | ✅ Done |
| R-59 | 引擎健康度与指纹趋势（Engine health & fingerprint trends, v1.16） | 新增 `browserkit/engine_health.py`：`inventory`（camoufox/patchright/Chrome/Edge 可用性，不联网不下载）、`matrix`（模式×引擎矩阵，`no-hard-pin` 不伪造版本范围）、`record_report`/`load_history`/`summarize`（`data/health/fingerprints.jsonl`，仅摘要 key，不含 URL/标题/正文/signals/Cookie/凭据）、`health`/`brief`（`healthy/degraded/unsupported/unknown` + `suggested_engine/suggested_mode/switch_with` + `recommendation`）。`bk engine health\|matrix\|history`、`bk fp check` 默认记录（`--no-record`）、MCP `browser_engine` / `browser_fingerprint record`；daemon `/action` 只读 `engine_health/engine_matrix/engine_history`，`open` 健康告警不阻塞；**绝不在会话中途静默切引擎** | ✅ Done |
| R-60 | 不可逆动作确认刹车（Irreversible-action confirmation brake, v1.16） | 新增 `browserkit/safety.py`：显式 `risk=irreversible` / `irreversible=true` + 保守关键词启发式（目标文本/aria-label/title/value/type/name；英文词边界；press 仅 Enter/Return 焦点；eval 查 `.submit(` 等）；`request_confirmation` 复用 pending（`data/confirmations.json`，TTL 默认 120s，`BK_CONFIRM_TTL`）、`approve_confirmation` 必须 `--yes`/`yes=true` 才发一次性 `ct-` token、`verify_confirmation` 绑定 `(profile, action, payload_digest)` 并消费，过期/参数不匹配/重放返回 `CONFIRM_INVALID`；daemon 在环境刹车/执行前拦截并返回 `CONFIRMATION_REQUIRED`（动作不执行），成功后回执带 `confirmed_irreversible=true`；CLI `--risk/--confirm-token`、`bk confirm <id> --yes\|--list\|--clear`，CLI 日志脱敏 token；MCP `browser_confirm` 与动作工具 `risk/confirm_token`；信任模式不绕过；协议护栏非沙箱/非反渗透 | ✅ Done |
| R-61 | 本地策略遥测（Local policy telemetry, v1.17.0） | 新增 `browserkit/telemetry.py`：默认关闭（opt-in）、纯本地、无网络/无上传/不向仓库回传（只导入标准库本地模块，无网络库导入）；`BK_TELEMETRY` 环境变量优先于 `data/telemetry/config.json`（`BK_TELEMETRY_DIR` 可覆盖；损坏配置安全回退关闭）；`events.jsonl` 只追加白名单非隐私事件（动作/耗时/成败/失败码/回执字节代理/`run` 12位摘要/引擎/模式/仅主机名/规则 id/布尔标记），绝不保存 URL 路径/查询、标题、正文、选择器、输入值、Cookie、凭据、备注、错误原文、profile 名或完整回执；>8MB 原子裁剪保留 5000 行；`report(days)` 汇总 totals/efficiency/by_action/by_engine/failure_codes/by_host/by_rule/stale_candidates（≥2 动作、≥2 失败、失败率 ≥30%）/fingerprint_health/recommendations；关闭时可按需只读 journal 降维回退但不写遥测文件；`bk telemetry status\|on\|off\|report [--days N]\|clear --yes`（缺 `--yes` 返回 `CONFIRM_REQUIRED`）、MCP `browser_telemetry`；daemon 在 open/action/v1 写 journal 后接入（`note` 与 `confirm_token` 不记录）；CLI `telemetry` 命令不写 CLI 日志；完整双语免责声明 `docs/TELEMETRY.md` | ✅ Done |
| R-62 | 批量模式 + 声明式脚本工作流 + 显式 opt-in 本地 Python（Batch & script workflow, v1.18.0） | 新增 `browserkit/batch.py`（纯标准库、无 `eval`/无网络导入）：`validate_spec`/`plan_spec`/`run`/`run_raw`/`compact_receipt`/`resolve_templates`/`eval_condition`/`http_timeout`；`mode=batch` 固定步骤序列，`mode=script` 支持 `vars`/`${var}`/`as`/`set`/`when`/`if`/`repeat`/`foreach`；默认 compact 白名单回执 + 聚合结果，`--full` 完整回执；`on_error=stop\|continue`、`max_seconds`（默认 120、上限 600）、`max_steps`（100）、`final_snapshot`、`dry_run`（计划脱敏不含参数/变量值）；上限嵌套 ≤5、循环总迭代 ≤1000、`repeat`/`foreach` ≤50、静态节点 ≤500、变量 ≤100；禁止 `confirm`/`confirm_list`/`batch`/`script` 嵌套，命中 `CONFIRMATION_REQUIRED` 即使 `on_error=continue` 也强制停止并返回 `confirmation`/`next_action`（绝不自动批准）；每步经 daemon 既有 `handle_action`/`handle_open`/`handle_close` 管线（隐私脱敏/导出拦截/确认刹车/journal/遥测/站点规则/插件 hooks 保留）；`POST /batch`、`client.api_batch()`、`bk batch run/validate`、MCP `browser_batch`（不暴露本地代码执行）；daemon 仅记一条安全汇总 journal/遥测（不含原始 spec/参数/URL）；新增 `browserkit/script.py`：仅 CLI `bk script run <file.py\|-> --allow-code` 显式 opt-in，独立 Python 子进程 + 总超时（默认 120s、上限 900s）+ 注入 `bk`/`browser`/`args`/`result`/`ScriptActionError`；缺 `--allow-code` 返回 `CODE_EXECUTION_NOT_ALLOWED`、`.json` 冲突 `SCRIPT_FLAG_CONFLICT`、`.py --dry-run/validate --allow-code` 仅语法检查；`result` 上限 200,000 字符、stdout/stderr 各保留最后 8,000；envelope 明示 `allow_code=true, sandbox=false`；`docs/BATCH.md` 完整双语手册与免责声明；`tests/unit/test_batch.py` 17 项离线单测（全量 124 passed） | ✅ Done |
| R-63 | Lightpanda 外部可选只读抓取后端（Lightpanda optional external fetch backend, v1.19.0） | 新增 `browserkit/lightpanda.py`（纯标准库，无网络/下载导入）：`BK_LIGHTPANDA_BIN` > PATH > 同级 `lightpanda/` 发现本机二进制（不联网、不下载、不打包）；`CAPABILITIES` 明示 `external=true,bundled=false,auto_download=false,license=AGPL-3.0,render=false,screenshot=false,layout=false,interactive=false,cookies=false,js=true,dom=true,read_only_fetch_only=true`；以外部进程调用 `lightpanda fetch --dump html --wait-until <load|domcontentloaded|networkidle|done> --wait-ms <100..60000> [--http-proxy ...] [--obey-robots] URL`，返回 HTML/耗时/`stderr_tail?`/`engine=lightpanda(external)`；`adaptive.fetch(..., engine=http|lightpanda, wait_until, wait_ms, obey_robots)` 默认仍 http（Scrapling Fetcher/curl_cffi），lightpanda 仅 GET 只读（非 GET/请求体/自定义 headers 返回 `LIGHTPANDA_UNSUPPORTED`），复用 `out/show_html/max_chars/title/queries`（Scrapling 可用经 `adaptive_helper.mode_fetch_html`，否则基础解析 + warning，不丢 HTML）；CLI `bk fetch --engine http|lightpanda --wait-until --wait-ms --obey-robots`、MCP 新增 `browser_fetch`、REST `action=fetch`（无需 open）、batch `fetch` 步骤支持 `engine=lightpanda` 且 compact 保留外部标记；`engine_health.inventory/matrix` 增加 `external_engines.lightpanda`（available/binary/requires/capabilities/reason）；daemon 回执标记 `engine=lightpanda(external)/external=true/render=false/screenshot=false/license=AGPL-3.0`，错误码 `LIGHTPANDA_MISSING/TIMEOUT/FAILED/EMPTY/BAD_URL/BAD_OPTION/UNSUPPORTED/BAD_ENGINE` 附 hint/next_action；不修改 `engines.py/modes.py/session.py`，不进入 open 主会话/插件/扩展/指纹/验证码链路，不打包 Lightpanda 二进制；`docs/LIGHTPANDA.md` 完整中英说明与免责声明；`tests/unit/test_lightpanda.py` 11 项离线单测（全量 135 passed） | ✅ Done |

| R-64 | 发布编排与绿色包冒烟（Release orchestration & bundle smoke, v1.20.0） | 新增 `scripts/release.py`（纯标准库）：preflight 校验 `browserkit/__init__.py` 与 `pyproject.toml` 版本一致 / git 状态 / 目标目录 / `gh` 登录（dry-run 不检查登录）；`compileall` + `pytest tests/unit`；`build_lite.py` 构建；`smoke_bundle.py` 冒烟（默认含真实浏览器）；同步仓库跟踪 + 未忽略新文件到 truth/release（保留 `data/`、`config/`、`.venv/`、根 launcher，不删除额外文件）；渲染 Skill `SKILL.md`（description `docs/→references/`、工具本体行写实际路径）+ `references/*.md` 平铺；留言板按 `## ` 标题去重；`--commit`；`--push` 经 `gh` Git Data API（blob→tree→commit→PATCH ref，带重试；`fetch` 校验 tree 后 `reset --soft` 对齐 GitHub 归一化 hash；要求工作区干净、配置分支、本地包含远端，拒绝非快进/强制推送）；`--wait-ci` 轮询 Actions；配置放 git 忽略的 `release.local.json`（模板 `release.local.example.json`）；默认本地，`--dry-run` 不写入/不联网；不读取/保存/打印 token。新增 `scripts/smoke_bundle.py`：安全解压（拒绝绝对路径/盘符/`..` 穿越）、独立 `BK_PORT` 临时 daemon、检查 version/help/fetch-help/batch validate/`LIGHTPANDA_MISSING`，`--browser` 走 `profile create → open`（本地 `file://` HTML）`→ snap → close`；临时目录清理。CI 新增 `windows-smoke`（`--no-embed` 源码包构建 + 冒烟 + 单测）。`docs/RELEASE.md` 完整中英手册与免责声明；`tests/unit/test_release_tooling.py` 10 项离线单测（全量 145 passed） | ✅ Done |
| R-65 | 真机指纹对齐（Real-device fingerprint alignment, v1.20.1） | 新增 `browserkit/hostinfo.py`；无头 Chromium 逐 page CDP 对齐 UA/UA-CH/screen/dpr 并按主屏设置窗口大小；`fingerprint.py` 增加 `host_screen/client_hints_high/worker_consistency/iframe_consistency/window_metrics`；`session.py` 传入宿主屏幕基线；`tests/unit/test_modes_fp.py` 新增 5 项（全量 150 passed）；实测无头/有头 Chromium 的 UA/UA-CH/screen/dpr/WebGL/canvas/language/timezone/webdriver 与真机一致 | ✅ Done |
| R-66 | 指纹协议探针与外部基准审计（Fingerprint protocol probes & online benchmark audit, v1.21） | `fingerprint.py` 新增 CDP `Runtime.enable` 泄漏探针、自动化全局变量、webdriver getter 原生性与 WebRTC/代理时区检查；`engines.py` 对代理/`block_webrtc` 自动加 `--force-webrtc-ip-handling-policy=disable_non_proxied_udp`；新增 `fp_audit.py` 与 `session.fingerprint_audit`、CLI `bk fp audit [--online] [--only] [--timeout]`、daemon/MCP/batch 接入；默认不联网，显式 `--online` 才访问公开测试页且只输出脱敏摘要（IP 脱敏、不存完整页面/截图/Cookie）；`tests/unit/test_modes_fp.py` 新增 5 项（全量 155 passed）；不承诺任何站点 100% 不识别，不提供绕过能力 | ✅ Done |
| R-67 | 提示词注入防护层（Prompt-injection guard, v1.22） | 新增 `prompt_guard.py`：不可信网页正文随机 nonce 包裹+边界转义、可见/隐藏 DOM/注释/隐藏 input/属性/URL 与 fetch/extract 字段确定性扫描、会话 taint 状态、warn/strict 动作确认门控（复用 v1.16 确认刹车）；CLI `bk guard status|scan|mode|reset`、MCP `browser_guard`、batch `prompt_guard_status/scan`；新增 11 项离线测试（全量 166 passed）；本地、不调用模型、不上传；仅缓解不承诺 100%，不提供绕过登录/验证码/访问控制/付费墙/风控/限流能力 | ✅ Done |
| R-68 | 上下文效率与缓存友好接入（Context efficiency, v1.23） | 自动上下文默认 `delta`（`BK_CONTEXT_MODE` > runtime `context_mode` > delta；支持 `full/off`），未变化的 trust/blockers/media/net/errors/downloads/site_rule 不再重发；`snap --text-offset` / `text --offset` 分页，`text` 大文本落本机 `data/results` 返回 `result_id`，新增 `bk result get/list`、MCP/batch `result_get/result_list`；batch compact 保留 `prompt_guard/content_trust` 与分页字段；防护扫描默认跟随模式限长（eco 1500/lite 3000/heavy 12000、iframe≤3）并精简元数据；MCP `BK_MCP_TOOLS=core` 启动时选 15 个核心工具（默认 full 61），会话中途不切换以保 prompt cache；新增 11 项离线测试（全量 177 passed）；不控制/不保证模型缓存命中，不联网、不上传；详见 `docs/CONTEXT.md` | ✅ Done |
| R-69 | 跨平台隐私库、确定性 E2E 与质量修复（Portable vault, deterministic E2E & quality fixes, v1.24） | 新增 `vault_crypto.py`（纯标准库 scrypt-hmac，PBKDF2 回退，Encrypt-then-MAC，AAD；非 Windows/口令模式绝不降级明文）与 `privacy_vault.py` 双后端/锁定状态/legacy 迁移；`bk data status/clean` 默认预演、`--yes` 才删，保护隐私库/密钥/profiles/config/plugins；补齐 `tests/site` fixture，`smoke_test.py` 临时信任并恢复 runtime、本地会话 `proxy=direct`（87/87）；`agent_protocol_regression.py` 自动建 profile（55/55）；第二轮评审修复：doctor 复用 engine_health 且兼容 `.zst`、必填参数统一 `TARGET_REQUIRED/URL_REQUIRED` 不可重试、失效 ref 立即 `STALE_HANDLE`、`fp check` 扁平 `failed_checks/warned_checks`；新增 `test_vault_crypto_data.py` 5 项、`test_v124_quality.py` 7 项（全量 189 passed）；README/ARCHITECTURE/MODES §13/PLUGINS §10/SKILL/reference 更新；完整中英免责声明见 `docs/MODES.md` §13 | ✅ Done |

| R-70 | 第三轮实测补丁：open 自动建 profile、CLI JSON 参数错误、回归脚本兼容（v1.24.1） | `open` 缺失 profile 时按传入 `engine`/`headless` 自动创建并返回 `profile_created: true`，非法名称返回不可重试 `INVALID_PROFILE`；CLI argparse 错误统一输出 JSON `INVALID_ARGS`（`retryable=false`、`next_action=observe`、退出码 2）；`STALE_HANDLE` 等过期码改为不可重试；`agent_protocol_regression.py` 测试期间临时开启信任并恢复 `runtime.json`（兼容默认隐私打码 `***`，干净 trust 关闭环境 55/55）；新增/更新 `test_v124_quality.py` 至 9 项 | ✅ Done |

| R-71 | 第四轮实测 P0/P1 修复（v1.25.0） | `url_guard.py` scheme 白名单（file:// 需 `--allow-local-file`、禁目录）；proxy null=直连+旧配置一次性迁移 auto，proxyd 仅 healthy=true 可选+双 HTTPS 验活+免费拉取默认 disabled，open 前 TCP 预检 `PROXY_UNREACHABLE`；eval 按结果值/Cookie 名值对脱敏；daemon `/health` version+root 协商与旧 daemon 自动重启、idle_ttl 1800、忽略断连 traceback；ref 全局递增+跨导航 `STALE_HANDLE`（含 r 前缀）；空 profile/保留名/`TARGET_REQUIRED`/`URL_REQUIRED` 结构化；单测 207 passed、smoke 88/0、协议回归 55/55 | ✅ Done |
| R-72 | Agent 输出契约、失败诊断与临时 profile（v1.26.0） | 新增 `output.py`（CLI `--brief/--fields/--est-tokens`、`_meta` 估算、失败保底字段）、`diagnostics.py`（`failure_class/env_related`、视口/元素截图、outerHTML 摘要、Top3 候选、本机 `data/diagnostics/`）、`ephemeral.py`（`open --ephemeral` 生成 `eph_*`、close/GC/startup 自动清理、`bk doctor --clean [--orphan] [--yes]` 默认预演）、`spec.py`（`bk spec --json` 反射命令/错误/契约/MCP 工具）；`next_action.command` 在 CLI/daemon/MCP/v1/异常路径统一补齐；MCP `browser_open` 支持 `ephemeral`；单测 216 passed、smoke 88/0、协议回归 55/55；完整中英免责声明见 `docs/MODES.md` §15 | ✅ Done |
| R-73 | 本机 API 硬化、路径边界与构建供应链（v1.27.0） | daemon 生成随机 token 写 `data/daemon.token`（尽力 0600），POST 与 `GET /sessions` 需 `X-BK-Token`（缺失/错误 401 `UNAUTHORIZED`），Host/Origin 仅回环同端口（403 `FORBIDDEN_HOST/FORBIDDEN_ORIGIN`），请求体上限 8MB（413 `PAYLOAD_TOO_LARGE`）、坏请求 400 `BAD_REQUEST`，异常 trace 默认仅写日志（`BK_DEBUG=1` 才回传）；`/health` 无 token 仅返回最小版本信息（带 token 才含 sessions），单例启动比对 version/root；CLI/MCP 客户端自动附 token、协议回归支持 `--token-file`。生态 `fetch_bytes/fetch_json/resolve_relative` 支持 `allow_local/allowed_root` 与严格相对路径/同源，远程 feed 拒绝 `file://`/盘符/绝对路径/`..`/反斜杠，本地 feed 限目录；`bk download --out` 默认必须位于 `data/downloads` 内（越界 `OUTSIDE_DOWNLOADS_DIR`，显式 `--allow-outside`），快照/产物扫描有界（5000/500）；`build_lite.py` 校验嵌入式 Python SHA256 并安全解包 zip；单测 226 passed、隔离 smoke 88/0、协议回归 55/55；完整中英免责声明见 `docs/MODES.md` §16 | ✅ Done |

## 3. Non-functional Requirements / 非功能需求

- **Platform & dependencies / 平台与依赖**：Python ≥ 3.10；绿色包面向 Windows 64 位，内嵌 Python 3.12.9；核心隐私库只用标准库（Windows DPAPI 用 ctypes）。
- **Disk policy / 磁盘策略**：开发仓与绿色包放 D 盘，避免占 C 盘；构建产物与本地数据 git-ignored。
- **Security / 安全**：仓库不提交真实密钥/隐私库/登录态；`data/`、`config/runtime.json`、`dist/` 已忽略；临时 PAT 用后应撤销/轮换。远程同步/导入必须 `--yes` 且默认禁用，sha256 校验、覆盖前备份、可回滚；站点规则纯声明式且单点校验拒绝可执行字段；反馈本地化且脱敏。
- **Maintainability / 可维护性**：薄壳包装已有能力，不重复造轮子；站点无关通用能力优先，站点差异下沉为 `site_rules/` 声明式元数据而非硬编码脚本；生态能力统一收敛到 `browserkit/ecosystem/`，每种资产单一存储/引擎；错误信息自带下一步建议。
- **Observability / 可观测性**：所有动作/回执/失败/拦截写本地 JSONL，便于 Agent 完成任务后复盘优化；日志脱敏永不落明文。策略遥测（v1.17）默认关闭、显式开启、纯本地、不联网不上传仓库，只保存白名单非隐私计数；报告仅用于用户自我优化，不自动改配置或上传。
- **Resource budget / 资源预算**：每种模式有明确的快照/注入/日志/netlog/嗅探上限；会话空闲自动回收。

## 4. Deferred & Future Candidates / 明确暂不做或后续候选

| Item / 项 | Status / 现状 | Notes / 说明 |
|---|---|---|
| Advanced leak-prevention policies（origin 绑定/TTL/一次性引用/会话密钥轮换/FPE 合成） | 🟡 Placeholder | 先保留占位符，后续单独测试再实现 |
| nokk / Obscura 接入 | ⏳ Not integrated | Alpha 0.1.x，需要另行适配会话协议；当前主力仍是 Camoufox + Patchright |
| 便携绿色包内嵌 Scrapling | ⏳ Not bundled | 体积考虑；未安装时 `fetch/extract` 明确返回 `PROVIDER_MISSING`，浏览器会话不受影响 |
| 独立 Web 控制台/官网页面 | ⏳ Planned | 当前交付形态是 CLI/MCP/REST + 文档；若要项目主页/控制台需另立需求 |
| GitHub 仓库公开 | ✅ Done (2026-12-25) | 已清理本地路径/补测试依赖并推送 `6ce0516`；仓库 public，GitHub 识别 Apache-2.0；CI success |
| v1.18 批量/脚本模式（Batch / opt-in script mode） | ✅ Done (2026-12-25) | 已实现 `browserkit/batch.py`（批量 + 声明式控制流 + compact/full + 聚合 + 预算 + 确认刹车强制停止）与 `browserkit/script.py`（仅 CLI `--allow-code` 本地 Python 子进程，非沙箱，MCP 不暴露）；反渗透/高级泄露防护仍只保留占位 |
| v1.19 Lightpanda 外部可选抓取（Lightpanda external fetch backend） | ✅ Done (2026-12-26) | `bk fetch --engine lightpanda` / MCP `browser_fetch` / batch fetch 步骤；仅外部进程可选调用本机自行安装的 AGPL-3.0 Lightpanda，不打包/不自动下载/非 open 引擎/仅 GET 只读/非沙箱；反渗透与高级泄露防护仍只保留占位 |
| v1.20.1 真机指纹对齐（Real-device fingerprint alignment） | ✅ Done (2026-12-26) | 新增 `browserkit/hostinfo.py`（本机主屏逻辑尺寸/DPR，支持 `BK_HOST_SCREEN`）；无头 Chromium 使用 `--window-size` + 逐 page CDP 保留原生 UA-CH（`platformVersion=12.0.0`、`fullVersionList`）并设 screen/dpr，窗口外框保持真实比例；`bk fp check` 增加宿主屏幕基线、UA-CH 高熵、Worker/iframe 一致性、窗口外框检查，Basic Render Driver 不再误报；实测无头 Chromium 与真机基线一致（score 100/A），Camoufox 保持自身 Firefox 真机指纹；全量 150 passed；不承诺任何站点 100% 不可识别，不提供绕过登录/验证码/风控能力 |
| v1.21.0 指纹协议探针与外部基准审计（Fingerprint protocol probes & online benchmark audit） | ✅ Done (2026-12-26) | `bk fp check` 新增 CDP `Runtime.enable` 泄漏探针、自动化全局名、`navigator.webdriver` 原生性、WebRTC 候选与代理时区一致性；Chromium 代理/`block_webrtc` 自动 `disable_non_proxied_udp`；`bk fp audit` + MCP `browser_fingerprint action=audit` + batch `fingerprint_audit`，默认离线，`--online` 显式 opt-in 访问公开测试页（sannysoft/creepjs/browserscan/browserleaks_webrtc/browserleaks_tls/deviceinfo）只存脱敏摘要；实测无头/有头/block_webrtc 均 100/A，真机 mDNS 候选不误报；全量 155 passed；不承诺任何站点 100% 不识别，不提供绕过登录/验证码/访问控制/付费墙/风控/限流能力 |
| v1.22.0 提示词注入防护层（Prompt-injection guard） | ✅ Done (2026-12-26) | 参考 OWASP LLM01 / Microsoft Spotlighting+Prompt Shields / Google 确定性监督+状态追踪 / Anthropic Claude for Chrome 权限确认 / OpenAI Atlas 确认与来源约束 / CaMeL 能力隔离，落地本地确定性四层：snapshot/text 随机 nonce 包裹+边界转义；隐藏 DOM/注释/隐藏 input/属性/URL 与 fetch/extract 扫描（指令覆盖、角色伪造、敏感数据外泄、工具诱导、AI 话术、Markdown 图片、编码载荷、零宽字符）；会话 taint；warn/strict 敏感动作复用确认刹车；`bk guard status|scan|mode|reset`、MCP `browser_guard`、batch 只读动作；实测无头 Chrome 隐藏注入页高风险并可拦截 click、清洗后包裹、taint 持久、strict 干净页也需确认；全量 166 passed；不承诺 100%，不提供绕过能力 |
| v1.23.0 上下文效率与缓存友好接入（Context efficiency） | ✅ Done (2026-12-26) | 自动上下文默认 delta（仅回变化块，`page_state` 常驻；full/off 可切；`BK_CONTEXT_MODE` > runtime）；`snap --text-offset` / `text --offset` 分页，大文本落本机 `data/results` 并返回 `result_id`（`bk result get/list`、batch `result_get/result_list`，200 文件/2MB 上限）；batch compact 保留 `prompt_guard/content_trust` 与分页字段；guard DOM 扫描接受 max_text 并跟随模式（eco 1500/lite 3000/heavy 12000、iframe≤3），隐藏节点判定 WeakMap 缓存，结果元数据精简，fetch 防护模式按 profile 读取；MCP `BK_MCP_TOOLS=core` 启动时裁剪为 15 个核心工具（默认 full 61，中途不切换）；全量 177 passed；不控制/不保证模型 prompt cache 命中，不联网、不上传；完整中英免责声明见 `docs/CONTEXT.md` |
| v1.24.0 跨平台隐私库、确定性 E2E 与质量修复（Portable vault, deterministic E2E & quality fixes） | ✅ Done (2026-12-26) | `vault_crypto.py` 标准库 scrypt-hmac（PBKDF2 回退、Encrypt-then-MAC、AAD），`privacy_vault.py` 双后端/锁定/legacy 迁移；`bk data status/clean` 默认预演、`--yes` 才删且保护核心目录；`tests/site` fixture + smoke 87/87（临时信任并恢复 runtime，本地会话 `proxy=direct`）；`agent_protocol_regression.py` 自动建 profile 55/55；第二轮评审修复：doctor 复用 engine_health 并兼容 `.zst`、统一 `TARGET_REQUIRED/URL_REQUIRED` 不可重试、未知 ref 立即 `STALE_HANDLE`、`fp check` 扁平 `failed_checks/warned_checks`；README 示例补 profile create 与排错表；新增单测 12 项，全量 189 passed；完整中英免责声明见 `docs/MODES.md` §13 |
| v1.24.1 第三轮实测补丁（open auto-profile / CLI JSON args / regression mask-aware） | ✅ Done (2026-12-26) | `open` 自动创建缺失 profile（`profile_created: true`，非法名称 `INVALID_PROFILE` 不可重试）；CLI 参数错误统一 JSON `INVALID_ARGS`（退出码 2，非 argparse 文本）；`STALE_HANDLE` 等改为 `retryable=false`；`agent_protocol_regression.py` 测试期间临时信任并恢复 runtime（兼容 cookies/`confirm_token` 默认打码 `***`），干净 trust 关闭环境 55/55；`bk open cf1 --engine chromium` 一条命令可跑通；新增单测 2 项，全量 191 passed；`docs/MODES.md` §13、README、reference、SKILL 同步；完整中英免责声明沿用 §13 |
| v1.20 发布编排与绿色包冒烟（Release orchestration & bundle smoke） | ✅ Done (2026-12-26) | `scripts/release.py`（本地默认/`--dry-run`；显式 `--commit/--push/--wait-ci`；gh Git Data API 带重试并可对齐 hash）+ `scripts/smoke_bundle.py`（基础冒烟 + `--browser` 真实浏览器 open/snap/close）+ CI `windows-smoke` 源码包冒烟；个人路径放 git 忽略的 `release.local.json`；不读取/保存 token、不上传绿色包、不是沙箱；详情与完整中英免责声明见 `docs/RELEASE.md` |

## 5. Verification & Test Index / 验收与测试索引

| Check / 验证 | Result / 结果 | Location / 位置 |
|---|---|---|
| Full unit suite / 全量单测 | 226 passed（v1.27 新增 `tests/unit/test_v127_security.py` 10 项；v1.26 为 216 passed，新增 `tests/unit/test_v126_quality.py` 9 项；v1.25 为 207 passed，新增/更新 16 项：test_v125_quality.py 15 项 + privacy 语义更新；v1.24.1 为 191 passed；v1.24 新增 12 项；v1.23 为 177 passed；v1.22 为 166 passed；v1.21 为 155 passed；v1.20.1 为 150 passed；v1.19 新增 lightpanda 11 项；v1.18 新增 batch/script 17 项；v1.17 新增 telemetry 12 项；v1.16 含 health/safety 13 项） | `tests/unit/` |
| v1.25 / v1.26 / v1.27 deterministic E2E / 确定性回归 | `agent_protocol_regression.py` 本地 fixture 55/55 passed（Chromium，v1.27 携带 token 复测）；`smoke_test.py` 本地 fixture 双引擎 88/88 passed（v1.27 隔离 8899 复测）（自动恢复信任 runtime，代理池断言对已有节点稳定） | `tests/agent_protocol_regression.py`、`tests/smoke_test.py`、`tests/site/` |
| v1.27 local API & path boundary tests / 本机 API 与路径边界单测 | 10 passed（token 文件与客户端头、POST/GET sessions 鉴权与 401、Origin/Host 403、8MB 413 与坏 JSON 400、trace 默认隐藏/`BK_DEBUG=1`、单例 version/root 比对、远程 feed 拒绝本地与越界路径、本地 feed 边界与 fetch_bytes guard、下载 out 边界/有界扫描、CLI `--allow-outside`、build_lite SHA256/zip 安全解包） | `tests/unit/test_v127_security.py` |
| v1.26 output & diagnostics tests / 输出契约与诊断单测 | 9 passed（brief/fields/est_tokens、CLI 选项预扫描、next_action.command 映射、failure_class、fake session 诊断采集与截图、临时 profile 注册/清理/dry-run/orphan、daemon ephemeral 守卫与 close 清理、MCP ephemeral 透传、spec 无重复命令/错误码/契约） | `tests/unit/test_v126_quality.py` |
| v1.24 quality fixes / 质量修复单测 | 9 passed（失效 ref 即时 `STALE_HANDLE` 且不可重试、缺 target/url 不可重试、open 自动建 profile、CLI argparse JSON 错误、fp 摘要 detail、fpgen `.zst` 探测、doctor 复用 engine_health、smoke 信任恢复与 fixture 存在） | `tests/unit/test_v124_quality.py` |
| v1.24 vault/data tests / 隐私库与清理单测 | 5 passed（scrypt-hmac 往返/篡改/错口令、口令锁定、keyfile 回退缺失、legacy 明文迁移、data_clean status/dry-run/confirm/protected） | `tests/unit/test_vault_crypto_data.py` |
| Lightpanda unit tests / Lightpanda 外部后端单测（v1.19） | 11 passed（本机发现与能力/AGPL 标记、假二进制传参与结果与校验、缺失/超时/失败/空输出、adaptive 基础与 Scrapling fetch_html 分支及回退、helper fetch_html、daemon 标记与错误 hint、CLI parser 与转发、MCP schema 与转发、engine_health external_engines、batch fetch 步骤与 compact 白名单、静态无网络/不打包边界） | `tests/unit/test_lightpanda.py` |
| Batch/script unit tests / 批量与脚本单测（v1.18） | 17 passed（校验与 dry-run 脱敏/不安全规格/声明式控制流/compact 与 full/on_error/确认强制停止与不自动批准/模板条件/if·repeat·foreach 与预算/超时与 final_snapshot/daemon 管线复用与安全汇总/CLI batch/CLI script JSON 与 Python opt-in/Python 子进程与超时/MCP schema 与转发/静态边界） | `tests/unit/test_batch.py` |
| Telemetry unit tests / 策略遥测单测（v1.17） | 12 passed（默认关闭/显式开关与环境变量/损坏配置回退/白名单与敏感字段丢弃/仅主机名/run 摘要/窗口过滤/报告效率与规则失效候选/指纹下降建议/journal 只读回退不泄露/clear --yes/CLI/无网络导入约束） | `tests/unit/test_telemetry.py` |
| Health/safety unit tests / 健康与确认单测（v1.16） | 13 passed（健康状态转换/趋势/矩阵/历史隐私/确认状态机/过期/CLI 脱敏/MCP 工具/daemon 拦截与指纹记录） | `tests/unit/test_health_safety.py` |
| Ecosystem unit tests / 生态单测 | 11 passed（schema 禁止可执行字段/匹配与启停/运行时等待与只读 probes/feed 确认与同步更新回滚与 sha256 篡改/非隐私增量反馈/提案审核导出导入/统一管理健康报告/MCP/CLI） | `tests/unit/test_ecosystem.py` |
| Plugin unit tests / 插件单测 | 8 passed（生态适配/脚手架/validate/zip 穿越/registry+sha256/hooks/MCP） | `tests/unit/test_plugins.py` |
| Preference unit tests / 偏好画像单测 | 6 passed（白名单/不泄露/衰减/CLI 信号/dry-run/MCP） | `tests/unit/test_preferences.py` |
| Privacy unit tests / 隐私相关单测 | 18 passed（vault 9 + privacy 9） | `tests/unit/test_privacy_vault.py`、`test_privacy.py` |
| v1.11 privacy vault E2E | 23 passed，0 泄漏 | `D:\tmp\bk_e2e\v111_e2e.py`（开发机测试资产） |
| Lite bundle smoke / 绿色包冒烟 | v1.18.0 解压包 50.09MB / 603 文件：`bk.cmd --version`=1.18.0；`batch validate`（脱敏计划）、`script run flow.json --dry-run`、`script run simple.py --allow-code --arg name=world`（独立 Python 子进程 `SCRIPT_OK`, `allow_code=true, sandbox=false`）均正常；既有 `privacy/pref/plugin/manage/site/eco/engine/confirm` 命令随包保留 | `dist/browserkit-lite-1.18.0.zip` |
| Lite bundle smoke / 绿色包冒烟（v1.19） | v1.19.0 解压包 50.12MB / 605 文件：`bk.cmd --version`=1.19.0；含 `browserkit/lightpanda.py` 与 `docs/LIGHTPANDA.md`，不含 Lightpanda 二进制；`bk fetch --help` 显示 `--engine http|lightpanda --wait-until --wait-ms --obey-robots`；`bk engine health` 的 `external_engines.lightpanda.available=false` 且带 AGPL-3.0 能力；缺失二进制 `bk fetch --engine lightpanda` 返回 `LIGHTPANDA_MISSING`（不崩溃/不下载）；假二进制 `bk fetch --engine lightpanda --show-html --out --wait-until load --wait-ms 700 --obey-robots` 返回 `renderer=lightpanda, engine=lightpanda(external), license=AGPL-3.0, external=true, js_executed=true, render=false, screenshot=false, html_formatter=basic`，`out` HTML 含预期标题；既有能力随包保留 | `dist/browserkit-lite-1.19.0.zip` |
| Lite bundle smoke / 绿色包冒烟（v1.20） | v1.20.0 解压包 50.13MB / 606 文件：`release.py` 自动化构建内置 Python + patchright（不含 Lightpanda 二进制）；`smoke_bundle.py --browser` 9 项全过（version/help/fetch_help/batch_validate/lightpanda_missing/browser_profile/browser_open/browser_snap refs=1/browser_close），独立 `BK_PORT` 临时 daemon 不触碰现有会话；`--no-embed` 源码包基础冒烟通过；CI `windows-smoke` 验证 Windows launcher | `dist/browserkit-lite-1.20.0.zip` |
| Release tooling unit tests / 发布工具单测（v1.20） | 10 passed（版本一致性/不一致报错、配置合并与相对路径、Skill 渲染映射、文件同步保留额外文件、留言板去重、JSON 解析与 zip 穿越拒绝、假绿色包全流程冒烟含 `--browser` 与版本不匹配、GitHub Git Data API tree 构建/删除/对齐、示例配置与 `.gitignore` 边界） | `tests/unit/test_release_tooling.py` |
| Version & sync / 版本与同步 | D 仓提交记录见 `git log`；真身/release 已同步 | `git log -1` |

## 6. Sources / 需求来源

- 多轮讨论记录（2026-12-21 ~ 2026-12-25）：运行模式、绿色包、环境一致性自检、信任模式、自动注入、隐私引用库、下载嗅探/格式、Scrapling、无障碍树、日志复盘、本地非隐私偏好画像、插件生态与市场、第三方 Chrome/Edge 扩展与用户脚本、统一管理/站点适配规则生态闭环/完整免责声明等。
- 详细用法见 [`SKILL.md`](SKILL.md)、[`reference.md`](reference.md)、[`MODES.md`](MODES.md)、[`INJECTION.md`](INJECTION.md)、[`ECOSYSTEM.md`](ECOSYSTEM.md)、[`HEALTH_SAFETY.md`](HEALTH_SAFETY.md)、[`TELEMETRY.md`](TELEMETRY.md)、[`BATCH.md`](BATCH.md)、[`LIGHTPANDA.md`](LIGHTPANDA.md)、[`RELEASE.md`](RELEASE.md)、[`ARCHITECTURE.md`](ARCHITECTURE.md)、[`PLUGINS.md`](PLUGINS.md)。
| v1.25.0 第四轮实测 P0/P1 修复（proxy semantics / eval privacy / daemon negotiation / URL guard / refs） | ✅ Done (2026-12-26) | `profile.proxy=null` 严格直连、旧配置迁移 `auto`（`proxy_semantics:2`）；proxyd 只选 `healthy is True`、双 HTTPS 验活、免费源默认 disabled；代理 TCP 预检 `PROXY_UNREACHABLE`；eval 内容级脱敏（混淆 Cookie 不漏、length/slice 不误伤）；daemon `/health` 增 `root`、版本/目录不一致自动重启、idle_ttl 1800、忽略 WinError 10054；`url_guard.py` 默认只允许 http/https/about:blank，file:// 需 `--allow-local-file` 且禁目录；ref 全局递增与跨导航/`r999999` 即时 `STALE_HANDLE`；空 profile `INVALID_PROFILE`、Windows 保留名拒绝、错误字段统一；单测 207 passed、smoke 88/0、协议回归 55/55；完整中英免责声明见 `docs/MODES.md` §14 |
| v1.26.0 Agent 输出契约与失败诊断（output contract / diagnostics / ephemeral / spec） | ✅ Done (2026-12-26) | CLI 全局 `--brief`/`--fields`/`--est-tokens`（`_meta` 粗略估算；`--fields` 优先；失败保留完整错误字段）；`next_action.command` 全路径统一；浏览器失败诊断包（`failure_class/env_related`、视口/元素截图、outerHTML、Top3 候选，本机 `data/diagnostics/` 非加密不上传）；`open --ephemeral`（`eph_*`，显式持久 profile 报 `EPHEMERAL_PROFILE_EXISTS`，close/空闲回收/启动自动清理）+ `doctor --clean [--orphan] [--yes]` 默认预演；`bk spec --json`（`browserkit-spec/v1`，命令/错误/契约/MCP 工具）；单测 216 passed、隔离 smoke 88/0、协议回归 55/55；真机验证见 `docs/MODES.md` §15；完整中英免责声明见 §15 |
| v1.27.0 本机 API 硬化、路径边界与构建供应链（local API / path boundaries / build supply chain） | ✅ Done (2026-12-26) | daemon `X-BK-Token`（`data/daemon.token`，所有 POST 与 `/sessions` 必须带）、Host/Origin 回环同端口校验（403）、8MB 请求体上限（413）、坏 JSON 400、失败 trace 默认不回传（`BK_DEBUG=1` opt-in）、单例启动比对 version/root；`/health` 无 token 仅返回基础字段；CLI/MCP 客户端自动带 token，回归脚本支持 `--token-file`；生态 `fetch_bytes/fetch_json/resolve_relative` 路径边界与同源约束，远程 feed 禁 `file://`/盘符/绝对路径/`..`/反斜杠，本地 feed 限目录；下载 `--out` 限 `data/downloads`（越界 `OUTSIDE_DOWNLOADS_DIR`，显式 `--allow-outside`）且扫描有界（5000 文件/500 产物）；`build_lite.py` 校验嵌入式 Python SHA256 与安全 zip 解包；隔离 smoke 88/0、协议回归 55/55、单测 226 passed；完整中英免责声明见 `docs/MODES.md` §16 |
