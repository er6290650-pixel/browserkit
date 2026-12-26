# browserkit

**Managed browser automation for AI agents — reliable observations, self-explaining actions, reproducible browser profiles.**  
**面向 AI Agent 的受管浏览器自动化工具包 —— 可复现的浏览器环境、自解释的动作回执、可审计的本地日志。**

One command per action, one JSON per command, and every reply carries a compass (`ok / code / next_action / hint / captcha_alert`) so a *stranger* agent can drive a real browser without getting lost.  
一次命令一个动作、一次一个 JSON；返回体自带「指南针」（下一步建议、错误码、验证码提示），陌生 Agent 也能按图索骥。

> 中文简介：browserkit 驱动 Camoufox（Firefox）与 Patchright（Chromium），提供会话管理、页面观测、交互动作、下载、代理轮换、运行模式、信任模式、隐私引用库、本地偏好画像、插件生态/插件市场、v1.15 统一生态管理与声明式站点适配规则闭环、v1.16 引擎健康度/指纹趋势与不可逆动作确认刹车、v1.17 **默认关闭、纯本地、不上传仓库**的策略遥测与自我优化报告，v1.18 **批量模式 / 声明式脚本工作流 / 显式 opt-in 本地 Python 脚本**，以及 v1.19 **Lightpanda 可选外部只读抓取后端**（`bk fetch --engine lightpanda`；不打包二进制、不自动下载、AGPL-3.0 仅外部进程边界）。完整中文手册见 [`docs/SKILL.md`](docs/SKILL.md)。  
> **Version 版本：v1.19.0** · **Requirements & status 需求与状态：**[`docs/REQUIREMENTS.md`](docs/REQUIREMENTS.md)

![browserkit map](docs/media/2026-12-24-browserkit-%E5%85%A8%E6%99%AF%E5%9C%B0%E5%9B%BE.png)

## Why browserkit / 为什么选择 browserkit

