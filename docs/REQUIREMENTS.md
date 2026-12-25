# browserkit 需求总览与状态（Requirements & Status）

> 整理自 2026-12-21 至 2026-12-25 的多轮讨论与实现。当前版本：**v1.11.0**。  
> 本文把「已经实现」「预留占位」「暂不做/后续」分开，避免需求散落在聊天记录里。

## 1. 产品定位与边界

- **目标**：给 AI Agent 用的指纹浏览器工具包，让陌生 Agent 只读 SKILL 也能驱动真实浏览器完成登录、填表、点击、抓取、下载与排错。
- **核心形态**：一次命令一个动作、一次一个 JSON；返回体自带「指南针」`ok / code / next_action / hint / captcha_alert / phase_state`。
- **接口**：CLI（`bk` / `bk.cmd`）、MCP（stdio）、本地 REST（`127.0.0.1:8765`）、`/v1` Agent Protocol、`proxyd`（`127.0.0.1:8766`）。
- **合规边界**：仅用于自有账号、授权站点、QA/隐私测试与合规采集；不用于绕过付费墙、攻击账号或违反目标站条款。
- **隐私边界**：v1.11 只解决「LLM 不看到明文」；反渗透（origin 绑定/TTL/一次性引用等）只保留占位，后续单独测试后再实现。

## 2. 功能需求与实现状态

图例：✅ 已实现并测试 ｜ 🟡 占位/可选 ｜ ⏳ 后续或未接入

### 2.1 会话、导航与观测

| ID | 需求 | 现状 | 状态 |
|---|---|---|---|
| R-01 | 后台常驻守护进程、多 profile 会话、空闲回收（默认 1800s） | `daemon.py`、`session.py`；`BK_IDLE_TTL` 可调 | ✅ |
| R-02 | 打开/关闭/阶段探测/标签页/前进后退刷新 | `open/close/phase/tabs/back/forward/reload` | ✅ |
| R-03 | 阶段保护：挑战/提交/跳转/下载中拒绝静默关闭 | `SESSION_PENDING` + `phase_state`，`--force` 才强关 | ✅ |
| R-04 | 环境刹车：引擎/代理/模式等关键变更暂停会话 | `HALTED_ENV_CHANGED`，`bk ack` 解除，危险动作不重发请求 | ✅ |
| R-05 | 快照：可交互 `refs` + 正文 + `frames` + 验证码/挑战提示 | `snap`；ref 支持 `eN`、iframe `fN:`、CSS/text/role/xpath/placeholder | ✅ |
| R-06 | 无障碍树（AX）：给 Agent 语义骨架省 token | `bk ax` / `bk snap --ax`；Chromium CDP `Accessibility.getFullAXTree`，其他引擎 DOM/ARIA 回退 | ✅ |
| R-07 | 每回合自动注入上下文，不用 Agent 额外调用 | v1.10：`page_state/trust/blockers/media_sniff.place/net_digest/errors_digest/downloads_digest/auto_meta` | ✅ |
| R-08 | 注入预算：eco/lite/heavy 逐级裁剪，不注入完整 DOM/原始 netlog/Cookie | `eco` ≤1KB / `lite` ≤2.5KB / `heavy` ≤6KB | ✅ |
| R-09 | 会话时钟与环境变更事件流 | `session_clock`、`changes`、`window.__bkClock` | ✅ |
| R-10 | 页面错误捕获（console.error / 未捕获异常） | Chromium CDP `Runtime.consoleAPICalled`/`Runtime.exceptionThrown`；`errors_digest` 只报新增 | ✅ |

### 2.2 交互与自适应定位

