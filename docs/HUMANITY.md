# Humanity Scoring / 拟人度评分（实验性 v1.31）

> **实验性功能（Experimental）/ 暂不完善**：评分规则、阈值、字段与本地事件格式都可能调整。`strict` 与 `sources` 是**本地可解释代理规则（local surrogate）**，不是 Cloudflare / Akamai / DataDome / reCAPTCHA / hCaptcha 的官方评分。

拟人度评分是独立模块：只读取本地 journal 动作事件，**随每次动作常驻计算**（不是遇到风控才开启），回答三个问题：

1. **最严合集分**：按常用封控规则（Cloudflare / Akamai / DataDome / reCAPTCHA / hCaptcha / 通用 WAF）看，现在最危险的一项是多少？
2. **来源原始标注**：是哪一个来源、因为什么信号拉低的？（保留 `cf_low`、`recaptcha_low` 等原始类别，不混成一个黑盒）
3. **日常操作分**：当前行为相对本机日常操作是否异常？含跨站通用分子分 `generic` 与站点特化子分 `site`。

**常驻口径**：从第一条真实动作起就给出三组可评分数（`provisional: true`、低置信，并带 `warmup_samples` 预热罚分）；累计 3 条动作后去掉预热罚分转为稳定口径。分源分始终由当前完整 `daily`（含 `site`）计算，**没有任何“先遇到风控/挑战信号才计算”的开关**。`strict/sources/daily` 在每个浏览器回合后台刷新并更新 `last_seen`；只有“显著变化/新来源告警”的提示仍按事件触发，避免每回合灌水。站点特化分仍要求同站真实历史 ≥8 条、4 个间隔；不足时 `site=null / insufficient`，不硬编。

## 快速开始

```bash
bk humanity status
bk humanity score -p demo
bk humanity score -p demo --url https://example.com/path?token=x   # 只取 host，不落路径/查询串
bk humanity off          # 运行时关闭采集/打分（BK_HUMANITY=0 等价）
bk humanity on
bk humanity clear --yes  # 清理 data/humanity 事件与 last_seen 状态
```

回执顶层结构：

```jsonc
{
  "ok": true, "experimental": true, "local_only": true,
  "profile": "demo", "site": "example.com",
  "samples": {"events": 14, "window_events": 14, "site_baseline": 0},
  "scores": {
    "strict":  {"score": 55.1, "band": "risky", "worst_source": "cloudflare",
                "observed": ["cloudflare"], "method": "local_surrogate"},
    "daily":   {"score": 82.0, "band": "good", "generic": 82.0, "site": null,
                "site_status": "insufficient", "site_samples": 0,
                "site_confidence": 0.0, "drivers": ["challenge_seen"]},
    "sources": [
      {"source": "cloudflare", "name": "Cloudflare", "score": 55.1, "label": "cf_low",
       "band": "risky", "confidence": 0.9, "observed": true, "evidence": ["cf_challenge"]},
      {"source": "akamai", "name": "Akamai", "score": 89.2, "label": "akamai_ok", "observed": false, "evidence": []}
      // + datadome / recaptcha / hcaptcha / waf
    ],
    "labels": [{"source": "cloudflare", "label": "cf_low", "score": 55.1, "evidence": ["cf_challenge"]}]
  }
}
```

## 三组结果

### 1. `strict` — 最严合集

- 对 Cloudflare、Akamai、DataDome、reCAPTCHA、hCaptcha、通用 WAF 分别按本地代理规则计算 0–100 分（越高越安全），取所有来源与日常分中的**最低值**，并记录 `worst_source`。
- 目标不是冒充厂商算法，而是“最严口径下哪里最可能先触发封控/挑战”。

### 2. `sources` / `labels` — 保留来源原始类别

- 每个来源独立保留：`source / name / score / label / band / confidence / observed / evidence`。
- `label` 形如 `cf_low`、`cf_mid`、`cf_ok`、`cf_unknown` 等；只要已有动作样本，六路来源分都会常驻计算（首条动作起 `provisional`），仅完全没有事件时才为 `<prefix>_unknown`。
- `observed: true` 表示本地真实观测到了该来源的信号（例如 `cf_challenge`、`recaptcha_challenge`），不是纯行为推断。
- `labels` 只输出来源告警（低分或实际观测到信号），方便管家用极短文本提示；**不会把 Cloudflare 低分合并成“网络异常”这类模糊总结**。

