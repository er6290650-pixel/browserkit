# browserkit v1.11 — Runtime Modes, Trust Mode & Privacy Vault / 三档运行模式、信任模式与隐私引用库

同一套 browserkit 按机器能力和交付形态切换三档预设，不再二选一（轻量 vs 满配）。

## 1. 三档模式

| 维度 | `eco` 边缘设备/节能 | `lite` 绿色轻量（便携包默认） | `heavy` 重型武器/满配 |
|---|---|---|---|
| 引擎 | 强制 Chromium（本机 Chrome/Edge） | 强制 Chromium（本机 Chrome/Edge） | 保留 profile 引擎（默认 Camoufox） |
| 窗口 | 强制 headless | 跟随 profile（默认有头） | 跟随 profile |
| 自然节奏输入 humanize | 关闭（省 CPU） | 开启 | 跟随 profile |
| 页面资源 | 禁图片/媒体/字体/WebRTC/WebGL | 不拦截 | 不拦截（profile 若显式开 block_* 仍生效） |
| Chromium 启动参数 | `--disable-gpu`、`--disable-background-networking`、`--renderer-process-limit=1`、`--js-flags=--max-old-space-size=384` 等 | 仅通用环境一致性参数 | 仅通用环境一致性参数（可按 profile 扩展） |
| `snap` 默认上限 | 40 refs / 1500 字 / 无 iframe | 120 refs / 3000 字 / 6 frames | 400 refs / 12000 字 / 20 frames |
| 媒体嗅探 `media_sniff` | top 1 / ttl 8s / iframe 0 | top 3 / ttl 2.5s / iframe 1 | top 6 / ttl 1.2s / iframe 3 |
| 自动注入 `inject` | blockers 2 / net_apis 0 / errors 0 / 整包 ≤1KB；`dataset_digest` ≤160B / 错误码 Top1 | blockers 4 / net_apis 2 / errors 2 / 整包 ≤2.5KB；`dataset_digest` ≤280B / Top2 | blockers 6 / net_apis 5 / errors 5 / 整包 ≤6KB；`dataset_digest` ≤420B / Top3 |
| 网络日志 `netlog` 容量 | 200 | 500 | 1500 |
| 日志上限 str/list/receipt | 1500 / 30 / 6000 | 3000 / 80 / 14000 | 8000 / 200 / 32000 |
| `doctor` 判定 `ok` | 只要求 patchright + Chrome/Edge | 只要求 patchright + Chrome/Edge | 额外要求 Camoufox 内核 + fpgen 模型 |

显式传给 CLI/MCP 的 `--max-refs/--max-text` 只会**收紧**上限，不会突破模式上限；不传时按模式默认取。

## 2. 切换与优先级

```
显式参数（open --engine/--headless） > BK_MODE 环境变量 > config/runtime.json > 便携包默认 lite（BK_PORTABLE=1） > heavy
```

- `bk mode show` / `bk mode list`：查看当前模式、来源、能力、取舍与建议。
- `bk mode set eco|lite|heavy`：写 `config/runtime.json`；新 `open` 生效。
- 已打开会话的处理：
  - 模式切换后再 `open` 同一 profile → 返回 `code:"MODE_CHANGED"`（`session_mode` / `active_mode` / `next_action: close`），避免误以为已按新模式启动。
  - 不 close 直接发动作 → `runtime.build_env` 发现 `runtime_mode` 变化，按 critical 环境变更刹车 `HALTED_ENV_CHANGED`（reason `identity.mode_changed`）；`bk ack` 可继续旧会话，但启动参数/资源拦截不会改变。
- 模式是启动期预设；profile 继续保存 locale/timezone/proxy/os 等身份信息，不被模式覆盖。

## 3. 绿色免安装包

构建：`python scripts/build_lite.py [--out D:/dist/browserkit-lite-1.11.0.zip] [--no-embed]`

默认内嵌 Windows 嵌入式 Python 3.12.9 + `patchright`、`greenlet`、`pyee`、`requests`、`urllib3`、`certifi`、`charset_normalizer`、`idna`、`puremagic`、`magic`（python-magic-bin / libmagic）+ 源码与启动器，**不含浏览器内核**：

- 解压后运行 `bk.cmd --version` / `bk.cmd doctor`；无需安装 Python、无需 pip、不下载 Camoufox，直接驱动本机 Chrome/Edge。
- 启动器设置 `BK_PORTABLE=1`：未设 `BK_MODE` 且无 `config/runtime.json` 时默认 `lite`；`bk.cmd mode set eco|lite|heavy` 可正常覆盖（不会因环境变量锁死）。
- 体积约 50MB（zip，含 Node 版 Patchright 驱动 94MB 的压缩）；`--no-embed` 版本约 200KB，但要求目标机器有 Python 3.10+ 与依赖。
- 包内 `LITE.md` 带快速开始、模式表、信任模式/自动注入、隐私引用库与依赖说明。

## 4. 环境一致性自检与标准 Chrome persona

- `bk fp check -p <profile>`（MCP `browser_fingerprint`，需先 open）：页面真实信号 vs profile 声明/当前模式。
- 检查项：`webdriver`、`ua_not_headless`、`platform`（os→Win32/MacIntel/Linux）、`ua_os`、手动 UA 生效、`language`/`languages`、`timezone`（profile.timezone > 代理出口时区）、`client_hints`（Chromium 应存在且 brands 含 Chromium/Chrome；Camoufox 应无）、`screen`/`color_depth`/`hardware_concurrency`/`device_memory`、`webgl`（eco 主动禁用记 pass；SwiftShader/llvmpipe 等软件渲染记 warn）、`canvas`。
- 输出 `score(0-100)/grade(A-D)/failed/warned/checks[]/hints[]/signals{...}`；无 fail 即 `ok:true`。
- 标准 Chrome persona：不随机 UA，默认复用本机真实 Chrome/Edge 身份；v1.9 起无头 Chromium 会按本机 Chrome/Edge 版本自动把 UA 的 `HeadlessChrome/<ver>` 替换为标准 `Chrome/<major>.0.0.0`，避免 eco/无头会话被一眼识别。
- 未引入 nokk / Obscura（均为 Alpha 0.1.x 的独立无头引擎，需要新适配整套会话协议）；当前优先把现有双引擎的环境配置自洽性与三档资源策略做扎实。后续可作为 `fetch` 快引擎单独评估，不进主链路。

## 5. 关键代码位置

- `browserkit/modes.py`：三档预设、优先级、`effective_profile`、CLI/MCP 描述。
- `browserkit/fingerprint.py`：`SIGNALS_JS` + 纯函数 `analyze()`。
- `browserkit/engines.py`：eco Chromium 启动参数、Route 级图片/媒体/字体拦截、无头 UA 修正。
- `browserkit/session.py`：`mode_cfg`、`media_sniff`/`snapshot` 上限、`fingerprint_check()`。
- `browserkit/runtime.py`：`runtime_mode` 环境配置 + `identity.mode_changed` 刹车。
- `browserkit/daemon.py`：`fingerprint` 动作、`MODE_CHANGED` 检测。
- `browserkit/journal.py`：按模式取日志上限。
- `scripts/build_lite.py`：绿色包构建。
- `tests/unit/test_modes_fp.py`、`D:/tmp/bk_e2e/mode_e2e.py`：离线单测 + 三档真实 Chrome E2E（60 项断言）。

## 6. v1.10 信任模式（默认关闭）

默认 **不信任**：Agent 收到的所有回执、自动注入、下载嗅探结果、日志里，7 类隐私全部隐藏。只有显式开启后才可接触密钥/隐私，开启时仍可勾选「还要隐藏什么」。

