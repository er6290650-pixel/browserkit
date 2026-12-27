# Geodesic Route Memory（路线记忆与在线最短路径学习 · v2 · 实验性功能）

> [!WARNING]
> **实验性功能（Experimental）/ 暂不完善**：路线学习、轨迹蒸馏与多策略选择仍在快速迭代，**策略参数、统计结构、回执字段与路线库格式可能调整**，暂不保证长期兼容。  
> 所有路线回执统一带 `experimental: true`、`stability: "experimental"` 与 `experimental_note`；**默认策略是 `ucb`（当前最推荐）**，`thompson / epsilon_greedy / linucb / greedy` 仅建议用于对比实验，不建议生产依赖。  
> 目标：**不在上下文里堆 Skill，而是把每一次真实交互炼成磁盘上的最短路线。**  
> 上下文（intent + URL）→ 选择路线 → 真实执行 → 独立校验 → 成本/奖励 → 更新策略 → 下次走更短的路。
> v2 在 MVP 之上补齐：daemon `/route` 与 MCP `browser_route`、成功轨迹自动蒸馏、路线并行流水线（探索/复用）、跨进程路线库写锁、5 种可切换学习策略（实验性）。

## 1. 行业标杆：大家已经做到哪一步

| 标杆 | 核心做法 | 可量化结果（公开来源口径） | Geodesic MVP 的取舍 |
|---|---|---|---|
| **Skyvern**（cached code replay） | 自托管服务器回放此前保存的生成脚本，不再每步问模型；`ai_fallback` 默认开启，缓存脚本失败回退 AI；文档说明回退不会自动更新已保存脚本 | 官方文档：回放 cached code 更快更省；Cloud 不回放缓存脚本 | 保留「整段路线直接执行、失败降级」，但把回退与路线更新交给调用方显式重新探索；增加多路线 UCB 选择与成本奖励，不依赖其云服务 |
| **Stagehand / Browserbase**（action caching） | 缓存单步 `act/observe/extract` 解析出的 selector；用指令 + 页面快照指纹做 key，执行前校验页面仍匹配，否则 self-heal；本地浏览器缓存不生效（需 Browserbase） | 官方博客：重复负载两轮连续运行最高约 80% 加速；首次走 LLM，命中缓存不再调用 LLM | 我们缓存的是**整条参数化路线**而非单个 selector；本地 JSON 即用；MCP/CLI 无需云账号；上下文键用 intent + host/path/regex |
| **ReUseIt**（ACM） | 从多次任务的成功/失败轨迹中用 LLM 合成可复用 workflow：失败经验变成 condition checks，成功经验变成 fallback actions，支持变体泛化 | 论文：带条件检查与自恢复的合成 workflow | MVP 用显式 `--steps-file` 探索 + 独立 `verify` 固化；**v2 已加入确定性「成功轨迹 → 参数化路线」蒸馏**（不调用 LLM，先清洗/占位符化，再独立重放校验后固化）；LLM 合成多轨迹泛化仍未做 |
| **Holon**（ACM SIGMOD / 管理数据） | 把 Agent 工作流中间状态物化为 evidence / recipes / views，带版本与依赖校验，只重跑失效区域 | 论文：跨 6 个 benchmark 降低端到端开销，并支持局部重算 | 我们的 route ≈ recipe；v2 仍以整条路线奖励学习为单位，不做子步骤物化与局部重跑 |
| **Agent Workflow Memory (AWM, ICML 2025)** | 从历史轨迹归纳可复用子任务 routine，放进提示词上下文；失败轨迹丢弃 | 论文报告 WebArena GPT-4：35.5% vs BrowserGym 23.5%；后续工作发现新模型上收益可能缩小甚至消失 | 我们把路线放磁盘、由本地策略直接调度，不占 LLM 上下文；失败也计入奖励（0）并自动降权 |
| **WebCoach**（arXiv） | 跨会话 episodic memory：压缩日志、外部记忆库、相似度+时间检索，按需把建议注入 Agent 上下文；不更新参数 | 论文：WebVoyager 上 38B 模型成功率 47%→61%，平均步数持平或下降，但推理开销上升 | 不把经验再塞回上下文，而是直接改变**下一次执行路径的选择分布**；控制面不增加 LLM 调用 |
| **Anthropic Agent Skills**（工程参照） | 元数据常驻、正文按需加载、文件按需读取，用渐进披露缓解上下文压力 | 官方文档：未触发的 Skill 只占名称与描述 | 说明「能力不必全进上下文」的方向正确；Geodesic 更进一步：熟悉任务完全不经过模型规划，直接执行已验证路线 |

