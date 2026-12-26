# browserkit Plugin Ecosystem & Marketplace / 插件生态与本地优先插件市场（v1.14）

> 目标：让 browserkit 从一个工具包长成一个**生态入口**——优先适配 agent gjb 里已有的开源工具/脚本，社区贡献以标准 `plugin.json` + JSON 索引聚合，所有第三方代码默认不自动下载、不自动执行。

## 1. Design principles / 设计原则

| Principle / 原则 | Behavior / 行为 |
|---|---|
| Local-first / 本地优先 | 插件装在本机 `data/plugins/<id>/`（`BK_PLUGIN_DIR` 可覆盖）；市场索引是仓库内 `marketplace/index.json` + 可选远程 registry JSON 缓存，不依赖中心服务器。 |
| Adapt existing ecosystem first / 优先适配已有生态 | 自动发现 agent gjb `registry.json` 中 `status=active` 的 60+ CLI 工具（tbx 下载引擎、cat-catch、trafilatura、yt-dlp、scrapling、chaojiying/yescaptcha 等），以 **adapter 包装**方式暴露为插件，不复制代码、不重复造轮子。 |
| Explicit consent / 显式授权 | `search/index/list/info` 纯读本地；远程 URL/市场 `download_url` 安装必须 `--yes`；安装后默认禁用，`bk plugin enable <id>` 后才可 `run`；hooks 默认 `hooks_auto=false`。 |
| Honest permissions / 权限透明 | `network / local_files / browser / credentials / clipboard` 在 `info/list` 展示；权限是告知，不是沙箱，运行不可信插件前请审阅源码。 |
| Community wisdom / 集合社区智慧 | 精选索引 + 社区 registry JSON（`bk plugin registry add <url>`）；投稿走 `marketplace/CONTRIBUTING.md` PR；下载 zip 支持 `sha256` 校验、路径穿越防护、50MB 限制。 |

## 2. Architecture / 架构

```
marketplace/index.json (curated, tracked)  ─┐
remote registry JSON cache (opt-in fetch)  ─┼─▶ all_records() ─▶ search / index / info
agent gjb registry.json (auto-discovered)  ─┤                        │
plugins/<builtin> + data/plugins/<local>   ─┘                        ▼
                                                install / enable ─▶ run_plugin() ─▶ JSON wrapper
daemon after_action / on_open / on_close ─▶ dispatch() ─▶ hook plugins (hooks_auto=true only)
```

- **Ecosystem adapter**：`type=adapter`，`entry={"type":"exec","command":["<toolkit>/tools/<id>/<id>.cmd"]}`；`bk plugin install <id>` 对未启用/已禁用适配器直接启用；对市场条目且本机已有同 id 工具则写入 adapter manifest 到 `data/plugins/<id>/plugin.json`。
- **Packaged plugin**：`type=script|hook|module`，`entry.type=python|exec|module`；目录/zip 安装；`main.py` 通过 `BK_PLUGIN_CONTEXT` JSON 环境变量（+ stdin）接收上下文，stdout 输出 JSON。
- **Hooks**：事件 `before_action / after_action / on_open / on_close / on_download / on_error`；当前 daemon 已接入 `after_action`、`on_open`、`on_close`。传给 hook 的只有安全元数据：`event/at/action/profile/ok/code/duration_ms`，绝不传页面内容、URL、Cookie、凭据。单插件超时 3 秒，失败不影响动作；回执会附 `plugin_hooks:[{id,ok,exit_code,duration_ms}]`。
- **Manual hooks**：`bk plugin hook <event> --payload '{...}'` 无视 `hooks_auto` 手动触发已启用 hook 插件（测试用）。

## 3. Plugin manifest / 插件清单 `plugin.json`

```json
{
  "schema": 1,
  "id": "my-plugin",
  "name": "My Plugin",
  "version": "0.1.0",
  "description": "What it does + boundaries / 做什么与边界",
  "category": "workflow",
  "author": "your-name",
  "license": "MIT",
  "homepage": "https://github.com/you/my-plugin",
  "tags": ["extract", "local"],
  "permissions": ["local_files"],
  "type": "script",
  "entry": {"type": "python", "file": "main.py"},
  "hooks": [],
  "bk_min_version": "1.13.0"
}
```

