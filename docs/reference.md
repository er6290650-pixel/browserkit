# browserkit Reference / 参考手册（CLI · MCP · REST）

工具根目录：`<repo>\`（当前版本 1.33.0）

## 1. CLI 命令（`bk.cmd`）

所有动作命令输出 JSON；`-p/--profile` 放在子命令之后（默认 `default`；`status`/`sessions` 这类全局命令不接 `-p`）。`shot` 的 PATH 是位置参数（`bk.cmd shot out.png --full`），没有 `--path`。

| 分类 | 命令 |
|---|---|
| 会话 | `open [profile] [--url URL] [--engine camoufox\|chromium] [--headed\|--headless] [--proxy direct\|auto\|ID\|URL] [--fallback off\|dallas] [--allow-local-file] [--no-snapshot]`、`close [-p] [--force]`（验证/提交/跳转中默认拒绝静默关闭）、`phase [-p]`、`sessions`、`status`、`serve [--port N] [--idle-ttl 秒]`、`stop` |
| 页面 | `goto URL [--wait-until domcontentloaded\|load\|networkidle\|commit] [--timeout MS] [--challenge-wait 12] [--hydration-wait 3.5]`（命中访问挑战页（challenge page）自动等待其通过，默认 12 秒、0=只探测；v1.27.1 起首屏正文为空时轮询等待最多 `--hydration-wait` 秒，命中浏览器错误页返回 `ok:false, code=PAGE_LOAD_ERROR` + `page_error`）、`snap [--max-refs 150] [--max-text 4000] [--no-text]`、`click TARGET [--button left\|right\|middle] [--count N]`、`hover TARGET`、`hold TARGET [--ms 5000] [--button] [--no-jitter]`、`drag SOURCE [DEST] [--to-target SEL] [--to-x X --to-y Y] [--from-x X --from-y Y] [--dx N --dy N] [--steps N] [--duration-ms MS]`（通用平滑拖拽，源/目标可跨 iframe）、`select TARGET VALUES... [--label\|--index]`（原生 select 与 ARIA combobox）、`upload TARGET FILE...`、`fill TARGET VALUE`、`type TARGET TEXT`、`press KEY`、`scroll [--direction down\|up] [--amount 600]`、`text [--max-chars 8000] [--offset N] [--no-save]`（返回 `offset/total_chars/next_offset` 及别名 `text_offset/text_total/next_text_offset`，空正文输出 0）、`eval "JS表达式" [--file 脚本路径\|-]`（含 `(` `)` `|` 等字符或较长脚本用 `--file`，`-` 走 stdin 避免 Windows 命令行转义）、`wait-clear [--timeout 25] [--interval 2]`（等访问挑战页（challenge page）自动通过，超时返回 new-profile 建议）、`shot [PATH] [--full]`、`tabs [list\|new\|switch\|close] [--index N] [--url URL]`、`back`、`forward`、`reload`、`wait [--seconds N] [--selector SEL] [--text TXT] [--timeout MS]` |
| 弹窗与观测 | `dialog [--mode accept\|dismiss] [--prompt-text TXT] [--clear]`、`downloads [--wait 秒]`、`netlog [--limit N] [--filter URL子串] [--resource-type document\|xhr\|fetch\|script\|image\|stylesheet...] [--clear]`、`cookies [get\|set NAME VALUE --url URL \| clear] [--url URL]... [--domain D] [--path P] [--http-only] [--secure]` |
| 登录态 | `export-state [PATH]`、`import-state PATH`、`export-cookies [PATH] [--format netscape\|header]` |
| 档案 | `profile list`、`profile show NAME`、`profile create NAME [--engine camoufox\|chromium] [--os windows\|macos\|linux] [--locale zh-CN] [--timezone IANA时区] [--proxy direct|auto|ID|URL] [--fallback off\|dallas] [--headless] [--user-agent UA]`、`profile set NAME [--engine] [--os] [--locale] [--proxy] [--fallback off\|dallas] [--headless\|--headed] [--block-webrtc] [--user-agent] [--notes]`、`profile delete NAME [--purge]` |
| 代理池 | `proxy list [--healthy\|--unhealthy] [--label 渠道]`、`proxy add URL [--id p1] [--label 名称] [--region US]`、`proxy import FILE [--label 渠道] [--region US] [--prefix 前缀]`（`-` 读 stdin）、`proxy remove ID`、`proxy enable ID`、`proxy disable ID`、`proxy test [ID] [--concurrency 8] [--timeout 12] [--only-unhealthy]`、`proxy mode sticky\|round_robin\|random\|none`、`proxy rotate [profile]`、`proxy pull [--source auto\|proxmint\|monosans\|goodips\|zdaye\|89ip\|geonode] [--limit N] [--timeout N] [--dry-run]` |
| 隐私/信任 | `trust show\|list\|on [--hide a,b]\|off\|set --hide a,b`、`privacy list [--type T]`、`privacy status`、`privacy add --type T (--value-env VAR\|--value-file F\|--value-stdin) [--fmt F] [--label L]`、`privacy inject REF --target TARGET [--mode fill\|type]`、`privacy remove REF`、`privacy clear --yes` |
| 本地策略遥测 (v1.17) | `telemetry status`（默认）、`telemetry on`、`telemetry off`、`telemetry report [--days N]`、`telemetry clear --yes`（默认关闭、纯本地、不联网、不上传仓库；`BK_TELEMETRY` / `BK_TELEMETRY_DIR` 可覆盖） |
| 批量 / 脚本工作流 (v1.18) | `batch run <file\|-> [-p P] [--compact\|--full] [--on-error stop\|continue] [--max-seconds S] [--max-steps N] [--dry-run]`、`batch validate <file\|-> [-p P]`；`script run <file\|-> [-p P] [--allow-code] [--arg K=V]... [--compact\|--full] [--on-error stop\|continue] [--max-seconds S] [--max-steps N] [--dry-run] [--timeout S]`、`script validate <file\|-> [-p P] [--allow-code]`（JSON 声明式流程；`.py` 仅 `--allow-code` 显式 opt-in，本地子进程非沙箱，MCP 不暴露；详见 `BATCH.md`） |
| 跨站批量抓取 (v1.27.1) | `crawl URL... [--urls-file FILE] [-p P] [--max-chars 4000] [--hydration-wait 3.5] [--out-dir DIR] [--no-text] [--no-save] [--compact\|--full] [--on-error continue\|stop] [--max-seconds 600] [--dry-run]`（单 CLI 进程 + 单次 daemon `/batch` 批量 `goto`+`text`，最多 50 个 URL；返回 `sites[]` 汇总，`--out-dir` 写 `<序号>_<host>.txt`；不绕过 guard/确认/隐私脱敏；详见 `BATCH.md`） |
| 抓取 (v1.7.1/v1.19) | `fetch URL [--engine http\|lightpanda] [--method GET] [--impersonate chrome] [--proxy P] [--timeout 25] [--wait-until load\|domcontentloaded\|networkidle\|done] [--wait-ms N] [--obey-robots] [--header K:V]... [--param K=V]... [--data S\|--json S] [--out FILE] [--extract-css\|--extract-xpath\|--extract-text\|--extract-regex]... [--limit 30] [--show-html] [--max-chars 20000]`（无需 open；默认 `http`=Scrapling Fetcher/curl_cffi；`lightpanda`=外部 Lightpanda 执行 JS 返回 HTML，仅 GET 只读、无渲染/截图/登录态、AGPL-3.0 外部进程、不打包/不自动下载，详见 `LIGHTPANDA.md`） |
| 其他 | `doctor`、`mcp`（stdio MCP 服务）、`mode show\|set eco\|lite\|heavy`、`fp check`、`--version` |

示例：

```powershell
$bk = "bk"
& $bk open shop_us --url https://example.com --engine camoufox
& $bk snap -p shop_us
& $bk fill -p shop_us e1 "user@example.com"
& $bk type -p shop_us e2 "password123"
& $bk click -p shop_us e3
& $bk wait -p shop_us --text "登录成功"
& $bk hover -p shop_us e4
& $bk select -p shop_us e5 banana
& $bk upload -p shop_us e6 "C:\tmp\resume.pdf"
& $bk dialog -p shop_us --mode accept
& $bk downloads -p shop_us --wait 10
& $bk netlog -p shop_us --resource-type xhr --filter "/api/"
& $bk cookies -p shop_us set sid abc --url https://example.com/
& $bk export-state -p shop_us
& $bk export-cookies -p shop_us --format netscape
& $bk close -p shop_us
```

### 选择器 `target` 写法（v1.1）

- 快照 ref：`e12` 或 `@e12`（跨 iframe 时为全局连续编号，ref 项带 `frame` 下标）
- 跨 iframe 选择器：`f<下标>:<CSS>`，如 `f0:#submit`、`f1:a.link`
- CSS：`#login`、`.btn`；`text=登录`；`role=button[name="登录"]`；`xpath=//button`；`placeholder=用户名`

快照结构新增字段：`frames: [{index, url, name, refs_count}]`；ref 项新增 `frame`（位于 iframe 时）、`hidden`（如隐藏的 file input）、`role: "file"`；名称补全支持 `label[for]`、`aria-labelledby`（含 shadow root 内）与 open shadow DOM 递归。