| 类别 | 隐藏内容 |
|---|---|
| `secrets` | API Key、Token、Authorization/Cookie 头、私钥、代理凭据、密钥类 query 参数 |
| `cookies` | Cookie 值（保留 name/domain 等结构）、localStorage/sessionStorage、storage_state 导出 |
| `credentials` | 密码框/PIN/OTP/CVV/安全码等凭据字段 |
| `personal` | 邮箱、手机号、身份证号，姓名/地址/证件类字段，以及文本里的邮箱/手机号/身份证模式 |
| `payment` | 银行卡号（Luhn 校验）、有效期、CVV、银行账户、支付字段 |
| `form` | 快照/读回中的输入框、文本域、下拉框当前值 |
| `url` | URL 的全部 query 参数值、userinfo、fragment |

```powershell
bk trust show                  # 当前开关、来源、隐藏/可见类别
bk trust list                  # 7 类隐私说明
bk trust on                   # 开启信任，全部可见（调试用，用完记得 off）
bk trust on --hide personal,payment   # 开启信任，但仍隐藏个人身份/支付
bk trust set --hide secrets,cookies   # 改「仍隐藏」清单，不改开关
bk trust off                  # 关闭，恢复默认：全部隐藏
```

- 配置写 `config/runtime.json`：`{"trust":{"enabled":false,"hide":[...],"updated_at":"..."}}`；优先级 `BK_TRUST` / `BK_TRUST_HIDE` 环境变量 > runtime.json > 默认不信任。
- 不信任时：`export-state` / `export-cookies` 直接返回 `CODE=TRUST_REQUIRED` 且不落盘；`eval` 访问 cookie/storage 时整段结果 `***`；含明文隐私的回执带 `privacy:{trusted,hidden,redacted,hint}`。
- 环境变量示例：`BK_TRUST=1 BK_TRUST_HIDE=secrets,payment`（仅本次进程覆盖，不改文件）。
- **边界**：这是 Agent 回执层护栏（guardrail），不是操作系统沙箱；截图、下载文件内容、浏览器页面里的真实操作不在文本过滤范围；journal 日志仍永久脱敏。开启信任模式前先确认当前任务确实需要接触密钥/隐私，调试完 `bk trust off`。
- MCP：`browser_trust`（action=show/list/on/off/set，可选 hide/reason）；CLI 与 MCP 结果统一走同一套过滤。代码：`browserkit/privacy.py`。

## 7. v1.10 每回合自动注入（自动观察上下文）

每个动作/`open` 回执自动附带一组精简上下文（不再只有 `media_sniff`），Agent 不用额外调用即可知道页面状态、阻塞项、媒体位置、接口与错误：

| 字段 | 内容 |
|---|---|
| `page_state` | `url`（受隐私过滤）、`title`、`ready`、`loading`、`frames`、`nav`（是否本回合导航）、`rev`（页面短哈希，判断是否变化） |
| `trust` | 当前信任模式压缩快照 `{enabled,hide,source}` |
| `blockers` | 检测到的阻塞项：`captcha` / `login_form` / `cookie_consent` / `modal` / `rate_limit` / `error_page` / `paywall`，带置信度、短文本、命中元素的 `ref`（如有） |
| `media_sniff` | 精简媒体候选；`top[]` 带 `format/kind/source/sources/confidence/bytes/status`，并在 `place` 里标注位置：`area`（`main` 或 `iframe[i]:url`）、`selector`（如 `video:nth-of-type(1)`）、`playing/paused/duration_s/width/height/visible`，方便 Agent 决定下载哪个、对应哪个视频/音频 |
| `net_digest` | `requests/failed` 计数；按模式限额给出最近去重 XHR/fetch/JSON API `{m,host,path,status,mime,size}`（永不包含 query/token） |
| `errors_digest` | 自上次注入以来新增的页面/控制台错误 `{count,new,items[{type,text}]}`（`console` / `pageerror`；Chromium 经 CDP Runtime 捕获页面 `console.error` 与未捕获异常，避免补丁版不透出） |
| `downloads_digest` | 有下载时给出 `{pending,count,last{name,status,size}}` |
| `dataset_digest` | v1.30：本地全量数据集精简运行摘要 `{on,records,bytes,kinds,cmd{total,failed,p50_ms},errors{TopN},network{probes,ttfb_ms,total_ms,mbps,stages}}`；仅聚合计数/分位/错误码，无 IP/域名/URL/正文/选择器/输入值等原文；增量读取 `records.jsonl`，`BK_DATASET_INJECT=0` 可关闭（详见 `docs/DATASET.md` 3.4） |
| `auto_meta` | 本回合采集耗时 `ms` 与载荷字节数 `bytes` |

- 按模式限额：`eco` 不采集 iframe 媒体、不返回 API/错误明细，整包 ≤1KB（`dataset_digest` ≤160B、错误码 Top1）；`lite` iframe 1 个、API/错误各 2 条，整包 ≤2.5KB（`dataset_digest` ≤280B、Top2）；`heavy` iframe 3 个、API/错误各 5 条，整包 ≤6KB（`dataset_digest` ≤420B、Top3）；超预算时按「先丢 API 明细 → 错误明细 → 媒体候选 → blockers → 可选块（`dataset_digest` 放最后尽量保留）」逐级裁剪，保留计数与核心候选。
- 只注入摘要，绝不注入完整 DOM / 完整无障碍树 / 原始 netlog / Cookie / 密码 / 带 token 完整 URL / 截图；错误文本截断 200 字，`media_sniff` 候选 URL 截断 300 字。
- 自动注入会经过隐私过滤（`page_state.url`、`net_digest` 等），`trust.enabled=false` 时 URL query 全部脱敏。
- 代码：`session.py`（`CONTEXT_JS`/`context_summary`/`net_digest`/`errors_digest`/`downloads_digest`/`dataset_digest`/`_fit_auto_context`）、`dataset.py`（`runtime_digest`）、`daemon.py`（`_attach_auto`）、`downloader.py`（`SNIFF_JS` 的 `place` + `summarize_resources`）、`modes.py`（`inject`/`max_frames`）。

## 8. v1.11 隐私引用库（只防 LLM 看明文）

**目标**：不信任模式下，LLM 只接触「正确格式头 + 加盐哈希」引用，不接触明文；真值保存在本地隐私库，只由运行时注入（fill/type/fetch/inject/download）替换。**不是高级泄露防护系统**，origin 绑定/TTL/一次性引用等仅留占位钩子。

- **引用 token**：`<bk:{type}:{fmt}:h={hash}>`；`hash = sha256(salt + "\0" + type + "\0" + value).hexdigest()[:12]`；salt 存在库内，同一 `type+value` 稳定。默认格式头按类型推断：API Key 保留 `sk-***` / `ghp_***` / `AKIA***` 等前缀，邮箱保留域名 `***@example.com`，密码/Cookie 为 `***`。
- **存储**：`data/privacy_vault.json`（`BK_VAULT_PATH` 覆盖）；Windows 下 payload 用 stdlib ctypes 调 DPAPI 加密，失败回退 plain；不存明文以外的日志。库文件只由 `privacy_vault` 读写，不进 Agent 上下文；没有 `privacy get/reveal`。
- **CLI**：`bk privacy list [--type T]`、`status`、`add --type T --value-env VAR|--value-file F|--value-stdin [--fmt F] [--label L]`、`inject REF -p <p> --target TARGET [--mode fill|type]`、`remove REF`、`clear --yes`。`inject` 走 fill/type，由 daemon 展开，不回显原值。
- **MCP**：`browser_privacy{action:list|status|add|remove|clear|inject,...}`；结果跳过 `privacy.apply_action_result`，避免 token 被二次脱敏。
- **运行时注入点**：`runtime._resolve_value` 展开 token；`daemon` 在 `fill`/`type`/`cookies set` 与 `_handle_fetch`（url/headers/params/data/json_body）展开；`downloader.run` 展开 `cookie_str`/`headers`；staged cookie/storage 在 goto 应用前展开；无效引用抛 `VaultError`，回执 `UNKNOWN_REF`。
- **展示过滤**：`privacy.apply_action_result` 先把已知隐私值映射为 token，再只对 token 之外的文本跑正则；URL query 用 `_urlencode_pairs` 保留 token 原文；cookie 容器与字段级脱敏输出 token；`eval` 访问 cookie/storage 时只隐藏 `result`，其余字段继续脱敏。自动注入（page_state/blockers/media_sniff）同样经过该层。
- **高级泄露防护占位**：`privacy_vault.antileak_snapshot()` 返回 `{enabled:false, hooks:["origin_binding","ttl","max_uses","one_time","session_key_rotation","fpe_synthetic"]}`；`_antileak_allow()` 当前 no-op，后续测试再实现。
- **边界**：只避免 LLM 看见明文，不是系统沙箱；截图、下载文件内容与页面真实操作不在文本过滤内；信任模式开启时仍可看明文（调试完记得 `bk trust off`）。代码：`browserkit/privacy_vault.py`、`privacy.py`、`runtime.py`、`daemon.py`、`downloader.py`、`cli.py`、`mcp_server.py`。