参考链接：

- Skyvern Browser automation：<https://www.skyvern.com/docs/developers/browser-automation>
- Skyvern 指南与 changelog：<https://www.skyvern.com/blog/ai-web-agents-complete-guide-to-intelligent-browser-automation-november-2025/>、<https://www.skyvern.com/blog/skyvern-changelog-april-may-2026/>
- Stagehand caching 官方博客：<https://www.browserbase.com/blog/stagehand-caching>
- Stagehand caching 文档：<https://docs.stagehand.dev/v4/best-practices/caching>
- ReUseIt：<https://dl.acm.org/doi/pdf/10.1145/3742413.3789083>
- Holon：<https://dl.acm.org/doi/10.1145/3856351>
- Agent Workflow Memory 结果与限制汇总：<https://aiagentmemory.org/articles/agent-workflow-memory/>
- WebCoach：<https://arxiv.org/html/2511.12997v1>
- Anthropic Agent Skills：<https://platform.claude.com/docs/en/agents-and-tools/agent-skills/overview>

### 结论：MVP 应该抄什么、不抄什么

**抄：**

1. **缓存/复用是主路径，LLM 是回退**（Skyvern、Stagehand、AWM 共同方向）：重复任务直接执行已学路线。
2. **复用前必须校验**（Stagehand 的页面指纹校验、ReUseIt 的 condition checks）：Geodesic 用独立 `verify`，不盲信 `ok:true`。
3. **把失败当信号**（ReUseIt 的失败经验、Skyvern 的 self-healed retry 与真实失败分离）：Geodesic 把失败记为 reward=0 并降权。
4. **路线库存外部、不进上下文**（WebCoach / Anthropic Skills 的上下文约束）：Geodesic 存本地 JSON，按上下文检索。

**仍然不抄（v2 边界）：**

- 不做 LLM 轨迹合成（ReUseIt / AWM 的开放语义 workflow induction）；v2 采用**确定性蒸馏**：可审计、不额外花 token，但依赖显式 verify 与占位符规则。
- 不做 Holon 式子步骤物化与依赖图局部重跑；仍以「一条完整路线」为单位。
- 不把经验文本注入提示词（AWM / WebCoach）；成本和注意力都更高，且与「直接执行最短路径」冲突。

## 2. Geodesic v2 架构

```
成功 batch/script ──► daemon 内存轨迹环（仅元数据+步骤，不落盘、不含正文）
                              │
                              ▼
用户/Agent/CLI/MCP ──► daemon /route（统一执行引擎 route.execute_request）
   │                        │
   ├─ run（带 steps）──► 探索：batch/script 执行 → 独立 verify → 固化/更新路线
   ├─ run（无 steps）──► 按 intent+URL 用所选策略选路 → 执行 → verify → 成本/奖励 → 统计回写
   ├─ distill ────────► 轨迹清洗/占位符化 → 独立重放 verify → 通过才固化
   ├─ strategies ─────► 列出实验性学习策略、推荐项与学习路径
   └─ list/show/explain/traces/remove/reset
                              │
             ┌────────────────┴────────────────┐
             ▼                                 ▼
   data/routes/routes.json（原子写 + 跨进程文件锁）
                              ▲
   daemon /pipeline（mode=route）──► 每 job 独立临时 profile worker 并行探索/复用 ──┘
```

- CLI `bk route strategies/run/list/show/explain/remove/reset` 可直接本地操作路线库；`bk route distill/traces` 走 daemon `/route`。
- MCP 新增 `browser_route`（路线全套动作）与 `browser_pipeline`（通用/路线并行流水线）。
- 路线库写临界区统一 `store_lock()`：进程内 `RLock` + 跨进程文件锁（Windows `msvcrt.locking` / POSIX `flock`）；只包住「读-改-写」，绝不在浏览器执行期间持锁。