## 2. MCP 工具（`browserkit-mcp.cmd` 启动，stdio）

**会话**：`browser_open{profile?,url?,engine?,headless?,proxy?,fallback?:off|dallas}`、`browser_close{profile?,force?}`（默认阶段保护，force=true 强制关闭）、`browser_sessions{}`

**页面**：`browser_goto{url,profile?,wait_until?}`、`browser_snapshot{profile?,max_refs?,max_text?,include_text?}`、`browser_click{target,profile?,button?,click_count?}`、`browser_hover{target,profile?}`、`browser_hold{target,profile?,hold_ms?,button?,jitter?}`、`browser_drag{target,to_target?,to_x?,to_y?,dx?,dy?,steps?,duration_ms?,button?,jitter?,profile?}`、`browser_select{target,profile?,values?,label?,index?}`、`browser_upload{target,files[],profile?}`、`browser_fill{target,value,profile?}`、`browser_type{target,text,profile?}`、`browser_press{key,profile?}`、`browser_scroll{profile?,direction?,amount?}`、`browser_wait{profile?,seconds?,selector?,text?}`、`browser_text{profile?,max_chars?}`、`browser_eval{script,profile?}`、`browser_wait_clear{profile?,timeout?,interval?}`、`browser_screenshot{profile?,path?,full_page?}`、`browser_tabs{profile?,action,index?,url?}`、`browser_back{profile?,action:back|forward|reload}`

**弹窗与观测（v1.1）**：
- `browser_dialog{profile?,mode?:accept|dismiss,prompt_text?,clear?}` —— 弹窗策略与记录（不传参数=查询）
- `browser_downloads{profile?,wait_seconds?}` —— 下载记录（落盘 `data/downloads/<profile>/`）
- `browser_netlog{profile?,limit?,filter?,resource_type?,clear?}` —— 网络请求日志
- `browser_cookies{profile?,action:get|set|clear,urls?[],cookies?[],name?,value?,url?,domain?,path?,http_only?,secure?,same_site?}` —— Cookie 读写清

**登录态**：`browser_export_state{profile?,path?}`、`browser_import_state{path,profile?}`、`browser_export_cookies{profile?,path?,format?}`

**信任 / 隐私引用库**：`browser_trust{action:show|list|on|off|set,hide?,reason?}`（v1.10）；`browser_privacy{action:list|status|add|remove|clear|inject,type?,value_env?,value?,fmt?,label?,ref?,target?,mode?,profile?}`（v1.11；`add` 建议传 `value_env` 而非明文 `value`；token 形如 `<bk:type:fmt:h=hash>`，真值只在 fill/type/cookies/fetch/download 运行时注入；高级泄露防护策略仅占位；MCP 的 `clear` 直接清空，调用前需确认）。

**本地策略遥测（v1.17）**：`browser_telemetry{action:status|on|off|report|clear,days?,yes?}`（默认关闭、opt-in、纯本地、无网络、不上传仓库；`report` 返回效率/失败码/站点规则失效候选/指纹趋势；`clear` 需 `yes=true`；完整契约见 `docs/TELEMETRY.md`）。

**只读抓取（v1.7.1 / v1.19）**：`browser_fetch{url,engine?:http|lightpanda,method?,impersonate?,proxy?,timeout?,headers?,params?,data?,json_body?,out?,queries?,limit?,show_html?,max_chars?,wait_until?:load|domcontentloaded|networkidle|done,wait_ms?,obey_robots?,profile?}`（无需 open；默认 `http`=Scrapling Fetcher/curl_cffi；`engine=lightpanda` 调用本机自行安装的外部 Lightpanda（AGPL-3.0，不打包、不自动下载），执行 JS 后返回 HTML 并复用 `out/queries/show_html`；仅 GET 只读，非 GET/请求体/自定义头返回 `LIGHTPANDA_UNSUPPORTED`；无渲染/截图/点击/登录态/扩展/反指纹，不是沙箱；`status=null`；详见 `docs/LIGHTPANDA.md`）。
**批量 / 声明式脚本（v1.18）**：`browser_batch{steps[],mode?:batch|script,vars?,name?,profile?,compact?,on_error?:stop|continue,max_seconds?,max_steps?,final_snapshot?,dry_run?}`（一次执行多步既有动作，默认 compact 白名单回执+聚合结果；`mode=script` 支持 `vars/${var}/as/set/when/if/repeat/foreach` 纯 JSON 控制流；禁止 `confirm`/`confirm_list`/嵌套 batch，命中 `CONFIRMATION_REQUIRED` 强制停止并须独立 `browser_confirm` 后把 `confirm_token` 放回该步骤重试；**不暴露本地 Python 代码执行**，无 `browser_script`/`browser_code` 工具；详见 `docs/BATCH.md`）。

**验证码（v1.3）**：`browser_captcha{profile?,action:scan|solve|image,type?:auto|recaptcha_v2|recaptcha_v2_enterprise|recaptcha_v3|recaptcha_v3_enterprise|hcaptcha|turnstile|cloudflare,sitekey?,url?,page_action?,invisible?,proxy?,task_type?,timeout?,no_inject?,target?,fill_target?}`（CLI 对应 `bk.cmd captcha -p <profile> [scan|solve|image] [--type ...] [--sitekey ...] [--url ...] [--page-action ...] [--invisible] [--proxy ...] [--task-type ...] [--timeout N] [--no-inject] [--target IMG] [--fill INPUT]`）

**档案**：`profile_list{}`、`profile_show{name}`、`profile_create{name,engine?,os?,locale?,headless?,proxy?,fallback?}`、`profile_set{name,engine?,os?,locale?,proxy?,fallback?,headless?,block_webrtc?,user_agent?,notes?}`、`profile_delete{name,purge?}`

**代理**：`proxy_list{healthy?,label?}`（返回 `proxies[]` 与 `stats{total,enabled,disabled,healthy,unhealthy,untested}`）、`proxy_add{url,id?,label?,region?}`、`proxy_import{text,label?,region?,prefix?}`（`text` 为多行文本，每行 `[scheme://][user:pass@]host:port [标签]`，`#` 注释；返回 `added/skipped/errors/entries/total`）、`proxy_remove{id}`、`proxy_enable{id}`、`proxy_disable{id}`、`proxy_test{id?,concurrency?,timeout?,only_unhealthy?}`（不传 `id` 批量并发，返回 `total/healthy/unhealthy/ms/results`）、`proxy_rotate{profile?}`、`proxy_mode{mode}`、`proxy_pull{source?,limit?,timeout?,dry_run?}`

代理池行为（v1.2）：自动分配（`sticky`/`round_robin`/`random`）与 `proxy_rotate` 只挑 `healthy != false` 且未 `disabled` 的代理；全部不健康时兜底仍用启用节点；`profile` 固定绑定与 `open --proxy ID|URL` 不受限。`proxy_test` 依次探测 `http://ip-api.com/json/` → `https://api.ipify.org?format=json`，写回 `healthy/last_ip/last_ms/country/city/timezone/last_error`。Camoufox 有代理且 profile`geoip` 未显式设 false 时自动开 `geoip`（时区/经纬度/WebRTC 跟随出口 IP，语言仍由 `locale` 决定），geoip 启动失败会自动退回无 geoip 重试一次。以上数据与选路均已由独立服务 **proxyd**（`127.0.0.1:8766`）承载，`bk proxy` 命令只是兼容入口。

**网络回退（已全局自动关闭）**：`DISABLE_IP_FALLBACK=True`，`normalize_fallback()` 恒返回 `off`；旧 profile 中的 `fallback=dallas` 会在加载时自动改成 `off` 并落盘，`open --fallback dallas` / `profile set --fallback dallas` 也会被规范化成 `off`。`fallback_active` 恒为 `false`，直连/代理失败会直接报错，不会悄悄切换达拉斯出口；需要换网络请显式指定固定代理。

**免登录免费源 `proxy_pull`**：GitHub 源（proxmint/monosans）走 jsDelivr 镜像；其余直连优先（8s），超时/连接失败/其他 HTTP 错误（404/405 除外）自动走达拉斯；候选验活直连。proxmint 四协议文本、monosans `proxies.json`（按 timeout 排序）、goodips 分页 4×100、zdaye 前 2 页、89ip 首页、geonode API 500 条（按 upTime/responseTime 排序）。`auto` 跨源凑够 limit；入池的验活成功项直接写 `healthy=true`。代理池刷新是按需触发（平时休眠）：proxyd 在 10 分钟内 ≥3 次选路/失败且免费池无健康节点时后台 `pull_free(auto, limit=2)`，1 小时内最多一次；计划任务 `browserkit-proxy-refresh` 已停用，手动/强制用 `tools\proxyd\tools\proxy_refresh.ps1`（`Limit=3/MinIntervalHours=24/MinHealthy=4`，`-Force`/`-DryRun`）或 `proxyd pull`。

**自检**：`doctor{}`

MCP 客户端配置（通用）：

```json
{
  "mcpServers": {
    "browserkit": {
      "command": "browserkit-mcp",
      "args": []
    }
  }
}
```