| Capability / 能力 | Summary / 说明 |
|---|---|
| Observation / 页面观测 | `snap` → accessible & interactive `refs` (`e1…eN`) + text + frames + `captcha_alert`；ref 支持跨 iframe 与多种选择器 |
| Action loop / 主循环 | `open → snap → act(ref) → snap → close`；one CLI call per step（一步一调用） |
| Self-explaining / 自解释 | 每个回执带 `ok / code / next_action / hint / phase_state`；`code` ∈ `NOT_OPEN · SESSION_DEAD · SESSION_PENDING` |
| Managed profiles / 受管浏览器环境 | 每个 profile 独立持久化 cookies/storage，并保持 locale、timezone、UA、视口与代理出口一致；sticky proxy pool (`proxyd`, `:8766`) |
| Interaction pacing / 交互节拍 | 平滑鼠标轨迹、逐字节奏输入、长按与惯性滚动，适用于可访问性测试与 QA 场景 |
| CAPTCHA assistance / 验证码辅助 | 回执自动挂 `captcha_alert`；图片验证码可接可选服务适配器（需自行配置并遵守目标站条款） |
| Interfaces / 接口 | CLI · MCP (stdio) · REST (`127.0.0.1:8765`) · `/v1` Agent Protocol |
| Accessibility tree / 无障碍树 (v1.7) | `bk ax` / `bk snap --ax`：Chromium CDP `Accessibility.getFullAXTree`，其他引擎 DOM/ARIA 回退 |
| Adaptive relocation / 自适应定位 (v1.7.1) | `bk adapt save/relocate`（Scrapling 评分门控）、`bk extract`、`bk fetch` |
| Operation journal / 操作日志 (v1.7.2) | 本地 JSONL 全量日志 + `bk logs tail/stats/export/note`，复盘优化且永久脱敏 |
| Unified downloader / 统一下载器 (v1.8) | `bk download` 包装 tbx 引擎，支持路由、登录态默认关闭、资源嗅探与格式探测 |
| Media sniff / 媒体嗅探 (v1.8.2) | `media_sniff.top[].place` 标注位置；`download sniff --candidate <id>` 直下 |
| Runtime modes / 运行模式 (v1.9) | `eco` 边缘节能 · `lite` 绿色复用本机 Chrome/Edge · `heavy` 满配；`bk mode set eco\|lite\|heavy` |
| Environment check / 环境一致性自检 (v1.9, v1.20.1) | `bk fp check -p <profile>`：检查 webdriver、UA/platform、locale、时区、Client Hints、WebGL 与 profile 声明是否一致；v1.20.1 增加宿主真机屏幕基线、UA-CH 高熵字段、Worker/iframe 一致性、窗口外框检查 |
| Portable bundle / 绿色免安装包 (v1.9) | `python scripts/build_lite.py` → 约 50MB 解压即用包（内嵌 Python，不含浏览器内核，默认复用本机 Chrome/Edge） |
| Trust mode / 信任模式 (v1.10) | `bk trust show\|on [--hide a,b]\|off`；默认关闭信任 = 隐藏全部 7 类隐私；MCP `browser_trust` |
| Auto-injection / 自动注入 (v1.10) | 每回合自动带 `page_state/trust/blockers/media_sniff.place/net_digest/errors_digest/downloads_digest` |
| Privacy vault / 隐私引用库 (v1.11) | `bk privacy add/list/inject`；LLM 只看 `<bk:type:fmt:h=hash>` 引用，真值只在运行时注入；MCP `browser_privacy` |
| Local preference profile / 本地偏好画像 (v1.12) | `bk pref status/show/learn/apply/export/reset`；离线学习本地日志中的非隐私使用信号（动作/引擎/模式/下载类型/时段），输出可解释建议与免责声明；MCP `browser_preferences` |
| Plugin ecosystem & marketplace / 插件生态与市场 (v1.14) | `bk plugin search/install/enable/disable/run/new/validate/hooks/registry ...`；自动适配 agent gjb 60+ 现有工具/脚本、精选 30 条社区索引、JSON registry 聚合；MCP `browser_plugin` |
| Third-party browser ecosystem / 第三方浏览器生态 (v1.14) | 适配 Chrome/Edge 扩展（MV2/MV3 本地目录/zip/crx/本机已装 `chrome:<extid>`，chromium profile 会话内 `--load-extension` 加载）与 Tampermonkey/Greasemonkey `.user.js`（`add_init_script` + @match/@run-at 守卫）；`bk plugin extension/userscript/ecosystem`；MCP `browser_plugin` 对应 action |
| Unified ecosystem management / 统一生态管理 (v1.15) | `bk manage overview/list/show/enable/disable/remove/attach/health/report` + MCP `browser_manage`：一个入口统一管理插件/Chrome·Edge 扩展/用户脚本/声明式站点规则；离线单文件 HTML 仪表盘；风险标签仅提示非沙箱 |
| Site adaptation loop / 站点适配闭环 (v1.15) | `bk site` + `bk eco` + MCP `browser_ecosystem`：本地非隐私反馈（仅主机名计数）→ 站点规则提案 → 审核 → 本地启用 → 导出/投稿 → 社区 feed `sync --yes` 一键更新（sha256 校验/默认禁用/备份/回滚）；全链路双语免责声明，纯声明式规则禁止绕过登录/验证码/访问控制/风控/限流 |
| Engine health & fingerprint trends / 引擎健康度与指纹趋势 (v1.16) | `bk engine health -p P [--check] / matrix / history` + MCP `browser_engine`：本机引擎/浏览器可用性 + 本地指纹摘要趋势（不含 URL/标题/signals）+ 显式降级建议；`bk fp check` 自动记录摘要；绝不在会话中途静默切引擎 |
| Irreversible-action confirmation brake / 不可逆动作确认刹车 (v1.16) | `bk click ... --risk irreversible` / 目标文案启发式 → `CONFIRMATION_REQUIRED`（不执行）→ `bk confirm <id> --yes` 换一次性 `confirm_token` → 带 token 重试；MCP `browser_confirm`；绑定参数摘要、过期/重放拒绝；信任模式不绕过 |
| Local policy telemetry / 本地策略遥测 (v1.17) | `bk telemetry status / on / off / report [--days N] / clear --yes` + MCP `browser_telemetry`：**默认关闭、显式开启、纯本地、无网络、不上传仓库**；只存白名单非隐私计数（动作/耗时/成败/失败码/回执字节代理/规则 id/仅主机名），不存 URL 路径/标题/正文/输入值/Cookie/凭据；报告关联站点规则失效候选、效率与指纹趋势，仅用于用户自我优化；关闭时支持只读 journal 回退复盘 |
| Batch & script workflow / 批量与脚本工作流 (v1.18) | `bk batch run/validate`、`bk script run/validate`（JSON 声明式流程 + 显式 `--allow-code` 本地 Python 子进程）+ MCP `browser_batch` + REST `POST /batch`：一次执行多步既有动作，默认 compact 白名单回执 + 聚合结果；`mode=script` 支持 `vars/${var}/as/set/when/if/repeat/foreach` 纯 JSON 控制流；`on_error`、`max_seconds`（默认 120，上限 600）、`max_steps`（上限 100）、`final_snapshot`、`dry_run`；复用隐私脱敏/导出拦截/journal/遥测/站点规则/插件 hooks/不可逆确认刹车；`confirm` 禁止在步骤内，命中确认强制停止；MCP/daemon 永不执行本地代码 |
| Lightpanda external fetch / Lightpanda 外部只读抓取 (v1.19) | `bk fetch <url> --engine lightpanda [--wait-until ...] [--wait-ms N] [--obey-robots]` + MCP `browser_fetch` + REST `action=fetch` + batch `fetch` 步骤：可选调用**你本机自行安装**的 Lightpanda 二进制（AGPL-3.0）；执行 JS 后返回 HTML 并复用 `out/queries/show_html` 提取流程；**不随仓库/绿色包分发、不自动下载、仅 GET 只读、非 `open` 主会话引擎**；无渲染/截图/坐标点击/登录态/Cookie/扩展/反指纹；不是沙箱；`bk engine health/matrix` 的 `external_engines` 登记能力与可用性；完整中英免责声明见 `docs/LIGHTPANDA.md` |
| Real-device fingerprint alignment / 真机指纹对齐 (v1.20.1) | 无头 Chromium 自动对齐本机主屏逻辑尺寸/DPR、真实桌面窗口大小、原生 UA-CH（`platformVersion=12.0.0` 不再被降级为 10.0）和主世界/Worker/iframe 一致；`bk fp check` 增加 `host_screen/client_hints_high/worker_consistency/iframe_consistency/window_metrics`；`BK_HOST_SCREEN=1707x1067@1.5` 可手动指定基线；边界见 `docs/MODES.md` |
| Fingerprint protocol probes & online benchmark audit / 指纹协议探针与外部基准审计 (v1.21) | `bk fp check` 新增 CDP `Runtime.enable` 泄漏探针（`cdp_runtime_leak/automation_globals/webdriver_native`）与 WebRTC 候选检查（`webrtc_leak/proxy_timezone`）；Chromium 代理/`block_webrtc` 自动加 `--force-webrtc-ip-handling-policy=disable_non_proxied_udp`；`bk fp audit [--online] [--only ...] [--timeout N]`（MCP `browser_fingerprint action=audit`）默认只做本地检查，显式 `--online` 才访问公开测试页并只返回脱敏摘要（不存完整页面/截图/Cookie，不自动上传）；不承诺任何站点 100% 不识别 |
| Prompt-injection guard / 提示词注入防护 (v1.22) | 本地确定性分层防护，非模型判官：`snapshot/text` 的网页正文用随机 nonce 包裹为不可信数据（防边界伪造）；扫描可见/隐藏 DOM 文本、HTML 注释、隐藏 input、title/alt/aria/meta、URL 与 `fetch/extract` 字段；当前页高风险或会话 `tainted` 时，`click/fill/type/press/select/upload/goto/eval/export` 等敏感动作复用 v1.16 确认刹车；`bk guard status/scan/mode off\|warn\|strict/reset --yes`（MCP `browser_guard`；batch `prompt_guard_status/scan`）；仅缓解不承诺 100%，不提供绕过登录/验证码/访问控制/付费墙/风控/限流能力；完整中英免责声明见 `docs/MODES.md` 第 11 节 |
| Context efficiency & cache-friendly output / 上下文效率与缓存友好回执 (v1.23) | 自动上下文默认 `delta`（只回变化的 `trust/blockers/media_sniff/net_digest/errors_digest/downloads_digest/site_rule`；`page_state` 常驻；`bk context status/mode delta\|full\|off`；`BK_CONTEXT_MODE` 可覆盖）；`snap --text-offset` / `text --offset` 正文分页，`text` 大文本自动落本机 `data/results/res-*.json` 返回 `result_id`（`bk result get/list`、batch `result_get/result_list`）；batch compact 保留 `prompt_guard/content_trust` 与分页字段；防护扫描默认跟随运行模式限长（eco 1500/lite 3000/heavy 12000、iframe≤3）并精简 guard 元数据；MCP `BK_MCP_TOOLS=core` 启动时选 15 个核心工具（默认 full 61 个），避免中途换工具破坏 prompt cache；完整中英免责声明见 `docs/CONTEXT.md` |
| Portable vault, deterministic E2E & safe data cleanup / 跨平台隐私库加密、确定性 E2E 与数据清理 (v1.24) | 非 Windows/口令模式改用标准库 `scrypt-hmac`（Encrypt-then-MAC）加密隐私库，绝不降级写明文；`bk data status / clean --dry-run / clean --older-than N --yes` 统一查看与安全清理本地数据（默认预演，永不触碰隐私库/密钥/profiles/config/plugins）；本地 fixture E2E 覆盖登录态、Cookie、iframe、confirm/prompt、下载与不可逆确认刹车，`python tests/agent_protocol_regression.py` 可重复运行；`bk doctor` 复用引擎健康探测并兼容 fpgen `.zst` 模型；补齐 `tests/site` 冒烟站点；参数校验统一为不可重试的 `TARGET_REQUIRED/URL_REQUIRED`，失效 ref 立即返回 `STALE_HANDLE`；README 增加 10 分钟上手与插件可选依赖说明；完整中英免责声明见 `docs/MODES.md` 第 13 节 |
| Fourth-round review P0 fixes / 第四轮评审修复 (v1.25) | **代理语义**：`profile.proxy=null` 现在严格直连（不再自动注入代理池），要轮换请显式 `auto` 或 `--proxy auto`；旧配置一次性迁移为 `auto` 保留既有出口；健康检查改为经代理访问 HTTPS 出口 IP + example.com 双目标，仅 `healthy=true` 才可选，免费源拉取默认 `disabled`（`--enable` 才启用）。**eval 隐私**：按结果值/Cookie 名值对脱敏（`document['coo'+'kie']` 等混淆不再漏明文，`localStorage.length`/slice 不再误伤）。**daemon 版本协商**：`/health` 返回 `version` + `root`，客户端发现旧版本/异目录 daemon 自动重启；默认 `idle_ttl_s=1800`，忽略客户端断连 traceback。**本地文件防护**：`open`/`goto` 仅允许 `http/https/about:blank`，`file://` 默认关闭，需显式 `--allow-local-file` 且禁止目录列举；`javascript:` 等返回不可重试 `URL_SCHEME_NOT_ALLOWED`。**ref 与 profile**：ref 编号全局递增、跨导航旧 ref 立即 `STALE_HANDLE`；`r999999` 按 ref 语法即时失败；空 profile 返回 `INVALID_PROFILE` 不再回退 default；拒绝 Windows 保留设备名；参数/错误统一结构化字段；代理 TCP 预检快速失败 `PROXY_UNREACHABLE`。完整中英免责声明见 `docs/MODES.md` 第 14 节 |
| Agent output contract & diagnostics / Agent 输出契约与失败诊断 (v1.26) | CLI 全局输出整形 `--brief`（丢弃低频元数据、正文截 600 字符、refs 留 20）、`--fields a,b,page_state.url`（始终保留 `ok`，失败时保留 `code/error/hint/next_action/retryable/diagnostics`）、`--est-tokens`（`_meta.est_tokens/raw_est_tokens`）；统一 `next_action.command` 可直接复制执行；浏览器动作失败附本地诊断包 `diagnostics`（`failure_class`/`env_related`、视口/元素截图、outerHTML 摘要、Top3 候选，仅存本机 `data/diagnostics/`）；`bk open --ephemeral` 临时 profile（`eph_<随机>`，close/空闲回收/daemon 重启自动清理，不覆盖已有持久 profile）+ `bk doctor --clean [--orphan] [--yes]`（默认预演）；`bk spec --json` 机器可读能力目录（命令/选项/错误码/输出与诊断契约/MCP 工具）；完整中英免责声明见 `docs/MODES.md` 第 15 节 |
| Daemon API hardening, path boundaries & build supply-chain / 本机 API 硬化、路径边界与构建供应链 (v1.27) | daemon 本机 HTTP API 要求 `X-BK-Token`（启动生成随机 token 写 `data/daemon.token`，尽力 0600；CLI/MCP 客户端自动携带），校验 `Host`/`Origin`（非本机返回 403），POST 请求体上限 8MB（`PAYLOAD_TOO_LARGE` 413），失败 `trace` 默认不回传（仅 `BK_DEBUG=1`）；生态远程 feed 条目拒绝 `file://`、盘符、绝对路径、`..`、反斜杠并保持同源，本地 feed 限本目录，`fetch_bytes` 支持 `allow_local`/`allowed_root`；`bk download --out` 默认必须位于 `data/downloads` 内（越界需显式 `--allow-outside`），目录快照/产物收集有界扫描；`build_lite.py` 内置嵌入式 Python SHA256 校验与 zip 安全解包；完整中英免责声明见 `docs/MODES.md` 第 16 节 |
| Release & smoke tooling / 发布编排与冒烟 (v1.20) | `python scripts/release.py [--dry-run] [--commit --push --wait-ci]` 一键串起版本校验、单测、绿色包构建、冒烟、真身/release/Skill/留言板同步、`gh` 带重试推送与 CI 等待；`python scripts/smoke_bundle.py [--browser]` 验证绿色包基础能力与真实浏览器 `profile → open → snap → close`；个人路径放 git 忽略的 `release.local.json`；CI 新增 `windows-smoke` 源码包冒烟；完整中英免责声明见 `docs/RELEASE.md` |

