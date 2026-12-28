# dsh-host — browserkit 的 DSH 兼容宿主原型

`dsh-host` 是一个**无界面（headless）的 DeepSeek Harness（DSH）插件宿主**。它不重写 DSH，而是直接复用官方 Cordis / DSH 运行时包，加载 DSH Bundle 插件，把插件注册的工具汇总到同一个 `ctx.tools` 注册表，再通过 CLI 或 TypeScript API 调用。

- 方向互补：`adapters/dsh-browserkit` 是「browserkit 作为 DSH 插件被调用」；本包是反方向「让 browserkit 侧宿主加载别人的 DSH 插件」，两者合起来构成“半个 DSH”的兼容面。
- 当前版本 `0.1.0`，属于**原型**：已在 Windows + Node 22.23.2 + DSH `0.3.0-rc.5` 上实测 5 个热门工具型 DSH 插件能够加载，并通过真实 `ctx.tools.execute` 管线执行工具（含 `dsh-free-search` 13 个工具）。
- **它不是完整 DSH**：没有 GUI、Agent Loop、会话持久化、设置 UI 持久化、插件市场或安全沙箱，详见下方边界说明。

---

## 架构

```
browserkit CLI / 你的程序
        │
        ▼
dsh-host（独立 Node 进程 / sidecar，无界面）
        ├─ 官方 @deepseek-ai/cordis Context
        ├─ 宿主核心服务：sessionProjections 最小桩 → SystemPrompt → ToolsService → NativeToolRegistry
        ├─ 可选官方能力：ctx.fs（@deepseek-ai/dsh-fs-local）、ctx.web（@deepseek-ai/dsh-web）
        ├─ 无界面设置服务：ctx.settings（内存命名空间，支持 describe/mutate/update/replace）
        └─ DSH Bundle 插件（读取 package.json → dsh.bundle.patch → cordis.patch.yml 的 insert 行）
                └─ 插件调用 ctx.tools.register() 注册的工具
        │
        ▼
CLI：doctor（逐个插件体检）/ tools（列出工具）/ call（执行工具）
库：createHost() / host.callTool() / probePlugins()
```

它实际完成的事情：

1. 解析已安装 npm 包的 `dsh.bundle.patch`（YAML 顶层数组），读取 `insert` 的每一行 `id / name / config / disabled`。
2. 按 DSH 配置叠加方式处理覆盖：行自带 config → 宿主 `pluginConfig[包名]` → `pluginConfig[row.name]` → `pluginConfig[row.id]`。
3. 兼容两种插件导出形态：ESM 命名空间导出（`export function apply`）与 `default` 类/函数导出。
4. 挂载官方运行时：`SessionProjections` 最小桩、`SystemPrompt`、`ToolsService`、`NativeToolRegistry`；可选挂载官方 `dsh-fs-local`、`dsh-web` 和内存版 `ctx.settings`（默认开启）。`settings.mutate('web', ...)` 会同步驱动 `ctx.web` 的 provider 选择引用，不重挂载服务。
5. 读取 Cordis fiber 状态（`2 = ACTIVE`、`0 = PENDING`、`3 = FAILED`），计算 `status / rows / missing / tools` 兼容报告。
6. 通过真实 `ctx.tools.execute` 执行工具，带 `AbortSignal.timeout` 超时，返回 `{ tool, isError, value, content }`。
7. CLI 把第三方插件写到 stdout 的日志转到 stderr，保证 stdout 始终是单个可解析 JSON。

---

## 快速开始

要求：Node.js ≥ 22、pnpm 10。

```powershell
cd adapters/dsh-host
pnpm install
pnpm build
pnpm test
```

使用示例配置体检 5 个热门插件：

```powershell
node lib/cli.js doctor --config dsh-host.config.example.json
node lib/cli.js tools  --config dsh-host.config.example.json
node lib/cli.js call search_fetch_tool_manual --config dsh-host.config.example.json --args '{"topic":"list"}'
```

PowerShell 下 `--args` 的引号容易丢，复杂参数可用 `--args-file`：