## 3. 本地 REST API（守护进程，默认 `http://127.0.0.1:8765`）

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/health` | 健康检查（`version、root、pid、uptime_s、idle_ttl_s、sessions`） |
| GET | `/sessions` | 会话列表（含 `last_used`） |
| POST | `/open` | `{profile, url?, engine?, headless?, proxy?}` 打开/复用会话（死会话自动重建） |
| POST | `/action` | `{profile, action, ...params}`，action 见下 |（`action=fetch` 无需 open，支持 `engine=http|lightpanda`、`wait_until`、`wait_ms`、`obey_robots`；Lightpanda 为外部可选只读后端，v1.19）
| POST | `/batch` | v1.18：`{spec:{steps,...}, profile?, mode?, compact?, on_error?, max_seconds?, max_steps?, dry_run?}` 或直接 `steps` + 可选 `vars/name/final_snapshot`；每步经既有 `/open`·`/action`·`/close` 管线执行；返回聚合结果与 compact/full 步骤回执；详见 `BATCH.md`。`dry_run` 只校验不执行；daemon 只写一条安全汇总 journal（不含原始 spec/参数/URL）；不执行本地代码 |
| POST | `/v1/observe` | Agent Protocol v1：结构化观察（稳定 handle、语义区域、affordance、blocked、diff） |
| POST | `/v1/candidates` | Agent Protocol v1：按 intent 返回最多 N 个候选元素，给快决策模型选择 |
| POST | `/v1/act` | Agent Protocol v1：带 `snapshot_id` 的动作，前置校验 + settle + 后置校验 |
| POST | `/v1/state` | Agent Protocol v1：会话级状态摘要 |
| POST | `/close` | `{profile, force?}` 关闭会话；默认阶段保护，challenge/验证码/提交中/跳转中/下载中返回 `SESSION_PENDING` 且不关闭，`force:true` 强制关闭 |
| POST | `/shutdown` | 停止守护进程并关闭所有浏览器 |

`action`：`goto / snapshot / click / hover / hold / drag / drag_to / fill / type / select / upload / dialog / downloads / netlog / cookies / press / scroll / wait / wait_clear / challenge / phase / text / eval / screenshot / tabs / back / forward / reload / export_state / import_state / export_cookies / captcha / info`
（`goto` / `snapshot` 命中访问验证页（challenge page）时返回额外带 `challenge{kind,title,url,markers}` 与 `hint`；`goto` 默认会先自动等最多 12 秒：通过则返回 `challenge_cleared:true, challenge_waited_s`，超时才带 `challenge`。`challenge` 只探测不等待，`wait_clear` 手动轮询等待，`eval` 语法错会自带指向 `--file` 的 `hint`。v1.27.1 起 `goto` 支持 `hydration_wait`（默认 3.5 秒）并在 http(s) 首屏 `document.body.innerText` 为空时轮询等待，回执带 `hydrated/hydration_waited_ms`；命中 `about:neterror`/`chrome-error://`/标题 `Problem loading page`、`Origin is unreachable`、`This site can't be reached`、`ERR_*` 等错误页返回 `ok:false, code:"PAGE_LOAD_ERROR", retryable:true, page_error:{type,url,title,error_code,reason}` 且跳过站点规则；`text` 返回 `offset/total_chars/next_offset` 及别名 `text_offset/text_total/next_text_offset`）

参数与 MCP 同名工具一致（如 `{"profile":"default","action":"click","target":"e3"}`、`{"profile":"default","action":"downloads","wait_seconds":10}`）。

**v1.1 守护进程行为**：
- 单实例：端口已在监听时再次启动会直接退出；pid 文件在成功绑定端口后写入。
- 并发：`/open`、`/close` 由锁串行化；`close` 会取消会话挂起任务。
- 阶段保护（v1.6）：`/close` 默认先探测页面阶段，返回 `{ok:false, code:"SESSION_PENDING", phase, phase_state, next_action, hint}` 且保留会话；`force:true` 跳过保护直接关闭。
- 失败自解释（v1.6）：失败响应（旧 `/action` 或 `/v1/*`）统一尽量补 `next_action` + `hint` + `retryable`，如 `STALE_HANDLE→observe`、`NOT_OPEN→open`、`TIMEOUT→wait_and_observe`、`CAPTCHA→human_or_confirm`。
- 错误码：`/action` 对死会话返回 `{"ok":false,"code":"SESSION_DEAD","profile":...}`；未打开返回 `{"ok":false,"code":"NOT_OPEN",...}`（HTTP 仍为 200，不再抛 500）。
- 空闲回收：`bk.cmd serve --idle-ttl N` 或 `BK_IDLE_TTL=N`（秒，0=关闭；默认 1800），超时会话由后台 `_gc_loop` 自动关闭；每个会话记录 `last_used`。
- 超时：单个 action 默认 240s 超时。

### Agent Protocol v1（`/v1/*`）

用于 Agent 主循环，不再把压缩后的匿名 `e1..eN` 直接喂模型。

- `POST /v1/observe`：`{profile?, mode:"viewport|full", max_elements?, max_text?, offset?, include_screenshot?}`
  - 返回 `schema_version=agent-browser/v1, snapshot_id, url, title, page_state, blocked, regions[], elements[], text{content,total_chars,truncated}, diff, truncated`
  - 元素字段：`handle`（形如 `h_xxx`，只要 DOM 元素还在就跨快照稳定）、`role, name, region, frame, bbox, state, affordance, risk, description?, href?, value/value_len, type`
  - `affordance`：`click/fill/type/select/upload`；`risk`：`safe/submit/destructive/payment/external`
  - `blocked`：识别到 captcha 时返回 `{reason:"captcha", widget_family, supported_by_captcha_plugin, human_required}`；阿里云无痕标记 `supported_by_captcha_plugin=false`；识别到长按类挑战返回 `{reason:"challenge", widget_family:"press_and_hold", requires_interaction:true, suggested_action:{action:"hold", duration_ms:5000, target_hint}}`
- `POST /v1/candidates`：`{profile?, snapshot_id?, intent, limit?}` → `candidates[{handle, role, name, region, affordance, bbox, risk, score}]`（最多 8 个，不调用付费模型）
- `POST /v1/act`：`{profile?, snapshot_id, action, target?, to_target?, to_x?, to_y?, dx?, dy?, steps?, duration_ms?, text?, url?, key?, direction?, amount?, seconds?, selector?, value?, files?, hold_ms?, jitter?, observe_after?}` 
  - 动作：`navigate/click/fill/type/press/scroll/select/hold/drag/drag_to/upload/back/forward/reload/wait_for`
  - `select` 支持原生 `<select>` 与 `role=combobox`；`hold` 需 `target` 和可选 `hold_ms`（默认 5000，200–60000）；`drag` / `drag_to` 需 `target`（源）+ `to_target`（目标 handle）或 `to_x/to_y` / `dx/dy`；`observe` 的 `blocked.widget_family=="press_and_hold"` 时会给出 `suggested_action`
  - 必须带当前 `snapshot_id`；目标用 `handle`，不接受模型自造选择器
  - 返回 `status`：`verified / not_verified / failed / blocked / stale`，及 `settled, settle_ms, exec_ms, observed_change, blocked, error, next_action?, hint?, observation?`；失败/过期/阻塞自带 `next_action` 与 `hint`
  - click 前做可见/可用/遮挡检测；fill/type 后读回值（密码只比对长度）；动作后等待 DOM 稳定并观察 diff；无变化返回 `not_verified`（`NO_OBSERVED_CHANGE`）
  - `destructive/payment` 风险目标未带 `confirm_risk:true` 时返回 `blocked: risk_confirm`
- `POST /v1/state`：返回当前 profile/session 和最近一次 observation 摘要

**注意**：旧 `/action`、`snapshot`（`e1..eN`）继续兼容，但 Agent 循环应优先使用 `/v1/*`；`generic_browser_agent_v2.py` 是参考实现。

## 4. 配置文件与数据位置

