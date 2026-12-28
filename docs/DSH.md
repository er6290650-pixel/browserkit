# DeepSeek Harness (DSH) 集成指南

browserkit 提供三条与 DeepSeek Harness（DSH）相关的路径：前两条把 browserkit 接进 DSH，第三条反过来让 browserkit 侧宿主加载 DSH 插件。

| 方式 | 形态 | 暴露能力 | 适用场景 | 状态 |
|---|---|---|---|---|
| **A. MCP 接入**（P0） | DSH 内置 `@deepseek-ai/dsh-mcp-client` 拉起 `browserkit mcp`（stdio） | `BK_MCP_TOOLS=core` 的 15 个核心工具，名称前缀 `mcp__<serverName>__` | 零代码、想直接用完整浏览器工具集 | 已用 DSH 0.3.0-rc.5 实测通过 |
| **B. 原生 Cordis 插件**（P1） | [`adapters/dsh-browserkit`](../adapters/dsh-browserkit)（TypeScript，Cordis Bundle） | `bk_open` / `bk_snap` / `bk_close` 三个结构化工具 | 工具列表轻量、按 DSH 插件规范安装与卸载 | 已构建并通过单元 + 真实 Cordis 集成测试 |
| **C. 反向兼容宿主**（原型） | [`adapters/dsh-host`](../adapters/dsh-host)（TypeScript，独立 Node 无界面侧车） | 解析 DSH Bundle patch，把第三方插件工具注册进统一 `ctx.tools`，供 CLI/API 调用 | 想复用热门 DSH 工具插件、做“半个 DSH” | 已实测 5 个热门工具型插件加载并执行工具（含 `dsh-free-search` 内存版 `settings` 激活） |

A、B 两条路径都只调用本机 browserkit daemon，**都不会自动启动或停止 daemon**；使用前请先让 daemon 在目标端口运行（`bk status` 可查看）。方式 C 是独立宿主原型，不依赖 browserkit daemon，也不修改 browserkit 的 Python 插件系统。

---

## 方式 A：DSH 内置 MCP 客户端接入 `bk mcp`

面向：已安装 DSH（0.3.0-rc.5 验证）；希望一次接入全部核心 MCP 工具。

在 DSH 的 profile 补丁（例如 `$DSH_HOME/profiles/web/cordis.patch.yml`）追加，或把下面的内容存为单独文件并通过 `dsh --profile web --patch <file>` 传入：

```yaml
- insert:
    - id: browserkit-mcp
      name: "@deepseek-ai/dsh-mcp-client"
      config:
        serverName: browserkit
        transport: stdio
        command: C:/path/to/browserkit/.venv/Scripts/python.exe
        args: ["-m", "browserkit", "mcp"]
        cwd: D:/path/to/browserkit
        env:
          BK_MCP_TOOLS: core
          BK_PORT: "8765"
          PYTHONPATH: D:/path/to/browserkit
        failOnStartupError: true
```

要点：

- **入口必须是 `python -m browserkit mcp`**（或等价控制台脚本 `browserkit-mcp`），不要写 `-m browserkit.mcp_server`：后者没有 `__main__` 启动 `serve()`，DSH 会看到子进程立刻退出。
- `command` 要指向**真正装了 browserkit 依赖（patchright 等）的解释器**：源码用仓库自己的 `.venv`；Windows 绿色包解压目录自带的 Python 也可。仅装好 browserkit 的普通环境不需要 `cwd` / `PYTHONPATH`。
- `BK_MCP_TOOLS=core` 启动时固定 15 个核心工具（推荐，上下文稳定）；需要全部工具改为 `full`，或用 `BK_MCP_TOOLS` 逗号白名单（详见主 README 的 MCP 章节）。
- `serverName` 需匹配 `[A-Za-z0-9_-]{1,32}`；DSH 会把工具映射为 `mcp__browserkit__browser_open` 这类名称。
- `failOnStartupError: true` 让握手失败在启动时暴露，而不是静默缺工具。
- DSH 启动 Web profile 时默认会尝试打开系统浏览器；CI / 无桌面环境可加 `--no-open`。

