# Context Efficiency & Cache-Friendly Agent Integration / 上下文效率与缓存友好接入（v1.23）

> 面向把 browserkit 当 MCP / CLI 工具接入 LLM Agent 的用户。重点：**prompt/KV 缓存主要由 Agent/harness 管**；browserkit 负责稳定工具定义、压小工具回执、提供分页与可恢复句柄，并让提示词防护扫描遵循运行模式上限。

## 1. 缓存是谁的责任

- **Agent/harness 负责**：system prompt、tools 列表与顺序、消息历史、cache breakpoint、TTL、模型/部署路由、压缩时机、缓存命中监控。
- **browserkit 负责**：静态稳定的 MCP 工具定义；确定性的回执字段顺序；自动上下文只回变化块（delta）；正文分页与大结果本机句柄；不重复塞入长说明。
- 随机 nonce（提示词防护）只出现在**新追加**的 `snapshot/text` 结果末尾，不改变此前请求前缀；只要 Agent 不重写旧消息，就不导致前缀缓存失效。

参考行业做法：
- Anthropic Prompt Caching：`tools → system → messages` 前缀精确匹配，默认 TTL 5 分钟（命中续期），可选 1 小时；断点放在最后一段稳定内容，不要放在时间戳块上。
- OpenAI / Azure OpenAI Prompt Caching：前 1024 token 需一致，工具定义/顺序稳定、只追加不改写；旧模型可用 `prompt_cache_key` 固定路由，用 `cached_tokens` 观察命中。
- Google Gemini Context Caching：隐式缓存默认开启；显式缓存可设 TTL（默认 60 分钟），用 `cachedContentTokenCount` 观察命中。
- Manus《Context Engineering for AI Agents》：把 KV-cache 命中率当核心生产指标；稳定前缀、append-only、确定性 JSON；文件系统当外部记忆；todo 复述目标；工具用掩码/限制选择而不是动态增删。
- Claude Code：`/context` 查看占用、`/compact` 带重点压缩、`/clear` 换任务、子 agent 隔离大段读取；压缩后从文件系统重新加载规则/计划/路径。

## 2. 防止 prompt cache 失效的接入规则

1. **固定前缀**：同一任务内不要增删 MCP server / 工具、不要改 tools 顺序或 schema、不要在 system prompt 里塞时间戳、run_id、nonce、当前 URL。
2. **只用 delta/compact 默认值**：v1.23 起自动上下文默认 `delta`，未变化的 `trust / blockers / media_sniff / net_digest / errors_digest / downloads_digest / dataset_digest / site_rule` 不再每回合重发；只在变化时出现，并在 `auto_delta.removed` 里说明被移除的块。v1.31.1 的 `humanity` 三组分数随每次动作后台常驻刷新，但只有拟人度显著变化或出现来源告警时才注入一次提示，正常回合不注入。
3. **历史 append-only**：不要原地改旧工具结果、不要每两轮重写摘要。压缩放在自然阶段边界（约 70% 窗口占用时）。
4. **压缩后靠句柄恢复**：大段正文已落本机 `data/results/res-*.json`，保留 `result_id` 即可在压缩后用 `bk result get <id> --offset N` 或 batch `result_get` 恢复，不必把全文留在对话里。
5. **长等待注意 TTL**：浏览器验证/下载/长表单可能超过默认缓存 TTL；支持长 TTL 的模型用 1 小时 retention，或用不改变前缀的轻量请求续期。
6. **路由稳定**：同前缀尽量落到同一模型/部署/缓存 key；并发注意每 key 限流。
7. **监控命中率**：记录 `cache_read_input_tokens` / `cached_tokens` / `cachedContentTokenCount`；命中率骤降先查工具列表、system、压缩事件、模型路由。
8. **MCP 工具集在进程启动时选定**：`BK_MCP_TOOLS=core` 返回精简集（15 个工具，其余动作走 `browser_batch`）；`full`（默认）返回全部 63 个。**不要在会话中途切换**，否则 tools 前缀变化会触发缓存 miss。

## 3. 本次性能与上下文改动

### 提示词防护扫描限长与缓存

- `DOM_SCAN_JS` 的可见文本上限真正接受 `max_text`，默认跟随运行模式：eco 1500 / lite 3000 / heavy 12000；iframe 扫描上限跟随 `snapshot.max_frames`（最多 3）。
- 隐藏节点判定增加 `WeakMap` 缓存，减少同一父元素多个文本节点的重复 `getComputedStyle/getBoundingClientRect`。
- 结果里的 `prompt_guard` 改为紧凑状态：`mode/risk/tainted/max_risk/hidden_count/source/findings?/tldr?`；完整说明和免责声明保留在 `bk guard status` 与文档，不再每次快照重复几百字。
- 实测参考（本机微基准）：`scan_text` 1500 字符约 1.2ms，3000 字符约 2.8ms，12000 字符平均约 13ms（P95 约 54ms）；最坏 DOM 汇总约 70–100ms。限长后 eco/lite 的扫描成本明显下降。

### 自动上下文 delta / full / off

- 优先级：`BK_CONTEXT_MODE` 环境变量 > `config/runtime.json` 的 `context_mode` > 默认 `delta`。
- `bk context status` 查看；`bk context mode delta|full|off` 设置（写 runtime）。
- `page_state` 始终保留；其余可选块只在新增/改变/移除时出现，`auto_meta` 带 `context_mode`、`bytes`（本次回执）与 `full_bytes`（全量对照）。
- `off` 不自动注入任何上下文块；工具本身的回执（refs/text/guard）仍正常返回。

### 全量数据集精简运行摘要 `dataset_digest`（v1.30）