### 2.1 路线是什么

一条路线是**参数化的声明式浏览器步骤模板**，直接复用 `batch/script` 的 JSON 步骤格式：

```json
{
  "id": "pricecrawl@shop.example",
  "intent": "pricecrawl",
  "match": {"host": "shop.example"},
  "steps": [
    {"action": "goto", "url": "${u}", "as": "nav"},
    {"action": "text", "max_chars": 4000, "when": "${nav.ok}"}
  ],
  "verify": {"require_ok": true, "text_contains": ["价格"], "min_text_chars": 20},
  "max_seconds": 60,
  "max_steps": 20
}
```

- `match` 支持 `host`（含 `*.example.com` 通配子域）、`path_prefix`、`url_regex`。
- 运行时变量：`${u}` / `${url}`、`${id}`、`${index}`，以及 `--var k=v`（不落盘，不可覆盖保留变量）。
- 步骤禁止 `open` / `close`（profile 生命周期由调用方管理）与 `confirm`；其余隐私脱敏、确认刹车、prompt_guard、journal、遥测沿用既有 `batch` 管线。

### 2.2 独立校验器 `verify`

`verify` 可选字段：

- `require_ok`（默认 `true`）：batch 总 `ok` 必须为真；
- `url_contains` / `title_contains` / `text_contains`：字符串或字符串数组（全部命中）；
- `url_regex` / `title_regex` / `text_regex`；
- `min_text_chars`：所有 `text` 步骤正文合计最小长度。

校验只返回检查项布尔值与失败原因，**不回显页面正文**。

### 2.3 成本与奖励（最短路径的数学表达）

一次执行后计算：

\[
c = 0.65 \cdot \min\!\left(1, \frac{\text{duration\_ms}}{30000}\right) + 0.35 \cdot \min\!\left(1, \frac{\text{steps}}{10}\right)
\]

\[
r = \begin{cases} 1 - 0.45 \, c, & \text{verify 通过} \\ 0, & \text{verify 失败} \end{cases}
\]

- 越慢、步骤越多，`c` 越大，成功奖励越低 —— 等价于在「成功 + 更短」上做标量奖励。
- 失败固定 0，且连续失败会触发更低的近期均值。

### 2.4 路线学习路径与多种选择策略（实验性）

> 本节全部为**实验性功能**：默认 `ucb` 最稳妥；其他策略用于对比实验，暂不完善。

#### 2.4.1 三条学习路径（Learning paths）

| 路径 | id | 做什么 | 何时用 |
|---|---|---|---|
| 显式步骤探索 | `explore` | `bk route run --steps-file` 执行并独立 verify，通过后固化/更新路线 | 首次学习或站点改版后重新示范 |
| 成功轨迹蒸馏 | `distill` | `bk route distill` 从 daemon 内存最近成功 batch/script 轨迹确定性参数化并重放校验后固化 | 手上已有成功批量流程，不想手写路线步骤 |
| 路线复用反馈 | `replay` | `bk route run` 不带 steps，按所选策略选路执行，按独立 verify 回写奖励/成本统计 | 日常复用；每条路线逐次在线更新统计 |

三条路径共享同一份路线库与独立校验器；`bk route strategies` 的 `learning_paths` 会返回这份清单。

#### 2.4.2 五种选择策略对比（当前默认：`ucb`）

| 策略 | 类型 | 选择方式 | 优点 | 局限 / 注意 |
|---|---|---|---|---|
| **`ucb`（默认，推荐）** | 成本感知 UCB | 奖励均值 + 不确定性探索奖励 | 样本稀疏时稳定、可解释、无需调参；失败自动降权；新路线有探索机会 | 只按 intent 统计，不区分同一 intent 下的 URL 子路径差异 |
| `thompson` | Beta 后验采样 | 从 Beta(成功+1, 失败+1) 采样成功率，再乘成本条件奖励 | 小样本下探索自然；可用 `seed` 复现 | 结果带随机性；成本因子是乘性近似 |
| `epsilon_greedy` | ε-Greedy | 以 1-ε 选奖励均值最高路线，以 ε（默认 0.10）随机探索其他候选 | 实现简单，适合做基线对比 | 探索可能随机选中明显较差的路线；ε 固定不衰减 |
| `linucb` | URL 上下文 LinUCB | 每条路线维护 6 维线性模型（偏置、匹配特异度、HTTPS、路径深度、host 长度、URL 长度），线性 UCB 打分 | 能学习同一 intent 下不同 URL 子路径的差异 | 实验性最强：小样本易过拟合；特征简单；每条路线独立建模 |
| `greedy` | 纯利用基线 | 始终选奖励均值最高路线 | 适合离线验证统计/奖励是否正确 | 不探索；容易锁死在旧路线；不推荐长期使用 |