- `id`：`^[a-z0-9][a-z0-9._-]{1,63}$`。
- `type`：`script`（普通脚本）/ `hook`（钩子）/ `adapter`（包装已有工具）/ `module`（Python 模块 callable） / `bundle`。
- `entry.type=python` → 用当前 Python 解释器运行 `entry.file`（必须在插件目录内）；`exec` → `command` 数组（支持 `{plugin_dir}`、`{root}`、`{toolkit_root}` 占位符，Windows `.cmd/.bat/.ps1` 自动用 cmd/powershell 调起）；`module` → 导入 `entry.module` 并调用 `entry.callable`（默认 `main`，传入 context dict）。
- `permissions`：`network` / `local_files` / `browser` / `credentials` / `clipboard`。
- 完整 JSON Schema：`marketplace/schema.json`。

## 4. CLI reference / 命令参考

| Command / 命令 | What it does / 说明 |
|---|---|
| `bk plugin status` | 插件生态状态：已装/内置/生态适配器/精选市场/注册表数量、hooks 开关、策略。 |
| `bk plugin list [--all] [--enabled] [--category C]` | 默认列已安装+内置；`--all` 含 60+ 生态适配器与市场条目。 |
| `bk plugin search <q> [--category C] [--tag T] [--limit 15] [--no-ecosystem]` | 搜索全部来源，已安装/生态适配器加权优先。 |
| `bk plugin index [--category C] [--out FILE]` | 查看/导出社区精选索引（纯本地，无网络）。 |
| `bk plugin info <id>` | 详情：权限、许可、来源、适配目标、入口、路径。 |
| `bk plugin install <id|path|url> [--id X] [--yes] [--enable] [--force]` | 适配已有生态工具 / 安装本地目录或 zip / 安装市场或 URL zip。远程必须 `--yes`；第三方 zip 默认禁用。 |
| `bk plugin run <id> [--timeout 60] [--stdin TEXT|@FILE] [-- args...]` | 运行已启用插件；返回 `{ok,exit_code,stdout,stderr,parsed,duration_ms,permissions}`；写入 `data/plugins/runs.jsonl`（不记参数明文）。 |
| `bk plugin new <id> [--kind script|hook] [--category C] [--out DIR] [--description D]` | 生成脚手架 `plugin.json + main.py + README.md`。 |
| `bk plugin validate <path>` | 作者自检：id/必填字段/权限/hooks/入口路径越界。 |
| `bk plugin enable <id>` / `disable <id>` | 启用/禁用插件或生态适配器。 |
| `bk plugin remove <id> --yes` | 移除本地安装插件（内置示例仅禁用；生态适配器只能 disable）。 |
| `bk plugin doctor` | 健康检查：manifest、入口、CLI 可执行性、hooks/registries 状态。 |
| `bk plugin hooks [show|on|off]` | hooks 自动触发总开关（默认关闭），展示已注册 hook 插件。 |
| `bk plugin hook <event> --payload '{...}' [--timeout 5]` | 手动触发该事件的所有 hook 插件。 |
| `bk plugin registry list|add <url>|remove <url|idx>|update [--update]` | 社区索引管理：只拉/缓存 JSON 元数据（≤4MB），不安装不执行代码。 |
| `bk plugin ecosystem` | 外部生态适配矩阵：Chromium 扩展 / Userscripts / agent gjb CLI / Playwright / MCP / 注册表，含接入方式与已知边界。 |
| `bk plugin extension list [--browser]` / `discover [--no-browser]` | 已安装扩展插件 + agent gjb 生态扩展（如 `cat-catch-ext`）；`--browser` 只读扫描本机 Chrome/Edge 已装扩展。 |
| `bk plugin extension inspect <dir|zip|crx|id>` | 只读查看扩展 manifest：名称/版本/MV2orV3/权限/站点权限/内容脚本/告警。 |
| `bk plugin extension install <src> [--id X] [--enable] [--force] [--yes]` | 安装 Chromium 扩展为插件：支持解包目录、`.zip`、`.crx`、生态 id（`cat-catch`/`cat-catch-ext`）、`chrome:<extid>`；远程 URL 需 `--yes`；默认禁用。 |
| `bk plugin extension attach|detach <id> -p <profile>` | 写入/移除 `profile.extensions`；仅 `engine=chromium` 的 profile 会通过 `--load-extension` 加载（会话内加载，不改系统 Chrome）。 |
| `bk plugin userscript list [--no-ecosystem]` / `discover` | 已安装用户脚本插件 + 扫描 agent gjb 工具目录内已有 `.user.js`。 |
| `bk plugin userscript inspect <file.user.js>` | 解析 `==UserScript==` 元数据：`@match/@include/@exclude/@run-at/@grant/@require`。 |
| `bk plugin userscript install <file|url> [--id X] [--enable] [--force] [--yes]` | 安装 `.user.js` 为插件；URL 需 `--yes`；默认禁用；体积上限 2MB。 |
| `bk plugin userscript attach|detach <id> -p <profile>` | 写入/移除 `profile.userscripts`；打开会话时用 `context.add_init_script` 按 `@match/@run-at` 注入。 |
| `bk profile create|set <name> --extensions a,b --userscripts x,y` | 也可以直接通过 profile 命令维护挂载列表（空字符串清空）。 |

