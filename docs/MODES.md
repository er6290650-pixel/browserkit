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
| 自动注入 `inject` | blockers 2 / net_apis 0 / errors 0 / ≤1KB | blockers 4 / net_apis 2 / errors 2 / ≤2.5KB | blockers 6 / net_apis 5 / errors 5 / ≤6KB |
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
| `auto_meta` | 本回合采集耗时 `ms` 与载荷字节数 `bytes` |

- 按模式限额：`eco` 不采集 iframe 媒体、不返回 API/错误明细，整包 ≤1KB；`lite` iframe 1 个、API/错误各 2 条，整包 ≤2.5KB；`heavy` iframe 3 个、API/错误各 5 条，整包 ≤6KB；超预算时按「先丢 API 明细 → 错误明细 → 媒体候选 → blockers → 可选块」逐级裁剪，保留计数与核心候选。
- 只注入摘要，绝不注入完整 DOM / 完整无障碍树 / 原始 netlog / Cookie / 密码 / 带 token 完整 URL / 截图；错误文本截断 200 字，`media_sniff` 候选 URL 截断 300 字。
- 自动注入会经过隐私过滤（`page_state.url`、`net_digest` 等），`trust.enabled=false` 时 URL query 全部脱敏。
- 代码：`session.py`（`CONTEXT_JS`/`context_summary`/`net_digest`/`errors_digest`/`downloads_digest`/`_fit_auto_context`）、`daemon.py`（`_attach_auto`）、`downloader.py`（`SNIFF_JS` 的 `place` + `summarize_resources`）、`modes.py`（`inject`/`max_frames`）。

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