## 9. v1.20.1 真机指纹对齐与自检增强

- **宿主屏幕基线**：`browserkit/hostinfo.py` 读取本机主屏逻辑尺寸/DPR（Windows 用线程级 Per-Monitor V2 感知 + 系统 DPI 换算，失败返回 `None`）；可用 `BK_HOST_SCREEN=1707x1067@1.5` 手动指定（适合无显示的 Linux/CI）。
- **无头 Chromium 对齐**：启动时按主屏设置 `--window-size`（约 62% 宽、94% 高，受 availHeight 限制），再对每个页面做 CDP 覆盖：`Emulation.setUserAgentOverride` 使用干净 UA + 同版本 Chrome 原生 `userAgentMetadata`（取自临时 `chrome://version`，避免 Playwright `user_agent`/`--user-agent` 把 `platformVersion` 降级成 `10.0` 或清空高熵字段）；`Emulation.setDeviceMetricsOverride` 设 `screenWidth/screenHeight/deviceScaleFactor` 且 `width=height=0`（保留真实窗口外框）。新开页面通过 `ctx.on("page")` 同样应用；Web Worker 与 iframe 与主世界一致。
- **本机实测**（Windows Server 2022，2560x1600@150% → 逻辑 1707x1067 dpr1.5，Chrome 159）：无头/有头 Chromium 的 UA、UA-CH（`platformVersion=12.0.0`、`fullVersionList=159.0.8154.113`）、screen/dpr、WebGL、canvas、language/languages、timezone、webdriver 均与本机普通 Chrome 基线一致；无头窗口约 1058x1003（内容区 1036x905），不再是无头默认 780x580/800x600；`bk fp check` 为 100 分 / A。
- **已知细微差异**：无头 `screen.availHeight` 可能等于 `screen.height`（本机真实 Chrome 有任务栏时为 1027），等价于自动隐藏任务栏，属轻差异；未伪造 WebGL 显卡（本机真实 Chrome 同为 Microsoft Basic Render Driver）。Camoufox 保持其自洽的 Firefox 真机指纹（本机为 1920x1080/dpr1.5），不是本机 Chrome 指纹，也不应该伪装成 Chrome。
- **自检新增**：`host_screen`（Chromium 与宿主逻辑屏幕/DPR 对比，不一致 fail）、`client_hints_high`（UA-CH 高熵 platform/platformVersion/fullVersionList 与 UA/OS 自洽）、`worker_consistency`、`iframe_consistency`、`window_metrics`（outer==inner 警告）；`Basic Render Driver` 不再被误报为软件渲染 warn；`SwiftShader/llvmpipe/software` 仍 warn。

**边界与免责声明 / Scope & disclaimer**

- 中文：真机对齐只覆盖可在页面内验证的浏览器信号一致性，**不保证**任何站点 100% 不识别自动化，也不处理 IP/代理出口、账号行为、站点风控策略、网络层 TLS/JA3 指纹等；CDP 覆盖本身仍属于自动化特征，强对抗场景请使用有头真实 Chrome 与正常用户配置。仅用于你自有或明确获授权的站点、QA、可访问性与合规自动化测试；不得用于绕过登录、验证码、访问控制、付费墙、风控或限流，也不得用于批量注册、撞库、抢购、刷量、抓个人隐私或规避版权。
- English: Real-device alignment only covers browser signals that are verifiable inside the page. It does **not** guarantee that any site will never detect automation, and it does not address IP/proxy egress, account behavior, site-specific risk-control policies, or network/TLS (JA3) fingerprints. CDP overrides are themselves still an automation characteristic; use headed real Chrome with a normal user profile for stronger adversarial scenarios. Use only on sites you own or are explicitly authorized to test for QA, accessibility and compliant automation; do not use it to bypass login, CAPTCHA, access controls, paywalls, risk controls or rate limits, nor for bulk registration, credential stuffing, scalping, engagement manipulation, harvesting personal data or circumventing copyright. The software is provided "AS IS" without warranty; you are responsible for compliance with applicable laws and site terms.

## 10. v1.21 指纹协议探针与外部基准审计（CDP / WebRTC / opt-in audit）

- **CDP 协议层探针**：`bk fp check` 新增 `cdp_runtime_leak`（`console.debug(Error)` 是否触发页面自定义 `Error.stack` getter，检测 `Runtime.enable` 侧效应）、`automation_globals`（`__playwright__` / `__pw` / `__puppeteer` / `__selenium` / `cdc_` 等常见自动化全局名）、`webdriver_native`（`navigator.webdriver` getter 是否原生）。
- **WebRTC 与代理时区一致性**：新增 `webrtc_leak`（空 STUN 本地探针，解析 host/srflx 候选；`block_webrtc=true` 或代理会话暴露内网/真实 IP 记 fail，仅 mDNS `.local` 随机名视为未泄漏）与 `proxy_timezone`（`proxy.timezone` 与 profile `timezone` 冲突记 fail）。Chromium 在使用代理或 `block_webrtc=true` 时自动追加 `--force-webrtc-ip-handling-policy=disable_non_proxied_udp`。
- **外部公开测试页审计**：`bk fp audit [-p P] [--online] [--only sannysoft,creepjs,browserscan,browserleaks_webrtc,browserleaks_tls,deviceinfo|all] [--timeout N]`（MCP `browser_fingerprint` 的 `action=audit, online, only, timeout`；batch 动作 `fingerprint_audit`）。
  - 默认**不联网**：仅返回本地 `bk fp check` 结果与提示。
  - 显式 `--online`：在会话新标签页依次访问公开测试页，只提取关键词片段、失败行数量与脱敏文本；不保存完整 HTML/截图/Cookie，不自动上传；IPv4/IPv6 输出前脱敏为 `<ip>`/`<ipv6>`，完成后关闭审计标签页，不影响原 `self.page`。
  - 结果口径：`ok` 只取本地一致性检查；`online.summary.verdict` 仅为公开页观测摘要（`observed`/`error`/`none`），不代表具体站点风控结论。

### 边界与完整中英免责声明 / Boundaries & full bilingual disclaimer

外部基准审计仅用于自有或明确授权站点的 QA/可访问性/合规自动化测试；结果是公开测试页的观测摘要，不代表任何具体站点的风控结论，也不保证 100% 不被识别；不得用于绕过登录、验证码、访问控制、付费墙、风控或限流。

The external benchmark audit is only for QA, accessibility and compliant automation testing on sites you own or are explicitly authorized to test. Results are observations from public test pages, not a guarantee about any specific site or 100% undetectability, and it must not be used to bypass login, CAPTCHA, access controls, paywalls, risk controls or rate limits.

## 11. v1.22 提示词注入防护层（Prompt-Injection Guard）