| 路径（相对工具根目录） | 内容 |
|---|---|
| `config\profiles.json` | profile 配置：`engine, os, locale, headless, humanize, geoip, block_webrtc, block_images, block_webgl, proxy, fallback, channel, user_agent` |
| `..\proxyd\config\proxies.json`、`..\proxyd\data\runtime.json` | 代理池（sticky/round_robin/random/none、节点与健康状态）和调用方→代理绑定/轮换指针（由 proxyd 维护，browserkit 不再本地存代理池） |
| `data\profiles\<name>\<engine>\profile\` | 各 profile 浏览器持久化数据（cookies/localStorage/IndexedDB） |
| `data\downloads\<profile>\` | v1.1 页面下载落盘目录（重名自动 `-1` 后缀） |
| `data\exports\` | 导出的 storage_state JSON / cookies.txt |
| `data\screenshots\` | 截图默认目录 |
| `data\privacy_vault.json` | v1.11 隐私引用库（`BK_VAULT_PATH` 可覆盖；Windows 下 payload DPAPI 加密；不提供 reveal 给 LLM） |
| `data\preferences.json` | v1.12 本地非隐私偏好画像（`BK_PREF_PATH` 可覆盖；仅聚合计数，本地运行、无遥测） |
| `data\health\fingerprints.jsonl` | v1.16 本地指纹摘要历史（`BK_HEALTH_DIR` 可覆盖；不含 URL/标题/正文/signals） |
| `data\telemetry\config.json`、`data\telemetry\events.jsonl` | v1.17 本地策略遥测（`BK_TELEMETRY_DIR` 可覆盖；默认关闭；纯本地白名单事件；不联网不上传仓库；`bk telemetry clear --yes` 清理） |
| `data\plugins\` | v1.13 本地插件安装目录（`BK_PLUGIN_DIR` 可覆盖；第三方插件默认禁用；含 runs.jsonl/hooks.jsonl） |
| `config\plugins.json` | v1.13 插件配置（disabled 列表、registries、hooks_auto；git-ignored） |
| `marketplace\index.json` | v1.13 社区市场精选索引（25 条既有开源工具适配；schema 见 `marketplace/schema.json`） |
| `config\runtime.json` | v1.10 信任模式配置 `trust:{enabled,hide}`（默认不信任） |
| `data\daemon.pid`、`data\logs\daemon.log` | 守护进程 pid 与日志 |

## 5. 新增动作的返回结构（v1.1）

| 动作 | 主要返回字段 |
|---|---|
| `hover` | `ok, hovered, url` |
| `hold` | `ok, held_ms, requested_ms, button, point, box, target, url, title` |
| `select` | 原生：`ok, selected[]`（value 列表）, `mode:"native_select"`, `target`；ARIA combobox：`mode:"aria_combobox"`, `selected[]`（显示值）, `requested`, `option`, `display` |
| `upload` | `ok, uploaded[]`（已设置的文件名）, `count, target` |
| `dialog` | `ok, mode, prompt_text, count, dialogs[{type,message,default_value,action:accepted\|dismissed,value?,error?,at}]` |
| `downloads` | `ok, dir, pending, downloads[{name,url,status:downloading\|done\|failed,path,size,at,error?}]` |
| `netlog` | `ok, total, count, entries[{seq,method,url,resource_type,status,ok,content_type,duration_ms,bytes,failed,at}]` |
| `cookies` | get→`ok,count,cookies[]`；set→`ok,added,requested`；clear→`ok,cleared` |
| `snapshot` | `refs[{ref,role,name,value,checked,disabled,hidden?,frame?,...}]、refs_count、text、url、title、next_ref、frames[{index,url,name,refs_count}]、hint` |

## 6. 故障排查

| 现象 | 处理 |
|---|---|
| `doctor` 里 `fpgen_model_ok=false` 或 Camoufox 报模型/环境参数错误 | `.venv\Scripts\python.exe -W ignore tools\bootstrap_fpgen.py` |
| Chromium 引擎启动失败 | 确认本机有 Chrome/Edge，或 `.venv\Scripts\python.exe -m patchright install chromium` 后用 `profile set NAME --channel chromium` |
| 守护进程异常 / 端口占用 | `bk.cmd stop`，或设环境变量 `BK_PORT` 换端口 |
| `code: NOT_OPEN` / `SESSION_DEAD` | 先 `browser_open`（同 profile 重新打开即可，`/open` 会自动清理死句柄） |
| 元素点击超时 | 先 `snapshot` 看最新 refs；必要时 `wait --selector` 或 `scroll` |
| Camoufox 点下载链接无反应 | 内核只带 en-US 界面语言包，`intl.locale.requested` 为非英文时下载会被吞；`engines.py` 已固定 `intl.locale.requested=en-US`（保留 locale 的 Accept-Language/navigator.language）。若曾手动改过 profile，确认没有覆盖该 pref |
| `downloads` 为空 | 下载事件可能延迟数秒：用 `wait_seconds`；再看 `dialog()` 是否被拦、`netlog` 是否发出请求 |
| 弹窗脚本行为异常（confirm 总为 true） | 默认自动 accept；需要取消分支先 `browser_dialog(mode="dismiss")` |
| 需要彻底重装 | 删除 `.venv` 后运行 `install.ps1`（`data\` 与 `config\` 保留） |
| 代理开网页报超时/连不上 | `bk.cmd proxy test <id>` 看 `ok/error/ms`；确认协议（机场 trojan/vless/hy2 需先本地 mihomo/gost 转 `http`/`socks5` 端口）；`proxy list --unhealthy` 查坏节点并 `proxy disable` |
| 代理出口美国但页面时区/语言不符 | 时区由自动 geoip 跟随出口 IP；语言看 profile 的 `locale`（`profile show NAME`，要改 `profile set NAME --locale en-US`，然后 close→reopen） |
| 代理池空 / 想重测免费源 | `bk.cmd proxy pull --source auto --limit 10`（或 `proxyd pull ...`、手动 `tools\proxyd\tools\proxy_refresh.ps1`）；用前 `bk.cmd proxy test --only-unhealthy` |
| 代理池服务异常 | 先 `tools\proxyd\proxyd.cmd doctor` / `status`；浏览器侧 `bk doctor` 的 `proxies` 只反映 proxyd 状态；需要排查端口可停掉 8766 上旧进程后重新执行任意 proxyd 命令（会自动拉起） |
| 直连失败 | 自动回退已全局关闭；请检查本机网络或显式切换到固定代理，不要依赖达拉斯回退（避免账号出口国家跳变） |
---

## v1.16.0 新增：引擎健康度 / 指纹趋势 / 不可逆动作确认

| 命令 / Tool | 说明 |
|---|---|
| `bk engine health [-p P] [--check] [--no-record]` | 评估当前模式/引擎可用性与指纹历史趋势；`--check` 需已打开会话，先跑 `fingerprint` 并记录；返回 `status/health_score/trend/failed_keys/recommendation/suggested_engine/suggested_mode/switch_with/inventory`。MCP `browser_engine action=health`。 |
| `bk engine matrix` | 模式（eco/lite/heavy）× 引擎（chromium/camoufox）本机可用性矩阵；`compatibility.policy=no-hard-pin`，不写死上游版本范围；不自动下载。MCP `browser_engine action=matrix`。 |
| `bk engine history [-p P] [-n N]` | 查看 `data/health/fingerprints.jsonl` 最近 N 条摘要与趋势（`BK_HEALTH_DIR` 覆盖目录；不含 URL/标题/正文/signals）。MCP `browser_engine action=history`。 |
| `bk fp check [-p P] [--no-record]` | 原有指纹自检；v1.16 默认写入本地摘要历史，并在回执附加 `history_recorded` 与精简 `engine_health`；`--no-record` 关闭。MCP `browser_fingerprint(profile, record=false)`。 |
| `bk click\|hold\|drag\|press\|select\|upload\|fill\|type\|eval ... --risk irreversible [--confirm-token TOKEN]` | 显式高风险标记与重试 token；首次命中（显式或启发式）返回 `CONFIRMATION_REQUIRED`（不执行）。MCP 动作工具对应 `risk` / `confirm_token`。 |
| `bk confirm <confirm_id> --yes` / `bk confirm --list` / `bk confirm --clear` | 独立第二次确认，换取一次性 `confirm_token`（默认 TTL 120s，`BK_CONFIRM_TTL`）；缺 `--yes` 返回 `CONFIRM_YES_REQUIRED`；不存在的 id 返回 `CONFIRM_NOT_FOUND`。MCP `browser_confirm action=pending\|approve\|clear`。 |
| `/action` 只读动作 | `engine_health`、`engine_matrix`、`engine_history` 不需要 open；`confirm`（带 `confirm_id` + `yes`）与 `confirm_list` 也不需要 open。 |

完整状态表、确认状态机、限制与中英免责声明见 [`docs/HEALTH_SAFETY.md`](HEALTH_SAFETY.md)。

### 返回体新增字段 / New response fields (v1.16)

- `engine_health`: `profile/mode/engine/engine_available/status(healthy|degraded|unsupported|unknown)/health_score/score/grade/failed/failed_keys/warned_keys/history{latest,previous,avg,delta,trend,samples}/trend/reasons/recommendation/suggested_engine/suggested_mode/switch_with/hint/inventory`
- `engine_health_alert`（仅 `bk open` 在 `degraded`/`unsupported` 时）: `engine_health.brief(...)`
- `CONFIRMATION_REQUIRED`: `ok=false, code="CONFIRMATION_REQUIRED", blocked=true, confirmation_required=true, confirm_id, expires_in, risk{irreversible,risk,action,source,matched,reasons}, next_action{action:"confirm",params:{confirm_id,yes:true}}, hint`
- `CONFIRM_INVALID` / `CONFIRM_YES_REQUIRED` / `CONFIRM_NOT_FOUND`: `ok=false, code=...`
- 确认通过后的动作回执：`confirmed_irreversible: true`

## v1.17.0 新增：本地策略遥测（`bk telemetry` / MCP `browser_telemetry`）

| 命令 / Tool | 说明 |
|---|---|
| `bk telemetry status` | 默认；返回 `enabled/default_enabled/env_override/config/events_file/events_count/events_bytes/storage_dir` 与固定隐私契约 `local_only=true, network=false, upload=false, repo_upload=false`、完整中英免责声明。MCP `browser_telemetry action=status`。 |
| `bk telemetry on` / `bk telemetry off` | 显式开启/关闭本地遥测（写 `data/telemetry/config.json`；`BK_TELEMETRY=1\|0\|on\|off` 优先覆盖）。开启只追加本地白名单事件；关闭保留已有文件。MCP `action=on\|off`。 |
| `bk telemetry report [--days N]` | 默认 14 天（1–3650）；有遥测事件时 `source=telemetry_events`，否则按需只读降维 journal（`journal_fallback`，不写文件）；返回 totals/efficiency/by_action/by_engine/failure_codes/by_host/by_rule/stale_candidates/fingerprint_health/recommendations/insights。MCP `action=report, days?`。 |
| `bk telemetry clear --yes` | 清理本地 `events.jsonl`（缺 `--yes` 返回 `code=CONFIRM_REQUIRED`，不删除）；返回 `events_removed/bytes_removed`。MCP `action=clear, yes=true`。 |

- **事件字段**：`ts/time/kind/action/ok/code/duration_ms/receipt_bytes/step/run(12位摘要)/engine/mode/host(仅主机名)/rule_id/rule_applied/blocked/confirmed_irreversible/challenge/has_next_action`；不存 URL 路径/查询、标题、正文、选择器、输入值、Cookie、凭据、备注、错误原文、profile 名或原始 run_id；`receipt_bytes` 为成本代理非 token 计数。
- **报告阈值**：规则失效候选 = 同 `(host, rule_id)` ≥2 动作、≥2 失败、失败率 ≥30%；高步数建议 = 平均 ≥15 步且 ≥2 runs；指纹建议 = trend `declining` 或最新分 <60；全部建议只读、不自动改配置/不联网。
- **不建议**：无网络导入（单测 AST 断言），无自动上传/仓库同步路径；反渗透/加密保险箱不在范围内。完整说明与免责声明见 [`docs/TELEMETRY.md`](TELEMETRY.md)。

## v1.18.0 新增：批量模式 / 声明式脚本工作流 / 显式 opt-in 本地 Python（`bk batch` / `bk script` / MCP `browser_batch`）

| 命令 / Tool | 说明 |
|---|---|
| `bk batch run <file\|-> [-p P] [--compact\|--full] [--on-error stop\|continue] [--max-seconds S] [--max-steps N] [--dry-run]` | 读取 JSON 步骤（或顶层裸数组）一次执行；`compact` 默认 `true`；`--full` 返回完整回执；`--dry-run` 只返回脱敏计划（不含参数/变量值）。单次 HTTP 等待自动取 `max(240, min(900, max_seconds+60))` 秒。 |
| `bk batch validate <file\|-> [-p P]` | 仅校验规格并输出计划摘要（actions/id/控制计数）；不执行动作、不调用浏览器。 |
| `bk script run <file\|-> [-p P] [--allow-code] [--arg K=V]... [--compact\|--full] [--on-error stop\|continue] [--max-seconds S] [--max-steps N] [--dry-run] [--timeout S]` | `.json`：声明式流程（同 `/batch`，`mode=script` 由 `spec.mode` 推导/校验）；`--arg` 尝试 `json.loads` 后合并进 `vars`。`.py`：必须 `--allow-code`（否则 `CODE_EXECUTION_NOT_ALLOWED`）；独立 Python 子进程，`--timeout` 默认 120s、上限 900s；`--dry-run` 仅 `compile()` 语法检查。 |
| `bk script validate <file\|-> [-p P] [--allow-code]` | `.json`：同 `batch validate`；`.py --allow-code`：仅语法检查，不执行代码。 |
| REST `POST /batch` | 见第 3 节；`handle_batch(payload)` 接受 `spec` 或 `steps` + 顶层选项；`mode` 可由 `spec.mode` 推导。 |
| MCP `browser_batch` | `steps`（必填数组）、`mode`（`batch`/`script`）、`vars`、`name`、`profile`、`compact`、`on_error`、`max_seconds`、`max_steps`、`final_snapshot`（bool 或 `{max_refs,max_text,include_text,include_frames,ax,max_ax_nodes}`）、`dry_run`。**不提供本地 Python 执行**。 |
| `client.api_batch(spec, profile=None, mode="batch", compact=None, on_error=None, max_seconds=None, max_steps=None, dry_run=False, timeout=None)` | 客户端封装；自动按 `batch.http_timeout()` 计算等待超时。 |

- **声明式控制流（仅 `mode=script`）**：`vars`、`${name}` / `${name.path}`（整串单占位符保留原类型；`$${` 转义字面 `${`；变量值内 `${...}` 不递归展开）、`as`（保存裁剪后回执到作用域）、`set`（`{变量名: 值}`，回执只记录 `keys`）、`when`、`if/then/else`、`repeat`（0–50）、`foreach`（数组 ≤50，`var` 迭代变量）；条件支持 truthy、`not`、`== != > >= < <=`、`contains`、`in`/`not in`、`startswith`/`endswith`（无 `eval`）。上限：嵌套 ≤5、控制循环总迭代 ≤1000、静态节点 ≤500、变量 ≤100、`max_steps` 100。
- **确认刹车联动**：步骤禁止 `confirm`/`confirm_list`/`batch`/`batch_run`/`script`/`script_run`；任一步返回 `CONFIRMATION_REQUIRED` 时即使 `on_error=continue` 也停止（`status=confirmation_required`，附 `confirmation{step,action,id?,confirm_id,expires_in,risk,hint}` 与 `next_action`）；须批外 `bk confirm <id> --yes` 后把一次性 `confirm_token` 放进该步骤重试。
- **Python opt-in（仅 CLI）**：`browserkit/script.py` 子进程（`python -W ignore -m browserkit.script --child`）注入 `bk`/`browser`（`Browser`：`open/close/action/batch/goto/snapshot/snap/click/fill/type/press/wait/wait_clear/text/eval/screenshot/shot/tabs/cookies`；默认 `stop_on_error=True` 抛 `ScriptActionError`；`calls`/`last_receipt`）、`args`、`result`、`ScriptActionError`；envelope 字段 `ok, code, mode:"script", language:"python", allow_code:true, sandbox:false, profile, duration_ms, calls, result, result_chars?, result_truncated?, stdout, stderr, timeout_s, note`（失败另有 `error/hint/last_receipt?/traceback?`）；`result` 上限 200,000 字符、stdout/stderr 各保留最后 8,000 字符；`.json` 带 `--allow-code` 返回 `SCRIPT_FLAG_CONFLICT`。**非沙箱**，只运行可信脚本。
- **安全汇总日志**：daemon 外层只记一条 `journal.record_event("batch", action="batch_run"|"script_run", ...)` 与 `telemetry.observe_action(..., {"compact":..., "steps":...})`，绝不写入原始 spec/参数/URL/变量值；`dry_run` 不记；CLI `batch`/`script` 不写 CLI 命令日志，但内部动作仍按既有管线记 journal/遥测。
- 完整字段表、错误码、示例、边界与完整中英免责声明见 [`docs/BATCH.md`](BATCH.md)。


## v1.19.0 新增：Lightpanda 外部可选只读抓取后端（`bk fetch --engine lightpanda` / MCP `browser_fetch`）

| 命令 / Tool | 说明 |
|---|---|
| `bk fetch <url> --engine http|lightpanda [--wait-until load|domcontentloaded|networkidle|done] [--wait-ms N] [--obey-robots]` | 默认 `http` 仍为 Scrapling Fetcher（curl_cffi，纯 HTTP 无 JS）；`lightpanda` 可选调用你本机自行安装的 Lightpanda 执行 JS 后 dump HTML。二进制发现：`BK_LIGHTPANDA_BIN` > PATH > 同级 `lightpanda/`；不联网、不下载、不打包。`--wait-until` 默认 `done`；`--wait-ms` 默认 5000（100–60000）；`--obey-robots` 默认关；`--proxy` 传 `--http-proxy`。 |
| MCP `browser_fetch` | `url`（必填）、`engine`（`http`/`lightpanda`）、`method`、`impersonate`、`proxy`、`timeout`、`headers`、`params`、`data`、`json_body`、`out`、`queries`、`limit`、`show_html`、`max_chars`、`wait_until`、`wait_ms`、`obey_robots`、`profile`；转发到 daemon `action=fetch`。 |
| REST `POST /action` | `{"action":"fetch","url":"...","engine":"lightpanda","wait_until":"networkidle","wait_ms":5000,"obey_robots":true}`；无需 `open`；privacy 引用 `<bk:...>` 照常展开。 |
| batch `fetch` 步骤 | `{"action":"fetch","url":"...","engine":"lightpanda",...}`；compact 回执保留 `renderer/external/license/render/screenshot/js_executed/wait_until/wait_ms/obey_robots/html_len/title/extracts` 等；`engine_matrix` compact 保留 `external_engines`。 |
| `bk engine health` / `matrix` | 新增 `external_engines.lightpanda{available,binary,requires,capabilities,reason}`；`compatibility.note` 说明 Lightpanda 仅外部只读抓取、AGPL-3.0、不参与 `open` 引擎选择。 |

- **回执标记**：成功时 `renderer="lightpanda"`、`engine="lightpanda(external)"`、`license="AGPL-3.0"`、`external=true`、`js_executed=true`、`render=false`、`screenshot=false`、`status=null`、`headers={}`、`cookies=0`、`wait_until`、`wait_ms`、`obey_robots`；`out/title/show_html/max_chars/queries` 复用既有输出与 Scrapling 提取（Scrapling 可用：`html_formatter="scrapling"`；不可用/失败：`html_formatter="basic"` + `warning=SCRAPLING_MISSING|SCRAPLING_EXTRACT_FAILED`，HTML 不丢）。
- **严格边界**：仅 GET 只读；非 GET、`data`/`json_body`、自定义 `headers` 返回 `LIGHTPANDA_UNSUPPORTED`（不静默忽略）；无渲染/布局/截图/坐标点击/hover/滚动/上传/输入/扩展/Userscripts/持久化 profile/Cookie 登录态/验证码/反指纹；**不是沙箱**；不进入 `open` 主会话、插件、扩展、指纹、验证码链路。
- **错误码**：`BAD_ENGINE`、`LIGHTPANDA_MISSING`、`LIGHTPANDA_TIMEOUT`、`LIGHTPANDA_FAILED`、`LIGHTPANDA_EMPTY`、`LIGHTPANDA_BAD_URL`、`LIGHTPANDA_BAD_OPTION`、`LIGHTPANDA_UNSUPPORTED`；daemon 为 Lightpanda 缺失/超时/失败/空输出附 `next_action`（引导 `open`），不支持项引导改用 `--engine http` 或 `open`。
- **AGPL-3.0 边界**：Lightpanda 是第三方独立项目（AGPL-3.0）；browserkit 仓库与绿色包只含 Apache-2.0 的 `browserkit/lightpanda.py`，不含 Lightpanda 二进制/源码，不复制/内嵌/链接其代码，不自动下载/安装；单测使用本地假二进制且完全离线。
- 完整说明、能力矩阵、错误码与**完整中英免责声明**见 [`docs/LIGHTPANDA.md`](LIGHTPANDA.md)。摘要：browserkit 仅以外部进程方式可选调用你本机自行安装的 Lightpanda；只用于你已获授权的只读抓取与文本提取；Lightpanda 执行 JS 并构造 DOM 但没有图形渲染，不支持截图、坐标点击、登录态、扩展或真实浏览器指纹，不是沙箱也不是反检测/反风控工具；请遵守目标站点条款、robots 规则与适用法律，不得用于绕过登录、验证码、访问控制、付费墙、风控或限流，不得用于批量注册、撞库、抢购、刷量、抓取个人隐私或规避版权；其性能数字来自项目自测，是否安装与使用由你自行决定并承担全部责任。


## v1.20.0 新增：发布编排与绿色包冒烟（`scripts/release.py` / `scripts/smoke_bundle.py`）

| 命令 / Tool | 说明 |
|---|---|
| `python scripts/release.py [--dry-run]` | 只读预检（版本一致性/git/目标目录/gh 可用）+ 打印完整执行计划；不执行测试/构建/写入/提交/推送/联网。 |
| `python scripts/release.py [--skip-tests] [--skip-build] [--skip-smoke] [--skip-browser-smoke] [--skip-sync]` | 本地发布流水线：compileall/pytest → build_lite → smoke_bundle（默认含真实浏览器）→ 真身/release/Skill/references/留言板同步；不同步时自动跳过版本核对。 |
| `python scripts/release.py --commit [--message "release: vX"]` | `git add -A` + 提交（默认消息 `release: v<version>`）；无改动自动跳过。 |
| `python scripts/release.py --push --wait-ci [--ci-timeout 900]` | 要求工作区干净且处于配置分支（默认 `main`）；经 `gh` Git Data API 上传变更并带重试；被 GitHub 归一化 message 后自动 `fetch` + 校验 tree + `reset --soft` 对齐 hash；拒绝非快进/强制推送；随后轮询 Actions。 |
| `python scripts/smoke_bundle.py --bundle <zip|dir> [--expect-version V] [--browser] [--keep]` | 安全解压（拒绝绝对路径/盘符/`..` 穿越）；独立 `BK_PORT` 临时 daemon；检查 version/help/fetch_help/batch_validate/`lightpanda_missing`；`--browser` 追加 `profile create → open 本地 file:// HTML → snap → close`；结束清理临时会话/daemon/目录。 |

- **本地配置 `release.local.json`（git 忽略）**：键 `github_repo/branch/gh_cli/truth_dir/release_dir/skill_dir/board/build_site_packages/ci_workflow`；模板 `release.local.example.json`。相对路径按配置文件目录解析；命令行参数优先；路径为逻辑绝对路径（不解析 junction/符号链接）。
- **同步规则**：只复制仓库跟踪 + 未忽略新文件；真身/release 保留 `data/`、`config/`、`.venv/`、根 launcher 等运行时文件，不删除额外文件；Skill 由 `docs/SKILL.md` 渲染（仅 description 行 `docs/→references/`，工具本体行写实际路径），`docs/*.md`（不含 `SKILL.md`）平铺到 `references/`；留言板按第一个 `## ` 标题去重。
- **安全边界**：默认不联网；不读取/保存/打印任何 token（只调用已登录 `gh`）；不自动上传绿色包、不发布市场、不签名、不审批、不生成更新日志；`--browser` 依赖本机 Chrome/Edge 且只验证本地 `file://` 页；不是沙箱，不是绕过工具。
- **CI**：`windows-smoke` job 在 `windows-latest` 构建 `--no-embed` 源码绿色包并执行基础冒烟与单测；真实浏览器冒烟由本地发布脚本执行。
- 完整流程、CI 说明、已知限制与**完整中英免责声明**见 [`docs/RELEASE.md`](RELEASE.md)。测试：`tests/unit/test_release_tooling.py` 10 项离线单测。

## v1.20.1 新增 / 变更：真机指纹对齐与 `bk fp check` 增强

- 无头 Chromium 自动对齐本机主屏逻辑尺寸/DPR、真实桌面窗口大小、原生 UA-CH 与主世界/Worker/iframe 一致（`browserkit/hostinfo.py` + `engines.py`）；可用 `BK_HOST_SCREEN=1707x1067@1.5` 手动指定宿主屏幕基线。
- `bk fp check -p P`（MCP `browser_fingerprint`）新增检查项：`host_screen`、`client_hints_high`、`worker_consistency`、`iframe_consistency`、`window_metrics`；`signals` 增加 `uaHigh/window/worker/iframe`，回执增加 `host_screen`。仅本地检查，不联网、不上传；完整边界与中英免责声明见 `docs/MODES.md`。

## v1.21 新增 / 变更：指纹协议探针与 `bk fp audit`

- `bk fp check` 新增：`cdp_runtime_leak`、`automation_globals`、`webdriver_native`、`webrtc_leak`、`proxy_timezone`。
- `bk fp audit [-p P] [--online] [--only ...] [--timeout N]`；默认不联网，显式 `--online` 才访问公开测试页并仅输出脱敏摘要。
- MCP `browser_fingerprint` 增加 `action=audit` / `online` / `only` / `timeout`；batch 新增 `fingerprint_audit`。
- 完整中英免责声明见 `docs/MODES.md` 第 10 节。


## v1.22 新增：提示词注入防护（`bk guard`）

- `bk guard status|scan|mode off|warn|strict [-p P]|reset [-p P] --yes`；MCP `browser_guard`（`scope=profile|global`）；batch `prompt_guard_status/prompt_guard_scan`。v1.27.1 起 `mode -p P` 写 profile 覆盖（不传 `-p` 写全局）；`reset -p P --yes` 后立即静默复评当前页，回执带 `reassessed:true` 与 `guard:{url,risk,tainted,findings}`，仍命中会重新 taint 并附 warning；价格/计费文案误报排除见 `docs/MODES.md` 第 17 节。
- `snapshot/text` 的不可信正文用随机 nonce 边界包裹；`prompt_guard` 字段返回 `mode/risk/tainted/hidden_count/findings`。
- `warn`（默认）/ `strict` 下敏感动作复用确认刹车；`bk guard reset -p P --yes` 清除会话 taint 并静默复评当前页（v1.27.1）。
- 完整中英免责声明见 `docs/MODES.md` 第 11 节：本地确定性缓解，不是模型判官/沙箱，不保证 100%，不提供绕过能力。

## v1.23 新增：上下文效率与结果句柄（`bk context` / `bk result`）

- `bk context status`、`bk context mode delta|full|off`（`BK_CONTEXT_MODE` 可覆盖 runtime；默认 `delta`）。
- `bk snap -p P --text-offset N`；`bk text -p P --offset N --max-chars K [--no-save]`。
- `bk result get <result_id> [--offset N] [--max-chars K]`、`bk result list [-n N]`；MCP/batch 对应 `result_get/result_list`。
- `bk guard scan -p P [--max-text N]` 默认跟随运行模式上限；回执 `prompt_guard` 为紧凑字段。
- MCP `BK_MCP_TOOLS=core` 启动时固定 15 个核心工具（默认 full 63 个）。
- 完整中英免责声明见 `docs/CONTEXT.md`：只优化本机回执/分页/句柄/扫描上限，不控制也不保证模型 prompt cache 命中，不联网、不上传，结果文件可能含页面正文，仅用于合法授权的自动化与 QA。

## v1.24 新增 / 变更：跨平台隐私库、数据清理、确定性 E2E 与质量修复

- `bk privacy status`：返回 `enc`（`dpapi` / `scrypt-hmac`）、`key_source`、`security_warning`、`lock_reason`；非 Windows 或设置 `BK_VAULT_PASSPHRASE` 时使用纯标准库 `scrypt-hmac`（PBKDF2 回退、Encrypt-then-MAC），不降级写明文；密钥文件可用 `BK_VAULT_KEY_FILE` 指定（默认 `data/privacy_vault.key`）；锁定/口令错/密钥缺失返回 `VAULT_LOCKED`；旧明文库下次写入自动迁移。
- `bk data status`：只读统计本地数据；`bk data clean [--what results,journal,logs,screenshots,downloads,exports] [--older-than N] [--yes] [--dry-run]` 默认预演，`--yes` 才删除，永不触碰隐私库/密钥/profiles/config/plugins。
- `bk doctor`：`camoufox_browser_installed` 复用 `engine_health` 候选路径，`fpgen_model_ok` 同时识别 `values.dat` 与 `values.dat.zst`。
- 参数校验：缺 `target` 返回 `TARGET_REQUIRED`，`goto` 缺 `url` 返回 `URL_REQUIRED`，`retryable=false`、`next_action=observe`；未知/脱离 ref 立即返回 `STALE_HANDLE`。
- `bk fp check`：新增 `failed_checks` / `warned_checks`（`key/level/expected/actual/hint/detail`）。
- 测试：`tests/unit/test_vault_crypto_data.py` 5 项、`tests/unit/test_v124_quality.py` 7 项；全量 189 passed；本地 fixture `tests/smoke_test.py` 87/87、`tests/agent_protocol_regression.py` 55/55。
- 完整中英免责声明见 `docs/MODES.md` 第 13 节；插件可选依赖边界见 `docs/PLUGINS.md` 第 10 节。

## v1.24.1 补丁：open 自动建 profile、CLI JSON 参数错误与回归脚本兼容

- `POST /open` / `bk open`：profile 不存在时按传入 `engine`/`headless` 自动创建，成功回执附 `profile_created: true`；名称非法返回 `INVALID_PROFILE`（`retryable=false`）。
- `bk` 参数解析错误：统一输出 JSON `{"ok":false,"code":"INVALID_ARGS","error":"...","retryable":false,"next_action":{"action":"observe"}}` 并以退出码 2 结束；不再输出 argparse 文本 usage。
- 失败指引：`STALE_HANDLE` / `STALE_SNAPSHOT` / `SNAPSHOT_REQUIRED` 改为 `retryable=false`；旧接口 ref 语法是 `e1` 或 `ref=...`（`r999999` 非 ref 语法）。
- `tests/agent_protocol_regression.py`：测试期间临时开启信任并恢复 `runtime.json`（兼容 cookies/`confirm_token` 默认打码），干净环境 55/55。

## v1.25 新增 / 变更：第四轮实测 P0/P1 修复

- **代理语义**：`profile.proxy=null` 严格直连（不再自动走代理池）；`auto`/`pool` 显式走代理池健康节点；旧配置 `proxy_semantics<2` 一次性把 null 迁为 `auto` 保留既有出口绑定；新建 profile 默认 null 直连。`bk proxy pull` 新节点默认 `disabled`，`--enable`（MCP `proxy_pull{enable:true}`）才启用；proxyd 仅 `enabled && healthy is True` 可选，验活走 HTTPS 出口 IP + example.com 双目标。`open` 对选定代理做 2.5s TCP 预检，失败返回 `PROXY_UNREACHABLE`（`retryable=false`，hint 指向 `bk proxy test`/`--proxy direct`）。
- **eval 隐私**：`privacy.apply_action_result(..., eval_context=...)` 按结果值/Cookie 名值对脱敏（保留 `name=***` 结构），`document['coo'+'kie']` 等混淆表达式不再漏明文；`localStorage.length`、`document.cookie.slice(0,3)` 等普通结果不再整段误伤。
- **daemon 版本协商**：`GET /health` 返回 `version` + `root`；客户端发现 `service/version/root` 不一致会优雅停止旧 daemon（超时按 pid 终止进程树）并启动当前版本；默认 `idle_ttl_s=1800`；忽略客户端提前断开（WinError 10054）traceback。
- **URL 白名单**：`bk open/goto ... [--allow-local-file]`（MCP `browser_open/browser_goto allow_local_file`）；默认只允许 `http/https/about:blank`；`file://` 默认 `URL_SCHEME_NOT_ALLOWED`（`retryable=false`），显式允许时仅具体本地文件，目录返回 `LOCAL_DIRECTORY_NOT_ALLOWED`；`javascript:`/`data:`/`chrome:` 等直接拒绝。
- **ref/profile/契约**：snapshot ref 全局递增；导航/重载/切页清空 ref 映射；旧 ref 与 `r\d+`（如 `r999999`）立即 `STALE_HANDLE`（`retryable=false`）。空 profile 返回 `INVALID_PROFILE`（不回退 default）；拒绝 `CON/PRN/AUX/NUL/COM1-9/LPT1-9` 等保留名；`profile create/set` 异常结构化；`TARGET_REQUIRED/URL_REQUIRED` 补齐全部失败字段；`profiles.json` 默认字段深拷贝；`profile_created/profile_created_note` 仅在自动建 profile 时返回。
- **测试**：全量单测 207 passed；`smoke_test.py` 双引擎 88/0；`agent_protocol_regression.py` 55/55；真机复核见 `docs/MODES.md` §14。
- 完整中英免责声明见 `docs/MODES.md` 第 14 节。

## v1.26 新增 / 变更：Agent 输出契约与失败诊断

### 输出整形与 next_action.command
- 全局 CLI 选项（可放在任意命令位置）：`--brief`、`--fields a,b,page_state.url`、`--est-tokens`。`--brief` 丢弃 `mode_name/mode_features/session_clock/media_sniff/auto_delta/auto_meta/fallback/fallback_active/trust/ax/warnings`，`text` 截 600 字符（`text_truncated/text_original_chars`），`refs` 留 20（`refs_truncated/refs_count`）；`--fields` 支持点路径、始终保留 `ok`，失败时自动补 `code/error/hint/next_action/retryable/diagnostics`；`--est-tokens` 增 `_meta: {view, est_tokens, raw_est_tokens[, fields]}`。两者同传时 `--fields` 优先。
- 响应整形模块 `browserkit/output.py`；CLI 在 `main()` 前预扫描这三个选项（`--full` 等命令自有选项不受影响），`out()` 统一 `attach_next_command` 后再整形。
- `next_action.command` 由 `browserkit/agent/contract.py:command_for_next_action` 生成，覆盖 open（含 `--ephemeral`）、observe/snapshot、close/wait_then_close、ack、logs、profile_list/profile_create、inject、adapt、fetch、confirm、health、doctor、trust、wait_clear、wait_and_observe、scroll_and_observe、watch/text、shell；`provide_file`/`human_or_confirm`/未知 action 无 command。daemon `_decorate`、`handle_v1`、异常兜底与 `Handler._send` 都会补齐/保留。
- 失败回执新增 `failure_class` 与 `env_related`（`browserkit/diagnostics.py:classify_failure`）。

### 失败诊断包
- 浏览器动作失败（异常或 `ok:false`）且会话存活时，daemon 调用 `diagnostics.capture(s, action, params, error, code)`，把结果放入回执 `diagnostics`：
  `class`、`env_related`、`action`、`target`（若有）、`saved_at`、`page:{url,title,ready_state}`、`screenshots:{viewport, element?}`、`element?:{outer_html,text,box,matches}`、`candidates: Top3`、`note`。
- 截图与 HTML 摘要保存在本机 `data/diagnostics/<profile>/`（不自动上传、不加密）；候选由 `_CANDIDATE_JS` 按 CSS/ref/text 启发式筛选，优先 `[data-bk-ref]`/CSS 匹配，找不到时回退文本匹配/可操作元素。失败发生在浏览器创建前（如 URL 校验）或会话已退出时只返回分类字段，不采图。
- 相关模块：`browserkit/diagnostics.py`（`classify_failure/capture/write_report`）。

### 临时 profile 与清理
- `bk open --ephemeral [name]` 或 MCP `browser_open{ephemeral:true, profile?}`；不传名称自动生成 `eph_<6位hex>`；显式已有持久 profile 返回 `EPHEMERAL_PROFILE_EXISTS`（next_action 为 `bk open --ephemeral`）；URL 校验失败不创建临时 profile；open/snapshot 失败会立即清理刚创建的临时 profile。
- 登记在 `data/ephemeral_profiles.json`；关闭/空闲回收/daemon 启动时调用 `ephemeral.cleanup_profile/cleanup_registered` 删除配置与 `data/profiles/<name>`、`data/downloads/<name>`；回执带 `ephemeral/ephemeral_purged/purged`。
- `bk doctor --clean [--orphan] [--yes]`：默认 `dry_run=true` 只列出残留；`--yes` 真删；`--orphan` 同时列出/清理 `data/profiles` 下不在 `profiles.json` 且不在活跃 sessions 的目录。CLI 会尝试从 daemon `/health` 取活跃 sessions 作为保护。
- 模块：`browserkit/ephemeral.py`；client `api_open(..., ephemeral=False)` 在 `ephemeral=True` 且未传 profile 时省略 profile 字段。

### 机器能力目录
- `bk spec --json [--command <名>]`（默认即 JSON）；输出 `schema_version: browserkit-spec/v1`、`version`、`agent_protocol`、`commands`（反射 argparse：command/aliases/summary/args/subcommands）、`command_groups`、`output_contract`、`next_action_contract`、`diagnostics_contract`、`ephemeral_profile_contract`、`errors`（KNOWN_ERROR_CODES + hint/retryable/next_action.command/failure_class）、`mcp_tools/mcp_tool_count`。模块：`browserkit/spec.py`。
- 测试：全量单测 216 passed（新增 `test_v126_quality.py` 9 项）；隔离 daemon 冒烟 88/0；协议回归 55/55；真机复核见 `docs/MODES.md` §15。
- 完整中英免责声明见 `docs/MODES.md` 第 15 节。

## v1.27 新增 / 变更：本机 API 硬化、路径边界与构建供应链

### daemon 本机 API
- token 文件 `data/daemon.token`（`secrets.token_urlsafe(32)`，启动 bind 成功后原子写入，尽力 0600；`BK_TOKEN_FILE` 未新增，路径来自 `paths.DATA_DIR`）。客户端 `client._http` 每次请求动态读取并附 `X-BK-Token`；`tests/agent_protocol_regression.py` 支持 `--token-file`（默认 `<repo>/data/daemon.token`）。
- 所有 POST（含 `/shutdown`）先校验 Host/Origin 再校验 token：Host 仅允许回环地址且端口一致（否则 403 `FORBIDDEN_HOST`）；Origin 仅允许同端口 `http://127.0.0.1|localhost|[::1]`（否则 403 `FORBIDDEN_ORIGIN`）；token 错误/缺失 401 `UNAUTHORIZED`。`GET /health` 无 token 返回 `ok/service/version/root/pid/uptime/idle_ttl`（不含 `sessions`），带 token 才附 `sessions`；`GET /sessions` 必须带 token。
- POST 请求体上限 `MAX_BODY_BYTES = 8 MiB` → 413 `PAYLOAD_TOO_LARGE` 并关闭连接；坏 JSON/非对象/负 Content-Length → 400 `BAD_REQUEST`；响应头加 `Cache-Control: no-store`、`X-Content-Type-Options: nosniff`；`server_version = browserkit/1.2`。未捕获异常返回结构化错误，`trace` 默认不回执（仅 `BK_DEBUG=1` 时附 `trace`/写 journal），traceback 仍写日志/stderr。
- `daemon._probe_health`/`_same_root` 比对 `version` 与 `root`；同版本同目录才跳过重复启动，端口被旧版本/异目录 daemon 占用时拒绝启动并打印处理提示。`_warn_swallow` 记录空闲回收/关闭/journal 等吞掉的异常。

### 生态路径边界
- `ecosystem/common.py`：`fetch_bytes(source, ..., allow_local=True, allowed_root=None)`；`allow_local=False` 拒绝本地路径与 `file://`，`allowed_root` 用 `normcase(realpath)` + `commonpath` 校验；`fetch_json` 透传。`resolve_relative(source, rel, allow_local=True, allowed_root=None)` 拒绝反斜杠、开头 `/`、盘符/URL scheme、`..`；远程 feed 解析后必须同源，本地 feed 解析后必须在 feed 目录内。
- `ecosystem/sites.py`：`_validate_index` 同步限制 pack.path；`_fetch_pack`/`_sync_one_feed` 远程 feed 传 `allow_local=False`；`pack_import` 对本地/远程源选择 `allow_local`。

### 下载边界与有界扫描
- `browserkit/downloader.py`：`MAX_SCAN_FILES = 5000`、`MAX_ARTIFACT_FILES = 500`；`_snapshot_dir`/`collect_artifacts` 改用有界 `os.walk`（替换整目录 `rglob`）；`run(..., allow_outside=False)` 检测 `--out` 是否位于 `paths.DOWNLOADS_DIR` 内，越界返回 `OUTSIDE_DOWNLOADS_DIR`（hint 建议留默认目录或加 `--allow-outside`）；`sniff_download` 透传 `allow_outside`。
- CLI `bk download` 新增 `--allow-outside`；MCP `browser_download` 对应参数 `allow_outside`（以 spec/工具 schema 为准）。

### 构建供应链
- `scripts/build_lite.py`：`EMBED_PY_SHA256 = "615861fb801e8b04c847598db4e1e46e4b046295017caa37cb5486dde72b5865"`（`python-3.12.9-embed-amd64.zip`）；`_download_embed` 校验缓存与新下载临时文件，不匹配抛 `SystemExit` 并清理临时文件；`_safe_extract_zip` 拒绝绝对路径、盘符、`..`、反斜杠逃逸、符号链接及越出目标目录的成员。
- 测试：全量单测 226 passed（`tests/unit/test_v127_security.py` 10 项）；隔离 daemon 冒烟 88/0；协议回归 55/55；完整中英免责声明见 `docs/MODES.md` 第 16 节。

## v1.27.1 新增 / 变更：真实使用反馈修复

### guard
- `bk guard mode off|warn|strict [-p P]`：不传 `-p` 写全局 `config/runtime.json`，传 `-p` 写该 profile 覆盖（`data/profiles.json` 的 `prompt_guard`）；MCP `browser_guard{action:"mode", mode, profile?, scope?}`。
- `bk guard reset -p P --yes` / MCP `browser_guard{action:"reset", profile}`：清除 taint 后立即 `inspect_page(force=True)` 复评当前页，回执含 `reassessed:true` 与 `guard:{url,risk,tainted,findings}`；仍命中会重新 taint（附 warning/hint）。
- `secret_exfil` 排除“输入/输出 token 计费”“每百万 token 价格”“限时免费体验”“token 套餐 9.9 元”等定价/促销上下文；仅在无外泄 URL、无强外泄目的地、无 cookie/密码/密钥等其他敏感词时跳过，真实外泄仍 high。新增 `browserkit/prompt_guard.py` 的 `_PRICING_CONTEXT_RE/_OTHER_SENSITIVE_RE/_STRONG_EXFIL_RE/_is_secret_exfil_false_positive` 与 `reset_and_reassess`；`config.DEFAULT_PROFILE` 增加 `prompt_guard: null`。

### goto / SPA / 字段别名
- `goto` 新增 `--hydration-wait SEC`（默认 3.5；MCP `browser_goto{hydration_wait}`，daemon `goto` payload `hydration_wait`）；仅 http(s)，首屏 `document.body.innerText` 非空立即返回 `hydrated:true, hydration_waited_ms:0`，空则短间隔轮询至上限，超时 `hydrated:false` + warning。
- `goto` / `back` / `forward` / `reload` / history 返回识别错误页：`about:neterror`、`about:blocked`、`chrome-error://`、`edge-error://`、标题 `Problem loading page`/`Origin is unreachable`/`This site can't be reached`/`Server not found`/`Unable to connect`/`Secure Connection Failed`/`The connection has timed out`/中文“无法访问此网站/连接超时/页面加载失败”等、错误码 `ERR_*`/`NS_ERROR_*`/`PR_*` → `ok:false, code:"PAGE_LOAD_ERROR", error, retryable:true, page_error:{type,url,title,error_code,reason}, hint, warning`，`goto` 错误页跳过站点规则。
- `Session.text` 返回 `offset/total_chars/next_offset` 及别名 `text_offset/text_total/next_text_offset`（空正文也输出 0；`next_offset` 仅 `has_more` 时存在）；`Session.snapshot(include_text=True)` 返回 `text_total/next_text_offset` 及别名 `total_chars/next_offset`；batch compact 白名单同步增加 `page_error/hydrated/hydration_waited_ms/text_offset/text_total/next_text_offset/total_chars/next_offset`。

### `bk crawl`
- `bk crawl URL... [--urls-file FILE] [-p P] [--max-chars 4000] [--hydration-wait 3.5] [--out-dir DIR] [--no-text] [--no-save] [--compact|--full] [--on-error continue|stop] [--max-seconds 600] [--dry-run]`；生成 `mode=script` 的 `foreach` 流程（最多 50 URL），单个 CLI 进程调用一次 daemon `/batch`；`goto` 步骤 `as:"nav"`，`text` 步骤仅 `${nav.ok}` 时执行；汇总 `sites[]`（url/ok/code/title/hydrated/hydration_waited_ms/page_error/text_ok/total_chars/result_id/text 或 text_file），`--out-dir` 写 `<序号>_<host>.txt`；不绕过 guard/确认/隐私脱敏。
- 测试：相关单测 33 passed；全量 `tests/unit` 237 passed（安装可选 puremagic 后无失败）；完整中英免责声明见 `docs/MODES.md` 第 17 节。