**验证过的真实链路**（DSH 内置 mcp-client 使用的 `@modelcontextprotocol/client@2.2.0` + `StdioClientTransport`，以及 DSH Web 实际拉起子进程）：

1. `initialize` 返回 `serverInfo: { name: "browserkit", version: "1.27.0" }`；
2. `tools/list` 返回 15 个 core 工具；
3. `browser_open { url: "https://example.com", headless: true, engine: "chromium" }` → `{ ok: true, profile: "default", ... }`；
4. `browser_snapshot { profile: "default", max_refs: 10, include_text: false }` → `{ url: "https://example.com/", title: "Example Domain", refs: [...] }`；
5. `browser_close { profile: "default" }` → `{ ok: true, closed: true }`；
6. 整条链路 `isError: false`；DSH Web 启动后 MCP 子进程持续存活，未触发 `failOnStartupError`。

---

## 方式 B：原生 Cordis 插件 `dsh-browserkit`

面向：希望按 DSH Bundle 方式安装、只要最小工具集（先用 `open → snap → close` 跑通）的 Harness 用户。

### 目录结构

```
adapters/dsh-browserkit/
├── package.json          # dsh-browserkit@0.1.0，声明 dsh.bundle.patch 与 peerDependencies
├── cordis.patch.yml      # Bundle 层：insert id/name 为 dsh-browserkit 的插件行
├── tsconfig.json
├── src/
│   ├── config.ts         # Schemastery Config + resolveConfig 校验
│   ├── daemon.ts         # daemon HTTP 客户端（token 轮换 / 超时 / 错误规范化）
│   ├── tools.ts          # bk_open / bk_snap / bk_close
│   └── index.ts          # name / inject / Config / apply
├── lib/                  # tsc 构建产物（随仓库提交，便于 DSH 直接加载）
└── test/
    ├── unit.test.mjs     # 本地伪 daemon 的 11 项单元测试
    └── integration.dsh.test.mjs  # 真实 Cordis + ToolsService + NativeToolRegistry 集成测试
```

### 构建与测试

```powershell
cd adapters\dsh-browserkit
pnpm install
pnpm run build
pnpm test          # 构建后跑全部测试（单元 11 项 + 集成 2 项）
```

只跑某一组：

```powershell
node --test test/unit.test.mjs
node --test test/integration.dsh.test.mjs
```

Node 要求：适配器 `engines.node >= 22`。DSH 0.3.0-rc.5 自身声明 `^24.22.3`，本地验证环境为 Node 22.23.2，构建与真实 Cordis 集成测试均通过；生产使用建议直接配 DSH 官方要求的 Node 24。

### 安装到 DSH

DSH 插件以 Bundle 发布，本地目录安装（在 DSH 已可执行的终端中，路径指向包含 `package.json` 的适配器目录）：

```powershell
dsh plugin --profile web add D:\repos\browserkit\adapters\dsh-browserkit
```

安装后 Bundle 层只负责插入插件行：

```yaml
- insert:
    - id: dsh-browserkit
      name: dsh-browserkit
```

### 配置

用户级配置写在该 profile 的 `cordis.patch.yml`（或 `--patch` 文件）里，按 `id` 覆盖整行 config：

```yaml
- id: dsh-browserkit
  config:
    baseUrl: http://127.0.0.1:8765
    tokenFile: D:/repos/browserkit/data/daemon.token
    profile: default
    timeoutMs: 120000
```

| 字段 | 默认值 | 说明 |
|---|---|---|
| `baseUrl` | `http://127.0.0.1:8765` | 必填为 `http`/`https` 且仅回环主机（`127.0.0.1` / `localhost` / `[::1]` / `::1`）；禁止内嵌凭据、path、query、hash。防止 token 被发往非本机服务。 |
| `tokenFile` | `data/daemon.token` | **建议填绝对路径**：相对路径按 DSH 进程的 cwd 解析，而不是 browserkit 仓库根。每次请求前都会重读该文件并 `.trim()`，所以 daemon 重启轮换 token 后无需重启 DSH。 |
| `profile` | `default` | 调用方未传 `profile` 时使用的 browserkit profile 名。 |
| `timeoutMs` | `120000` | 单次 daemon HTTP 请求超时；须为正有限数，向下取整且不超过 2^31-1。工具层超时额外放宽 5 秒。 |