| ID | 需求 | 现状 | 状态 |
|---|---|---|---|
| R-11 | 常规交互动作 | `click/hover/hold/drag/drag_to/select/upload/fill/type/press/scroll/wait` | ✅ |
| R-12 | 拟人化输入/拖拽/长按 | Camoufox humanize、贝塞尔鼠标轨迹、逐字输入、jitter、跨 iframe | ✅ |
| R-13 | 暂存注入 `inject stage` | 暂存 cookie/localStorage/init_script，值可用 `env:变量名`，下一动作原子应用并回执 `applied` | ✅ |
| R-14 | Scrapling 自适应定位 | `adapt save/relocate`；旧选择器 0 命中时按特征重定位，回执带 `adaptive` | ✅ |
| R-15 | 自适应评分门控，低置信不误点 | 唯一候选 + `score≥45%` + `margin≥10`，否则 `ADAPTIVE_LOW_CONFIDENCE`；`adaptive_autosave`；支持 `xpath=` | ✅ |
| R-16 | 页面结构化提取 | `bk extract`（CSS/XPath/文本/正则/相似元素） | ✅ |
| R-17 | 无浏览器指纹 HTTP 抓取 | `bk fetch`（Scrapling `Fetcher`/curl_cffi，可一步 `--extract-*`）；缺失时明确 `PROVIDER_MISSING` | ✅ / 🟡 可选依赖未打进绿色包 |

### 2.3 下载与资源嗅探

| ID | 需求 | 现状 | 状态 |
|---|---|---|---|
| R-18 | 统一包装 agent gjb 下载引擎 | `bk download` / `bk dl` / MCP `browser_download`；yt-dlp/BBDown/lux/gallery-dl/xhs-downloader/N_m3u8DL-RE/streamlink/DouyinLiveRecorder/aria2 | ✅ |
| R-19 | 按 URL 自动路由与双后端 | `auto/video/info/gallery/xhs/stream/record/watch/file`；优先 tbx，回退 native；记录 `attempts` | ✅ |
| R-20 | 登录态复用默认关闭 | 仅显式 `--use-cookies` 才导出已打开会话 cookies；`--no-cookies` 强制关闭；显式 `--cookies/--cookie` 优先 | ✅ |
| R-21 | 页面资源自动嗅探与位置标注 | `bk download sniff` 合并 netlog+DOM+performance+兜底；候选带稳定 `id/format/label/origin/source_label/mode/rank` | ✅ |
| R-22 | 候选直下与 Referer | `--candidate <id>` / `--pick N`；回执 `picked`、`media_origin` | ✅ |
| R-23 | 每回合 `media_sniff` 注入 | 视频/音频/流/图片/文件计数 + `top[].place{area,selector,playing,duration,size,visible}`，iframe 按模式合并 | ✅ |
| R-24 | 本地/产物格式探测 | `bk download probe`：libmagic → puremagic → ffprobe → 后缀兜底；下载产物自动补真实格式 | ✅ |
| R-25 | 下载产物与演练 | 默认 `data/downloads/tool/<时间戳>/`；`artifacts(path/bytes/kind/sha256/format...)`；`caps/doctor/--dry-run` | ✅ |

### 2.4 指纹、代理与验证码

| ID | 需求 | 现状 | 状态 |
|---|---|---|---|
| R-26 | 每账号独立身份隔离 | profile 配置 + 持久化目录；Chromium locale 写入浏览器自身，主世界/Worker/HTTP 头一致 | ✅ |
| R-27 | 无头 Chromium 指纹修正 | 自动构造标准 Chrome UA 去掉 `HeadlessChrome`；时区与代理出口对齐 | ✅ |
| R-28 | 指纹一致性自检 | `bk fp check -p <profile>`（MCP `browser_fingerprint`）：webdriver/UA/platform/locale/时区/Client Hints/屏幕/WebGL/canvas → score | ✅ |
| R-29 | 代理池独立服务与批量导入/验活/轮换 | `proxyd`；`proxy list/add/import/remove/enable/disable/test/rotate/mode/pull` | ✅ |
| R-30 | IP 回退默认关闭，避免账号出口跨国跳变 | `DISABLE_IP_FALLBACK=True`；`fallback=dallas` 落盘归一为 `off` | ✅ |
| R-31 | 验证码检测与打码池 | `captcha_alert`；图片码超级鹰免费优先→YesCaptcha 回退并自动回填；token 类给 `next_cmd`；Cloudflare 盾 `wait-clear` | ✅ |
| R-32 | 失败自解释与可恢复建议 | 统一 `next_action/hint/retryable`；阶段/死会话/超时/验证码等错误码 | ✅ |

