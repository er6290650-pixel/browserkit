> 本文件是 skills/apihz-api/SKILL.md 的同步副本（2026-12-21），供 browserkit 浏览器自动化选代理、抓免费源使用。

---
name: apihz-api
description: 代理 IP 获取与网络类接口合集：① apihz.cn（接口盒子，需注册 id/key）的分钟级短效代理 IP（单个/批量/共享池，HTTP/HTTPS/Socks5）、IP 归属地、路由追踪、反向 DNS、TCP/UDP 连通性测试；② 免登录免费代理源（proxmint、monosans、goodips、站大爷、89ip、Geonode）多协议/分页/API 抓取、验活与低频无人值守刷新。
---

# apihz-api —— 代理 IP 获取与网络检测接口

以下第一节是 apihz.cn（需注册 id/key，按盟点计费），第二节是免登录免费代理源（89ip / goodips）。

- 站点：<https://www.apihz.cn/>（免费 API 聚合站，API 文档页 `https://www.apihz.cn/api/<别名>.html`）
- 鉴权：所有接口都要带开发者 `id`（数字用户 ID）和 `key`（通讯秘钥），登录 apihz.cn 后台「个人资料」查看；开启动态秘钥后还要 `dkey`
- 域名线路：普通接口 `https://cn.apihz.cn/api/...`，VIP 线路 `https://vip.apihz.cn/api/...`（同路径，稳定性/频次更高，会员专享）
- 调用方式：GET 即可，返回 JSON，`code` 200 成功 / 400 错误（错误看 `msg`）

## 代理 IP 接口（分钟级短效）

| 用途 | 接口地址 | 关键参数 | 返回 |
|---|---|---|---|
| 单个代理 IP（3–5 分钟有效） | `https://cn.apihz.cn/api/ip/dlip.php` | `type`：1=HTTP/HTTPS（默认），2=Socks5；`ip`：白名单 IP（不传=调用方 IP）；`tjtype=1` 直接返回 `ip:port` 文本 | `ip`、`port`、`prov`、`city` |
| 批量代理 IP（3–5 分钟有效，按单价×数量计费） | `https://cn.apihz.cn/api/ip/dlip2.php` | 同上 + `num`：数量，默认 1，单次最大 200 | `data[]`（`ip`、`port`、`prov`、`city`） |
| 共享代理 IP 池（1–3 分钟自动更新） | `https://cn.apihz.cn/api/ip/dlipc.php` | `type` 目前只支持 1（HTTP/HTTPS，Socks5 暂不支持）；`ip` 白名单必填效果（非白名单 IP 无法用）；长期彩钻/炫钻（剩余>3650 天）免费 | `ip[]`（`ip`、`port`、`time`、`time2`） |

调用示例（PowerShell，走统一入口 http.fetch，注意用 tbx.ps1 避免 URL 里的 `&` 被 cmd 截断）：

```powershell
$tbx = "tbx.ps1"
& $tbx run http.fetch "https://cn.apihz.cn/api/ip/dlip.php?id=你的ID&key=你的KEY&type=1"
# Socks5 + 直接要 ip:port 文本
& $tbx run http.fetch "https://cn.apihz.cn/api/ip/dlip.php?id=你的ID&key=你的KEY&type=2&tjtype=1"
# 批量 5 个 HTTP 代理
& $tbx run http.fetch "https://cn.apihz.cn/api/ip/dlip2.php?id=你的ID&key=你的KEY&type=1&num=5"
```

## 其他网络类接口

| 别名 | 名称 | 说明 |
|---|---|---|
| `ipipjh` | 查全球 IP 归属地（智能高准确版） | 多通道权重对比，准确率接近高精度版 |
| `ipluyou` | 路由追踪 / 线路检测 | 看目标地址跳数、线路类型（普线、CN2、CN2GIA） |
| `ipfdns` | 反向 DNS 查询 / 蜘蛛验证 | 反查 PTR 并识别国内外数十种蜘蛛 |
| `datacstcp` | 发送 TCP 数据 | 向指定主机发 TCP 数据，测连通性 |
| `datacsudp` | 发送 UDP 数据 | 向指定主机发 UDP 数据，测连通性 |
| `tcptcpbd` / `tcptcpmsg` | TCP 推送绑定 / 发消息 | 站内 TCP 推送服务（不是代理），后台「TCP 服务」开通 |
| `getip` / `chaip` | 查本机 IP / IP 归属地 | 常规 IP 查询 |

以上接口的完整参数以文档页为准：`https://www.apihz.cn/api/<别名>.html`。全部 551 个接口别名见站点 `https://www.apihz.cn/sitemap.xml`。

## 价格（2026-12 文档页，1 元 = 1000 盟点）

