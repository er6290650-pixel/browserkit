# DSH 插件静态兼容扫描报告

- 生成时间：2026-12-26T14:55:11.353Z
- 数据源：npm registry search `keywords:dsh-plugin`（搜索总数 22276），按 npm 搜索排名取前 **1000** 个包
- 方法：只下载 manifest 与 tarball（超过大小上限或下载失败时，用 unpkg/jsdelivr 按文件回退抓取），解析 `dsh.bundle.patch / cordis.patch.yml` 与 JS 源码中的 `inject` / `ctx.<service>` / `tools.register`；**不安装、不 import、不执行任何插件代码**
- 注意：npm 搜索排名不等于下载量/质量；静态识别 `inject` 是启发式，结果用于估计分布，不是运行验证
- 口径：`compatible_now` 仅表示 server/bundle 行可在无界面宿主静态激活，**不代表 client UI 可渲染或工具已实测可用**；`toolCapable` 表示源码出现 `tools.register`，或顶层/动态 `inject` 含 `tools`

## 样本构成

| 指标 | 数量 | 占样本 |
|---|---:|---:|
| 搜索排名前 N 个包（去重） | 1000 | 100.0% |
| 带 dsh 字段 | 981 | 98.1% |
| 非 DSH / 无 dsh 字段 | 19 | 1.9% |
| bundle patch 插件 | 971 | 97.1% |
| 其中同时带 client UI 字段 | 820 | 82.0% |
| 仅 client UI（无 bundle patch） | 7 | 0.7% |
| 有 dsh 但无 bundle patch | 3 | 0.3% |
| manifest 获取失败 | 0 | 0.0% |
| 单包扫描异常 | 0 | 0.0% |
| bundle 已完成分类（patch 解析 + 兼容性判定） | 961 | 96.1% |
| tarball 超限/失败，触发 CDN 单文件回退 | 103 | 10.3% |
| 其中 CDN 回退后完成分类 | 94 | 9.4% |
| 解析失败 / 未分类 | 10 | 1.0% |

未分类拆解：entry_missing 9、empty_patch 1、patch_missing 0、patch_error 0。

## 兼容性静态估计

| 指标 | 数量 | 占样本 | 占已分类 bundle |
|---|---:|---:|---:|
| 当前宿主运行时即可（compatible_now） | 367 | 36.7% | 38.2% |
| 其中工具型（toolCapable） | 191 | 19.1% | 19.9% |
| 补 settings 服务后（含 compatible_now） | 375 | 37.5% | 39% |
| 补 settings 后其中工具型 | 197 | 19.7% | 20.5% |
| 已分类 bundle 中识别为工具型 | 501 | — | 52.1% |

## 状态分布

| 状态 | 数量 |
|---|---:|
| needs_services | 543 |
| compatible_now | 367 |
| needs_external_rows | 43 |
| not_dsh | 19 |
| entry_missing | 9 |
| compatible_after_settings | 8 |
| client_only | 7 |
| dsh_without_bundle | 3 |
| empty_patch | 1 |

## 缺失服务频次（已分类 bundle，按插件计）

| 服务 | 当前缺失该服务的插件数 | 补 settings 后仍缺 |
|---|---:|---:|
| webServer | 225 | 225 |
| llm | 135 | 135 |
| agents | 100 | 100 |
| connection | 83 | 83 |
| sessions | 66 | 66 |
| skills | 60 | 60 |
| settings | 54 | 0 |
| commands | 52 | 52 |
| credentials | 45 | 45 |
| workspaceRegistry | 32 | 32 |
| attachments | 29 | 29 |
| sessionController | 20 | 20 |
| subprocess | 20 | 20 |
| workingDirectory | 18 | 18 |
| sessionPersistence | 18 | 18 |
| loader | 17 | 17 |
| storageDomain | 17 | 17 |
| subagents | 17 | 17 |
| agentDefaultModel | 15 | 15 |
| typert | 15 | 15 |
| timer | 15 | 15 |
| agentPresets | 14 | 14 |
| sandboxPolicy | 11 | 11 |
| sessionQuery | 11 | 11 |
| sessionTitle | 10 | 10 |

## 排名分段

| 样本 Top | bundle patch | 已分类 bundle | compatible_now | 补 settings 后 | now 占样本 | 补 settings 后占样本 | now 占 bundle | 补 settings 后占 bundle |
|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| 100 | 98 | 93 | 42 | 43 | 42% | 43% | 45.2% | 46.2% |
| 300 | 291 | 283 | 113 | 115 | 37.7% | 38.3% | 39.9% | 40.6% |
| 500 | 485 | 476 | 181 | 184 | 36.2% | 36.8% | 38% | 38.7% |
| 1000 | 971 | 961 | 367 | 375 | 36.7% | 37.5% | 38.2% | 39% |