MCP 工具：`browser_plugin`（action 同上，另含 `ecosystem`、`extension_list/extension_discover/extension_inspect/extension_install/extension_attach/extension_detach`、`userscript_list/userscript_discover/userscript_inspect/userscript_install/userscript_attach/userscript_detach`）。

## 5. Lifecycle examples / 典型流程

```bash
# 1) See what already exists in the toolkit (no network) / 看现有生态
bk plugin status
bk plugin search download --limit 8
bk plugin info ytdlp

# 2) Adapt a marketplace entry that points to an installed ecosystem tool / 适配现有工具
bk plugin install cat-catch            # writes adapter manifest, enabled
bk plugin run cat-catch -- --help

# 3) Author & run a local plugin / 本地插件
bk plugin new my-extract --kind script --category extract
# edit data/plugins/my-extract/main.py
bk plugin validate data/plugins/my-extract
bk plugin run my-extract -- --input sample.html

# 4) Hook plugin (auto dispatch off by default) / 钩子插件
bk plugin new my-hook --kind hook --category workflow
bk plugin hooks on                     # explicit opt-in
# next browser actions get "plugin_hooks": [{id,ok,exit_code,duration_ms}]
bk plugin hooks off

# 5) Community registry / 社区索引
bk plugin registry add https://example.org/browserkit/community-index.json
bk plugin registry update
bk plugin search <keyword>
bk plugin install <id> --yes           # remote zip requires --yes; disabled until enable
bk plugin enable <id>
```

## 6. Security & boundaries / 安全边界

- 插件是**本地受信任扩展点**，不是沙箱；`permissions` 仅用于知情选择。只运行你审阅过源码的插件。
- 远程安装要求显式 `--yes`；zip 校验路径穿越、文件数/体积上限；`sha256` 不符立即中止。
- 安装后的第三方插件默认进入 `disabled`；`run` 对禁用插件返回 `PLUGIN_DISABLED`。
- 插件 `run` 输出会作为普通回执经过 browserkit 隐私脱敏（`privacy.apply_action_result`），不跳过过滤。
- 插件生态与 `bk plugin` 命令本身不写入 CLI 日志（避免 argv 泄漏），运行记录只记 id/ok/exit_code/duration_ms/source。
- 合规：插件不得用于规避访问控制、滥用账号或针对第三方站点防护；市场审核会拒绝此类条目（见 `marketplace/CONTRIBUTING.md` 与 `SECURITY.md`）。

## 7. Known limits / 已知边界

- `before_action / on_download / on_error` 事件已定义但 daemon 尚未接入；可手动 `bk plugin hook` 触发。
- 远程插件分发仅支持 zip（HTTPS 或本地文件），不支持 git clone / npm / pip 自动安装依赖；插件自带依赖需在 README 说明并自行准备。
- 远程 registry 只缓存元数据，不做签名校验（仅 `sha256` 校验下载包）；社区索引可信度由用户选择的 registry 决定。
- 生态适配器依赖 agent gjb `registry.json` 里的 CLI 路径；工具未安装/被禁用时 `install` 返回 `ADAPTER_TOOL_MISSING`，`doctor` 会报 issue。


## 8. Third-party browser ecosystem (v1.14) / 第三方浏览器生态适配

目标是**直接适配别人已经成规模的插件/脚本生态**，不闭门造车：Chrome Web Store / Edge Add-ons 扩展（Manifest V2/V3）、Tampermonkey / Greasemonkey / Violentmonkey 用户脚本，以及已有的 agent gjb CLI 工具、Playwright/Patchright 引擎与 MCP。

### 8.1 Chromium extensions / Chrome/Edge 扩展

支持来源：

- 本地解包扩展目录（含 `manifest.json`，可带 `_locales`）；
- 本地 `.zip` / `.crx`（CRX 仅从 PK 头解包，**不校验发布者签名**）；
- agent gjb 工具自带扩展：`bk plugin extension discover` 可发现 `tools/cat-catch/extension` → `cat-catch-ext`；
- 本机 Chrome/Edge/Chromium/Brave 已安装扩展：`bk plugin extension list --browser` 只读扫描各 profile 的 `Extensions/<id>/<version>/manifest.json`，可用 `chrome:<extid>` 安装。