鉴权：请求头 `X-BK-Token` 只来自 `tokenFile`，适配器不持有、不缓存、不回显 token。适配器不做任何 daemon 进程管理。

### 工具

三个工具都以 `defineTool` 注册，声明 `inject = ['tools']`，注册随 Cordis Fiber 自动挂载/撤销；输出 `output.schema = { type: "json" }`，`render` 为单个文本块（JSON 字符串），并保留 browserkit daemon 返回的原始字段。

| 工具 | 参数（均可选） | 转发 |
|---|---|---|
| `bk_open` | `profile`、`url`、`engine: camoufox \| chromium`、`headless`、`ephemeral` | `POST /open`。非临时会话总是发送 `profile = 参数或默认值`；`ephemeral: true` 时仅在显式传 `profile` 时发送，并加 `ephemeral: true`；`url` 去首尾空白后非空才发送。 |
| `bk_snap` | `profile`、`max_refs`、`max_text`、`include_text`、`text_offset` | `POST /action`，body 含 `{ profile, action: "snapshot", ...已传字段 }`。 |
| `bk_close` | `profile`、`force` | `POST /close`，body 含 `{ profile }`，`force` 为真时加 `force: true`。 |

与 MCP 工具对应：`bk_open ↔ browser_open`、`bk_snap ↔ browser_snapshot`、`bk_close ↔ browser_close`。页面变化后 ref 会重新编号，`bk_close` 默认保留 browserkit 的阶段保护（challenge / submitting / navigating 等），确认立即关闭时传 `force: true`。

### 错误契约

适配器尽量原样透传 browserkit 的 `{ ok: false, code, hint, next_action, retryable }`（例如 `UNAUTHORIZED`、`SESSION_PENDING`、`INVALID_PROFILE`、`PROXY_UNREACHABLE`）；只有协议层失败才由适配器生成以下错误码，统一为 `{ ok: false, code, hint, retryable }`：

| code | 触发条件 | retryable |
|---|---|---|
| `ADAPTER_TOKEN_UNAVAILABLE` | `tokenFile` 不存在、不可读或内容为空（不发起网络请求） | `true` |
| `ADAPTER_DAEMON_UNREACHABLE` | 连接失败、请求超时或被系统中止；`hint` 说明不会自动启停 daemon，超时含毫秒数 | `true` |
| `ADAPTER_BAD_RESPONSE` | HTTP 200 但响应不是 JSON 对象 | `false` |
| `ADAPTER_HTTP_ERROR` | 非 2xx 且响应体不是 JSON 对象；`hint` 含状态码 | 5xx / 429 为 `true`，其余 `false` |

安全约束：错误输出绝不包含 token、堆栈或原始响应体。调用方通过 `exec.signal` 主动取消时按 `AbortError` 原样传播，不包装成普通失败对象。

### 验证记录（2026-12-26）

