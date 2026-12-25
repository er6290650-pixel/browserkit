# Lightpanda External Fetch Backend / Lightpanda 外部只读抓取后端（v1.19.0）

> **TL;DR**：Lightpanda 是一个由 Zig 从零编写的无头浏览器（V8 执行 JS + DOM + 网络，**没有图形渲染/布局**，许可证 **AGPL-3.0**）。browserkit v1.19 把它做成 **`bk fetch --engine lightpanda` 的可选外部进程后端**：只做只读 GET 抓取并返回执行 JS 后的 HTML，再复用既有 `out / queries / show_html` 输出与 Scrapling 选择器提取流程。**不随仓库或绿色包分发、不自动下载、不安装、不接入 `open` 主会话引擎、不支持截图/坐标点击/登录态/扩展/反指纹。**
>
> **TL;DR (EN)**：Lightpanda is a from-scratch headless browser written in Zig (V8 JS execution + DOM + networking, **no graphical rendering/layout**, **AGPL-3.0**). browserkit v1.19 uses it only as an **optional external-process backend for `bk fetch --engine lightpanda`**: read-only GET fetch returning post-JS HTML, then reusing the existing `out / queries / show_html` pipeline and optional Scrapling extraction. **It is not bundled in the repo or portable package, never auto-downloaded or installed, never an `open` session engine, and provides no screenshots/coordinate clicks/login state/extensions/fingerprint spoofing.**

## 1. 定位：为什么是 `fetch`，不是主引擎 / Why `fetch`, not a session engine

| 维度 / Aspect | browserkit 主会话（Camoufox / Patchright） | Lightpanda 外部后端（v1.19） |
|---|---|---|
| 入口 / Entry | `bk open / goto / click / snap / shot`，`engine=camoufox\|chromium` | 仅 `bk fetch <url> --engine lightpanda`、REST `action=fetch`、MCP `browser_fetch`、batch `fetch` 步骤 |
| 图形渲染/布局 / Rendering & layout | ✅ 真实浏览器渲染、可见性、坐标、截图 | ❌ 不渲染、不计算布局、不能截图/坐标点击/判断可见性 |
| JS 执行 / JS execution | ✅ | ✅ V8 执行 JS 后输出 DOM/HTML |
| 登录态 / Cookies / Profile | ✅ 持久化 profile、Cookie、扩展、UserScripts | ❌ 单次只读 GET，不读取/写入 profile，不支持请求头/Cookie/请求体 |
| 验证码 / 反指纹 / 风控 | 可配合人工/适配器与指纹档案 | ❌ 不是反检测工具，也不是沙箱 |
| 分发方式 / Distribution | pip 包 / 绿色包内代码，浏览器内核由用户/本机提供 | 仅调用**你本机自行安装**的二进制；不打包、不复制代码、不自动下载 |
| 许可证边界 / License boundary | Apache-2.0 | **AGPL-3.0**（外部独立进程，仅命令行调用） |

设计结论 / Design decision：

- **只做只读抓取**：适合"页面靠 JS 渲染、不需要登录/交互/截图，只想批量拿 HTML 或文本"的场景；批量脚本里可把 `fetch` 步骤的 `engine` 设为 `lightpanda`。
- **失败不会静默降级**：未安装/超时/参数不支持都会返回明确错误码与 `hint`；不会偷偷改用其它引擎。
- **不修改主会话架构**：`engines.py` / `modes.py` / `session.py` 不 import `lightpanda`；`bk engine matrix` 把 Lightpanda 放在独立 `external_engines` 字段，不混入 `open` 引擎选择。

## 2. 安装与配置 / Install & configure（用户自行完成）

browserkit **不会**联网下载或自动安装 Lightpanda。请自行从其官方项目获取与你的系统匹配的二进制，并按许可证（AGPL-3.0）使用。

二进制发现顺序 / Discovery order（仅查本机，不联网）：

1. 环境变量 `BK_LIGHTPANDA_BIN`：可执行文件路径，或 PATH 中的命令名；
2. `PATH` 中的 `lightpanda` / `lightpanda.exe`；
3. tool 根目录同级：`<browserkit 根目录父级>/lightpanda/` 下的 `lightpanda.exe`、`lightpanda`、`bin/lightpanda.exe`、`bin/lightpanda`。

