# 本地全量数据采集（v1.28，v1.30 增补每回合精简自动注入）

> 目标：把「本机网络能力 + 受访网站技术与连通性 + 浏览器命令执行细节」以**捕获前确定性隐私消除**的方式默认落到本机 `data/dataset/`，默认不上传；需要用于优化时，显式导出隐私安全分享包，再由你决定是否上传到自己的仓库。

## 1. 先看行业现状（有没有现成项目）

有可复用的**单点组件**，但没有与 Geodesic（浏览器自动化 + 路线学习 + 命令遥测 + 网络探针）一体化的采集器：

| 方向 | 代表项目 | 可借鉴 | 局限 |
|---|---|---|---|
| 匿名 Web 性能数据集 | Cloudflare BEACON / RUM Archive（<https://blog.cloudflare.com/how-fast-is-the-web/>） | 匿名聚合、公开研究、按日更新 | 只覆盖站点性能聚合，不含本机命令/站点技术细节 |
| HAR 脱敏 | Cloudflare HAR Sanitizer（<https://blog.cloudflare.com/introducing-har-sanitizer-secure-har-sharing>）、`har-sanitizer`（<https://crates.io/crates/har-sanitizer>） | Cookie/Authorization/Query/请求响应体脱敏字段清单与本地执行 | 面向 HAR 文件，不覆盖实时命令与网络探测 |
| Playwright Trace / 回放脱敏 | `trace-scrub`、`pw-sanitizer`、`@absolutejs/diagnostics`、`replays-cli` | 捕获时遮罩输入、默认去 cookie/敏感头、重放诊断时间线 | 面向测试诊断，不是长期本地数据集 |
| 网站隐私/技术测量 | Markup Blacklight、Princeton WebTAP/OpenWPM、`fingerprint-oss` | 第三方脚本/追踪器/指纹/页面技术检测项 | 指纹类字段多为可识别信息，不能原样纳入“隐私消除”数据集 |
| 隐私保护聚合 | Divvi Up / Prio / DAP（<https://divviup.org/about/>）、DPMon | 只上传聚合统计、最少披露 | 需要多方聚合基础设施，个人本地仓库场景过重 |

结论：Geodesic 自建 `dataset` 模块，吸收 HAR 脱敏字段清单、捕获时遮罩、性能时间线与技术签名检测思路；**确定性本地过滤跑在落盘前**，LLM 只做可选的已脱敏标签分类。

## 2. 默认行为与隐私契约

- **默认开启、纯本地**：默认写入 `data/dataset/records.jsonl`；`bk dataset off` 或 `BK_DATASET=0` 可关闭。`BK_DATASET_DIR` 可改目录；设置 `BK_JOURNAL_DIR` 时默认落在同级 `dataset/`。
- **捕获前过滤**：每条记录落盘前过 `audit_record`，命中原始 IP/URL/邮箱/JWT/密钥/本地路径/超长十六进制/超长文本即拒写。
- **绝不保存**：原始 IPv4/IPv6、URL 路径/查询串/fragment、页面标题/正文/HTML、Cookie/localStorage、Authorization/Token/Key、选择器/XPath、输入值/表单值、profile 名、文件路径/用户名/主机名、错误原文、HAR/Trace、响应正文。
- **主机处理**：公开域名在本地保留（去掉 `www.`）；IP 字面量、内网名、localhost 只存不可逆短哈希 `h_...` 与 `host_kind`。
- **本机 IP**：不保存原值，只保存地址类别计数（loopback/private/global、IPv4/IPv6 能力）、网卡数量与代理环境变量是否存在/协议类别。
- **默认不上传**：无自动上传路径。`bk dataset export` 只生成分享包；`bk dataset upload` 默认 dry-run，需 `--yes` 才调用 `gh` 以 GitHub Release 资产上传，且要求 `share_safe=true`。

## 3. 采集内容

### 3.1 网络探针（`bk dataset probe <url>`）

