# Geodesic Route Memory（路线记忆与在线最短路径学习 · MVP）

> 目标：**不在上下文里堆 Skill，而是把每一次真实交互炼成磁盘上的最短路线。**  
> 上下文（intent + URL）→ 选择路线 → 真实执行 → 独立校验 → 成本/奖励 → 更新策略 → 下次走更短的路。

## 1. 行业标杆：大家已经做到哪一步

| 标杆 | 核心做法 | 可量化结果（公开来源口径） | Geodesic MVP 的取舍 |
|---|---|---|---|
| **Skyvern**（cached code replay） | 自托管服务器回放此前保存的生成脚本，不再每步问模型；`ai_fallback` 默认开启，缓存脚本失败回退 AI；文档说明回退不会自动更新已保存脚本 | 官方文档：回放 cached code 更快更省；Cloud 不回放缓存脚本 | 保留「整段路线直接执行、失败降级」，但把回退与路线更新交给调用方显式重新探索；增加多路线 UCB 选择与成本奖励，不依赖其云服务 |
| **Stagehand / Browserbase**（action caching） | 缓存单步 `act/observe/extract` 解析出的 selector；用指令 + 页面快照指纹做 key，执行前校验页面仍匹配，否则 self-heal；本地浏览器缓存不生效（需 Browserbase） | 官方博客：重复负载两轮连续运行最高约 80% 加速；首次走 LLM，命中缓存不再调用 LLM | 我们缓存的是**整条参数化路线**而非单个 selector；本地 JSON 即用；MCP/CLI 无需云账号；上下文键用 intent + host/path/regex |
| **ReUseIt**（ACM） | 从多次任务的成功/失败轨迹中用 LLM 合成可复用 workflow：失败经验变成 condition checks，成功经验变成 fallback actions，支持变体泛化 | 论文：带条件检查与自恢复的合成 workflow | MVP 先不做 LLM 轨迹合成；用显式 `--steps-file` 探索 + 独立 `verify` 固化；为 v2 的「轨迹 → 路线」蒸馏留接口 |
| **Holon**（ACM SIGMOD / 管理数据） | 把 Agent 工作流中间状态物化为 evidence / recipes / views，带版本与依赖校验，只重跑失效区域 | 论文：跨 6 个 benchmark 降低端到端开销，并支持局部重算 | 我们的 route ≈ recipe；MVP 只做整条路线奖励学习，不做子步骤物化与局部重跑（v2 可把路线拆成可缓存子步骤） |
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

**MVP 先不抄：**

- 不在首版做 LLM 轨迹合成（ReUseIt / AWM 的 workflow induction）；先用显式步骤 + 自动固化跑通数据闭环。
- 不做 Holon 式子步骤物化与依赖图局部重跑；首版以「一条完整路线」为单位。
- 不把经验文本注入提示词（AWM / WebCoach）；成本和注意力都更高，且与「直接执行最短路径」冲突。

## 2. Geodesic MVP 架构

```
                ┌──────────── data/routes/routes.json（本地磁盘，原子写）────────────┐
                │  route: id / intent / match / steps / verify / max_seconds / stats  │
                └──────────────────────────────────────────────────────────────────────┘
                                        ▲                           │
                              reward / stats 更新            过滤 intent + URL
                                        │                           ▼
用户/Agent ── bk route run ──► 路线库 ──► 成本感知 UCB 选择 ──► batch/script 执行（1 次 daemon 请求）
                                        │                           │
                                        └── 独立 verify ◄── batch 结果（steps/text/url/title/耗时）
                                                  │
                                                  ▼
                                         cost_norm + reward
```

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

### 2.4 成本感知 UCB 选择

对每条候选路线：

\[
\bar r_{\text{life}} = \frac{\sum r + 0.5 \times 2}{n + 2}, \qquad
\bar r = 0.5\,\bar r_{\text{life}} + 0.5\,\text{EMA}_{0.25}(r)
\]

\[
\text{score} = \bar r + 0.25 \sqrt{\frac{\ln(\max(2, N_{\text{intent}}) + 2)}{n + 1}}
\]