接入流程（本地优先 + 显式授权）：

```bash
bk plugin extension discover                     # 看可适配的扩展来源
bk plugin extension inspect "C:\path\to\ext"   # 先核对权限 / host_permissions / content_scripts
bk plugin extension install "C:\path\to\ext" --id my-ext --enable
bk plugin extension attach my-ext -p chrome      # profile 需 engine=chromium
bk profile set chrome --engine chromium          # 如尚未切换引擎
bk open -p chrome https://example.com            # 会话内通过 --load-extension 加载
```

运行时行为：

- 仅对 `engine=chromium` 的 profile 生效；`bk open` 启动 Patchright/Chrome 时追加 `--disable-extensions-except=<dirs>` 与 `--load-extension=<dirs>`，**不写入系统 Chrome 配置**。
- Camoufox(Firefox) profile 不加载 Chromium 扩展；`attach` 返回告警，`open` 回执的 `ecosystem_warnings` 会说明。
- `open` 回执会显示 `extensions: ["my-ext"]`（已加载扩展插件 id）；扩展本身在浏览器内运行，browserkit 不提供沙箱。
- `profile.headless=true` 时部分 Chrome 版本旧无头模式不加载扩展，建议有头运行或确认支持 `--headless=new`。
- 扩展 Manifest 的权限会被展示：`permissions`（API 权限）、`host_permissions`（站点权限，`<all_urls>` / `*://*/*` 会额外告警）、`content_scripts` 数量与匹配。安装后默认禁用，核对来源与权限后 `bk plugin enable <id>`。

### 8.2 Userscripts / 用户脚本

支持 `.user.js` 的 Tampermonkey / Greasemonkey / Violentmonkey 元数据：`@name`、`@namespace`、`@version`、`@description`、`@match`、`@include`、`@exclude`、`@exclude-match`、`@run-at`、`@grant`、`@require`、`@connect`。

```bash
bk plugin userscript discover                    # 扫描 agent gjb 工具目录已有 .user.js
bk plugin userscript inspect demo.user.js        # 看 @match/@run-at/@grant 与不兼容提示
bk plugin userscript install demo.user.js --enable
bk plugin userscript attach us-demo -p default   # 写入 profile.userscripts
bk open -p default https://example.com           # 按 @match 自动注入
```

运行时行为：

- `open` 时把已挂载且已启用的用户脚本用 `context.add_init_script` 注册，脚本外壳内置 URL 正则守卫（`@match/@include` 命中、`@exclude` 排除）和 `@run-at` 调度（`document-start` / `document-end` / `document-idle`）。
- 内置最小兼容层：`GM_addStyle`、`GM_log`、`GM_info`、`unsafeWindow`；其他 `GM_*` API 会在 `inspect`/`install`/`open` 告警中明确列出。
- `@require` / `@resource` **不会自动联网加载**（避免隐式下载第三方代码）；需要时把依赖内置进脚本。
- 任意引擎（camoufox / chromium）都可用；`open` 回执显示 `userscripts: ["us-demo"]`。

### 8.3 生态矩阵 / Ecosystem matrix

`bk plugin ecosystem`（MCP `browser_plugin action=ecosystem`）返回当前可接生态：

| Ecosystem / 生态 | Status / 状态 | Integration / 接入方式 |
|---|---|---|
| Chrome/Edge extensions (MV2/MV3) | 支持（chromium） | `bk plugin extension ...` + `profile.extensions` + `--load-extension` |
| Userscripts (.user.js) | 支持（任意引擎） | `bk plugin userscript ...` + `profile.userscripts` + `add_init_script` |
| agent gjb CLI tools / scripts | 支持（60+ adapter） | `bk plugin search/install/run`（自动发现 `registry.json`） |
| Playwright / Patchright scripts | 原生 / 可包装 | browserkit 运行在 Patchright/Camoufox；外部脚本可用 `type=script` 插件包装 |
| MCP | 支持 | `bk mcp` 暴露 `browser_plugin` 等工具；外部 MCP server 可在 Agent 侧并行接入 |
| Community marketplace / registry | 支持 | `marketplace/index.json` + 远程 registry JSON（只读元数据，zip 安装需 `--yes`） |

### 8.4 Limits / 已知边界（v1.14）