```powershell
node lib/cli.js call apply_patch --config dsh-host.config.example.json --fs-cwd D:\tmp\bk-dsh-ws --args-file patch.json
```

最小化无 fs / web 的调用：

```powershell
node lib/cli.js call fixture_echo --plugins dsh-host-fixture --no-fs --no-web --args '{"text":"hi"}'
```

### CLI 命令

| 命令 | 作用 | 退出码 |
|---|---|---|
| `doctor` | 每个插件在独立新宿主里试挂载，输出兼容报告（互不影响） | 0；CLI 自身异常为 1 |
| `tools` | 在一个共享宿主里加载全部插件并列出工具（含归属插件/row 与参数 schema） | 0；异常 1 |
| `call <tool>` | 加载宿主并调用单个工具，输出 `ToolCallResult` JSON | 0（工具返回错误也以 `isError:true` 输出）；未知工具 2；CLI 异常 1 |
| `help` / `version` | 帮助与版本信息 | 0 |

通用参数：`--config <file>`（默认读当前目录 `dsh-host.config.json`，没有则空配置）、`--plugins a,b`、`--no-fs`、`--no-web`、`--no-settings`、`--fs-cwd <dir>`、`--timeout <ms>`（默认 120000）、`--args '<json>'` / `--args-file <file>`。环境变量 `DSH_HOST_CONFIG` 也可指定配置文件。

### 配置文件

见 [`dsh-host.config.example.json`](dsh-host.config.example.json)：

```json
{
  "plugins": ["dsh-blender-plugin", "dsh-windows-mcp", "dsh-patch-edit-plus", "dsh-union-search"],
  "pluginConfig": {
    "dsh-blender-plugin": { "autoStart": false, "tui": false },
    "dsh-patch-edit-plus": { "allowUnifiedDiff": true, "allowCodexPatch": true },
    "dsh-union-search": { "provider": "bing", "disabledEngines": [], "bingMarket": "zh-CN" }
  },
  "services": { "fs": true, "web": true, "settings": true },
  "fsCwd": "."
}
```

| 字段 | 含义 |
|---|---|
| `plugins` | 要加载的 DSH Bundle 包名，按顺序加载；**不会自动发现或安装** |
| `pluginConfig` | 覆盖键可为包名、`row.name` 或 `row.id`，后者优先级更高 |
| `disabledPlugins` | 整个跳过的包名 |
| `services.fs` / `services.web` / `services.settings` | 是否挂载 `dsh-fs-local` / `dsh-web` / 内存版 `ctx.settings`，默认都为 `true`（为了兼容常见插件） |
| `fsCwd` | `ctx.fs` 的相对路径基准与相对路径起点；默认当前目录；**不是安全沙箱** |
| `settleMs` | 每挂载一行后的等待时间，默认 100ms |

### 安装/试用新插件

在本包目录里安装（插件是 Node 包）：

```powershell
pnpm add <dsh-plugin-package>
```

然后把包名加入 `plugins`；如果插件默认会自动启动外部后端、监听端口或弹出 UI，先在 `pluginConfig` 中关闭这些开关再试。`dsh-host` 只负责加载与调用，不负责替你审查插件行为。

### TypeScript API

```ts
import { createHost, probePlugins } from 'dsh-host'

const host = await createHost({
  plugins: ['dsh-patch-edit-plus', 'dsh-union-search'],
  pluginConfig: {
    'dsh-patch-edit-plus': { allowUnifiedDiff: true },
    'dsh-union-search': { provider: 'bing', bingMarket: 'zh-CN' },
  },
  services: { fs: true, web: true },
  fsCwd: 'D:/tmp/bk-dsh-ws',
})

console.log(host.reports)                  // 兼容报告
console.log(host.tools())                  // 当前注册工具 + 归属 + schema
const res = await host.callTool('search_fetch_tool_manual', { topic: 'list' })
console.log(res.isError, res.value)
await host.close()

const reports = await probePlugins(['dsh-free-search']) // 独立宿主逐个探测（默认会挂载 settings）
```