- 目标结构：scheme/port、`path_depth`、query 参数个数、是否 fragment、host 类型（公开域名/哈希内网名）。
- 本地网络画像：`interface_count`、`address_families`、各地址类别计数、`has_ipv4/has_ipv6`、`proxy_env_present/proxy_schemes`。
- 连通性/延迟：DNS 耗时与答案数量/族、TCP 连接延迟多次采样（samples/median/jitter）、建连耗时（含 TCP/TLS）、TTFB、总耗时、下载耗时。
- 带宽采样：对最终 URL 发一次 Range 请求（可 `--bandwidth-bytes 0` 关闭），记录字节数/耗时/Mbps/是否支持 Range。带宽为单次实测值，受服务端与链路波动影响，不代表长期带宽。
- HTTP/TLS：HTTP 状态、HTTP 版本、重定向次数与状态码（不存 Location）、是否跨主机、TLS 版本/cipher/ALPN、证书签发组织/到期天数/SAN 数量与类型。
- 响应特征：MIME、Content-Length、实际读取字节、是否截断、Content-Encoding、缓存头布尔项、安全头布尔项（HSTS/CSP/X-Frame-Options 等）、CDN 头存在标记。

### 3.2 站点技术细节（同一次探测）

- 服务端/框架/CDN/分析/支付/挑战签名：`server`、`x-powered-by` 归一化、技术标签数组（React/Next.js/Vue/Nuxt/Angular/Svelte/Astro/WordPress/Shopify/jQuery/Tailwind/GA/GTM/BAIDU/Sentry/Hotjar/Ads/Turnstile 等）。
- HTML 结构计数：DOCTYPE、viewport/description/charset、title 长度、脚本（内联/外链/module）、样式/预加载/manifest/icon、链接/图片/懒加载/srcset/iframe/第三方 iframe、表单（GET/POST/输入/密码框/文本域/下拉/按钮）、canvas/svg/video/audio/table/noscript/自定义元素、语义标签列表、SPA root 提示。
- 脚本主机统计：仅记录外部/第一方/第三方脚本主机**数量**，不存主机名。
- 不含：页面正文、标题文本、HTML 原文、响应体、Cookie 值、脚本 URL、第三方域名列表。

### 3.3 命令执行细节（自动追加）

- daemon 动作（`open/action/v1/session_end`）：`action`、`ok`、错误码、耗时与耗时桶、回执字节与桶、步骤号、run 短哈希、公开主机或哈希主机、参数轮廓（键数量/是否含选择器/值/脚本/URL/超时/秒数/路径/脚本与值长度桶；**不含任何参数值**）、`blocked/challenge/has_next_action/rule_applied` 布尔标记。
- CLI 调用：顶层命令与纯字母二级命令、`ok`、错误码、耗时桶、参数个数、是否带 profile/`--yes`；**不保存参数值、URL、profile 名**。

### 3.4 每回合精简运行摘要自动注入（v1.30）

- 复用已接入 journal 的本地数据集（无需重复安装采集钩子）：浏览器 `open`/动作回执的自动上下文中新增 `dataset_digest`，不额外调用工具即可监控全局运行状态。
- 摘要字段固定白名单：`on`（采集开关）、`records`/`bytes`（全局记录数与文件体积）、`kinds`（各类记录计数）、`cmd{total,failed,p50_ms}`（浏览器命令总数/失败数/耗时中位数）、`errors{错误码:次数}`（按模式取 Top 1/2/3）、`network{probes,ttfb_ms,total_ms,mbps,stages}`（探针网络分位与错误阶段）。**不含原始 IP、域名/主机、URL/路径、页面正文/标题、Cookie/令牌、选择器、输入值、profile、错误原文**。
- 增量读取：daemon 长驻进程只在 `records.jsonl` 追加新行时读取新增字节（不是每回合重读全文件）；文件轮转/被清理/重建时自动重置计数；未写完的半行等待换行后再消费。
- 模式预算：`inject.dataset_bytes` 为 eco ≤160B / lite ≤280B / heavy ≤420B，`inject.dataset_errors` 为 1/2/3 个错误码；超预算时逐级丢弃网络细节、错误码、kinds、命令分位，最后回落为 `on/records/bytes` 计数核心。`auto_delta` 模式下摘要只在变化时随 `dataset_digest` 增量出现；`BK_CONTEXT_MODE=off` 时整段自动上下文关闭。
- 关闭自动注入：`BK_DATASET_INJECT=0`（只关闭每回合摘要注入，不影响本地采集与 `bk dataset` 命令）；`bk dataset status` 的 `auto_inject_enabled` / `auto_inject_env_override` 可核对状态。自动摘要同样只在本机生成并随工具回执交给当前 Agent，不联网、不上传。
- 与自动上下文预算裁剪协作：整包超过 `inject.max_bytes` 时先裁 `downloads_digest/errors_digest/net_digest/blockers`，尽量保留 `dataset_digest`；仍超才丢弃。