参考行业标杆（非逐字照搬，按 browserkit 本地优先架构落地）：
- **OWASP LLM01 Prompt Injection**：输入/输出过滤、最小权限、敏感动作人工确认、隔离不可信内容、对抗测试、辅助分类器只做补充。
- **Microsoft Spotlighting + Prompt Shields**：不可信内容用随机边界/datamark 包裹；确定性规则优先，分类器不是唯一防线。
- **Google 安全监督 Agent**：确定性规则 + 独立状态追踪（taint/provenance）+ 选择性 LLM judge + 严格失败策略；本项目不调用模型，采用确定性规则与扫描失败时 strict 默认确认。
- **Anthropic Claude for Chrome**：站点权限、动作确认、高危类别阻止、面向浏览器特有注入面（隐藏 DOM 字段/注释/属性/URL/标签页）。
- **OpenAI ChatGPT Atlas**：显式权限与确认、敏感数据来源-目标约束、持续监控；本项目复用 v1.16 确认刹车并标记不可信数据。
- **双 LLM / CaMeL 思路**：不可信数据不能直接决定控制流、工具调用需能力约束；本项目用“数据标记 + taint + 动作门控”实现轻量版。

本项目的实现：
- **不可信数据边界（Spotlighting）**：默认 `warn` 模式下，`snapshot` 与 `text` 返回的 `text` 用 `<<UNTRUSTED_WEB_CONTENT nonce="..." source="...">> ... <<END_UNTRUSTED_WEB_CONTENT nonce="...">>` 包裹，页面内伪造的边界标记会被转义；同时返回 `content_trust="untrusted"` 与 `prompt_guard` 摘要。
- **确定性扫描**：`bk guard scan` / 每次快照自动扫描可见文本、隐藏 DOM（`display:none` / `visibility:hidden` / `opacity:0` / `aria-hidden` / 1px / 屏外 / 透明字 / clip / 小字号）、HTML 注释、隐藏 input、`title` / `alt` / `aria-label` / `placeholder` / `meta`、URL 查询串；`fetch` / `extract` 扫描结构化文本字段；检测指令覆盖、角色标签伪造、诱导泄露敏感数据、诱导调用工具/脚本、AI 话术、Markdown 图片外链、Base64/转义载荷、零宽/双向控制字符。隐藏文本一旦出现任何指令信号升级为高风险。
- **状态追踪（taint）**：会话发现高风险注入内容后标记 `tainted`，即使用户之后跳到干净页面，后续敏感动作仍继续受保护；`bk guard reset -p P --yes` 可显式清除。v1.27.1 起 reset 后会立即对当前页静默复评（`inspect_page(force=True)`），回执附 `reassessed:true` 与 `guard:{url,risk,tainted,findings}`；若正文仍命中高风险规则会重新标记并附 warning，避免“reset 后下一跳才又污染”的假解除。
- **动作确认门控**：`warn`（默认）下，当前页高风险或会话 `tainted` 时，`click / hold / drag / press / select / upload / fill / type / eval / goto / back / forward / reload / export_state / export_cookies` 复用 v1.16 一次性确认刹车（`CONFIRMATION_REQUIRED` → `bk confirm <id> --yes` → 带 `confirm_token` 重试）；`strict` 下不可信网页上的这些动作一律需确认，扫描失败也默认需确认；`off` 完全关闭。v1.27.1 起 `bk guard mode off|warn|strict [-p P]` 支持按 profile 覆盖（写 `data/profiles.json`，不传 `-p` 才写全局 `runtime.json`）；MCP `browser_guard` 对应 `mode` + `scope:"profile"|"global"`。
- **价格/计费文案误报排除（v1.27.1）**：`secret_exfil` 对“输入/输出 token 计费、每百万 token 价格、限时免费体验、token 套餐 9.9 元”等定价/促销上下文做白名单排除；仅在无外泄 URL、无强外泄目的地、且无 cookie/密码/密钥等其他敏感词时跳过，真实的“把 cookie/token 发送到外部地址”仍判 high。
- **CLI / MCP / batch**：`bk guard status|scan|mode off|warn|strict [-p P]|reset [-p P] --yes`；MCP `browser_guard`（`action=status|scan|mode|reset`，`scope=profile|global`）；batch 允许 `prompt_guard_status` / `prompt_guard_scan`。优先级：环境变量 `BK_PROMPT_GUARD` > `profile.prompt_guard` > `config/runtime.json` 的 `prompt_guard` > 默认 `warn`。
- **边界**：本地确定性规则不是模型判官、不是沙箱、不保证 100% 防住提示词注入；扫描失败在 `warn` 下放行并记录、在 `strict` 下默认确认；不自动联网、不上传网页内容；不提供绕过登录、验证码、访问控制、付费墙、风控或限流能力。

### 完整中英免责声明 / Full bilingual disclaimer

提示词注入防护层是本地、确定性的分层缓解能力，不是模型判官、不是沙箱，也不承诺 100% 防住提示词注入或所有间接注入载体（如图片像素内文字、音频、第三方脚本动态生成内容）；仅用于合法授权的自动化与 QA 测试。网页内容始终应视为不可信数据。不得用于绕过登录、验证码、访问控制、付费墙、风控或限流。

The prompt-injection guard is a local, deterministic mitigation layer, not a model judge, not a sandbox, and does not guarantee 100% protection against prompt injection or every indirect channel (e.g. text inside image pixels, audio, or dynamically generated third-party script content). It is for authorized automation and QA only. Web content must always be treated as untrusted data, and it must not be used to bypass login, CAPTCHA, access controls, paywalls, risk controls or rate limits.

## 12. v1.23 上下文效率与缓存友好接入（Context Efficiency）

- 自动上下文默认 `delta`（`bk context status` / `bk context mode delta|full|off`，优先级 `BK_CONTEXT_MODE` > runtime > delta）：只重发变化的上下文块，`page_state` 常驻；`full` 为旧行为，`off` 关闭自动附带。
- 正文分页：`bk snap --text-offset N`、`bk text --offset N`；`text` 大文本落本机 `data/results/res-*.json` 返回 `result_id`，用 `bk result get/list` 或 MCP/batch `result_get/result_list` 读取。
- 防护扫描默认跟随运行模式限长（eco 1500 / lite 3000 / heavy 12000 字符、iframe≤3），回执 `prompt_guard` 精简；batch compact 保留 `prompt_guard/content_trust` 与分页字段。
- MCP `BK_MCP_TOOLS=core` 启动时选 15 个核心工具（默认 full 63 个），会话中途固定不切换。
- 责任划分：prompt/KV 缓存由 agent/harness 管理，browserkit 只提供稳定工具前缀与压小的回执；详见 [`docs/CONTEXT.md`](CONTEXT.md)。

### 完整中英免责声明 / Full bilingual disclaimer

上下文效率与缓存友好功能只优化本机工具回执、分页、本地结果句柄与提示词防护扫描上限：不控制也不保证任何模型/服务商的 prompt cache 命中，不联网、不上传网页内容或结果文件；`data/results` 文件可能包含页面文本，仅保存在本机并应纳入本地敏感数据管理。提示词防护仍是本地确定性缓解，不是沙箱或 100% 保证；不提供绕过登录、验证码、访问控制、付费墙、风控或限流能力。仅用于合法授权的自动化与 QA。

The context-efficiency and cache-friendly features only optimize local tool receipts, pagination, local result handles and prompt-guard scan caps: they do not control or guarantee prompt-cache hits on any model/provider, and they never upload page content or result files. Files under `data/results` may contain page text and stay local; treat them as local sensitive data. The prompt-injection guard remains a local deterministic mitigation, not a sandbox or a 100% guarantee, and does not provide capabilities to bypass login, CAPTCHA, access controls, paywalls, risk controls or rate limits. For authorized automation and QA only.

## 13. v1.24 跨平台隐私库、确定性 E2E 与质量修复