```powershell
# Windows 示例（路径按你的安装位置修改）
$env:BK_LIGHTPANDA_BIN = "D:\tools\lightpanda\lightpanda.exe"
bk fetch "https://example.com" --engine lightpanda --show-html
bk engine health          # 查看 external_engines.lightpanda.available/binary
```

```bash
# macOS / Linux 示例
export BK_LIGHTPANDA_BIN="$HOME/tools/lightpanda/lightpanda"
bk fetch "https://example.com" --engine lightpanda --out page.html
```

未安装时 `bk fetch ... --engine lightpanda` 不会崩溃，会返回：

```json
{"ok": false, "code": "LIGHTPANDA_MISSING", "error": "未找到 Lightpanda 二进制（不自动下载）", "hint": "安装 Lightpanda 后设置环境变量 BK_LIGHTPANDA_BIN ... 或改用默认 --engine http ..."}
```

## 3. 用法 / Usage

### 3.1 CLI

```bash
# 默认 http 引擎保持不变（Scrapling Fetcher / curl_cffi，纯 HTTP，不执行 JS）
bk fetch https://example.com

# 可选 Lightpanda：执行 JS 后拿 HTML（无渲染）
bk fetch https://example.com --engine lightpanda
bk fetch https://example.com --engine lightpanda --wait-until networkidle --wait-ms 8000 --out page.html
bk fetch https://example.com --engine lightpanda --obey-robots --show-html --max-chars 4000
bk fetch https://example.com --engine lightpanda --proxy http://127.0.0.1:8888
```

| 参数 / Flag | 默认 / Default | 说明 |
|---|---|---|
| `--engine http\|lightpanda` | `http` | `http` = 既有 Scrapling Fetcher（curl_cffi）；`lightpanda` = 外部 Lightpanda 只读后端 |
| `--wait-until load\|domcontentloaded\|networkidle\|done` | `done` | 仅 Lightpanda：传给 `lightpanda fetch --wait-until` |
| `--wait-ms N` | `5000` | 仅 Lightpanda：最长等待毫秒，范围 100–60000（超界钳制） |
| `--obey-robots` | 关 | 仅 Lightpanda：传给 `--obey-robots`，抓取前遵守目标站 robots.txt |
| `--proxy URL` | 无 | 传给 `--http-proxy`（Lightpanda）或 Scrapling Fetcher（http） |
| `--timeout S` | `25` | 请求超时；Lightpanda 子进程总超时默认 `max(timeout+30, 45)` 秒（由 `adaptive` 传入的下限保护） |
| `--out PATH` / `--show-html` / `--max-chars N` / `--queries` / `--extract-css` | 既有 | 抓取后落盘/预览/选择器提取；Scrapling 可用时编辑提取，否则基础落盘+title |

> Lightpanda 后端 **仅支持 GET 只读抓取**：传 `--method POST/PUT/DELETE`、`--data`、`--json` 或自定义 `--headers` 会返回 `LIGHTPANDA_UNSUPPORTED`（明确拒绝，不静默忽略）。需要这些能力请用默认 `--engine http` 或 `bk open -p P --url URL`。

### 3.2 MCP / REST / Batch

- MCP：`browser_fetch{url, engine?, method?, proxy?, timeout?, headers?, params?, data?, json_body?, out?, queries?, limit?, show_html?, max_chars?, wait_until?, wait_ms?, obey_robots?, profile?}`（v1.19 新增工具，转发到 daemon `action=fetch`）。
- REST：既有 `POST /action` 体 `{"action":"fetch","url":"...","engine":"lightpanda","wait_until":"networkidle","wait_ms":5000,"obey_robots":true}`；无需 `open`。
- Batch / 声明式脚本：`fetch` 步骤直接带 `engine: "lightpanda"` 与 `wait_until/wait_ms/obey_robots`：

```json
{"steps": [
  {"action": "fetch", "url": "https://example.com", "engine": "lightpanda", "out": "a.html"},
  {"action": "fetch", "url": "https://example.com/b", "engine": "lightpanda", "wait_until": "networkidle", "wait_ms": 8000}
]}
```

> 批量里的 Lightpanda 步骤仍受既有隐私引用展开、步骤预算与回执脱敏约束；它不会自动打开浏览器，也不会获得登录态。

### 3.3 回执字段 / Response fields