## 示例（按搜索排名）

### 当前可加载（compatible_now）

| 排名 | 包 | 版本 | 工具型 | client | 缺失服务（现在） | 缺失服务（补 settings 后） | 描述 |
|---:|---|---|---|---|---|---|---|
| 2 | `dshmarket` | 1.89.0 | N | Y | — | — | Visual plugin market inside DeepSeek Harness — browse, search, and one-click install community plugins. · DSH 可视化插件市场：逛一 |
| 3 | `dsh-skillpie` | 2.5.1 | N | Y | — | — | SkillPie skill library for DeepSeek Harness: a Skills tab beside Discover on the Plugins page - search and install agent |
| 4 | `dsh-tokenbank` | 0.3.32 | N | Y | — | — | DSH 免费模型插件：注册免费领 TOKEN，一键接入 TokenBank 免费模型并自动同步；支持会员专享模型、余额与微信充值、TOKEN 交易行情与排行榜、API Key 托管生息和低余额提醒。官网：https://bank.skill |
| 5 | `dsh-windows-mcp` | 0.2.26 | Y | Y | — | — | Windows desktop automation for DeepSeek Harness — plugs CursorTouch/Windows-MCP (screenshot, UI automation, input, clipb |
| 6 | `dsh-remote` | 2.1.2 | N | Y | — | — | SSH remote workspaces for DeepSeek Harness: parallel projects across hosts, remote file browsing and editing, recursive  |
| 7 | `dsh-union-search` | 0.41.84 | Y | Y | — | — | Union web search for DeepSeek Harness (renamed from dsh-free-search): free keyless engines + many professional paid sear |
| 8 | `dsh-windows-parallel-mcp` | 0.40.0 | Y | Y | — | — | A computer use deeply shaped by SkyDive — the macOS-first pilot that put DSH-native desktop flow on the map and taught w |
| 18 | `dsh-cost-meter` | 1.9.130 | N | Y | — | — | DeepSeek Harness 会话费用统计插件:本会话成本、当日费用、历史记录与官方价格同步,支持多厂商多模型价格计费(内置 1,000 多条渠道与模型价格记录，支持自动匹配)、主流 Coding Plan 订阅额度查询与显示(含 To |
| 19 | `dsh-spirit` | 0.13.138 | Y | Y | — | — | DSH 生平编年插件：把「事（交付）/ 感（体验）/ 线（里程碑）/ 得知 / 关于这个人」编到同一条时间轴上，带温度（还热着→快淡忘了）；模型步骤前注入「此刻 + 刚发生 + 被勾起 + 暖」。不是事实记忆库，是这条鱼的生平。 |
| 25 | `dsh-preset-doctor` | 0.9.41 | N | Y | — | — | Preset doctor for DeepSeek Harness: auto-detects broken agent presets (legacy format, renamed packages, stale config key |
| 31 | `ds-harness-remote` | 0.6.12 | N | Y | — | — | P2P-based, end-to-end encrypted remote access to DeepSeek Harness, CodeX, Claude Code, Pi, and other workspaces from web |
| 32 | `@mebular/dsh-plugin` | 0.3.9 | N | Y | — | — | Mebular memory, task graph, and shared Console for DeepSeek Harness. \| Mebular 为 DeepSeek Harness 提供记忆、任务图与共享 Console。 |
| 33 | `@beacon-ai-labs/dsh-explore` | 0.6.20 | Y | Y | — | — | DSH Explore is an AI project gallery for DeepSeek Harness. Find inspiration in chat, try interactive projects and remix  |
| 34 | `dsh-ops` | 0.5.11 | Y | Y | — | — | Native file and PTC tools for DSH on Windows x64, Linux x64 and macOS arm64/x64; Windows-only optional Bash payload and  |
| 35 | `dsh-paste-dock` | 0.2.28 | Y | Y | — | — | dsh-paste-dock — DeepSeek Harness 插件:大段文本粘贴自动存为 pastes/*.txt,输入框上方 dock 卡片管理,草稿内只留最小徽标。 |
| 39 | `dsh-media-lens` | 0.3.47 | Y | Y | — | — | Media evidence lens + provider router for DeepSeek Harness: media_read_video / media_read_audio / media_read_image turn  |
| 42 | `dsh-patch-edit-plus` | 0.4.36 | Y | Y | — | — | Patch-style file editing for DeepSeek Harness: one apply_patch tool accepting git/unified diff (default) and Codex apply |
| 44 | `dsh-cookie-cleaner` | 0.8.25 | N | Y | — | — | Fixes the 'desktop welcome: Web authentication failed' (HTTP 431) launch failure caused by dsh-auth-* cookie pile-up in  |
| 46 | `dsh-computer-use-win` | 0.7.3 | Y | Y | — | — | Windows desktop & browser Computer Use MCP server for DeepSeek Harness (DSH) and other Windows AI clients (Antigravity,  |
| 52 | `dsh-coupons` | 0.2.5 | N | Y | — | — | 微小券：DSH 侧栏里的微信 ClawBot 查券助手，查看好物推荐、订单与积分，支持积分兑换到微信零钱 |

### 补 settings 后可加载（compatible_after_settings）

| 排名 | 包 | 版本 | 工具型 | client | 缺失服务（现在） | 缺失服务（补 settings 后） | 描述 |
|---:|---|---|---|---|---|---|---|
| 23 | `dsh-free-search` | 1.5.3 | Y | Y | settings | — | Free web search for DeepSeek Harness: 36 built-in engines (18 keyless + 18 keyed) plus 10 optional extension engines (br |
| 184 | `dsh-email` | 1.4.1 | Y | Y | settings | — | DeepSeek Harness 邮件工作台：多账号收发、图文回复草稿、确认定时发送、Google/Outlook OAuth、可选邮件任务与 13 套设计风格 × 8 套字体切换。欢迎提交 issues。 |
| 331 | `dsh-calendar` | 0.22.0 | Y | Y | settings | — | DeepSeek Harness 原生日历工作台：默认 Bento 卡片工作室与今日聚焦条（倒计时、冲突状态与一键新建），CalDAV 日程管理、月/周/议程视图、空闲时段建议、ICS 预览导入、4 套布局与 13 套设计风格 + 8 种字 |
| 590 | `@mengbot/mem` | 0.61.27 | Y | Y | settings | — | 记忆核心（Memory Eternal）：自研的 DeepSeek Harness 记忆插件，不移植任何既有记忆框架——对话结束后自动沉淀知识卡到本地 Markdown Vault（自研去重、自研 CJK 检索、可 git 管理），设置页提 |
| 636 | `@aiwayds/dsh-model-sync` | 0.17.5 | N | N | settings | — | Keep dsh model catalogs in sync with pi.dev and vendor APIs — zero patches. |
| 679 | `@goodandready/dsh-context-lens` | 0.1.42 | Y | Y | settings | — | DSH plugin for semantic AST code skeletonization and test/build log compression |
| 703 | `memory-eternal` | 0.49.11 | Y | Y | settings | — | 记忆核心（Memory Eternal）：自研的 DeepSeek Harness 记忆插件，不移植任何既有记忆框架——对话结束后自动沉淀知识卡到本地 Markdown Vault（自研去重、自研 CJK 检索、可 git 管理），设置页提 |
| 964 | `@lynn123411/dsh-native-plus` | 0.8.2 | N | Y | settings | — | 对话界面增强：会话头部的标签与更多操作重排，Markdown 正文的标题、引用、表格、图片与卡片统一配色。 |

### 仍缺其他服务（needs_services）

| 排名 | 包 | 版本 | 工具型 | client | 缺失服务（现在） | 缺失服务（补 settings 后） | 描述 |
|---:|---|---|---|---|---|---|---|
| 1 | `dsh-mobile-plugin` | 0.5.225 | N | Y | webServer | webServer | Mobile API (/api/mobile/v1) and relay client for the DSH mobile app — desktop profile build (dsh 0.2.x / 0.3.x / 0.4.x,  |
| 9 | `dsh-perm-gate` | 5.10.85 | Y | Y | agentDefaultModel, llm, webServer | agentDefaultModel, llm, webServer | DSH permission-gate for the DeepSeek Harness 0.1.5 line: a single self-sufficient, deterministic-first, fail-closed gate |
| 10 | `dsh-manage-session` | 2.1.75 | N | Y | webServer, webStartup | webServer, webStartup | 会话控制台：统一管理活跃与已归档会话 —— 归档（archive）视图、按工作区搜索、恢复、删除进回收站（可还原）、按周期压缩归档、四门会话体检。Session console for active and archived session |
| 11 | `dsh-agent-compare` | 4.1.0 | Y | Y | agents | agents | 让同一想法，长出更多实现方案！在 DSH 主对话里比较回答、文件与网页，选风格，盲选或公开对比，再审查采用。Compare 2–6 answers, files or live pages in DeepSeek Harness (DSH) |
| 13 | `dsh-pet` | 0.4.14 | N | Y | agentDefaultModel, commands, connection, credentials, llm, webServer | agentDefaultModel, commands, connection, credentials, llm, webServer | 吃白饭的蓝色大肥鱼，赖在 DeepSeek Harness 里不走了。平时爱玩魔方、爱吃各种零食、偶尔打个盹，闲不住就在桌面上溜达两圈，被你拖来甩去也照旧赖着；你忙起来它跟着忙前忙后，也会帮你打理余额钱包，闲下来爱碎碎念，还乐意陪你唠两句。 |
| 14 | `dsh-tidy-display` | 0.9.102 | N | Y | webServer | webServer | One plugin for a calmer DeepSeek Harness: reading view + message rail + smart history loading, for Harness 0.1.0-0.2.1 ( |
| 15 | `dsh-cheso-design` | 0.1.12 | Y | Y | credentials | credentials | Turn your ideas, files, and research into presentations (PPT), images, posters, videos, and motion graphics with Cheso. |
| 16 | `dsh-cheso-translate` | 0.1.4 | Y | Y | credentials, workingDirectory | credentials, workingDirectory | Cheso File Translator supports research papers, PDFs, images, HTML, Markdown, and other formats. |
| 17 | `dsh-mcp-connector` | 0.2.135 | Y | Y | loader, storageDomain, workspaceRegistry | loader, storageDomain, workspaceRegistry | MCP Connector for DeepSeek Harness: a data marketplace connecting enterprise, financial, legal, patent and research data |
| 21 | `dsh-progress-union` | 0.26.54 | Y | Y | agents, commands, llm, settings, webServer | agents, commands, llm, webServer | 进度结合原型：dsh-progress-board 槽位真相源 × 鲸程 widget 时间/ETA 引擎；向压缩插件暴露只读三层进度锚点（service + HTTP 双平面）；0.6.0 起每回合落一版会话归档（handoff + 重启 |
| 22 | `dsh-connect-workbuddy` | 5.43.5 | Y | Y | llm, settings | llm | 把本机登录的 WorkBuddy 模型（国内版与国际版）接入 DeepSeek Harness：每次刷新按上游目录自动读取每个模型的积分倍率，支持逐模型图片输入开关、多账号切换与账号池自动换号，并提供每日签到、卡片与输入框里的胶囊积分读数等 |
| 26 | `dsh-whale-widget` | 0.4.3 | N | N | connection, credentials, webServer | connection, credentials, webServer | DSH Web 界面右下角的 DeepSeek 余额小鲸鱼挂件:余额/今日已用/峰谷定价、自定义泡泡点击序列(文本/余额/今日/峰谷/图片/随机语句与并列加权选择)、逐行样式与字体、悬浮快捷编辑、音效与每轮消耗、自定义角色/动图/音效、吸附 |
| 30 | `dsh-mnemon` | 1.0.6 | Y | Y | agents, commands, settings, subagents | agents, commands, subagents | Composable, view-based context for DeepSeek Harness. Pluggable sources and strategies, with layered memory and self-evol |
| 36 | `@michengai/dsh-archive-manager` | 1.12.1 | Y | Y | sessionPersistence, sessionProjectionCache, storageDomain, typert, webServer, workspaceRegistry | sessionPersistence, sessionProjectionCache, storageDomain, typert, webServer, workspaceRegistry | 归档、恢复、收藏和永久删除会话，并诊断损坏的会话日志。 · Archive, restore, favorite, and permanently delete sessions, and diagnose damaged session  |
| 37 | `@michengai/dsh-skills-manager` | 1.5.28 | Y | Y | sessions, skills | sessions, skills | DSH Skills Manager — 在 DeepSeek Harness 中统一加载并安全管理本机 Agent Skills · Load and safely manage local Agent Skills in DSH |
| 38 | `dsh-plugin-wallpaper-engine` | 1.5.6 | N | Y | wallpaperEngineHost, webServer | wallpaperEngineHost, webServer | Wallpaper Engine backgrounds for the DSH web GUI: render your local Wallpaper Engine wallpapers behind the chat — Scene  |
| 43 | `ds-bot` | 0.4.15 | Y | Y | commands, connection, llm, sessionController, sessionTitle, sessions, skills, workspaceRegistry | commands, connection, llm, sessionController, sessionTitle, sessions, skills, workspaceRegistry | DS Bot: a team of long-lived Bots for DeepSeek Harness, with Main Bots, Bot-to-Bot messages and group chats |
| 45 | `dsh-reference-session-collector` | 0.2.29 | N | Y | webServer | webServer | DSH Web 插件：会话原文投影同步器（DRS）——只读扫描 ~/.dsh/sessions 会话日志，解码后投影进自有 SQLite（segments/replaces/FTS5），经 /api/dsh-reference-sessio |
| 47 | `deep-view` | 0.1.2 | Y | Y | connection, sessionController, sessions | connection, sessionController, sessions | Deep View: interactive views (charts, tables, inputs, answers) in any DeepSeek Harness chat |
| 49 | `dsh-ppt` | 1.3.4 | Y | Y | skills | skills | DeepSeek Harness 演示文稿插件。用 Markdown 大纲、Word、Excel、PDF 或 HTML 文件生成可编辑的 PPTX 和离线放映网页。支持 24 套主题预览、逐页编辑、旧 PPTX 翻新和公司母版复用。 |