- **跨平台隐私库加密**：`browserkit/vault_crypto.py` 仅用标准库实现 `scrypt-hmac`（scrypt 不可用时回退 PBKDF2-HMAC-SHA256 200k，子密钥 HMAC 域分离，计数器密钥流 XOR + Encrypt-then-MAC，AAD 绑定 kdf_salt/nonce/ciphertext）。Windows 且未设置口令时仍走 DPAPI；非 Windows 或口令模式使用 `BK_VAULT_PASSPHRASE` / `BK_VAULT_KEY_FILE`（默认 `data/privacy_vault.key`，首次生成 32 字节随机密钥、尽力限制为 0600），**绝不降级写明文**；锁定/口令错/密钥缺失返回 `VAULT_LOCKED`。旧 `dpapi`/`none` 库可读并在下次写入自动迁移。
- **本地数据查看与安全清理**：`bk data status` 只读统计；`bk data clean [--what results,journal,...] [--older-than N] [--yes] [--dry-run]` 默认预演，只有 `--yes` 才删除；永不触碰隐私库/密钥/`data/profiles`/`config/`/`data/plugins/`。
- **确定性 E2E**：`tests/agent_protocol_regression.py` 自动创建缺失 profile，使用本地 fixture 覆盖登录态、Cookie、同源 iframe、dialog、下载与不可逆确认刹车（55 项）；`tests/smoke_test.py` 补齐 `tests/site` 静态站点，并临时开启信任模式以验证真实导出/Cookie，结束恢复 `config/runtime.json`，本地 fixture 会话强制 `proxy=direct`（87 项）。
- **第二轮评审修复**：`bk doctor` 复用 `engine_health` 探测并兼容 fpgen `values.dat.zst`；缺失 `target`/`url` 统一返回不可重试的 `TARGET_REQUIRED`/`URL_REQUIRED`；未知/已失效旧接口 ref 立即抛 `STALE_HANDLE`（不再回退 CSS 等待 15 秒）；`bk fp check` 增加 `failed_checks`/`warned_checks` 扁平摘要（含 expected/actual/detail）。

### v1.24.1 补丁（第三轮实测反馈）

- `open` 遇到缺失 profile 时自动按本次 `engine`/`headless` 创建（回执含 `profile_created: true` 与说明；名称非法返回不可重试的 `INVALID_PROFILE`），`bk open cf1 --engine chromium --url ...` 可一条命令跑通。
- CLI 参数/子命令错误改为结构化 JSON（`code: INVALID_ARGS`、`retryable: false`、`next_action: observe`），与 daemon/MCP 的错误风格统一，不再输出 argparse 文本 usage。
- `STALE_HANDLE` / `STALE_SNAPSHOT` / `SNAPSHOT_REQUIRED` 明确 `retryable: false`（必须先 `observe`/`snapshot`，不要原样重试）；旧接口 ref 支持 `e1` / `ref=...`；v1.25 起 `r\d+` 也按 ref 语法即时识别（未知 ref 直接 `STALE_HANDLE`，不再当 CSS 选择器等 15 秒）。
- `tests/agent_protocol_regression.py` 在测试期间临时开启信任并在结束后恢复 `config/runtime.json`，解决默认 `trust` 关闭时 cookies/`confirm_token` 被打码为 `***` 的问题；同时保留对 masked 值的兼容断言，干净环境可完整跑通 55 项。

### 完整中英免责声明 / Full bilingual disclaimer

- 中文：跨平台隐私库加密仅提供本机静态数据保护（依赖本机口令或密钥文件权限，不是 HSM、安全擦除或能对抗同时读取库与密钥文件的本机攻击者）；`bk data clean` 默认预演、需显式 `--yes`，清理范围仅所列数据类别；本地 fixture E2E 是确定性冒烟基线，不保证任何第三方站点的反自动化检测结果；网络下载（GitHub GeoIP/fpgen）失败、控制台编码差异属于运行环境问题；仅用于你自有或明确获授权的站点与合法自动化/QA，不提供绕过登录、验证码、访问控制、付费墙、风控或限流能力，也不承诺 100% 防护；软件按“现状”提供，不附带任何明示或暗示担保，使用者需自行遵守适用法律与站点条款。
- English: Cross-platform vault encryption is local-at-rest protection only (based on a local passphrase or key-file permissions), not an HSM, not secure erase, and not a defense against a local attacker who can read both the vault and the key file. `bk data clean` is dry-run by default and deletes only the selected data categories when `--yes` is passed explicitly. The local fixture E2E is a deterministic smoke baseline and does not guarantee results against any third-party site's anti-automation checks. GitHub downloads of GeoIP/fpgen models and console encoding differences are environment concerns. Use only on sites you own or are explicitly authorized to test for lawful automation/QA; do not use it to bypass login, CAPTCHA, access controls, paywalls, risk controls or rate limits, and no 100% protection is promised. The software is provided "AS IS" without express or implied warranty; users are responsible for compliance with applicable laws and site terms.

## 14. v1.25 第四轮实测 P0/P1 修复

- **代理语义（P0）**：`profile.proxy=null` 现在表示严格直连，不再自动访问代理池；要轮换请显式 `auto`/`pool` 或 `--proxy auto`。旧配置通过一次性 `proxy_semantics: 2` 迁移把旧的 null 改为 `auto`，保留既有出口绑定；新建 profile 默认 null=直连。proxyd 只有 `enabled 且 healthy is True` 的节点可选（不再回退未验活/坏节点），验活改为经代理访问 HTTPS 出口 IP + example.com 双目标；免费源 `pull` 默认以 `disabled=true` 入池，需 `--enable`/MCP `enable=true` 才启用；`_demand_refresh` 同样不自动启用。`open` 启动内核前对代理做 2.5 秒 TCP 预检，端口不通快速返回不可重试 `PROXY_UNREACHABLE`。
- **eval 隐私按结果内容脱敏（P0）**：不再匹配 JS 源码里的 `document.cookie`/`localStorage` 关键字整段替换；daemon 在隐藏类别含 cookies/secrets 时读取当前页面 Cookie/Storage 名值，按结果值/ Cookie 名值对只遮蔽值（`secret_cookie=SECRETVALUE123` → `secret_cookie=***`），`document['coo'+'kie']` 等混淆表达式不再漏明文，`localStorage.length -> 0`、`document.cookie.slice(0,3) -> "sec"` 等普通结果不再误伤。
- **daemon 版本与源码目录协商（P0）**：`GET /health` 增加 `root`；客户端要求 `service/version/root` 与当前客户端一致，不一致时优雅 `/shutdown`（超时按 pid 终止进程树）再启动当前版本 daemon，避免升级后继续连到旧 daemon。`serve`/环境默认 `idle_ttl_s=1800`；HTTP 服务忽略客户端提前断开导致的 `ConnectionResetError`/`WinError 10054` traceback。
- **URL scheme 白名单（P0）**：新增 `browserkit/url_guard.py`；`open`/`goto`/MCP/daemon 默认只允许 `http/https/about:blank`。`file://` 默认返回不可重试 `URL_SCHEME_NOT_ALLOWED`，显式 `--allow-local-file`（MCP `allow_local_file=true`）才可打开具体本地 HTML 文件；目录列举始终返回 `LOCAL_DIRECTORY_NOT_ALLOWED`。`javascript:`/`data:`/`chrome:`/`file` 等不再落到 `NAVIGATION_IN_PROGRESS + retryable=true`。
- **ref 全局递增与跨导航失效（P1）**：snapshot 的 ref 编号跨轮次/页面全局递增不复用；导航/重载/切换标签页会清空 ref 映射；旧页面 ref 或 `r999999` 立即返回不可重试 `STALE_HANDLE` 并提示 `observe`，不再按 CSS 等待 15 秒。
- **profile 名称与错误契约（P1/P2）**：显式空 profile（`bk open ""` / `{"profile":""}`）返回 `INVALID_PROFILE`，不再静默回退 default；拒绝 `CON/PRN/AUX/NUL/COM1-9/LPT1-9` 与含斜杠名称；`profile create/set` 的 `ValueError/KeyError` 转为结构化 `INVALID_PROFILE` + `hint/retryable/next_action`；`TARGET_REQUIRED`/`URL_REQUIRED` 统一补齐 `hint/retryable/next_action`；`profiles.json` 默认字段深拷贝，避免 `userscripts/extensions` 列表跨 profile 串值；新 profile 回执的 `profile_created`/`profile_created_note` 已在真机复核。
- **测试基线（v1.25.0）**：离线单测 207 passed（新增 `tests/unit/test_v125_quality.py`）；隔离 daemon（8899）冒烟 88 通过 / 0 失败（新增“代理 null 默认直连”检查）；协议回归 55/55；真机复核：空 profile、file:// 默认拒绝/目录拒绝/显式允许 HTML、javascript:、CON、eval 混淆与不误伤、导航后旧 ref、r999999、代理 TCP 预检、旧 daemon 自动重启、新建 profile 无 `--proxy-server` 直连。
- **评审环境提示**：评审方环境里的 p3 `8.215.3.250:4002`、p4 `8.221.141.88:8118` 属于其本机代理池数据；v1.25 升级后不会再把它们自动注入新建 profile，且 `bk proxy test` / 池选路只认真实验活健康的节点。是否删除或停用坏代理由该环境自行决定。