### 3. `daily` — 日常操作分

- `generic`：跨站通用启发式，基于最近 30 分钟窗口（最多 24 条真实动作）：操作间隔方差/规律性、单分钟突发、耗时规律、动作单调性、最近挑战/封禁信号与失败率。**从第 1 条动作起就出分**；样本 <3 时为 `provisional`（n=1 预热罚 25 分、n=2 罚 12 分、置信度 0.12+0.10×n），避免把“没样本”误当成安全分。
- `site`：站点特化分，用同一站点**更早的本地历史**（至少 8 条、4 个有效间隔）作为自身日常基线，比较当前节奏是否突然变快/变规律/变单一，或首次在该站出现挑战。
- 采样：`MIN_EVENTS=1`、`WARMUP_EVENTS=3`、`SITE_MIN_EVENTS=8`、`SITE_MIN_INTERVALS=4`；`DROP_ALERT=15.0`、`LOW_SCORE=60`、`WARN_SCORE=80`、`COOLDOWN_S=20`。分源分（`cf_*/akamai_*/...`）始终用完整 `daily.score`（含站点特化）作为行为基底，再叠加该来源的观测/通用信号证据；所以正常操作也会持续更新来源分，而不是等风控挑战出现才算。
- 分数解释：≥80 `good`，60–79 `caution`，40–59 `risky`，<40 `bad`，样本不足 `insufficient`。

## 自动提示（管家事件，不是每回合仪表盘）

- 评分常驻运行，提示按事件触发：正常访问时三组分数仍在每次动作后后台刷新并写入 `last_seen`，只是不会把分数塞进每回合上下文。
- 仅当以下情况由自动上下文注入 `humanity` 一条极短提示：
  - `strict / daily / generic / site` 相比上次显著下降（默认 `≥15` 分）；
  - 任一分数从 ≥60 跌到 <60；
  - 出现新的来源告警（如 `cf_low`）或新的实际观测信号；
  - 冷启动首次即观测到实际挑战/封禁信号。
- 提示包含：`level`、`strict`、`daily`、`labels`、`delta`、`why`、`msg`、`suggest`；不包含原始 URL/正文等。
- 无新变化不重复提示；`last_seen` 保存在 `data/humanity/last_seen.json`。
- 历史趋势：每次触发告警并写状态时，会向 `data/humanity/state.json` 顶层 `history` 追加一条分数点（ts/at/profile/site/strict/daily/generic/site_score/labels，最多保留 300 条；只存分数与标签/站点键，不存 URL 路径、正文、标题或输入值）。`bk humanity history [-p profile] [--limit 20]`（别名 `trend`）返回 `summary.trend`（improving/declining/stable/no_data）及 strict/daily/generic/site 的 count/latest/min/max/avg/delta。历史只记录触发告警的时点，不是逐动作全量时间序列；本地文件可用 `bk humanity clear --yes` 清理。

## 数据与隐私

- 目录：`data/humanity/`（`BK_HUMANITY_DIR` 可覆盖；仅本地，不联网、不上传）。
- 只存：动作名、时间戳、耗时、成功与否、profile 名、公开站点键（IP/内网主机只存哈希）、固定词表的来源信号标签。
- **不存**：URL 路径/查询串、页面正文、标题、选择器、输入值、Cookie、凭据、错误原文、sitekey。
- `bk humanity off` / `BK_HUMANITY=0` 关闭；`bk humanity clear --yes` 清理；`bk data clean --what humanity --yes` 也可按数据清理策略处理。

## 与其他能力的边界

- 依赖本地 journal 动作记录作为事件源；`BK_JOURNAL=0` 时不会产生新事件。
- 不替代 `bk fp check/audit`：指纹检查看环境一致性；拟人度看行为节奏与来源告警；站点规则/路线学习负责最短路径。
- **实验性声明**：本评分仅用于用户观察自身本地操作节奏与风险变化，不构成对任何第三方的画像、监控或自动化决策；不提供绕过登录、验证码、访问控制、付费墙、风控或限流的能力。请仅在自有或获授权环境使用。
