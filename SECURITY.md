# Security Policy / 安全策略

## Reporting a vulnerability or abuse / 报告漏洞或滥用

Open a private security advisory on GitHub (Security → Report a vulnerability), or contact the maintainer listed in the repo profile. Please do not open a public issue for credential leaks, sandbox escapes, or findings that could be used to target third parties.

请通过 GitHub 私密安全公告（Security → Report a vulnerability）或仓库资料中的维护者联系方式报告；凭据泄露、沙箱逃逸或可能被用于针对第三方的发现，请勿公开提 Issue。

## Scope of responsible use / 合规使用范围

browserkit automates real browsers with managed browser profiles, proxy rotation, and optional CAPTCHA assistance. These capabilities are provided strictly for:

browserkit 驱动真实浏览器，支持受管浏览器环境、代理轮换与可选验证码辅助服务，仅限以下用途：

- sites you own or operate, and your own accounts / 自有或运营的站点及自有账号；
- QA, accessibility, and privacy testing / QA、可访问性与隐私测试；
- permitted data collection that complies with the target's terms and applicable law / 符合目标站条款与适用法律的授权数据采集。

**Not allowed / 禁止用途**：using the project to circumvent access controls of third-party services, abuse accounts, bypass payment requirements, or send unsolicited traffic. Maintainers may decline issues/PRs whose sole purpose is targeting a specific third-party site's protections.

不得用于规避第三方服务的访问控制、滥用账号、规避付费要求或发送未经请求的流量；仅以针对第三方站点防护为目标的 Issue/PR，维护者有权拒绝。

## Credentials / 凭据管理

The repository never contains API keys. CAPTCHA provider keys live in each provider's own `config/` directory; browser profiles, cookies, exported login state, and proxy credentials live under `data/` and `config/profiles.json`, both git-ignored.

仓库不包含任何 API 密钥。验证码服务密钥保存在各服务自己的 `config/` 目录；浏览器 profile、Cookie、导出的登录态与代理凭据位于 `data/` 与 `config/profiles.json`，均已加入 `.gitignore`。

## Privacy vault (v1.11) / 隐私引用库

`data/privacy_vault.json` is git-ignored and encrypted with Windows DPAPI when available. Under the default untrusted mode, agent-visible replies only expose salted-hash references such as `<bk:api_key:sk-***:h=...>`; raw values are expanded only at runtime by `fill/type/cookies/fetch/download/inject` and are never returned by a `get/reveal` command. This is a plaintext-visibility guardrail, not a sandbox or an advanced leak-prevention system: screenshots, downloaded file contents, and real page actions are outside text filtering. Origin binding, TTL, one-time references, and related advanced leak-prevention policies are reserved as no-op hooks until separately evaluated.

`data/privacy_vault.json` 已加入 `.gitignore`，在 Windows 上优先使用 DPAPI 加密。默认不信任模式下，Agent 可见回执只暴露加盐哈希引用（如 `<bk:api_key:sk-***:h=...>`）；明文仅在 `fill/type/cookies/fetch/download/inject` 运行时展开，且不提供 `get/reveal` 命令。该机制只用于避免 LLM 接触明文，不是沙箱，也不是完整的高级泄露防护系统——截图、下载文件内容与真实页面动作不在文本过滤范围内。origin 绑定、TTL、一次性引用等策略目前仅保留为 no-op 占位钩子，后续单独评估后再启用。

## Local preference profile (v1.12) / 本地偏好画像

`bk pref` (`browser_preferences` over MCP) is an optional, **local-only** learner that reads allowlisted non-private usage signals from browserkit's own local logs (action, timestamp, duration, success flag, engine, runtime mode, download mode, media format, local hour). It performs no network requests and no telemetry, never reads or stores URLs, titles, page text, selectors, input values, cookies, credentials, filenames or error messages, and writes only aggregated counts to the git-ignored `data/preferences.json` (`BK_PREF_PATH` override). `bk pref apply` is dry-run unless `--yes` is passed, and only changes the runtime mode.

`bk pref`（MCP `browser_preferences`）是可选的**纯本地**偏好学习器：只从 browserkit 自己的本地日志读取白名单非隐私信号（动作、时间、耗时、成功标记、引擎、运行模式、下载模式、媒体格式、本地时段），不发起网络请求、无遥测，不读取也不保存 URL、标题、页面正文、选择器、输入值、Cookie、凭据、文件名或错误信息，只在已 git-ignore 的 `data/preferences.json` 中保存聚合计数。`bk pref apply` 默认 dry-run，只有显式 `--yes` 才修改运行模式。

**Disclaimer / 免责声明**：this feature is for a single user tuning their own local workflow preferences only. It must not be used to build profiles of third parties, to surveil or track individuals, or in violation of any website's terms or applicable law. Output is heuristic, may be inaccurate, and is not professional advice; you may export or delete it at any time (`bk pref export` / `bk pref reset --yes`).

本功能仅用于用户根据**自己的本地数据**调整个人使用偏好：不得用于对第三方进行画像、监控或追踪，不得违反任何站点条款或适用法律；输出仅为启发式建议，可能不准确，不构成专业意见；用户可随时导出或删除（`bk pref export` / `bk pref reset --yes`）。

## Plugin ecosystem & marketplace (v1.13) / 插件生态与市场

Plugins are **local trusted extension points, not a sandbox**. `bk plugin search/index/list/info` only read local metadata. Installing from a remote URL, a marketplace `download_url`, or a community registry requires an explicit `--yes`; downloaded zips are limited to 50MB, checked for path traversal, and verified against `sha256` when provided. Third-party plugins are installed **disabled** and must be enabled explicitly before `bk plugin run`. Confirmed permissions (`network`, `local_files`, `browser`, `credentials`, `clipboard`) are informational, not enforced isolation — review source before running untrusted plugins. Hooks are globally off by default (`hooks_auto=false`); when enabled, daemon hooks receive only safe metadata (`event/action/profile/ok/code/duration_ms`), never page text, URLs, cookies or credentials, and failures never break browser actions. Plugin output is still passed through the normal privacy redaction layer. Marketplace entries describe third-party tools under their own licenses; do not submit or use plugins that circumvent access controls or violate site terms.

插件是**本地受信任扩展点，不是沙箱**。`search/index/list/info` 只读本地元数据；从远程 URL、市场 `download_url` 或社区注册表安装必须显式 `--yes`，下载包限制 50MB、校验路径穿越并在提供 `sha256` 时强校验；第三方插件安装后**默认禁用**，需显式 `bk plugin enable` 后才能 `bk plugin run`。声明的权限（`network/local_files/browser/credentials/clipboard`）仅用于知情选择，不等于隔离——运行不可信插件前请审阅源码。hooks 默认全局关闭（`hooks_auto=false`）；开启后 daemon 只向 hook 传安全元数据（`event/action/profile/ok/code/duration_ms`），不传页面正文/URL/Cookie/凭据，且 hook 失败绝不影响浏览器动作。插件输出仍经过常规隐私脱敏层。市场条目描述的是各自许可下的第三方工具；不得提交或使用规避访问控制、违反站点条款的插件。