## Quick start / 快速开始

Requires Python ≥ 3.10（需要 Python 3.10 及以上）.

```bash
# 1) install / 安装
python -m venv .venv
. .venv/bin/activate            # Windows: .venv\Scripts\activate
pip install -e .

# 2) optional: fetch the Camoufox engine (Firefox-based) + fpgen model
# 可选：下载 Camoufox 引擎（Firefox 内核）与 fpgen 模型；只使用 lite/系统 Chrome 可跳过
python -W ignore -m camoufox fetch
python tools/bootstrap_fpgen.py

# 3) sanity check & first run / 自检与首次运行
bk doctor
# 缺失 profile 会自动创建；--engine 可选 chromium/camoufox
bk open demo --engine chromium --headless --url https://example.com
bk snap -p demo
bk shot -p demo out.png --full
bk close -p demo

# v1.26：输出整形 / 机器能力目录 / 临时 profile
bk snap -p demo --brief --est-tokens
bk snap -p demo --fields url,page_state.url,refs_count --est-tokens
bk spec --json --command open
bk open --ephemeral --engine chromium --url https://example.com
bk doctor --clean --orphan        # 预演；加 --yes 才真正清理

# v1.27：本机 daemon token 自动处理；下载目录边界
bk download video "<url>" --out D:\Downloads\bk-demo --allow-outside  # 越出 data\downloads 需显式允许
```