**哪种最有效？** 以当前 Geodesic 的场景（单步路线选择、样本稀疏、每次反馈来自独立 verify + 耗时/步数成本），**默认推荐仍是 `ucb`**：它对小样本稳健、可解释、失败降权直接，且不需要调参。`linucb` 只有在同一 intent 下多 URL 子路径表现差异显著、样本足够多时才可能优于 UCB，当前仅作为实验性上下文策略提供。`thompson` / `epsilon_greedy` / `greedy` 主要用于对比实验与基线验证。

**默认 UCB 公式**：

\[
\bar r_{\text{life}} = \frac{\sum r + 0.5 \times 2}{n + 2}, \qquad
\bar r = 0.5\,\bar r_{\text{life}} + 0.5\,\text{EMA}_{0.25}(r)
\]

\[
\text{score}_{\text{ucb}} = \bar r + 0.25 \sqrt{\frac{\ln(\max(2, N_{\text{intent}}) + 2)}{n + 1}}
\]

- \(n\)：该路线历史 trial 数；\(N_{\text{intent}}\)：同 intent 下所有路线总 trial 数。
- 新路线从先验 0.5 出发并获得探索奖励；持续失败路线分数下降；站点改版导致近期失败时，EMA 会把分数拉下来，让新路线或重新探索的路线接管。
- 同分时优先更具体的匹配（host / path / regex），再按 id 稳定排序。
- 其他策略的 `score` 定义：`thompson = sampled_success_rate × max(0, 1 - 0.45 × mean_cost_norm)`；`epsilon_greedy` 与 `greedy` 的 `score = mean_reward`（ε-greedy 另以 `explore_choice` 标记是否随机探索）；`linucb = xᵀθ + 0.30·sqrt(xᵀA⁻¹x)`，其中 `A = λI + Σxxᵀ`（λ=1.0）、`b = λ·0.5·e₀ + Σr·x`，每次执行后按 context URL 更新。

**选择与复现**：

- 请求级：`strategy`（`ucb` / `thompson` / `epsilon_greedy` / `linucb` / `greedy`，或别名 `ts`、`eps`、`linear_ucb` 等）；环境变量 `BK_ROUTE_STRATEGY` 可作为默认值；请求 > 环境变量 > `ucb`。
- 随机策略可传 `seed`（整数）复现；CLI、daemon `/route`、MCP `browser_route` 与 route pipeline 均透传。
- 非法策略返回 `ROUTE_BAD_STRATEGY`，并提示可用值。
- `bk route explain` / `bk route strategies` 会输出策略分解字段：默认 UCB 含 `mean_reward`、`recent_ema_reward`、`explore_bonus`、`mean_cost_norm`、`smoothed_success_rate`；Thompson 另含 `posterior_alpha/posterior_beta/sampled_success_rate/conditional_reward`；LinUCB 另含 `linucb_mean/linucb_features/linucb_alpha`；ε-greedy 含 `epsilon/explore_choice`。
- 所有路线回执顶层统一带 `experimental: true`、`stability: "experimental"`、`experimental_note`，策略请求另带 `learning_strategy` / `strategy`。

## 3. 使用方式

> 前置：与 `bk batch` 一致，目标 `profile` 需已打开（如 `bk open <profile> --headless --url about:blank`）；未打开会返回 `NOT_OPEN`，此时不写入路线库、不计学习样本。

### 3.1 探索一次，成功后自动固化