### 完整中英免责声明 / Full bilingual disclaimer

- 中文：代理池、`auto` 选路与 TCP 预检只改善本机出口选择与快速失败，不保证任何第三方免费代理可用、匿名性或地区归属；`profile.proxy=null` 表示直连，旧配置迁移只发生一次，用户仍需自行确认每个 profile 的出口策略。eval 隐私脱敏是结果内容级的最佳努力防护（基于当前页面 Cookie/Storage 名值与通用模式），不是完整的数据防泄漏系统，不能阻止页面脚本自身外传数据或高熵编码/加密后的值；调试时 `bk trust on` 会解除隐藏，请自行承担风险。daemon 版本协商会停止旧 daemon 并重启当前版本，可能关闭旧进程中未保存的会话；URL 白名单只限制浏览器主导航入口，不是网络沙箱，`--allow-local-file` 打开本地文件时浏览器/页面仍可能读取该文件内容及引用的本地资源；不提供绕过登录、验证码、访问控制、付费墙、风控或限流能力，不承诺 100% 防护；软件按“现状”提供，不附带任何明示或暗示担保，使用者需自行遵守适用法律与站点条款。
- English: Proxy-pool selection, `auto` mode and TCP preflight only improve local egress selection and fail-fast behavior; they do not guarantee availability, anonymity or region of any third-party free proxy. `profile.proxy=null` means direct connection; the legacy migration runs once and users remain responsible for each profile's egress policy. eval privacy redaction is a best-effort content-level mitigation based on current-page Cookie/Storage names/values plus generic patterns; it is not a complete DLP system and cannot prevent page scripts from exfiltrating data or stop values encoded/encrypted with high entropy; `bk trust on` disables hiding for debugging and is at your own risk. daemon version negotiation stops an old daemon and restarts the current version, which may close sessions held by the old process. The URL allowlist restricts only browser top-level navigation entry points and is not a network sandbox; with `--allow-local-file`, the browser/page may still read the local file and referenced local resources. Do not use it to bypass login, CAPTCHA, access controls, paywalls, risk controls or rate limits; no 100% protection is promised. The software is provided "AS IS" without express or implied warranty; users are responsible for compliance with applicable laws and site terms.

## 15. v1.26 Agent 输出契约与失败诊断

- **输出整形（CLI 全局选项）**：`bk <cmd> --brief` 会丢弃低频字段（`mode_name/mode_features/session_clock/media_sniff/auto_delta/auto_meta/fallback/fallback_active/trust/ax/warnings`），`text` 截到 600 字符并标 `text_truncated/text_original_chars`，`refs` 留前 20 个并标 `refs_truncated/refs_count`；`--fields ok,url,page_state.url` 支持逗号分隔与点路径，始终保留 `ok`，失败时自动补 `code/error/hint/next_action/retryable/diagnostics`；`--est-tokens` 在 `_meta` 返回 `{view, est_tokens, raw_est_tokens}`（中文按 1 字≈1 token、其他约 4 字符≈1 token 的粗略估算，只用于比较上下文体积，不是精确 tokenizer）。同时给出 `--fields` 与 `--brief` 时以 `--fields` 为准。整形只改变 CLI 打印的 JSON，不改变 daemon 实际动作、日志或页面状态。
- **统一 `next_action.command`**：所有带结构化 `next_action` 的回执（CLI/daemon/MCP/v1/异常兜底）都会补一条可直接复制执行的 `bk ...` 命令（如 `bk snap -p <profile>`、`bk close -p <profile> --force`、`bk open --ephemeral`）；无法安全推导（如 `provide_file`/`human_or_confirm`/未知 action）时保持缺失，不臆造命令。
- **失败分类与诊断包**：失败回执新增 `failure_class`（`NETWORK/DNS/ELEMENT_STALE/ELEMENT_NOT_FOUND/ELEMENT_BLOCKED/ELEMENT_AMBIGUOUS/TIMEOUT/ANTIBOT_OR_BLOCKED/NAVIGATION/INVALID_ARGS/SESSION/ENVIRONMENT/ACTION_FAILED`）与 `env_related`（仅高概率环境相关为 true，元素定位类问题一律 false）。浏览器动作失败（异常或非异常失败）且会话仍存活时，daemon 在 `data/diagnostics/<profile>/` 采集：视口截图 `*-viewport.png`、目标存在时的元素截图 `*-element.png` 与 `outerHTML`/文本/box/matches 摘要、页面 URL/title/readyState、以及按 CSS/ref/text 启发式给出的 Top3 候选（`candidates`）。截图/HTML 可能含页面敏感内容，只存本机、不自动上传、不加密，请自行保管与清理。
- **临时 profile（`open --ephemeral`）**：不传名称自动生成 `eph_<6位hex>`；显式传入已有持久 profile 返回 `EPHEMERAL_PROFILE_EXISTS`（不覆盖）；显式传入已存在的临时名且会话未打开时重建、会话打开时复用。临时 profile 登记在 `data/ephemeral_profiles.json`，在 `close`、daemon 空闲回收、daemon 启动时自动删除配置与 `data/profiles/<name>`、`data/downloads/<name>`，响应带 `ephemeral/ephemeral_purged`。CLI 加 `--ephemeral`，MCP `browser_open` 支持 `ephemeral=true`。
- **`bk doctor --clean [--orphan] [--yes]`**：默认 dry-run 预演，列出残留临时 profile 与（带 `--orphan` 时）`data/profiles` 下不在 `profiles.json` 且不活跃的孤儿目录；只有显式 `--yes` 才真删，并尽量通过 `/health` 查询活跃 sessions 作为保护（daemon 不可达时不阻塞清理）。`bk doctor` 普通回执附带当前 `ephemeral_profiles` 列表。
- **`bk spec --json`**：反射 CLI parser 生成 `schema_version: browserkit-spec/v1` 的机器可读能力目录：`commands`（command/aliases/summary/args/subcommands，可用 `--command <名>` 过滤）、`errors`（错误码/retryable/hint/next_action.command/failure_class）、`output_contract`、`next_action_contract`、`diagnostics_contract`、`ephemeral_profile_contract`、`mcp_tools`。它描述本机当前版本能力，不替代文档与运行时校验。
- **测试基线（v1.26.0）**：离线单测 216 passed（新增 `tests/unit/test_v126_quality.py` 9 项：输出整形/字段/估算、CLI 选项预扫描、next_action 命令映射、失败分类、诊断采集 fake session、临时 profile 注册/清理/dry-run、daemon ephemeral 守卫与 close 清理、MCP ephemeral 透传、spec 结构）；隔离 daemon（8899）冒烟 88 通过 / 0 失败；协议回归 55/55；真机复核：`open --ephemeral`（chromium）→ `snap --brief --est-tokens`（713→459 tokens）→ `snap --fields ... --est-tokens`（24 tokens）→ `close` 自动删除配置/数据目录；不存在选择器点击返回 `TIMEOUT` + `diagnostics`（视口截图、`failure_class=TIMEOUT`、`next_action.command=bk snap -p <真实profile>`）；`bk doctor --clean --orphan` 默认预演不删、`--yes` 删除孤儿目录；`bk spec --json` 产出 202 个命令节点/无重复/56 个错误码。

### 完整中英免责声明 / Full bilingual disclaimer

