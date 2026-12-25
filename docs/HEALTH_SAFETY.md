# Engine Health, Fingerprint Trends & Irreversible-Action Confirmation Brake / 引擎健康度、指纹趋势与不可逆动作确认刹车 (v1.16)

> Scope / 范围：本文件说明 v1.16 新增的两项本地协议能力——
> 1. **引擎健康度与指纹趋势（Engine Health & Fingerprint Trends）**：把上游指纹引擎（Camoufox / Patchright）的“继承性维护风险”变成可查询、可告警、可降级的本地健康信息；
> 2. **不可逆动作确认刹车（Irreversible-Action Confirmation Brake）**：在动作执行前为高风险动作增加一次独立确认与一次性 token，避免 Agent 被误导后直接提交/支付/删除/发送。
>
> **定位声明 / Positioning**：两者都是**本地协议护栏（local protocol guardrails）**，不是沙箱、不是反渗透系统、不是权限隔离，也不承诺阻止恶意插件或已泄露凭据的滥用。信任模式（Trust Mode）只影响隐私隐藏，**不会自动绕过**确认刹车。反渗透/高级泄露防护仍保持占位（见 `docs/REQUIREMENTS.md` §4）。

---

## 1. Engine health & fingerprint trends / 引擎健康度与指纹趋势

### 1.1 Why / 为什么

browserkit 的反检测能力依赖两个外部引擎：Camoufox（Firefox 内核）与 Patchright（Chromium 补丁）。上游维护空窗、版本滞后或依赖缺失都可能让“看起来正常”的会话实际已退化。v1.16 不假装能修复上游，而是：

- 启动前/运行中可查询 **本机依赖与浏览器是否真的可用**；
- 每次指纹自检自动沉淀**不含页面内容的本地摘要**，观察分数漂移（`improving` / `stable` / `declining`）；
- 给出**显式建议**（`healthy` / `degraded` / `unsupported` / `unknown` + `suggested_engine` / `suggested_mode`）；
- **绝不在会话中途静默切换引擎**：引擎与运行模式是启动期预设，切换需先 `bk close -p <profile>` 再按建议重开。

### 1.2 Commands / 命令

```bash
# 评估当前 profile + 运行模式的引擎健康度与历史趋势（本地离线，只读）
bk engine health -p default

# 先现跑一次指纹自检并记录，再评估（需要已打开会话）
bk engine health -p default --check

# 不写入历史（只做一次性检查）
bk fp check -p default --no-record

# 模式 × 引擎可用性矩阵（不伪造上游版本范围）
bk engine matrix

# 查看本地摘要历史与趋势
bk engine history -p default -n 20
```

MCP 对应工具：`browser_engine`（`action=health|matrix|history`，`check=true` 时先做一次自检并记录，`record=false` 不记录）；`browser_fingerprint` 默认记录摘要并附带 `engine_health` 精简提示，`record=false` 可关闭。

### 1.3 Health statuses / 健康状态

| Status | Meaning / 含义 | Recommendation / 建议 |
|---|---|---|
| `healthy` | 当前引擎可用，最近一次自检 `ok=true` 且 `score ≥ 80`，无持续下滑 | `continue`：继续当前模式，定期 `bk fp check` 观察漂移 |
| `degraded` | 最近一次自检失败/`score < 80`，或窗口内下降 ≥ 5 分且最近 `score < 90` | 先 `bk fp check` 看失败项；必要时 `bk close` 后按 `suggested_mode` 切换并重开（给出 `switch_with` 命令） |
| `unsupported` | 当前引擎不可用（如 patchright 未安装、无 Chrome/Edge、camoufox 包或浏览器缓存缺失） | 切到可用模式的引擎，或按官方文档安装缺失依赖/浏览器；**本工具不自动联网下载** |
| `unknown` | 尚无自检历史 | 运行 `bk fp check -p <profile> --record` 建立基线 |

补充：`bk open` 在打开/复用会话时也会带上 `engine_health_alert`（仅当 `degraded` / `unsupported`），不会阻塞 open。`bk fp check` 的回执包含 `history_recorded` 与精简的 `engine_health`。

### 1.4 History & privacy / 历史与隐私