```bash
# steps.json 可以是步骤数组，或 {"steps":[...], "verify":{...}}
bk route run --intent pricecrawl --url https://shop.example/p/1 \
  --steps-file steps.json --verify '{"text_contains":["价格"],"min_text_chars":20}'
```

- 执行后按 `verify` 独立校验；通过则写入 `data/routes/routes.json`，并记入第一条 trial。
- 未通过返回 `ROUTE_LEARN_FAILED`，**不写入路线库**（避免把坏路线学进去）。
- 同一 `--route-id`（或同 intent + host 自动生成的 id）再次探索成功会更新步骤与修订号，并保留历史统计。

### 3.2 后续直接复用最短路径

```bash
# 同 host 的新 URL 自动匹配路线；--var 的值不会写入路线库
bk route run --intent pricecrawl --url https://shop.example/p/2 --var sku=A1

# 只解释当前会选哪条、为什么，不启动浏览器
bk route explain --intent pricecrawl --url https://shop.example/p/2

# 实验性：查看可用学习策略与当前推荐（默认 ucb）
bk route strategies

# 实验性：切换策略（可加 --seed 复现随机策略）；其他策略仅建议对比实验
bk route explain --intent pricecrawl --url https://shop.example/p/2 --strategy greedy
bk route run --intent pricecrawl --url https://shop.example/p/2 --strategy thompson --seed 7

# 查看路线库 / 单条路线 / 重置统计 / 删除
bk route list --intent pricecrawl
bk route show pricecrawl@shop.example
bk route reset pricecrawl@shop.example --yes
bk route remove pricecrawl@shop.example --yes

# 只校验探索步骤或复用计划，不调用浏览器
bk route run --intent pricecrawl --url https://shop.example/p/1 \
  --steps-file steps.json --dry-run
```

回执关键字段：`route.id`、`route.policy_before / policy_after`、`selection.candidates[]`、`selection.strategy`、`verification.checks[]`、`cost.cost_norm`、`reward`、`learned`、`stats_updated`；顶层统一含 `experimental: true`、`stability: "experimental"`、`experimental_note`（实验性功能标识）。

- 复用失败：返回原 batch 错误码或 `ROUTE_VERIFY_FAILED`，并且**降权**（`stats.failures += 1`、`consecutive_failures += 1`）。
- `NOT_OPEN`：沿用 `batch` 语义不自动开浏览器；先 `bk open`（该失败发生在路线步骤前，不计入路线学习统计）。
- 站点改版后：带新的 `--steps-file` 再探索一次即可更新路线；`--no-learn` 可只试跑不固化。

### 3.3 成功轨迹自动蒸馏（v2）

`bk batch run` / `browser_batch` / `bk script` 每次**成功**执行都会进入 daemon 内存轨迹环（默认保留最近 40 条，不落盘、daemon 重启即清空）。蒸馏是确定性规则，不调用 LLM：

```bash
# 查看最近成功的 batch/script 轨迹（只返回元数据，不返回步骤/变量值/URL/正文）
bk route traces --profile work --limit 10

# 从该 profile 最近一次成功轨迹蒸馏；独立重放校验通过才固化
# 可选 --strategy 透传实验性策略与 --seed（默认 ucb）
bk route distill --intent pricecrawl --profile work \
  --verify '{"require_ok":true,"text_contains":["价格"]}' --strategy ucb

# 指定 trace_id / 显式覆盖变量（仅本次重放使用，不落盘）
bk route distill --intent pricecrawl --trace-id tr_xxx --var sku=A1 --dry-run
```

清洗与安全规则：

- 移除 `open` / `close` 生命周期步骤；`goto` 起始 URL → `${u}`；其他字面量 URL → `${linkN}`。
- `fill.value` / `type.text` / `set` 的字面量 → `${inputN}`；原始值只放在本次重放的内存 `vars` 中，**不写入路线库、不回显在回执**。
- 若轨迹含 `upload` 步骤直接拒绝（`ROUTE_DISTILL_UNSAFE`），避免把本地文件路径落盘；`eval` 步骤保留但给出 warning。
- 轨迹原有 `${var}` 引用保留；被引用但未由步骤定义的变量名列在 `distill.required_vars`，后续复用需 `--var`（或 MCP `vars`）传入。
- 未显式提供 `verify` 时自动生成弱校验 `{"require_ok":true,"min_text_chars":N}`（`distill.verify_auto=true` + warning）；**建议显式提供 verify**，否则只证明“页面有非空文本”，判据较弱。
- 蒸馏候选必须再真实重放一次并通过独立 verify 才固化；失败返回 `ROUTE_DISTILL_FAILED`，不写入路线库。
- 轨迹环只在 daemon 内存：对隐私敏感或含敏感输入值的批量流程，不要把 `trace` 作为长期记录依赖。