### 2.5 运行模式、绿色包与日志

| ID | 需求 | 现状 | 状态 |
|---|---|---|---|
| R-33 | 三档运行模式 | `eco` 边缘节能 / `lite` 绿色复用本机 Chrome/Edge / `heavy` 满配；`bk mode show/set`，`BK_MODE` 优先 | ✅ |
| R-34 | 模式切换保护 | 旧会话 `open` 返回 `MODE_CHANGED`，继续动作触发 `HALTED_ENV_CHANGED`，需 close 重开 | ✅ |
| R-35 | 绿色免安装静态包 | `scripts/build_lite.py`：内嵌 Python 3.12.9 + patchright/requests/puremagic/libmagic，不含浏览器内核；约 50MB | ✅ |
| R-36 | 全量操作日志本地 JSONL | `data/logs/journal`（daemon）与 `data/logs/cli`（CLI）；按天轮转、可配保留天数、脱敏、单条截断 | ✅ |
| R-37 | 日志复盘工具 | `bk logs` tail / stats / export（md/jsonl/json）/ note / path / clear | ✅ |

### 2.6 信任模式与隐私引用库（v1.10 / v1.11）

| ID | 需求 | 现状 | 状态 |
|---|---|---|---|
| R-38 | 信任模式默认关闭，不信任隐藏 7 类隐私 | `secrets/cookies/credentials/personal/payment/form/url`；`bk trust show/on --hide/off/set`；MCP `browser_trust` | ✅ |
| R-39 | 自定义隐藏类别与环境变量覆盖 | `--hide a,b`；`BK_TRUST` / `BK_TRUST_HIDE` 仅本次进程覆盖 | ✅ |
| R-40 | 回执/日志/自动注入统一脱敏 | 所有 CLI/MCP/REST 回执过 `privacy.apply_action_result`；不信任时 `export-state/export-cookies` 返回 `TRUST_REQUIRED` 且不落盘；journal 永久脱敏 | ✅ |
| R-41 | `eval` 访问 cookie/storage 的防护 | `result` 整体 `***`，且同回执其余字段（blockers/page_state 等）继续脱敏 | ✅ |
| R-42 | 隐私引用格式与加盐哈希 | `<bk:{type}:{fmt}:h={hash}>`；`h=sha256(salt+"\0"+type+"\0"+value)[:12]`；同 type+value 稳定 | ✅ |
| R-43 | 本地隐私库与 Windows 加密 | `data/privacy_vault.json`（`BK_VAULT_PATH` 可覆盖）；Windows DPAPI 加密；不提供 `get/reveal` | ✅ |
| R-44 | 隐私录入与引用列表 | `bk privacy add --type T --value-env VAR\|--value-file F\|--value-stdin [--fmt F] [--label L]`；`list/status/remove/clear --yes` | ✅ |
| R-45 | 运行时注入替换明文 | `fill/type/cookies set/fetch url+headers+params+data+json_body/download cookie_str+headers/staged cookie+storage/privacy inject`；未知引用 `UNKNOWN_REF` | ✅ |
| R-46 | MCP 隐私工具 | `browser_privacy`（list/status/add/remove/clear/inject）；结果跳过二次脱敏防止 token 被替换 | ✅ |
| R-47 | 反渗透策略占位 | `antileak_snapshot()` 返回 `enabled=false`；hooks：origin_binding/ttl/max_uses/one_time/session_key_rotation/fpe_synthetic；`_antileak_allow()` 为 no-op | 🟡 占位，后续测试 |

### 2.7 接口、文档与交付