- `pnpm run build`：通过（TypeScript 5.9.3）。
- `node --test test/unit.test.mjs`：11 项通过。覆盖注册恰好 3 个工具与 `inject: ['tools']`、Config 非法值拒绝、三接口路径/方法/头/body 与返回值原样保留、显式 `profile` 覆盖、ephemeral 省略默认 profile、token 热轮换、browserkit 错误契约透传、网络失败/缺失 token/非 JSON 响应/超时/调用方 abort。
- 真实 browserkit daemon 端到端（隔离端口 8899，browserkit 1.27.0）：通过真实 Cordis + `ctx.tools.execute` 依次调用 `bk_open`（`https://example.com`，chromium，headless，profile `dsh_e2e`）→ `bk_snap` → `bk_close`；返回 `ok=true`、`title=Example Domain`、`refs=1`，关闭后 `after dispose: []`。
- DSH CLI 安装与启动（DSH 0.3.0-rc.5，临时 `DSH_HOME`）：`dsh plugin --profile web add D:\repos\browserkit\adapters\dsh-browserkit` 安装成功（pnpm 记为 `link:`）；`--dump-config` 显示 Bundle 行已插入且 `--patch` 的 `baseUrl` / `tokenFile` / `profile` / `timeoutMs` 覆盖生效；真实启动 Web profile 后约 30 秒内监听 `127.0.0.1:3080`，stderr 为空，测试后已结束进程。
- `node --test test/integration.dsh.test.mjs`：2 项通过（真实 `@deepseek-ai/cordis@4.2.1` + `@deepseek-ai/dsh-tools@0.3.0-rc.5` 的 `ToolsService` + `NativeToolRegistry`）：
  - 挂载后 `ctx.tools.getAll()` 恰好含 `bk_open / bk_snap / bk_close`；通过真实 `ctx.tools.execute` 流水线跑 `bk_open → token 文件轮换 → bk_snap → bk_close`，请求路径与 token 版本符合预期，`result.content[0].text` 为 `result.value` 的 JSON；插件 Fiber `dispose()` 后三工具从注册表消失，再次调用不会触达 daemon；
  - daemon 不可达时流水线得到规范值 `ADAPTER_DAEMON_UNREACHABLE`（`isError: false`、`retryable: true`），渲染结果不含 token 与堆栈。

### 已知边界与后续

- **P2（后续）**：按同样方式补 `bk_click / bk_type / bk_shot` 等高频动作，并从 `bk spec --json` 生成参数 schema，避免手写漂移。
- **P3（部分推进）**：DSH Bundle 通用 loader 已在方式 C 的 `dsh-host` 原型中独立实现（不改写 `browserkit/plugins.py`）；双向事件桥（browserkit hooks ↔ DSH Event/Policy）仍暂缓。
- DSH 仍处于 developer preview，插件规范可能变动；适配器通过 `engines.dsh: ">=0.3.0-rc.5 <0.4.0"` 与 peer 范围声明兼容边界。
- 适配器每次调用多一层本机 HTTP 转发；极高频场景可后续评估直连，但当前三工具以协议简洁与错误契约一致为先。
- 权限与合规：本适配器只转发操作指令，不提供绕过登录、验证码、访问控制、付费墙、风控或限流的能力，也不承诺 100% 防护；仅在本机回环地址通信。

---

## 方式 C：反向兼容宿主 `dsh-host`（原型）

面向：不只让 browserkit 被 DSH 调用，而是反过来在 browserkit 侧加载热门 DSH 插件工具，做成“半个 DSH”。

- 位置：[`adapters/dsh-host`](../adapters/dsh-host)，独立 Node 包 `dsh-host@0.1.0`，详细配置、API、兼容矩阵与安全边界见 [`adapters/dsh-host/README.md`](../adapters/dsh-host/README.md)。
- 原理：直接使用官方 `@deepseek-ai/cordis@4.2.1` + `@deepseek-ai/dsh-tools@0.3.0-rc.5` + `dsh-system-prompt` + `dsh-tool-registry-native` + `dsh-fs-local` + `dsh-web` 搭建无界面宿主；解析第三方包 `package.json → dsh.bundle.patch → cordis.patch.yml` 的 `insert` 行，挂载插件到同一个 `ctx.tools`，通过真实 `ctx.tools.execute` 调用工具。
- 不包含：GUI、Agent Loop、会话持久化、settings 持久化/profile 编辑器、官方 MCP 客户端桥、安全沙箱、插件市场安装器；UI/远程/IM/Agent 类插件不承诺兼容。当前提供无界面内存版 `ctx.settings`（默认开启，不落盘），用于激活依赖 settings 的工具型插件。

快速验证：

```powershell
cd adapters/dsh-host
pnpm install
pnpm test
node lib/cli.js doctor --config dsh-host.config.example.json
node lib/cli.js call search_fetch_tool_manual --config dsh-host.config.example.json --args '{"topic":"list"}'
```