成功回执（节选，双语字段名固定）：

```json
{
  "ok": true,
  "mode": "fetch",
  "status": null,
  "url": "https://example.com",
  "method": "GET",
  "headers": {},
  "cookies": 0,
  "elapsed_ms": 412.5,
  "html_len": 18342,
  "renderer": "lightpanda",
  "engine": "lightpanda(external)",
  "license": "AGPL-3.0",
  "external": true,
  "js_executed": true,
  "render": false,
  "screenshot": false,
  "wait_until": "done",
  "wait_ms": 5000,
  "obey_robots": false,
  "title": "Example Domain",
  "out": "D:\\work\\page.html",
  "html_formatter": "scrapling",
  "html": "<html>…（仅 show_html=true 时返回预览）…</html>"
}
```

- `status` 为 `null`：Lightpanda CLI 的 HTML dump 不提供 HTTP 状态码；不要把它当 HTTP 客户端状态判断。
- `html_formatter`：`scrapling`（Scrapling 可用，执行 title/queries/out 统一收尾）或 `basic`（Scrapling 缺失时基础落盘/title/HTML 预览，`queries` 返回空 `extracts` 并附 `warning: SCRAPLING_MISSING`）。
- daemon 对 `engine=lightpanda` 的回执补全 `engine="lightpanda(external)"`、`external=true`、`render=false`、`screenshot=false`、`license="AGPL-3.0"` 和 Lightpanda 专属 `hint`。
- 不返回 Cookie/请求头内容（Lightpanda 也不支持设置 Cookie/自定义头）。

## 4. 能力矩阵 / Capability matrix

`bk engine health`（以及 `bk engine matrix` 的 `external_engines`）会登记：

```json
{
  "external_engines": {
    "lightpanda": {
      "available": false,
      "binary": null,
      "requires": ["自行安装的 Lightpanda 二进制（AGPL-3.0）", "BK_LIGHTPANDA_BIN 或 PATH"],
      "capabilities": {
        "external": true, "bundled": false, "auto_download": false, "license": "AGPL-3.0",
        "render": false, "screenshot": false, "layout": false, "interactive": false,
        "extensions": false, "userscripts": false, "fingerprint_spoofing": false,
        "persistent_profile": false, "cookies": false, "js": true, "dom": true,
        "fetch_cli": true, "cdp": true, "read_only_fetch_only": true,
        "recommended_actions": ["fetch"],
        "unsupported_actions": ["open", "click", "hover", "hold", "drag", "screenshot", "upload", "scroll", "eval", "export_state", "import_state", "export_cookies"]
      },
      "reason": "未检测到 Lightpanda 二进制（不自动下载）"
    }
  }
}
```

> 注：上游 Lightpanda 支持 CDP / WebDriver BiDi 等接口，但 browserkit v1.19 **只使用**其 `fetch --dump html` CLI，不开放 CDP/交互会话；`cdp: true` 仅记录上游能力，`recommended_actions` 只有 `fetch`。

## 5. 错误码与处理 / Error codes

| 错误码 / Code | 含义 / Meaning | 建议 / Action |
|---|---|---|
| `BAD_ENGINE` | `engine` 不是 `http`/`lightpanda`（含别名 `lp`） | 改用 `--engine http` 或 `--engine lightpanda` |
| `LIGHTPANDA_MISSING` | 未找到/无法启动 Lightpanda 二进制（不自动下载） | 设置 `BK_LIGHTPANDA_BIN`、加入 PATH 或放到同级 `tools/lightpanda/` |
| `LIGHTPANDA_TIMEOUT` | 子进程超过总超时 | 增大 `--timeout`、减小 `--wait-ms` 或改用 `--wait-until load` / `--engine http` |
| `LIGHTPANDA_FAILED` | 二进制退出码非 0 或启动异常；`stderr_tail` 附尾部错误 | 检查二进制可运行、URL/代理可达；或改用 http / 浏览器会话 |
| `LIGHTPANDA_EMPTY` | 退出成功但无 HTML 输出 | 页面可能为空/加载失败；增大等待或改用 http / 浏览器会话 |
| `LIGHTPANDA_BAD_URL` | URL 非 http/https 或无法解析 | 检查 URL |
| `LIGHTPANDA_BAD_OPTION` | `wait_until` 不在枚举内或 `wait_ms` 非整数 | 枚举：`load/domcontentloaded/networkidle/done`；`wait_ms` 100–60000 |
| `LIGHTPANDA_UNSUPPORTED` | 非 GET、`data`/`json_body`、自定义请求头/Cookie | 改用 `--engine http` 或 `bk open + goto` |
| `MISSING_URL` | 没传 URL | `bk fetch <url>` |
| `ADAPTIVE_FAILED` 等 | 既有 fetch 管线异常 | 按既有 hint 处理 |