- v1.28 的本地隐私消除数据集已自动挂到 journal/CLI；v1.30 起每回合自动上下文新增 `dataset_digest`，只含 `on/records/bytes/kinds/cmd{total,failed,p50_ms}/errors{TopN}/network{probes,ttfb_ms,total_ms,mbps,stages}`，不重复正文/URL/主机/IP/选择器/Cookie 等任何原始信息。
- 由 `records.jsonl` 增量读取新行生成（长驻 daemon 成本近似 O(新增字节)）；未变化的回合在 `delta` 模式下不重发。
- 每模式预算：eco ≤160B / lite ≤280B / heavy ≤420B（错误码 Top 1/2/3）；整包超预算时先丢其他可选块，尽量保留 `dataset_digest`。
- 关闭摘要注入：`BK_DATASET_INJECT=0`（不影响本地采集）；`BK_CONTEXT_MODE=off` 关闭全部自动上下文。详见 `docs/DATASET.md` 第 3.4 节。

### 拟人度变化提示 `humanity`（v1.31.1，实验性）

- 独立模块 `bk humanity` 从本地真实 journal 动作事件计算三组分数：`strict`（常用封控规则最严合集，本地代理规则）、`sources/labels`（保留原始来源类别，如 `cf_low` + `cf_challenge`）、`daily`（`generic` + 站点特化 `site`）。
- **常驻计算，事件触发提示**：首条动作起即给出 `provisional` 分数（3 条起稳定），三组分数在每次动作后后台刷新；不是遇到风控才开启。正常时不注入；只有 `strict/daily/generic/site` 相比上次下降 ≥15 分、跨过 60 分风险档、出现新来源告警或首次观测到挑战/封禁信号时，才向自动上下文注入一个紧凑 `humanity` 提示（含 `strict/daily/labels/delta/msg/suggest`），且 `delta` 模式下不重复。
- 该块属于高优先级告警，预算裁剪时不会随 `downloads_digest/errors_digest/net_digest/blockers/dataset_digest` 等可选块一起丢弃。
- 不存 URL 路径/查询串、正文、选择器、输入值、Cookie、错误原文；`BK_HUMANITY=0` 关闭，`bk humanity clear --yes` 清理。详见 `docs/HUMANITY.md`。

### 正文分页与大结果句柄

- `bk snap -p P --text-offset N [--max-text K]` / MCP `browser_snapshot(text_offset=N)`：返回 `text_offset / text_total / next_text_offset / truncated`（v1.27.1 起同时提供 `total_chars / next_offset` 别名）。
- `bk text -p P --max-chars K --offset N [--no-save]` / MCP `browser_text(offset=N)`：返回 `offset / total_chars / next_offset / has_more / truncated`（v1.27.1 起同时提供 `text_offset / text_total / next_text_offset` 别名，空正文时长度字段为 0）；`offset=0` 且正文超过 `max_chars` 时，完整正文落到本机 `data/results/res-*.json` 并返回 `result_id / result_path`。
- 读取句柄：`bk result get <result_id> [--offset N] [--max-chars K]`、`bk result list`；MCP/batch 用 `result_get`（需 `result_id`）、`result_list`。
- 结果目录只写本机、不联网、不上传；最多保留最近 200 个结果，单条最多 2 MB；文件可能含页面数据，按本地敏感数据管理。
- `batch` compact 白名单保留 `prompt_guard / content_trust / prompt_guard_spotlight / raw_text_len / result_id / result_path` 以及分页字段，避免批量模式丢安全元数据或分页游标。
- 跨站批量抓取优先用 `bk crawl <urls...> [--out-dir DIR]`：单进程 + 单次 `/batch` 完成 `goto`+`text`，避免每站多次起进程（v1.27.1）；正文仍受 `max_chars` 与隐私脱敏约束。

## 4. 上下文预算建议

| 层 | 内容 | 目标占比 |
|---|---|---:|
| L0 固定前缀 | tools + system + 项目规则 + skill 路由 | 约 10% |
| L1 任务状态 | 目标、todo、约束、成功标准、当前 URL/阶段 | 约 5% |
| L2 最近回合 | 最近 6–12 次完整工具交互 | 约 40% |
| L3 历史摘要 | checkpoint、结论、失败记录、待办 | 约 15% |
| L4 外部资料 | 文件、`result_id`、按需读取的页面片段 | 约 10% |
| 预留 | 输出 token + 下一步工具结果 | 约 20% |

实用上限（可按模型窗口调）：单次工具回执默认 2–8KB；`snap` 默认 `include_text` 只在需要时开启；重复流程用 `browser_batch` 一次执行、compact 回执；大段抽取放脚本/子 agent，只返回最终结构化结果和句柄。

## 5. 边界与完整中英免责声明 / Boundaries & full bilingual disclaimer

上下文效率与缓存友好功能只优化本机工具回执、分页、本地结果句柄与提示词防护扫描上限：不控制也不保证任何模型/服务商的 prompt cache 命中，不联网、不上传网页内容或结果文件；`data/results` 文件可能包含页面文本，仅保存在本机并应纳入本地敏感数据管理。提示词防护仍是本地确定性缓解，不是沙箱或 100% 保证；不提供绕过登录、验证码、访问控制、付费墙、风控或限流能力。仅用于合法授权的自动化与 QA。

The context-efficiency and cache-friendly features only optimize local tool receipts, pagination, local result handles and prompt-guard scan caps: they do not control or guarantee prompt-cache hits on any model/provider, and they never upload page content or result files. Files under `data/results` may contain page text and stay local; treat them as local sensitive data. The prompt-injection guard remains a local deterministic mitigation, not a sandbox or a 100% guarantee, and does not provide capabilities to bypass login, CAPTCHA, access controls, paywalls, risk controls or rate limits. For authorized automation and QA only.