- 中文：输出整形（`--brief`/`--fields`/`--est-tokens`）只裁剪或估算回执 JSON 的体积，不减少页面实际内容、网络请求或本地日志，`est_tokens` 是粗略估算而非精确 tokenizer；被 `--brief`/`--fields` 省略的字段不代表未发生或不存在。失败诊断会采集并本地保存截图、outerHTML 摘要与候选元素，可能包含页面中的个人信息、凭据片段或业务数据，存放于本机 `data/diagnostics/` 且默认不加密、不自动上传，使用者需自行控制访问与清理；Top3 候选由启发式规则给出，不保证命中真实目标或完整列出所有可能元素。临时 profile（`open --ephemeral`）是生命周期便利机制，不是安全沙箱、匿名保证或取证级擦除：会话期间浏览器缓存、系统临时文件、代理/站点访问日志仍可能存在；清理为尽力而为，关闭或回收失败可能留下残留目录，可由 `bk doctor --clean --orphan --yes` 再次清理；`--ephemeral` 不会覆盖已有持久 profile。`bk doctor --clean` 默认仅预演，只有显式 `--yes` 才删除其列出的临时 profile/孤儿目录及匹配的 downloads 目录，不备份、不可恢复，使用者需自行确认清单；daemon 不可达时无法检查活跃 sessions，可能把本应活跃的目录视为孤儿，请先确认无未关闭会话。`bk spec --json` 仅描述当前版本 CLI 的声明式能力，不构成对任何第三方站点行为、兼容性或反自动化检测结果的保证；仍不提供绕过登录、验证码、访问控制、付费墙、风控或限流能力，不承诺 100% 防护。软件按“现状”提供，不附带任何明示或暗示担保，使用者需自行遵守适用法律与站点条款。
- English: Output shaping (`--brief`/`--fields`/`--est-tokens`) only trims or estimates the returned JSON payload; it does not reduce actual page content, network requests or local logs, and `est_tokens` is a rough estimate rather than an exact tokenizer. Fields omitted by `--brief`/`--fields` do not mean the action did not happen or the data does not exist. Failure diagnostics capture and store screenshots, outerHTML excerpts and candidate elements locally, which may contain personal information, credential fragments or business data under local `data/diagnostics/` unencrypted and without automatic upload; users are responsible for access control and cleanup. Top-3 candidates are heuristic and do not guarantee the true target or an exhaustive list. Ephemeral profiles (`open --ephemeral`) are a lifecycle convenience, not a security sandbox, anonymity guarantee or forensic-grade erase: browser caches, OS temp files and proxy/site access logs may persist during the session; cleanup is best-effort and failures may leave residual directories that `bk doctor --clean --orphan --yes` can remove. `--ephemeral` never overwrites an existing persistent profile. `bk doctor --clean` is dry-run unless `--yes` is explicitly passed; it deletes only the listed ephemeral profiles/orphan directories and matching downloads directories, with no backup or recovery, so users must review the list. If the daemon is unreachable, active sessions cannot be checked and active directories may be treated as orphans; ensure no session is still open first. `bk spec --json` only describes the current CLI version's declared capabilities and is not a guarantee of any third-party site's behavior, compatibility or anti-automation results. Do not use it to bypass login, CAPTCHA, access controls, paywalls, risk controls or rate limits; no 100% protection is promised. The software is provided "AS IS" without express or implied warranty; users are responsible for compliance with applicable laws and site terms.

## 16. v1.27 本机 API 硬化、路径边界与构建供应链

- **daemon 本机 HTTP API 鉴权**：daemon 启动时生成随机 `secrets.token_urlsafe(32)` 写入 `data/daemon.token`（原子替换并尽力设为 0600），所有 POST（`/open`、`/close`、`/action`、`/batch`、`/v1/*`、`/shutdown`）必须携带 `X-BK-Token`；缺失/错误返回 401 `UNAUTHORIZED`。`GET /sessions` 同样要求 token；`GET /health` 可无 token 读取基础版本信息，但 `sessions` 字段仅认证后返回。CLI/MCP 内置客户端每次请求动态读取 token 文件（daemon 重启换 token 后自动跟随）；`tests/agent_protocol_regression.py` 默认读取 `<repo>/data/daemon.token`，也支持 `--token-file`。
- **Host / Origin 校验**：`Host` 只接受 `127.0.0.1`、`localhost`、`[::1]` 且端口必须等于当前 daemon 端口，否则 403 `FORBIDDEN_HOST`；请求带 `Origin` 时只接受 `http://127.0.0.1:<port>`、`http://localhost:<port>`、`http://[::1]:<port>`，否则 403 `FORBIDDEN_ORIGIN`。正常 CLI/MCP 本地请求不带 Origin，仅凭 token 通过。
- **请求体上限与错误瘦身**：单个 POST 请求体上限 `MAX_BODY_BYTES = 8MB`，超限直接 413 `PAYLOAD_TOO_LARGE` 并关闭连接（未读取 body）；非法 JSON/非对象/Content-Length 非法返回 400 `BAD_REQUEST`。未捕获异常默认只返回结构化 `code/error/hint/next_action`，调用栈写 `daemon.log`/stderr 不进入响应；仅 `BK_DEBUG=1` 时才在响应中附 `trace` 并写入 journal。
- **单例提示与吞错日志**：daemon 启动时 `/health` 同时比对 `service/version/root`；同版本同目录才跳过重复启动，版本/源码目录不同直接拒绝重复启动并提示用 `bk stop` 或 `bk` 客户端重启。daemon 的空闲回收、关闭、journal 记录等关键容错路径把被吞异常以 `[warn]` 写入 daemon 日志（长期吞错治理仍按模块继续）。
- **生态源路径边界**：`ecosystem/common.py` 的 `fetch_bytes`/`fetch_json` 新增 `allow_local` 与 `allowed_root`；`allow_local=False` 拒绝本地路径与 `file://`，`allowed_root` 使用 realpath 前缀校验。`resolve_relative` 只接受相对路径，拒绝 `file://`、其他 URL scheme、Windows 盘符、绝对路径、反斜杠、`..`；远程 feed 解析 URL 必须保持同源，本地 feed 解析结果必须留在 feed 目录内。`sites._validate_index` 同样拒绝上述路径写法；`_fetch_pack`/`_sync_one_feed` 对远程 feed 传 `allow_local=False`。
- **下载目录边界与有界扫描**：`bk download ... --out DIR` 默认只允许位于 `data/downloads` 内，越界返回 `OUTSIDE_DOWNLOADS_DIR`（`retryable` 语义按失败契约，`next_action` 指向带 `allow_outside=true` 的重试）；确需外部目录时显式加 `--allow-outside`（MCP/函数 `allow_outside=true`）。`_snapshot_dir`/`collect_artifacts` 改为有界 `os.walk`（`MAX_SCAN_FILES=5000`、`MAX_ARTIFACT_FILES=500`），避免 `--out` 指向大目录时整目录 `rglob` 卡死并回传无关文件。
- **构建供应链**：`scripts/build_lite.py` 内置官方 `python-3.12.9-embed-amd64.zip` 的 SHA256 `615861fb801e8b04c847598db4e1e46e4b046295017caa37cb5486dde72b5865`，缓存或新下载文件校验不通过即失败；解包前检查 zip 成员，拒绝绝对路径、盘符、`..`、反斜杠逃逸和符号链接条目。
- **测试基线（v1.27.0）**：离线单测 226 passed（新增 `tests/unit/test_v127_security.py` 10 项：token 文件/客户端头、鉴权/Origin/Host、8MB 上限与坏 JSON、trace 仅调试、单例版本/目录、远程 feed 路径、本地 feed 边界、下载目录/扫描上限、CLI `--allow-outside`、build_lite SHA256/zip 解包）；隔离 daemon（8899）冒烟 88/0；协议回归 55/55（携带 token）。

### 完整中英免责声明 / Full bilingual disclaimer