- 不绕过 Chrome Web Store / Edge Add-ons 的在线安装与账号同步；需要本地解包目录、`.zip`/`.crx` 或本机已安装扩展。
- `.crx` 不校验发布者签名；只从可信来源解包安装。
- Camoufox(Firefox) 不加载 Chromium 扩展；Firefox `.xpi` 暂无适配。
- 用户脚本不自动加载 `@require/@resource`，不实现全部 `GM_*` API。
- 远程扩展/用户脚本安装需要 `--yes`，安装后默认禁用；attach 需先 enable。

---

## 9. v1.15 Unified Management & Site Adaptation Rules / 统一管理与站点适配规则

v1.15 keeps `plugins.py` as the **single engine** for plugins / extensions / userscripts, and adds `browserkit/ecosystem/` for cross-asset management and a declarative site adaptation loop. The plugin/extension/userscript commands and storage in this document remain fully compatible and unchanged.

v1.15 保留 `plugins.py` 作为插件/扩展/用户脚本的**唯一引擎**，新增 `browserkit/ecosystem/` 负责跨资产统一管理与声明式站点适配闭环；本文的插件/扩展/用户脚本命令与存储完全兼容。

```bash
bk manage overview / list / show / enable / disable / remove --yes / attach / detach / health / report / disclaimer
bk manage list --type plugin      # plugin (script/hook/adapter/builtin) + extension + userscript + site-rule
bk manage show <id>               # type normalized to plugin/extension/userscript/site-rule; risk label advisory only
```

- `manager.py` delegates to `plugins.*` for plugin/extension/userscript actions and to `sites.*` for site rules — no second store, no parallel registry.
- MCP: `browser_manage` (unified) and `browser_ecosystem` (site rules / feeds / feedback / proposals).
- Site rules are pure declarative JSON (wait selectors, workflow hints, pacing caps, read-only probes); validator recursively rejects `script/eval/inject/command` etc. They are **not** a plugin/execution channel and never bypass login, CAPTCHA, access controls, paywalls, risk-control systems or rate limits.
- Full manual, schema, feedback loop, feed sync/rollback and complete bilingual disclaimer: [`ECOSYSTEM.md`](ECOSYSTEM.md). Architecture & convergence rationale: [`ARCHITECTURE.md`](ARCHITECTURE.md). Contribution rubric: [`site_rules/CONTRIBUTING.md`](../site_rules/CONTRIBUTING.md).

## 10. v1.24 Plugin ecosystem as an optional dependency / 外部插件生态为可选依赖

- **Optional by design**: `agent gjb/registry.json` auto-discovery is an optional adapter source, not a startup prerequisite. If no toolkit root or `registry.json` exists, `ecosystem_plugins()` returns an empty list and all core browser commands (`open/snap/click/fill/...`) still work; `bk doctor` / `bk plugin ecosystem` only show zero adapters rather than failing.
- **No implicit install or execution**: adapters only wrap already-installed local CLIs (`status=active`); browserkit does not download or run third-party code on discovery. Missing adapter CLIs return `ADAPTER_TOOL_MISSING`; installing/uninstalling a plugin never affects core browser sessions.
- **Isolation / configuration**: local plugins live in `data/plugins/` (override with `BK_PLUGIN_DIR`); user config via `BK_PLUGIN_CONFIG` where supported. A fresh clone with no `agent gjb` directory is fully functional as a standalone browser toolkit.
- **最小上手路径 / quickstart**：`bk doctor` → `bk profile create demo --engine chromium --headless` → `bk open demo --url https://example.com`，先读懂回执里的 `next_action` / `hint` / `page_state`；不需要先安装插件或外部 toolkit。

### 边界与完整中英免责声明 / Boundaries & full bilingual disclaimer

中文：插件与外部生态适配为**可选能力**，是否安装/启用由用户决定；browserkit 不对外部注册表、第三方插件、扩展、用户脚本或 `agent gjb` 工具的正确性、安全性、许可证与持续可用性作保证，不自动联网拉取或执行第三方代码；启用插件/扩展/用户脚本可能扩大权限面，请仅使用可信来源并自行审查。不得用于绕过登录、验证码、访问控制、付费墙、风控或限流；仅用于合法授权的自动化与 QA。

English: Plugins and external ecosystem adapters are optional. browserkit does not warrant the correctness, security, licensing or availability of external registries, third-party plugins, extensions, userscripts or `agent gjb` tools, and does not automatically fetch or execute third-party code during discovery. Enabling them can expand the permission surface; use trusted sources and review before use. Do not use them to bypass login, CAPTCHA, access controls, paywalls, risk controls or rate limits; for authorized automation and QA only.