公开类型与函数从 [`src/index.ts`](src/index.ts) 导出：`createHost`、`probePlugins`、`readBundle`、`extractRows`、`BundleError`、`DSH_RUNTIME_VERSION`、`describeHostServices` 及 `DshHost / HostOptions / PluginReport / ToolInfo / ToolCallResult` 等。

---

## 热门插件兼容矩阵（2026-12-26 实测）

运行环境：Windows x64、Node `v22.23.2`、pnpm `10.34.10`、DSH 运行时包 `0.3.0-rc.5`、Cordis `4.2.1`。`pnpm test` 共 11 项测试全部通过（含真实工具执行）。

| 插件 | 版本 | 状态 | 注册工具数 | 实测动作 | 说明与限制 |
|---|---|---|---|---|---|
| `dsh-blender-plugin` | 3.0.6 | `compatible` | 15 | `blender_rt_plan({op:"catalog"})` 返回 `verdict=pass`，目录 34 family / 228 op | 宿主必须覆盖 `{autoStart:false,tui:false}`，默认 `autoStart:true` 可能拉起外部后端；真实建模/渲染仍需要本机 Blender 与该插件后端 |
| `dsh-windows-mcp` | 0.2.26 | `compatible`（宿主行） | 3 | `windows_mcp_doctor({})` 返回环境诊断报告 | Bundle 第二行 `windows-mcp-bridge` 依赖 DSH 桌面安装包内置的 `@deepseek-ai/dsh-mcp-client`，本宿主按 bundle 默认 `disabled` 跳过，未接 MCP 客户端；真实桌面桥接还需安装 uv/Windows-MCP 并启用 bridge。`windows_computer_use / windows_desktop` 仅验证注册，未执行真实桌面操作 |
| `dsh-patch-edit-plus` | 0.4.36 | `compatible` | 1 | `apply_patch` unified diff 在临时 `fsCwd` 创建 `demo.txt`（+2 行，内容正确） | 需 `ctx.fs`；`allowCodexPatch` 配置已打开但 Codex patch 格式未单独实测；`dsh-fs-local` 的 `cwd` 不是沙箱（见安全） |
| `dsh-union-search` | 0.41.84 | `compatible` | 6 | `search_fetch_tool_manual({topic:"list"})` 离线返回手册列表 | 需 `ctx.web`；真实联网搜索/抓取未在自动化测试中调用；包声明 peer 版本较旧（最高 0.3.0-rc.2），在 0.3.0-rc.5 上实测可加载 |
| `dsh-free-search` | 1.5.3 | `compatible` | 13 | `cache_search({query:"..."})` 离线执行返回 `hits: []`；`dsh-host` 默认挂载内存版 `ctx.settings` | 插件依赖 `ctx.web` + `ctx.settings`；设置写入仅在本宿主进程内有效，不持久化到 profile；联网搜索/抓取需真实网络与出口策略，未在自动化测试中默认联网 |
| 其他热门插件 | — | 未实测 | — | — | `dsh-image-gen`、`dsh-ops`、`dsh-plugin-catalog`、`dsh-md-preview`、`dsh-persist`、`dsh-im`、`dsh-agent-teams`、`dsh-pocket`、`dsh-connect-workbuddy` 等本轮未纳入；其中大量依赖 UI、session、agent、settings、远程账号或桌面壳，无界面工具宿主不承诺兼容 |

### 状态含义

| 状态 | 条件 |
|---|---|
| `compatible` | 包内启用的行全部 `ACTIVE`（bundle 中 `disabled` 的行不计） |
| `partial` | 至少一行 `ACTIVE`，同时存在 `PENDING / FAILED / 跳过` 的行 |
| `needs-services` | 没有 `ACTIVE` 行，但存在等待缺失服务的 `PENDING` 行（`missing` 会列出服务名） |
| `failed` | 包加载失败、插件 apply 抛错或 fiber 进入 `FAILED` |
| `unsupported` | 包未声明 `dsh.bundle.patch`，或所有启用行都无法导入/无活动能力 |
| `disabled` | 被宿主配置 `disabledPlugins` 跳过，或 bundle 全部行 disabled |