| 接口 | 单价 | 折算 |
|---|---|---|
| `dlip` 单个代理 IP | 4 盟点/次 | ≈ ¥0.004/个（0.4 分） |
| `dlip2` 批量代理 IP | 4 盟点 × `num`（1~200） | ≈ ¥0.004/个，200 个 ≈ ¥0.8 |
| `dlipc` 共享代理池 | 5 盟点/次 | ≈ ¥0.005/次（一次返回 ≥2 个 IP；长期彩钻/炫钻剩余>3650 天免费） |

调用限制：收费接口对注册用户/钻石会员均无频次限制，`dlipc` 1 分钟并发上限 5000（全站合计）。余额在 apihz.cn 登录后的用户中心查看（无公开余额查询接口）。

## 免登录免费代理源（2026-12-21 实测）

不花钱、不要 key 的备用源，适合临时出口/测试；**IP 存活几分钟到几十分钟，用前必须现抓现验**。低频抓取（间隔 ≥1s，不要硬刷）。

| 源 | 入口（免登录） | 数量/格式 | 实测可用率（2026-12-21） |
|---|---|---|---|
| **谷德 goodips.com** | `https://www.goodips.com/` | 15 个/页，HTML 直出 | ✅ 4 抽 3 完整可用（HTTP 2–4.5s 回显代理 IP）+ 1 个空 200；HTTPS 隧道可通（证书校验异常，需 `curl -k`） |
| **proxmint/free-proxy-list** | `https://raw.githubusercontent.com/proxmint/free-proxy-list/main/proxies/http.txt`（另有 `https.txt`、`socks4.txt`、`socks5.txt`、`all.txt`、`all.json`） | 371 个 HTTP（纯文本 `ip:port`），每 30 分钟真请求复验 | ✅ 6 抽 3 完整可用（0.5–0.7s，其中 1 个为带内网头的透明链）+ 1 个 403 Blocked + 1 个劫持 HTML + 1 个超时；综合约 50%，本轮最佳 |
| **monosans/proxy-list** | `https://raw.githubusercontent.com/monosans/proxy-list/main/proxies/http.txt`（HTTP，纯文本 `ip:port`；`socks4.txt` / `socks5.txt` 分协议；`all.txt` 每行带 `http://`/`socks4://`/`socks5://` 前缀） | `http.txt` 785 个，每小时复验 | ✅ 抽 5 个全部可用（0.7–2.9s 回显出口 IP）；注意用 `http.txt`，别把 `all.txt` 里的 socks 条目当 HTTP 用（之前 0/3 就是踩了这个坑） |
| **Privasto** | `https://privasto.com/free-proxy-list` | 页面约 30 个真实 IP（另混 6 个文档示例 IP，需过滤 `192.0.2.0/24`、`198.51.100.0/24`、`203.0.113.0/24`） | ❌ 3 抽 0 可用（全超时） |
| **89 免费代理 89ip.cn** | `https://www.89ip.cn/`（另有 `/api.html` 免费 API 页） | 40 个/页，HTML 直出 | ❌ 6 抽 0 可用（5 个超时、1 个 404），新鲜度差 |
| 站大爷 zdaye.com | `https://www.zdaye.com/free/` | 25 个/页，HTML 直接可见（IP 与 `Port：xxxx` 分标签，需专门解析） | ✅ 免登录可看列表（已解析出 25 条，未逐条验活）；免费 API `/doc/api/FreeProxy_get` 仍需注册账号→建应用→拿 `api`+`akey` |
| 66 免费代理 66ip.cn | `http://www.66ip.cn/` `https://www.66ip.cn/` | — | ❌ 本机 http/https 15s 超时；经美国代理复测 https TLS 握手失败、http 返回 503，站点当前不可用 |
| FineProxy.org | `https://fineproxy.org/free-proxy-list/` | — | ❌ 经美国代理复测返回 **410 Gone**（页面已主动下架，不是网络问题） |
| Geonode.com | `https://geonode.com/free-proxy-list` | 首屏 HTML 表格 100 条（IP 与端口分列，需专门解析；页面宣称 12,000+ 每分钟更新） | ⚠️ 本机直连超时；经达拉斯美国代理 200 可达（1.1MB），可解析出 100 条 IP:port；未做逐条验活 |
| 网页代理（hide.me / ProxySite / KProxy / 4everproxy） | 各站首页 | 浏览器在线代理，非 IP:port | 本机均不可达；经美国代理 hide.me、proxysite、4everproxy 返回 200 可达，KProxy 仍 TLS 握手失败；且不适合 Agent 取 IP 用 |

### 各渠道吃满方式（browserkit `proxy_sources.py` 已实现）