- 默认路径：`data/health/fingerprints.jsonl`（可用 `BK_HEALTH_DIR` 覆盖根目录）；仅本地，不上传、不联网。
- 每条记录只含：时间戳、profile、engine、mode、score、grade、ok、failed/warned 数量、失败/警告检查项的 **key**、browserkit 版本。
- **绝不记录**：URL、页面标题、页面正文、`signals`（UA/WebGL/canvas 等原始值）、Cookie、凭据、表单值。
- 历史文件过大（> 8MB）时会原子重写保留最近 5000 行；坏行自动跳过，不阻塞检查。
- `bk engine matrix` 的 `compatibility.policy = "no-hard-pin"`：不写死 Camoufox/Patchright 的版本区间（上游随浏览器发布节奏变化），以本机实测与历史趋势为准。

---

## 2. Irreversible-action confirmation brake / 不可逆动作确认刹车

### 2.1 Flow / 流程

1. 执行动作（如 `click` / `hold` / `drag` / `press` / `select` / `upload` / `eval` / `fill` / `type`）时：
   - 调用方可显式传 `risk="irreversible"`（CLI `--risk irreversible`，MCP `risk="irreversible"`）；
   - 否则由**保守关键词启发式**判定（读目标可见文本、`aria-label`、`title`、`value`、`type`、`name` 及 `target` 字符串；读取失败不阻塞，只在显式 `risk` 时拦截）。
   - 关键词示例：提交、支付、付款、购买、下单、确认、确定、删除、移除、发送、转账、发布、注销、销毁、清空、授权、同意、立即购买/立即支付/提交订单；英文 submit/pay/checkout/purchase/buy/place order/delete/remove/send/transfer/publish/confirm/authorize/deactivate/terminate/unsubscribe 等（按词边界匹配，`sender` 不会误判为 `send`）。`press` 仅对 Enter/Return 且焦点元素带风险文案时启发式拦截；`select` / `upload` 默认只响应显式 `risk`；`eval` 额外检查 `.submit(` / `requestSubmit(` / `order`/支付类高风险调用。
2. 命中后**第一次调用不执行动作**，返回：
   ```json
   {
     "ok": false,
     "code": "CONFIRMATION_REQUIRED",
     "blocked": true,
     "confirmation_required": true,
     "confirm_id": "cf-xxxxxxxx",
     "expires_in": 120,
     "risk": {"irreversible": true, "risk": "irreversible", "matched": "提交", "reasons": ["..."]},
     "next_action": {"action": "confirm", "params": {"confirm_id": "cf-xxxxxxxx", "yes": true}},
     "hint": "检测到不可逆动作，已拦截且未执行。请运行 `bk confirm cf-xxxxxxxx --yes` ..."
   }
   ```
3. 独立确认（第二次调用）：
   ```bash
   bk confirm cf-xxxxxxxx --yes      # 必须显式 --yes；缺少则返回 CONFIRM_YES_REQUIRED
   bk confirm --list                 # 查看待确认项与剩余秒数
   bk confirm --clear                # 清空本地待确认项与未使用 token
   ```
   MCP：`browser_confirm`（`action=pending|approve|clear`；`approve` 需要 `confirm_id` + `yes=true`）。批准后返回一次性 `confirm_token`（`ct-...`）。
4. 原动作带 `confirm_token` 重试（CLI `--confirm-token` / MCP `confirm_token`）：校验通过后**消费 token**并执行，回执带 `confirmed_irreversible: true`。
5. token 错误、过期、换 profile/动作/参数、重放均返回 `CONFIRM_INVALID`（或 `CONFIRMATION_REQUIRED`），不会执行。

### 2.2 Binding, TTL & storage / 绑定、有效期与存储

- **一次性 token**：`ct-` 前缀随机值，绑定 `(profile, action, payload_digest)`；`payload_digest` 排除 `confirm_token`/`risk`/`irreversible`/`profile`/`action` 本身，其余参数规范化 JSON 后 SHA-256 截断 32 位。
- **TTL**：待确认项与 token 默认各 120 秒（`BK_CONFIRM_TTL` 可覆盖，最小 1 秒）。同一 `(profile, action, params)` 在待确认期间重复触发复用同一个 `confirm_id`，不刷屏。
- **存储**：默认 `data/confirmations.json`（`BK_CONFIRM_FILE` 可覆盖）；只存待确认项/token 的哈希绑定与过期时间，不存页面内容；原子写入。`bk confirm --clear` 可清空。
- **日志脱敏**：CLI 日志会把 `--confirm-token` 的值替换为 `***`；守护进程 journal 的 params 不记录 `confirm_token`。
- **不绕过**：信任模式开启/关闭都不影响确认刹车；`ack` 只解除环境变更刹车，不能绕过本确认。