> 兼容矩阵只代表上表列出的具体版本与实测动作；DSH 仍是 developer preview，升级 `@deepseek-ai/*` 版本后需要重跑 `pnpm test` 验证。

### 热门生态静态兼容扫描（Top 1000）

`scripts/scan-registry.mjs` 只拉 npm manifest / tarball（超过 5MB 或下载失败时用 unpkg / jsdelivr 按文件回退）做源码静态分析，**不安装、不 import、不执行插件代码**。2026-12-26 扫描 `keywords:dsh-plugin` 搜索排名前 1000 个包：

- 971 个带 bundle patch，961 个完成分类（103 个触发 CDN 单文件回退、其中 94 个完成分类；剩余 10 个为 9 个缺 server entry + 1 个空 patch）。
- `compatible_now` 367 个（占样本 36.7%，占已分类 bundle 38.2%）；其中 `toolCapable` 191 个。
- 补 `settings` 后可加载 375 个（37.5% / 39%），其中 `toolCapable` 197 个。
- 剩余 543 个缺其他服务（`webServer` 225、`llm` 135、`agents` 100、`connection` 83 居前）；43 个引用外部 bundle 行。
- `compatible_now` 仅表示 server/bundle 在无界面宿主静态可激活，**不代表 client UI 能渲染或工具已实测可用**；82.0% 的 bundle 同时带 client UI 字段。

完整表格与示例见 [`docs/registry-scan.md`](docs/registry-scan.md)。复跑：

```powershell
pnpm scan:registry --top 1000 --out D:\tmp\dsh_scan\top1000.json --out-md D:\tmp\dsh_scan\top1000.md
```

---

## 安全边界（务必先读）

- **第三方 DSH 插件就是可执行的 Node 代码**，拥有当前进程的文件、网络、子进程权限。`dsh-host` 原型**不做代码沙箱、不做权限提示、不做审计**。
- **显式 opt-in**：宿主不会自动发现或安装插件；只加载 `--plugins` 或配置文件里明确列出的包。不要加载来源不明的 npm 包。
- **隔离运行**：建议在独立 Windows 用户/虚拟机/容器中运行；启动前清理敏感环境变量。`dsh-host` 不会主动注入 browserkit daemon token，但如果你的 shell 环境里已有 token、Cookie、API Key，插件进程仍可读取继承的环境变量。不要把 `data/daemon.token`、登录态或密钥暴露给不可信插件。
- **`dsh-fs-local` 的 `cwd` 不是沙箱**：官方说明相对路径以 `cwd` 为基准，但绝对路径和 `..` 可以越界；插件本身也可以直接 `import('node:fs')`。`--fs-cwd` 只用于范围约定与测试隔离，真正的隔离要靠 OS 账户/容器/只读挂载。
- **`dsh-web` 只提供 provider 注册与路由**，不等于联网限制；插件仍可直接联网，也会带回 `<untrusted-web-content>` 包装的外部内容，接入模型前应保留该边界。
- **慎用默认自动启动**：加载前先看插件 bundle 与 README；对会拉后端、装依赖、开端口、弹 UI 的插件（例如 blender 的 `autoStart`）在 `pluginConfig` 中关闭后再加载。本宿主不提供权限弹窗来替你拦截。
- 不需要 fs/web 时显式 `--no-fs --no-web`，减少暴露面。
- 不提供绕过登录/验证码/访问控制/限流的能力，也不承诺 100% 兼容或 100% 安全。

---

## 当前不包含 / 下一步

当前不包含：

- Agent Loop、会话日志、真实 `SessionProjections`、系统提示词拼装、UI 插件运行时、账号/远程/IM 托管；
- 官方 `dsh-settings` 的 profile 持久化 / Loader 配置编辑（当前提供无界面内存版 `ctx.settings`，可让依赖 settings 的插件激活与读写，但重启后不保留修改）；
- 官方 MCP 客户端桥（所以 `dsh-windows-mcp` 的 bridge 行不生效）；
- 插件安装器/市场、权限沙箱、热重载、事件/策略桥（`before_action` 等 hook 与 DSH `tools/pre-execute` 的双向转发）。