Windows users can also run `scripts\bk.cmd` (uses the bundled `.venv`) or `scripts\install.ps1`.  
Windows 也可直接使用 `scripts\bk.cmd` 或 `scripts\install.ps1`。

> **Portable lite bundle / 绿色免安装包**：运行 `python scripts/build_lite.py --out D:/dist/browserkit-lite-1.27.0.zip`，解压后直接 `bk.cmd`，无需安装 Python 或额外下载内核（默认 `lite`，复用本机 Chrome/Edge）。

### First 10 minutes / 首次使用 10 分钟教程 (v1.24)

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

# 4) 动作：用上一步拿到的 ref（如 e1）点击；页面变化后必须重新 snap
bk click -p demo e1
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

需要全部 61 个工具时再显式设 `BK_MCP_TOOLS=full`（启动时固定，中途不要切换）。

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
bk open demo --url https://example.com  # reply includes page_state/trust/blockers/media_sniff/net_digest/errors_digest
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
bk guard mode strict                  # opt-in strict: all write/navigation/script actions on web pages require confirmation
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
- **Local preferences / 本地偏好** `pref` (`status / show / learn / apply / export / reset`)
- **Local data cleanup / 本地数据清理 (v1.24)** `data` (`status / clean [--what ...] [--older-than N] [--dry-run|--yes]`；默认预演，永不触碰隐私库/密钥/profiles/config/plugins)
- **Plugins & marketplace / 插件与市场** `plugin` (`status / list / search / index / info / install / remove / enable / disable / run / new / validate / doctor / hooks / hook / registry`)
- **Ecosystem management & site rules / 统一生态管理与站点规则 (v1.15)** `manage` (`overview / list / show / enable / disable / remove / attach / detach / health / report / disclaimer`) · `eco` (`status / feed / sync / rollback / import / export / feedback / propose / proposals / approve / reject / publish`) · `site` (`list / show / match / enable / disable / remove / validate / install / status / disclaimer`)
- **Modes & tooling / 模式与工具** `mode / engine / fetch / extract / adapt / logs`（`engine` 子命令：`health / matrix / history`）
- **Safety & confirmation / 安全与确认 (v1.16)** `confirm` (`<confirm_id> --yes / --list / --clear`)；动作命令支持 `--risk irreversible` 与 `--confirm-token`
- **Local policy telemetry / 本地策略遥测 (v1.17)** `telemetry` (`status / on / off / report [--days N] / clear --yes`)；默认关闭、纯本地、不联网、不上传仓库
- **Lightpanda external fetch / 外部只读抓取 (v1.19)** `bk fetch <url> --engine lightpanda [--wait-until load|domcontentloaded|networkidle|done] [--wait-ms N] [--obey-robots]`；MCP `browser_fetch`；默认 `--engine http` 保持不变；不打包/不自动下载；`external_engines` 见 `bk engine health`
- **Batch & script workflow / 批量与脚本工作流 (v1.18)** `batch` (`run / validate`) · `script` (`run / validate`；JSON 流程；`.py` 需显式 `--allow-code`，非沙箱，MCP 不暴露)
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
      // v1.24 recommended slim start (15 core tools; default full = 61 tools)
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
| `BK_MCP_TOOLS` | `full` (61 tools) | MCP startup tool set; recommended `core` (15 core tools; fixed at startup) / MCP 启动时工具集（推荐 `core`，启动时固定） |
| `BK_CHAOJIYING_PY` | `../chaojiying/.venv/.../python` | python entry of the Chaojiying adapter / 超级鹰适配器入口 |

## Project layout / 项目结构

```
browserkit/      core package / 核心包: cli, daemon, session, engines, fingerprint, engine_health, safety, captcha, downloader, privacy_vault (v1.24 cross-platform vault_crypto), data_clean (v1.24), url_guard (v1.25), preferences, plugins, journal, modes, axtree, adaptive, agent/
browserkit/ecosystem/  unified ecosystem layer (v1.15): common, sites, feedback, manager, cli — site rules + feedback loop + management facade
plugins/         builtin plugin examples / 内置插件示例 (action-audit hook)
marketplace/     curated community index, schema, submission guide / 社区市场索引与投稿规范
site_rules/      builtin declarative site adaptation pack, schema, README, CONTRIBUTING / 内置声明式站点规则包与投稿规范
proxyd/          bundled proxy-pool daemon / 代理池服务 (sticky rotation, :8766)
docs/            SKILL.md, REQUIREMENTS.md, RELEASE.md, ECOSYSTEM.md, ARCHITECTURE.md, HEALTH_SAFETY.md, PLUGINS.md, MODES.md, INJECTION.md, reference.md, resilience-playbook.md, media/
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

## License / 许可

Apache-2.0. See [`LICENSE`](LICENSE) and [`NOTICE`](NOTICE).