### 2.3 Human-in-the-loop note / 人工把关提示

`browser_confirm`（MCP）与 `bk confirm` 是**协议级第二次确认**，不是“人类身份证明”。如果工作流要求必须由真人批准，请只把 `bk confirm` 留给操作员 shell，不要给 Agent 开放 `browser_confirm(action="approve")` 或 shell 执行权限；也可配合独立的浏览器 Profile 隔离敏感账号。**它不构成沙箱，也不阻止用户本人或其他有本地权限的进程直接操作。**

### 2.4 Env vars / 环境变量

| Var / 变量 | Default / 默认 | Meaning / 说明 |
|---|---|---|
| `BK_HEALTH_DIR` | `data/health` | 指纹健康历史目录（`fingerprints.jsonl`） |
| `BK_CONFIRM_FILE` | `data/confirmations.json` | 本地待确认项与一次性 token 存储 |
| `BK_CONFIRM_TTL` | `120` | 待确认项 / token 有效期（秒） |

---

## 3. Limitations & roadmap / 限制与后续

- 引擎健康度是**本机可用性 + 指纹历史趋势**的启发式判断，不等于对目标站点风控/指纹识别结果的保证；不能保证任何网站一定不识别自动化。
- 不联网比较上游最新版本，不自动下载/升级引擎或浏览器；版本健康以本机实测为准。
- 关键词启发式可能有漏判/误判：高风险场景请显式传 `risk="irreversible"`；若误拦，可换更精确的 target 或完成确认后重试。
- v1.17 候选：批量/脚本模式（减少一步一调用的 token 与延迟开销）；v1.18 候选：更完整的策略遥测（站点规则失效关联、回执字节/耗时等成本代理指标）。成本代理不冒充精确 token 统计。

---

## 4. Disclaimer / 免责声明

**中文（canonical 参考 `browserkit/ecosystem/common.py` 的 `DISCLAIMER_ZH`）**  
browserkit 及其引擎健康度、不可逆动作确认功能是**本地优先的兼容性辅助与协议护栏**，仅用于用户本人拥有或已获得明确授权的站点访问、可访问性适配、质量保证与自动化测试。它们不提供、也不得用于绕过登录认证、访问控制、付费墙、验证码、反滥用/风控机制或限流；不得用于批量注册、撞库、抢购、刷量、抓取个人隐私、规避版权保护或任何违反适用法律、网站服务条款与 robots 约定的行为。引擎健康度与指纹趋势只是基于本机依赖与历史摘要的启发式提示，不构成任何安全、法律、可用性或“不被识别”的担保；确认刹车是协议级第二次确认，不是沙箱、不是反渗透系统，也不能防止用户本人或拥有本地权限的程序直接操作。第三方引擎（Camoufox、Patchright、Playwright、Chrome/Edge 等）由各自权利人维护，其可用性、兼容性与更新节奏不在本工具控制范围内。历史与确认数据默认只保存在本机，不自动上传；用户应自行审阅并遵守所有适用法律与站点条款。使用本工具即表示您理解并自行承担全部责任。

**English**  
browserkit and its engine-health and irreversible-action confirmation features are **local-first compatibility aids and protocol guardrails** intended only for sites you own or are explicitly authorized to access, for accessibility adaptation, QA and authorized automation testing. They do not provide, and must not be used for, bypassing authentication, access controls, paywalls, CAPTCHAs, anti-abuse/risk-control systems or rate limits; nor for mass registration, credential stuffing, scalping, engagement manipulation, harvesting personal data, circumventing copyright protection, or any activity that violates applicable law, site terms of service or robots directives. Engine health and fingerprint trends are heuristic signals based on local dependencies and summary history only; they make no warranty of security, legality, availability or “undetectability.” The confirmation brake is a protocol-level second confirmation, not a sandbox, not an anti-exfiltration system, and cannot prevent the user or any process with local privileges from acting directly. Third-party engines (Camoufox, Patchright, Playwright, Chrome/Edge, etc.) are maintained by their respective owners and their availability, compatibility and release cadence are outside this tool’s control. History and confirmation data stay local by default and are never uploaded automatically; you are responsible for reviewing and complying with all applicable laws and site terms. By using this software you accept full responsibility for your own use.