## 6. AGPL-3.0 与安全边界 / License & safety boundary

- **不打包**：仓库与绿色包只包含 browserkit 自己的 `lightpanda.py`（Apache-2.0），**不包含** Lightpanda 二进制或源码；`scripts/build_lite.py` 不会下载它。
- **不复制代码**：browserkit 只按 Lightpanda 公开 CLI 约定以子进程调用你本机已有的二进制；不修改、不内嵌、不链接 Lightpanda 代码。
- **不自动下载/安装**：发现逻辑只做本地文件与 PATH 检查（见 `lightpanda.binary()`），无网络导入与下载代码（单测静态检查 `no network imports`）。
- **不是沙箱**：Lightpanda 进程以当前用户权限运行，可访问本机网络与文件；不要把它当成隔离或安全边界。
- **不是反检测/风控绕过工具**：无真实浏览器指纹、无登录态、无扩展、无验证码能力；不得用于绕过登录、验证码、访问控制、付费墙、风控或限流。
- **仅只读抓取**：拒绝非 GET、请求体、自定义头/Cookie；不读取/写入 browserkit profile。

## 7. 完整免责声明 / Full disclaimer

### 中文

免责声明：Lightpanda 是第三方独立项目（AGPL-3.0），browserkit 仅以外部进程方式可选调用你本机自行安装的 Lightpanda 二进制，不随仓库或绿色包分发、不自动下载、不修改其代码。该后端只用于你已获授权的只读抓取与文本提取：它执行 JavaScript 并构造 DOM，但没有图形渲染，不支持截图、坐标点击、登录态、扩展或真实浏览器指纹，不是沙箱，也不是反检测/反风控工具。请遵守目标站点条款、robots 规则与适用法律；不得用于绕过登录、验证码、访问控制、付费墙、风控或限流，不得用于批量注册、撞库、抢购、刷量、抓取个人隐私或规避版权。Lightpanda 的性能数字来自其项目自测，不代表在所有页面成立；是否安装与使用由你自行决定并承担全部责任。

### English

Disclaimer: Lightpanda is an independent third-party project licensed under AGPL-3.0. browserkit only invokes, as an optional external process, a Lightpanda binary that you installed yourself; it is not bundled in this repository or the portable package, is never downloaded automatically, and its code is not modified. This backend is for authorized read-only fetching and text extraction only: it executes JavaScript and builds a DOM but has no graphical rendering, no screenshots, no coordinate clicks, no login state, no extensions, and no real browser fingerprint. It is not a sandbox and not an anti-detection or anti-risk-control tool. Follow target-site terms, robots rules, and applicable law; do not use it to bypass login, CAPTCHA, access controls, paywalls, risk controls, or rate limits, or for bulk registration, credential stuffing, scalping, engagement farming, harvesting personal data, or circumventing copyright. Lightpanda's performance figures come from its own benchmarks and may not hold for every page. Whether to install and use it is your decision and your responsibility.

## 8. 验收 / Acceptance

- 未设置 `BK_LIGHTPANDA_BIN` 且 PATH 无二进制时：`bk fetch ... --engine lightpanda` 返回 `LIGHTPANDA_MISSING`（不崩溃、不下载）；`bk engine health` 的 `external_engines.lightpanda.available=false`。
- 用测试假二进制（`tests/unit/test_lightpanda.py`）验证：参数 `fetch --dump html --wait-until … --wait-ms … [--http-proxy …] [--obey-robots] URL`、HTML 回执、`out` 落盘、`show_html`、Scrapling `fetch_html` 分支与回退、非 GET/请求体/自定义头拒绝、超时/失败/空输出、daemon 标记与错误 hint、CLI/MCP 转发、engine_health 外部能力、batch fetch 步骤。
- 全量单测 ≥135 passed（v1.19 新增 11 项 Lightpanda 用例）。