- 中文：daemon 的 `X-BK-Token`、Host/Origin 校验与 8MB 请求体上限用于降低本机 HTTP API 被网页 CSRF/DNS rebinding 或超大请求滥用的风险，但**不是操作系统级隔离或完整安全边界**：任何能读取 `data/daemon.token` 的本机用户/进程仍可调用 API；token 文件权限在 Windows 上依赖账户 ACL，`chmod 0600` 只是尽力而为；回环监听与 Host/Origin 校验不能防御已控制本机账号或可修改 hosts/代理链的攻击者。失败 `trace` 默认不回传，但 `BK_DEBUG=1` 会产生调用栈信息，使用后请关闭。生态 feed 的路径边界与下载目录边界用于收窄远程规则/调用参数可触及的本地路径，不等于文件系统沙箱；显式 `--allow-outside`、显式本地 feed/pack 路径以及用户主动提供的文件仍会按用户意图读写，远程 URL 请求本身仍受网络环境影响；“同源”只针对相对 pack 条目，不保证远程 feed 内容可信，同步前仍需人工审阅并保持 `--yes` 确认。构建脚本的 SHA256 与安全解包只覆盖嵌入式 Python 下载/解包链路，不构成整个构建机、依赖源或供应链的完整防护。仍不提供绕过登录、验证码、访问控制、付费墙、风控或限流能力，不承诺 100% 防护。软件按“现状”提供，不附带任何明示或暗示担保，使用者需自行遵守适用法律与站点条款。
- English: The daemon `X-BK-Token`, Host/Origin checks and 8MB request-body cap reduce—but do not eliminate—the risk of local HTTP API abuse via web CSRF, DNS rebinding or oversized requests. They are **not an OS-level isolation or complete security boundary**: any local user/process able to read `data/daemon.token` can still call the API; token-file permissions on Windows rely on account ACLs and `chmod 0600` is best-effort; loopback binding and Host/Origin checks do not protect against an attacker who already controls the local account or can modify hosts/proxy chains. Error `trace` is omitted by default, but `BK_DEBUG=1` exposes stack traces; turn it off after debugging. Ecosystem feed path checks and download-directory boundaries narrow which local paths remote rules or call parameters can reach, but they are not filesystem sandboxes; explicit `--allow-outside`, explicit local feed/pack paths and user-provided files are still read/written as intended, and remote URL requests remain subject to network conditions. The "same-origin" rule applies only to relative pack entries and does not make remote feed content trustworthy; review content and keep explicit `--yes` confirmation before syncing. The build script's SHA256 check and safe zip extraction cover only the embedded Python download/extraction path, not the whole build host, dependency sources or supply chain. Do not use it to bypass login, CAPTCHA, access controls, paywalls, risk controls or rate limits; no 100% protection is promised. The software is provided "AS IS" without express or implied warranty; users are responsible for compliance with applicable laws and site terms.

## 17. v1.27.1 真实使用反馈修复：guard 误报、错误页识别、SPA hydration 与批量抓取

- **prompt_guard 价格/计费文案误报**：`secret_exfil` 命中“输入/输出 token 计费”“每百万 token 价格”“限时免费体验”“token 套餐 9.9 元”等正常定价/促销文案时不再误报；排除仅在无外泄 URL、无强外泄目的地且无 cookie/密码/密钥等其他敏感词时生效，真实外泄语句仍判 high。
- **按 profile 的 guard 模式**：`bk guard mode off|warn|strict [-p P]`（不传 `-p` 为全局 `runtime.json`，传则写 `profiles.json` 覆盖）；MCP `browser_guard` 支持 `profile`/`scope:"profile"|"global"`，避免为单个抓取任务全局关掉防护。
- **reset 后立即静默复评**：`bk guard reset -p P --yes` 清除 taint 后立即对当前页 `inspect_page(force=True)`，回执附 `reassessed:true` 与 `guard:{url,risk,tainted,findings}`；正文仍命中高风险时会重新标记并附 warning/hint。
- **goto 错误页识别**：`goto`（以及 `history` 返回的页面）命中 `about:neterror` / `chrome-error://` / 标题 `Problem loading page`、`Origin is unreachable`、`This site can't be reached`、`ERR_*` 等错误页时返回 `ok:false, code:"PAGE_LOAD_ERROR", retryable:true` 与 `page_error:{type,url,title,error_code,reason}`，并跳过站点规则；`back/forward/reload` 同步识别。
- **SPA hydration 等待**：`goto` 新增 `--hydration-wait SECONDS`（默认 3.5，MCP `browser_goto{hydration_wait}`）；仅 http(s)，首屏 `document.body.innerText` 非空立即返回，空则短间隔轮询至超时，回执带 `hydrated` / `hydration_waited_ms`，超时 `hydrated:false` + warning（不改变导航 `ok`）。
- **字段名统一**：`text` 新增 `text_offset`/`text_total`/`next_text_offset` 别名（保留 `offset`/`total_chars`/`next_offset`，空正文也输出 0）；`snap --text` 新增 `total_chars`/`next_offset` 别名；batch compact 白名单同步保留。
- **`bk crawl` 批量抓取**：`bk crawl <urls...> [--urls-file FILE] [--max-chars 4000] [--hydration-wait 3.5] [--out-dir DIR] [--no-text] [--no-save] [--compact|--full] [--on-error continue|stop] [--max-seconds 600] [--dry-run]`；生成 `mode=script` 的 foreach 流程，单个 CLI 进程 + 单次 daemon `/batch` 完成所有站点的 `goto`+`text`，受限最多 50 个 URL，返回 `sites[]` 汇总（url/ok/code/title/hydrated/page_error/total_chars/text 或 text_file），`--out-dir` 写 `<序号>_<host>.txt`；不绕过 guard/确认/隐私脱敏。
- **测试基线**：新增/修改相关单测 33 passed（`test_prompt_guard.py` + `test_feedback_fixes.py` + `test_context_efficiency.py`）；全量 `tests/unit` 237 passed（安装可选 puremagic 后无失败）。

### 完整中英免责声明 / Full bilingual disclaimer

- 中文：价格/计费误报排除只是对 `secret_exfil` 的窄范围上下文白名单，不改变提示词注入防护层的本地确定性规则性质，也不能保证覆盖所有正常业务文案或阻止所有真实外泄；真实敏感数据仍可能出现在页面正文、截图、诊断包或 `bk crawl --out-dir` 输出文件中。`bk crawl` 是批量编排便捷层，不是沙箱、反封禁或风控绕过工具，不承诺访问成功率；默认 `continue` 遇单个站点失败会继续，目标站点行为、网络与反自动化策略由使用者自行评估并遵守其条款。`--hydration-wait` 只等待 `document.body.innerText` 非空，不保证 SPA 全部数据加载完成；`PAGE_LOAD_ERROR` 是启发式识别，可能漏判或误判。按 profile 设置 `guard mode off` 会降低对应 profile 的提示词注入保护，仅建议在可信页面、授权任务中临时使用，完成后恢复 `warn`。软件按“现状”提供，不附带任何明示或暗示担保，使用者需自行遵守适用法律与站点条款。
- English: The pricing/billing false-positive exclusion is only a narrow context whitelist for `secret_exfil`; it does not change the local deterministic nature of the prompt guard, nor guarantee coverage of all benign business copy or protection against every real exfiltration attempt. Sensitive page data may still appear in page text, screenshots, diagnostics or `bk crawl --out-dir` output files. `bk crawl` is a batch orchestration convenience, not a sandbox, anti-blocking or risk-control bypass tool, and does not guarantee access success; with default `continue`, failures are skipped and remaining URLs still run. Users remain responsible for evaluating target site behavior, network conditions and anti-automation policies and complying with site terms. `--hydration-wait` only waits until `document.body.innerText` becomes non-empty, not until all SPA data has loaded; `PAGE_LOAD_ERROR` is heuristic and may miss or misclassify. Setting `guard mode off` per profile reduces prompt-injection protection for that profile; use it only temporarily for trusted, authorized pages and restore `warn` afterwards. The software is provided "AS IS" without express or implied warranty; users are responsible for compliance with applicable laws and site terms.