2026-12-26 实测（Windows，Node 22.23.2，DSH 0.3.0-rc.5；2026-12-28 补内存版 `ctx.settings` 后 `pnpm test` 11/11 通过；共享宿主 4 个原热门插件共注册 25 个工具，另 `dsh-free-search` 独立探测注册 13 个工具）：

| 插件 | 版本 | 状态 | 实测动作 |
|---|---|---|---|
| `dsh-blender-plugin` | 3.0.6 | `compatible`（15 工具） | `blender_rt_plan({op:"catalog"})` 返回 `verdict=pass`（34 family / 228 op）；需覆盖 `{autoStart:false,tui:false}`，真实建模仍要本机 Blender 后端 |
| `dsh-windows-mcp` | 0.2.26 | `compatible`（宿主行 3 工具） | `windows_mcp_doctor({})` 返回诊断报告；bridge 行依赖 DSH 桌面壳内置 `@deepseek-ai/dsh-mcp-client`，原型跳过，实际桌面桥接未验证 |
| `dsh-patch-edit-plus` | 0.4.36 | `compatible`（1 工具） | `apply_patch` unified diff 成功创建文件（+2 行）；需 `ctx.fs`；`dsh-fs-local` 的 cwd 不是沙箱 |
| `dsh-union-search` | 0.41.84 | `compatible`（6 工具） | `search_fetch_tool_manual({topic:"list"})` 离线返回手册；真实联网搜索未在自动化测试中调用 |
| `dsh-free-search` | 1.5.3 | `compatible`（13 工具） | `cache_search({query:"..."})` 离线返回 `hits: []`；默认挂载内存版 `ctx.settings`，设置写入仅在进程内有效，不持久化 profile |

**热门生态静态扫描（2026-12-26，Top 1000）**：不安装/不执行插件，只解析 npm 包的 patch 与 server 入口源码。971 个带 bundle patch 的包中 961 个完成分类：`compatible_now` 367 个（占样本 36.7%、占已分类 bundle 38.2%，其中工具型 191 个）；补 `settings` 后 375 个（37.5% / 39%，工具型 197 个）；仍缺服务的 543 个中主要缺 `webServer`（225）、`llm`（135）、`agents`（100）、`connection`（83）；43 个引用外部 bundle 行。该口径仅表示 server/bundle 静态可激活，不代表 client UI 可渲染或工具已实测可用。完整分布与复跑命令见 [`adapters/dsh-host/docs/registry-scan.md`](../adapters/dsh-host/docs/registry-scan.md)。

安全提醒：第三方 DSH 插件是**可执行的 Node 代码**，原型不做沙箱/权限提示；只加载显式 opt-in 的包，建议在隔离 VM/独立系统账户/容器中运行，启动前清理 token、Cookie、API Key 等环境变量。`dsh-fs-local` 的 `cwd` 只是相对路径基准，不是访问边界；不需要 ctx.fs/ctx.web 时用 `--no-fs --no-web`。不要向不可信插件暴露 browserkit daemon token 或登录凭据。

下一步优先级：~~补 `settings` 服务以解锁 `dsh-free-search`~~（已用内存版 `ctx.settings` 完成）→ 事件/策略钩子桥接 → 与 `bk` CLI 统一入口及允许列表 → 扩展更多热门插件兼容测试与 CI 烟测。DSH 仍为 developer preview，升级官方运行时包后必须重跑兼容测试。

---

## 免责声明

browserkit 及本适配器用于本地自动化与开发辅助，须遵守目标网站服务条款与所在地法律法规。不得用于绕过验证码、登录认证、访问控制、付费墙、风控或限流，不得用于未授权访问、批量滥用或骚扰。适配器不自动启停 daemon、不上传数据、不远程采集；token 仅从本机文件读取并发送至回环地址。DSH 为第三方开发者预览软件，其插件规范与行为可能变化，本指南验证结论仅对应 0.3.0-rc.5。