```json
"dataset_digest": {
  "on": true, "records": 5, "bytes": 534,
  "kinds": {"command": 3, "probe": 2},
  "cmd": {"total": 3, "failed": 0, "p50_ms": 12.5},
  "errors": {"ELEMENT_NOT_FOUND": 1},
  "network": {"probes": 2, "ttfb_ms": 120.0, "total_ms": 240.0, "mbps": 12.3, "stages": {"dns": 1}}
}
```

## 4. 命令速查

```powershell
bk dataset status                    # 默认：开关、隐私契约、本地记录数/体积
bk dataset on / off                  # 本地采集开关（不联网/不上传）
bk dataset probe https://example.com  # 单站探测并本地落盘
bk dataset list -n 20 --kind probe   # 查看最近记录
bk dataset clean                     # 确定性清洗 -> data/dataset/clean/{records.jsonl,summary.json}
bk dataset export                    # 生成 share 安全包 -> data/dataset/exports/dataset-<UTC时间>/
bk dataset export --local            # 保留公开域名（仅本地分析，产物不可上传）
bk dataset upload --file <bundle> --repo owner/repo          # dry-run
bk dataset upload --file <bundle> --repo owner/repo --yes    # 经 gh 上传为 Release 资产
bk dataset clear --yes               # 清理 dataset 文件（保留 config.json）
```

MCP 对应工具：`browser_dataset`（`action=status|on|off|probe|clean|export|list|clear`；上传仅 CLI 显式 `--yes`）。
环境变量：`BK_DATASET=0/1`、`BK_DATASET_INJECT=0/1`（关闭/开启每回合 `dataset_digest` 自动注入，默认开启）、`BK_DATASET_DIR`、`BK_DATASET_LLM_URL`、`BK_DATASET_LLM_MODEL`、`BK_GH_BIN`。

## 5. 清洗与可选免费模型

1. **捕获清洗（默认、强制）**：白名单字段构造 + `audit_record` 落盘前审计。
2. **本地确定性清洗（`bk dataset clean`）**：移除 `rid`/精确时间戳，生成 UTC 小时桶 `time_bucket_utc`；保留 ms/Mbps/计数等精确指标；再做一次隐私审计。
3. **分享导出（`bk dataset export` 默认）**：在 2 基础上把全部 `host` 哈希为 `host_hash`（每包随机 salt，不写入包内）、`host_kind` 标记 `hashed_public_domain`；生成 `manifest.json`（记录数、SHA-256、`share_safe:true`、`contains_raw:false`）。
4. **可选 LLM 清洗（`--llm` 或 `cleaner=llm`）**：仅把已脱敏的站点技术布尔/计数/技术名发给 `BK_DATASET_LLM_URL` 的 OpenAI 兼容端点（可免密钥/低额度），要求从固定词表 `spa/api_portal/docs/ecommerce/auth_wall/static/cdn_heavy/analytics_heavy/media/unknown` 输出标签；不发送正文/域名/URL/IP，不允许改数值，输出经词表白名单过滤。**它只是语义标注，不是隐私脱敏权威，也不是准确性权威**；默认不启用。

## 6. 已知边界

- 探针是独立 HTTP 客户端，不执行 JS；SPA 的客户端渲染后性能（LCP/INP/CLS、资源瀑布）由命令记录（`open/goto/eval` 的耗时、challenge、错误码）与后续浏览器内诊断补齐，不等同于 Chrome DevTools 完整性能剖面。
- 带宽为单次 Range 采样，短响应/限速/缓存会显著影响结果；对比时应多次采样或用同一口径。
- 隐私审计是确定性规则，不承诺识别所有间接标识组合；上传前建议先看 `summary.json` 与分享包样本。
- 仅用于你拥有或获授权的站点与自动化环境。