回执新增 `distill: {trace_id, verify_auto, placeholders, required_vars, warnings, steps_count}`；不包含占位符对应的原始值。

### 3.4 路线并行流水线（`mode=route`，探索或复用）

同一 `intent` 下多个 URL 可交给 `/pipeline` 的 route 模式：每 job 使用独立临时 profile worker（最多 8 并发的隔离）、结果保序、单 job 超时与失败回收沿用既有 pipeline。

```json
{
  "version": 1,
  "mode": "route",
  "name": "price routes",
  "intent": "pricecrawl",
  "workers": 4,
  "strategy": "ucb",
  "seed": 7,
  "jobs": [
    {"id": "a", "url": "https://shop-a.example/p/1"},
    {"id": "b", "url": "https://shop-b.example/p/2"}
  ],
  "steps": [
    {"action": "goto", "url": "${u}", "as": "nav"},
    {"action": "text", "max_chars": 4000, "when": "${nav.ok}"}
  ],
  "verify": {"require_ok": true, "text_contains": ["价格"], "min_text_chars": 20}
}
```

```bash
bk pipeline validate route.json --dry-run   # 只校验结构，不读/写路线库、不打开浏览器
bk pipeline run route.json --workers 4      # 带 steps：并行探索；每个 job 通过 verify 后按 host 固化/更新路线
# 省略 steps（保留 mode/intent/jobs）：并行复用已学路线；没有匹配路线的 job 明确返回 ROUTE_NOT_FOUND
```

- 带 `steps`：按 `intent@host` 自动生成路线 id；`route_id` 只允许单 job；每个 job 独立 verify + 统计回写（跨进程/线程用 `store_lock` 串行化）。
- 省略 `steps`：不要求 `verify` / `path_prefix` / `no_learn`；按 `intent + URL` 的 `strategy` 选择并更新统计（默认 `ucb`）。
- 可选 `strategy`（默认 `ucb`）与 `seed`（整数，复现 thompson/epsilon_greedy）；非法 strategy 校验失败并返回错误。
- 路线并行整体为实验性功能；dry-run plan 带 `experimental: true`、`stability: "experimental"`、`strategy`。
- 回执：`mode:"route"`、`explore`、`intent`，每个 job 结果含 `route`、`selection`、`verification`、`reward`、`learned`、`stats_updated`。

### 3.5 MCP 与 daemon `/route`

| 入口 | 用法 |
|---|---|
| daemon `POST /route` | `{action:"strategies"|"run"|"distill"|"traces"|"list"|"show"|"explain"|"remove"|"reset", strategy?, seed?, ...}`；与 CLI 共用 `route.execute_request`；所有回执带实验性字段 |
| MCP `browser_route` | `action` + `strategy`（enum: ucb/thompson/epsilon_greedy/linucb/greedy）、`seed`、`intent/url/profile/steps/verify/vars/trace_id/...`；`remove/reset` 需 `yes:true`；`distill` 仅接受 daemon 内存最近成功轨迹；schema 描述明确标注实验性 |
| MCP `browser_pipeline` | `spec`（通用 pipeline 或 `mode:"route"`，可带 `strategy`/`seed`），`workers`、`dry_run`、`timeout`；一次请求返回全部 job |
| client API | `client.api_route(payload)`、`client.api_pipeline(spec, workers=..., dry_run=...)` |

> 仍只用于自有或获授权站点，不用于绕过登录、验证码、访问控制、付费墙、风控或限流。

## 4. 与现有能力的边界