- **proxmint**：GitHub raw 国内直连常超时，改走 jsDelivr 镜像 `https://cdn.jsdelivr.net/gh/proxmint/free-proxy-list@main/proxies/`，抓 `http.txt / https.txt / socks4.txt / socks5.txt` 四个列表（约 1200 条，保留 http/socks4/socks5 协议）。
- **monosans**：`https://cdn.jsdelivr.net/gh/monosans/proxy-list@main/proxies.json` 全量（约 1800 条；字段 `protocol/host/port/timeout/username/password` 等），按 `timeout` 升序优先试快的，http/socks4/socks5 分开保留。
- **goodips**：`https://www.goodips.com/?page=N&size=100` 分页抓 4 页（约 400 条；行内解析 HTTP/HTTPS/Socks4/Socks5 协议列）。
- **站大爷**：`/free/` 与 `/free/2/` 两页（约 50 条，解析 `Port：xxxx` 标签与协议列）；翻页过多容易 405，保持低频。
- **89ip**：首页 40 条 HTTP。
- **Geonode**：官方 API `https://proxylist.geonode.com/api/proxy-list?limit=500&page=1&sort_by=lastChecked&sort_type=desc`，500 条/页，字段含 `protocols/upTime/responseTime/country/anonymityLevel`，按可用率+响应时间排序；browserkit 抓此源直连优先、失败自动回退达拉斯。

抓取 + 解析示例（PowerShell，先存 HTML 再本地正则提 IP:port）：

```powershell
$tbx = "tbx.ps1"
& $tbx run http.fetch "https://www.goodips.com/" --save "proxy_goodips.html"
# 从 artifacts 里解析（简单正则，去重）
$html = Get-ChildItem "runs" -Recurse -Filter proxy_goodips.html |
        Sort-Object LastWriteTime -Descending | Select-Object -First 1 | Get-Content -Raw
[regex]::Matches($html, '\b\d{1,3}(?:\.\d{1,3}){3}:\d{2,5}\b') | ForEach-Object Value | Select-Object -Unique
```

curl 验活（`origin` 等于代理 IP 才算真通，`http_code=000` 即超时/不可用）：

```powershell
curl.exe -s --max-time 8 --proxy "http://IP:PORT" -w "|http=%{http_code}|t=%{time_total}" "http://httpbin.org/ip"
# HTTPS 目标：代理证书校验常报 exit 60，加 -k 再试；仍不通就换下一个
curl.exe -sk --max-time 10 --proxy "http://IP:PORT" -w "|http=%{http_code}" "https://httpbin.org/ip"
```

- 选源优先级：proxmint ≈ monosans ≈ goodips > geonode > zdaye > 89ip（Privasto 实测太差已剔除）；想稳定/要 HTTPS 或 Socks5 还是用上面的 apihz.cn 付费接口或自备代理。
- 已接入独立本地代理池服务 **proxyd**（`127.0.0.1:8766`，`tools\proxyd\`）：六源抓取/验活/入池统一走 proxyd，`bk proxy pull` 和 `proxyd pull` 都可用；GitHub 源走 jsDelivr 镜像，其余直连优先（8s），超时/连接失败/403/5xx 自动回退达拉斯（404/405 直接换源）；`--source auto` 跨源凑够数量，只把验活成功的入池并标 `healthy=true`。`tools\proxyd\tools\proxy_refresh.ps1` 只作手动刷新（默认 `Limit=3, MinIntervalHours=24, MinHealthy=4`）；计划任务 `browserkit-proxy-refresh` 已停用，改由 proxyd 按需触发：10 分钟内 ≥3 次选路/失败且免费池无健康节点才后台补一次（1 小时内最多一次，有 BerryZee 兜底不触发）；浏览器侧网络回退 `fallback=off|dallas` 默认关，开启后导航失败才切达拉斯（8448→8443→8445→8444→8446）。
- 注意：goodips 首页有按省份 `/free/<省>/`、Socks4/Socks5 筛选，以及"免费API接口" `/create_api/`；89ip 免费 API 页为 `/api.html`。
- 页面明确写的使用范围：仅限学习和代码测试，勿用于非法用途。

## 注意事项

- 这三种代理 IP 都是**短效动态 IP（分钟级过期）**，适合临时出口或自建轮换池，不适合需要长期固定出口 IP 的场景。
- 实测（2026-12-21）：HTTP 代理可用（4 个中 2 个首次请求即成功回显出口 IP，另 2 个 CONNECT/接收超时）；`type=2` 返回的 socks5 节点 curl 握手失败（exit 97），用前务必先用 `curl -x` 验活，失败就重新取。代理 IP 只保证返回，不保证 100% 可连。
- 接口有频次/会员限制，批量拉取请控制频率、不要并发猛刷；代理 IP 仅用于合法合规用途（自有账号、授权采集、自动化测试）。
- `dlipc` 返回的池子是「数据集」，可能有 2 个及以上 IP，使用前检查 `code` 与 `ip` 数组是否为空。
- 站点 API 列表页是前端 AJAX 加载的（`user/ajax.php?act=ApiallInfo...` 直接请求返回 403），要枚举接口请用 `sitemap.xml`，不要硬刷 ajax 接口。
- 返回示例：`{"code":400,"msg":"通讯秘钥错误。"}` —— 先检查 id/key 是否配对、是否在后台开启白名单。