| ID | 需求 | 现状 | 状态 |
|---|---|---|---|
| R-48 | CLI / MCP / REST / Agent Protocol 四入口 | CLI `bk`；MCP `browser_*`/`profile_*`/`proxy_*`/`browser_privacy`；REST `/action`；`/v1/observe\|candidates\|act\|state` | ✅ |
| R-49 | SKILL 顶部全景地图与意图速查，陌生 Agent 不迷路 | `docs/SKILL.md`；真身 `skills/browserkit/SKILL.md`；`references/reference.md` | ✅ |
| R-50 | 文档与版本同步 | README、MODES、SKILL、reference、SECURITY、留言板；真身/release/绿色包重建 | ✅ |
| R-51 | 离线单测与 E2E 验证 | 全量单测 52 passed；v1.10 E2E 56/56、v1.11 E2E 23/23；日志明文扫描 0 泄漏 | ✅ |
| R-52 | GitHub 仓库与推送 | 私有仓库 `er6290650-pixel/browserkit`；`main` 跟踪 `origin/main` | ✅ |

## 3. 非功能需求

- **平台与依赖**：Python ≥ 3.10；绿色包面向 Windows 64 位，内嵌 Python 3.12.9；核心隐私库只用标准库（Windows DPAPI 用 ctypes）。
- **磁盘策略**：开发仓与绿色包放 D 盘，避免占 C 盘；构建产物与本地数据 git-ignored。
- **安全**：仓库不提交真实密钥/隐私库/登录态；`data/`、`config/runtime.json`、`dist/` 已忽略；PAT 用后建议撤销/轮换。
- **可维护性**：薄壳包装已有能力，不重复造轮子；站点无关通用能力优先，不写站点特化；错误信息自带下一步建议。
- **可观测性**：所有动作/回执/失败/拦截写本地 JSONL，便于 Agent 完成任务后复盘优化；日志脱敏永不落明文。
- **资源预算**：每种模式有明确的快照/注入/日志/netlog/嗅探上限；会话空闲自动回收。

## 4. 明确暂不做 / 后续候选

| 项 | 现状 | 说明 |
|---|---|---|
| 反渗透策略（origin 绑定/TTL/一次性引用/会话密钥轮换/FPE 合成） | 🟡 占位 | 用户要求先保留占位符，后续单独测试再实现 |
| nokk / Obscura 接入 | ⏳ 未接入 | Alpha 0.1.x，需要另行适配会话协议；当前主力仍是 Camoufox + Patchright |
| 便携绿色包内嵌 Scrapling | ⏳ 未内嵌 | 体积考虑；未安装时 `fetch/extract` 明确返回 `PROVIDER_MISSING`，浏览器会话不受影响 |
| 独立 Web 控制台/官网页面 | ⏳ 未做 | 当前交付形态是 CLI/MCP/REST + 文档；若要项目主页/控制台需另立需求 |
| GitHub 仓库公开 | ⏳ 待确认 | 当前为 private；切 public 前需确认 LICENSE/NOTICE/文档脱敏 |

## 5. 验收与测试索引

| 验证 | 结果 | 位置 |
|---|---|---|
| 单元测试全量 | 52 passed | `tests/unit/` |
| 隐私相关单测 | 18 passed（vault 9 + privacy 9） | `tests/unit/test_privacy_vault.py`、`test_privacy.py` |
| v1.11 隐私库 E2E | 23 passed，0 泄漏 | `D:\tmp\bk_e2e\v111_e2e.py`（开发机测试资产） |
| 绿色包冒烟 | `--version`=1.11.0；`privacy status` 正常 | `dist/browserkit-lite-1.11.0.zip` |
| 版本/同步 | D 仓提交 `cc54c60`；真身/release/绿色包已同步 | `git log -1` |

## 6. 需求来源

- 多轮讨论记录（2026-12-21 ~ 2026-12-25）：运行模式、绿色包、指纹自检、信任模式、自动注入、隐私引用库、下载嗅探/格式、Scrapling、无障碍树、日志复盘等。
- 详细用法见 [`SKILL.md`](SKILL.md)、[`reference.md`](reference.md)、[`MODES.md`](MODES.md)、[`INJECTION.md`](INJECTION.md)。