- \(n\)：该路线历史 trial 数；\(N_{\text{intent}}\)：同 intent 下所有路线总 trial 数。
- 新路线从先验 0.5 出发并获得探索奖励；持续失败路线分数下降；站点改版导致近期失败时，EMA 会把分数拉下来，让新路线或重新探索的路线接管。
- 同分时优先更具体的匹配（host / path / regex），再按 id 稳定排序。
- `bk route explain` 会输出 `mean_reward`、`recent_ema_reward`、`explore_bonus`、`mean_cost_norm`、`smoothed_success_rate`，便于审计。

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

# 查看路线库 / 单条路线 / 重置统计 / 删除
bk route list --intent pricecrawl
bk route show pricecrawl@shop.example
bk route reset pricecrawl@shop.example --yes
bk route remove pricecrawl@shop.example --yes

# 只校验探索步骤或复用计划，不调用浏览器
bk route run --intent pricecrawl --url https://shop.example/p/1 \
  --steps-file steps.json --dry-run
```

回执关键字段：`route.id`、`route.policy_before / policy_after`、`selection.candidates[]`、`verification.checks[]`、`cost.cost_norm`、`reward`、`learned`、`stats_updated`。

- 复用失败：返回原 batch 错误码或 `ROUTE_VERIFY_FAILED`，并且**降权**（`stats.failures += 1`、`consecutive_failures += 1`）。
- `NOT_OPEN`：沿用 `batch` 语义不自动开浏览器；先 `bk open`（该失败发生在路线步骤前，不计入路线学习统计）。
- 站点改版后：带新的 `--steps-file` 再探索一次即可更新路线；`--no-learn` 可只试跑不固化。

### 3.3 与并行流水线的关系（MVP 之后）

- `bk crawl <urls> --workers 2..8` 走 `bk pipeline` 的并行底座（每 worker 独立临时 profile，一次 daemon 请求）。
- 路线学习 MVP 目前以 **单路线单次执行**为单位；后续可以把「同一 intent 的多条候选路线/多站点并行探索」接入 pipeline，并把每 job 的验证结果写回对应路线统计。

## 4. 与现有能力的边界

- **本地优先**：路线库默认 `data/routes/routes.json`（可用 `BK_ROUTES_PATH` 覆盖）；不自动上传，不上传页面正文/变量值。
- **不存秘密**：`--var` 只在本次请求使用；不要把密码/令牌写死进 `steps` 或 `verify` 文本。
- **不是沙箱**：路线步骤仍是在本机浏览器执行的真实动作；仅用于你拥有或获授权的站点与账号，不用于绕过登录、验证码、访问控制、付费墙、风控或限流。
- **MVP 限制**：
  1. 尚无「任意成功轨迹 → 路线」自动蒸馏（ReUseIt 方向）；首版要求显式步骤文件。
  2. 尚无同一请求内自动 AI fallback；复用失败返回明确错误，由调用方重新探索。
  3. 路线库目前是单文件原子写，不含跨进程文件锁；建议单 CLI 写入，daemon `/route` / MCP 路线工具留待下一版。
  4. 学习器是成本感知 UCB（按 intent 分组统计），不是带丰富上下文特征的 LinUCB/GBDT；特征扩展与离线重训是下一步。

## 5. 验证

```bash
python -m pytest tests/unit/test_route.py tests/unit/test_pipeline.py -q
```

- `test_route.py`：路线校验、独立 verify、成本与 UCB 选择、失败降权/EMA、持久化、CLI 探索→固化→复用→失败惩罚闭环、变量不落盘。
- `test_pipeline.py`：并行 worker 隔离、结果保序、on_error=stop、worker 打开失败、单 job 超时、crawl `--workers` 与 `/pipeline` dry-run。

真机冒烟（2026-12-27，Windows，Chromium headless，`https://example.com/`）：

- 首次探索：独立校验 `text_contains:["文档示例"]` 未命中本地化页面文本时正确拒绝固化；修正后 2 步成功，`duration_ms=781`、`cost_norm=0.087`、`reward=0.961`，路线落盘。
- 直接复用：不带 `--steps-file` 自动命中同路线，2 步成功，`duration_ms=578`、`cost_norm=0.083`；统计变为 2 trials / 2 successes，EMA 与策略分数同步更新。
- 并行流水线：`bk pipeline run` 以 2 个隔离 worker 抓取 example.com / example.org，2/2 job 成功、4 步执行、`roundtrips=1`、worker 全部关闭回收。