建议的下一步（按收益排序）：

1. ~~**补 `settings` 服务适配**~~（已完成内存版）：`dsh-free-search` 已从 `needs-services` 变为 `compatible`（13 工具）；后续如需跨进程持久化，再接官方 profile 配置编辑。
2. **接事件/策略钩子**：把 browserkit 的 hook 与 DSH `tools/pre-execute` 等 waterfall 事件桥接，让策略拦截器能管住第三方插件工具调用。
3. **与 browserkit CLI 集成**：例如 `bk dsh doctor/tools/call` 或统一侧车管理，并加允许列表/环境隔离启动器。
4. **扩展兼容矩阵**：补测 `dsh-image-gen`、`dsh-ops`、`dsh-md-preview`、`dsh-persist`、`dsh-plugin-catalog` 等；UI/远程/Agent 类明确列为“需要完整 DSH 运行时”，不硬凑兼容。
5. **CI**：把 `dsh-host` 的 fixture 单测/CLI 测试与轻量兼容烟测接入仓库 CI；重插件或网络调用保持手动触发。

---

## 目录结构

```
adapters/dsh-host/
├── package.json                 # dsh-host@0.1.0，固定官方运行时版本，热门插件作为 devDependencies
├── tsconfig.json
├── dsh-host.config.example.json # 5 个热门插件示例配置（含安全覆盖项）
├── src/
│   ├── bundle.ts                # 解析 dsh.bundle.patch（insert/disabled/config）
│   ├── services.ts              # 运行时版本与服务清单
│   ├── settings.ts              # 无界面内存版 ctx.settings（describe/mutate/update/replace）
│   ├── host.ts                  # createHost / probePlugins / 工具执行 / 报告
│   ├── cli.ts                   # doctor / tools / call
│   ├── types.ts
│   └── index.ts
├── lib/                         # tsc 构建产物（随仓库提交）
├── scripts/
│   └── scan-registry.mjs        # npm 热门 DSH 插件静态兼容扫描器（不执行插件代码）
├── docs/
│   └── registry-scan.md         # Top 1000 静态扫描报告（2026-12-26）
└── test/
    ├── unit.test.mjs            # fixture Bundle、覆盖配置、缺服务、CLI stdout 洁净
    ├── compat.popular.test.mjs  # 5 个热门插件加载 + 真实/离线工具执行；settings 关闭时缺服务报告
    └── fixtures/                # 本地最小 DSH Bundle 测试夹具
```

## 验证记录（2026-12-26）

- `pnpm test`：11 / 11 通过（新增 settings 服务单测、dsh-free-search 激活与离线 `cache_search` 验证）。
- 共享宿主加载 4 个热门插件：共注册 25 个工具（15 + 3 + 1 + 6），名称无冲突，每个工具带归属插件与 row。
- 真实调用：
  - `apply_patch`：unified diff 创建文件成功，返回 `applied: true`，落盘内容 `hello\nworld\n`；
  - `search_fetch_tool_manual`：返回 `isError:false` 与手册列表；
  - `blender_rt_plan(op="catalog")`：返回 `envelope.verdict="pass"`，34 family / 228 op；
  - `windows_mcp_doctor`：返回 `isError:false` 与完整诊断报告（本机未装 uv/Windows-MCP，报告 `verdict: action required` 属工具自身的环境诊断，不是调用失败）。
- `dsh-free-search`（挂载内存版 `settings`）：`status: compatible`，13 个工具注册，`cache_search` 离线调用返回 `isError:false`、`hits: []`；`--no-settings`/`services.settings:false` 时仍如实报告 `needs-services`、`missing:["settings"]`。
- CLI stdout 均为可解析 JSON；第三方插件日志只出现在 stderr。