- **本地优先**：路线库默认 `data/routes/routes.json`（可用 `BK_ROUTES_PATH` 覆盖）；不自动上传，不上传页面正文/变量值；成功轨迹只驻留 daemon 内存。
- **不存秘密**：`--var` 只在本次请求使用；自动蒸馏把字面量输入/URL 转为占位符，原始值不落盘；但显式 `steps` / `verify` 仍由你负责不要把密码/令牌写死进去。
- **不是沙箱**：路线步骤仍是在本机浏览器执行的真实动作；仅用于你拥有或获授权的站点与账号。
- **实验性功能边界（暂不完善）**：路线学习、轨迹蒸馏、多策略选择与路线并行流水线均标注 `experimental: true`，策略参数（UCB_C、ε、Thompson 先验、LinUCB α/λ 与 6 维特征）、统计结构与回执字段可能调整；请勿把路线学习当作稳定生产契约。
- **v2 限制**：
  1. 蒸馏是确定性规则，不是 LLM 语义泛化：复杂控制流仅保留/递归清洗已知结构，`upload` 轨迹拒绝；多轨迹归纳、失败轨迹合成 condition checks（ReUseIt 方向）未做。
  2. 自动生成的 verify 在未显式提供时较弱（`require_ok + min_text_chars`）；生产路线应显式给 `verify`。
  3. 尚无同一请求内自动 AI fallback/自动改步骤；复用失败返回明确错误并降权，由调用方显式重新探索或蒸馏更新。
  4. 默认学习器是成本感知 UCB（按 intent 分组统计）；已提供实验性 `thompson / epsilon_greedy / linucb / greedy` 对比路线，但**不是 GBDT/深度强化学习**，LinUCB 仅用简单 6 维 URL/匹配特征且每条路线独立建模，小样本容易过拟合；尚无离线批量评估、自动调参与真实跨站点大规模对比基准。
  5. 路线选择是单步 bandit 统计，不做多步迁移/信用分配；`learned` 路线只按独立 verify 反馈在线更新，没有后台大模型训练或跨设备联邦学习。

## 5. 验证

```bash
python -m pytest tests/unit -q
```

- 全量单测：**297 passed**（含新增 `test_route_strategies.py` 10 项）。
- `test_route.py` / `test_route_v2.py`：路线校验、独立 verify、成本与 UCB、失败降权/EMA、持久化、并发写锁串行化、CLI 探索→固化→复用→失败惩罚、统一 `execute_request`、轨迹蒸馏占位符化/不泄漏字面量/upload 拒绝、daemon `/route` distill/traces/run、CLI 转发、MCP `browser_route`/`browser_pipeline`。
- `test_route_strategies.py`（新增）：5 种策略元数据/别名/非法策略、默认 UCB 回归、greedy、ε-greedy（ε=0/1）、Thompson 可复现与优劣路线偏好、LinUCB 上下文更新/重置/持久化、`execute_request` 的 `strategies/explain/run/list` 实验性字段、CLI `route strategies`/`--strategy`/`--seed`/转发、daemon `handle_route` 透传、MCP schema、route pipeline 的 `strategy/seed` 校验。
- `test_pipeline.py` / `test_route_v2.py`：普通 pipeline + route pipeline dry-run 幂等、route 并行探索固化 2 条路线、并行复用统计回写、无匹配明确失败、worker 隔离/超时/回收、结果保序。

真机冒烟（2026-12-27，Windows，Chromium headless）：

- 成功 `api_batch` 抓取 `example.com` 后进入轨迹环；`api_route traces` 返回 1 条元数据。
- `api_route distill`（显式 `text_contains:["文档示例"]`）自动把 `goto` 参数化为 `${u}`，独立重放通过并固化 `smoke-read@example.com`（`source=distilled`），路线步骤中不含原始 `https://example.com/` 字面量；再次 `api_route run` 复用成功，`stats.trials=2`、`reward=0.9606`。
- `/pipeline mode=route` 2 workers 并行探索 `example.com` / `example.org`：2/2 成功、各固化 `smoke-pipe@example.com` / `smoke-pipe@example.org`、`roundtrips=1`、workers_opened=2；省略 steps 再跑 2/2 复用成功，两条路线 `trials` 均变为 2。