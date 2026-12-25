# browserkit — Runtime Context, Observability & Integrations / 运行时上下文、可观测性与工具集成

> Session clock · staged injection · change guard · accessibility tree · adaptive relocation · structured extraction · operation journal · unified downloader · media sniffing

v1.7.0 把「AI 对会话的体感」和「页面改版后的韧性」做成了默认能力；v1.7.1 把 Scrapling 的原生能力补齐并加上评分门控；
v1.7.2 增加**全量操作日志本地存储**（每条动作/回执落盘 JSONL + 复盘查询/统计/Markdown 导出）；
v1.8.0 把 agent gjb 的**下载工具**（yt-dlp/BBDown/lux/gallery-dl/xhs-downloader/N_m3u8DL-RE/streamlink/DouyinLiveRecorder/aria2）统一包装进 `bk download`：
所有信息都塞进**每条回执**，所有约束都写进**返回体 + next_action**。

---

## 1. 一键集成方式（已经内置，无需额外配置）

| 能力 | 入口 | 返回字段 / 错误码 |
|---|---|---|
| 会话时钟（体感） | 任意命令自动带；页面 `window.__bkClock` | `session_clock` |
| 环境变更提醒 | 任意命令自动对比 | `changes[]` |
| 变更自动刹车（防错误请求） | 自动（critical 变更时） | `HALTED_ENV_CHANGED`、`paused{}`、`next_action:{action:"ack"}` |
| 解除刹车 | `bk ack -p P` | `acknowledged/true`、`was_paused` |
| 暂存注入（下一动作原子应用） | `bk inject stage/list/drop/clear -p P` | `staged{}` / `applied{}` / `STAGED_EXPIRED` |
| 无障碍树 | `bk ax -p P [--max-nodes N]`、`bk snap --ax` | `source:"cdp"\|"dom"`、`nodes[{role,name,depth,level?,ref?}]` |
| Scrapling 自适应定位 | `bk adapt save/relocate/list/forget`、click/fill/type/hover 自动重定位 | `adaptive{}`、`score/margin/top_scores`、`ADAPTIVE_LOW_CONFIDENCE`、`ADAPTIVE_NO_MATCH`、`PROVIDER_MISSING` |
| Scrapling 结构化提取（当前页） | `bk extract -p P --css/--xpath/--text/--regex/--similar` | `kind/hits/items[{tag,text,attrs,css,xpath}]`、`MISSING_QUERY` |
| Scrapling Fetcher（HTTP 请求特征兼容抓取，无需浏览器） | `bk fetch URL [--method/--impersonate/--proxy/--header/--param/--data/--json/--out/--extract-*/--show-html]` | `status/url/title/headers(脱敏)/out/extracts`、`engine:"scrapling-fetcher(curl_cffi)"`、`MISSING_URL` |
| 全量操作日志（本地 JSONL 落盘） | 自动（每条命令/动作/回执） | `run_id`（open/动作回执里）、`data/logs/journal/YYYY-MM-DD.jsonl`、`data/logs/cli/YYYY-MM-DD.jsonl` |
| 日志查询 / 统计 / 复盘导出 | `bk logs [tail] / stats / export / note / path / clear` | `items[]`、`insights[]`、导出 md/jsonl/json、`MISSING_TEXT`/`MISSING_ARG`/`BAD_TIME` |
| 下载工具（视频/图库/小红书/流/直播/直链磁力） | `bk download [mode] <url>`（别名 `bk dl`）；`caps` / `doctor` / `--dry-run` | `capability/engine/backend/artifacts[{path,bytes,kind,sha256}]/cookies_from/proxy_mode`、`ALL_FAILED`、`PROFILE_NOT_OPEN`、`TBX_NOT_FOUND` |

模块位置：`browserkit/runtime.py`（时钟/变更/刹车/暂存注入）、`browserkit/axtree.py`（无障碍树）、
`browserkit/adaptive.py` + `adaptive_helper.py`（Scrapling 子进程桥：save/relocate/extract/fetch/db_list/db_forget）、
`browserkit/journal.py`（v1.7.2 全量日志：脱敏/落盘/统计/导出）、
`browserkit/downloader.py`（v1.8.0 下载工具包装：能力路由/tbx 桥/本地引擎直调/浏览器 cookies 复用/代理池选路/产物校验）、
`daemon.py`（统一回合入口 `_prepare_action` 与回执装饰；`_handle_adapt/_handle_extract/_handle_fetch`；所有入口包一层 journal 记录）。

### 1.1 回合生命周期（daemon 的 `_prepare_action`）

```
收到动作请求
  ├─ rt.tick()              → 推进 turn、计算 since_last_turn_ms / page_age_ms / idle_ms
  ├─ rt.check_env()         → 对比环境配置；critical 变更 → 置 paused + sticky + pending
  ├─ paused?                → 非 ack/close/inject/info：直接返回 HALTED_ENV_CHANGED（不执行、不发请求）
  ├─ rt.staged?             → apply_staged()：仅随交互动作（goto/click/fill/type/...）原子应用，一次性
  ├─ runtime.inject_clock() → 把 session_clock 冻结写进 window.__bkClock（不篡改 Date.now）
  ├─ _dispatch(action)      → 真正的页面动作
  └─ note_action / note_nav → 写回 session_clock；整页动作后再写一次 __bkClock
```

> staged 注入只随会「发请求/改状态」的交互动作应用；`snapshot/ax/extract/adapt/fetch` 等只读动作不会消耗暂存注入。

### 1.2 环境配置与刹车（只拦「中途变了」的环境）

- 采集来源：`session.engine_kind/headless/proxy/fallback_active` + `config.get_profile(profile)`（每次现读磁盘，profile set 立即反映）。
- critical（触发暂停）：`engine / headless / humanize / locale / timezone / proxy / proxy_url_hash / fallback_active`。
- info：`nav.domain_changed`（同会话跳到别的域名，提示登录态/cookie 域可能不同）。
- 输出永远脱敏：代理 URL 只出 id 或哈希前 6 位。
- `ack`：清 paused、刷基线，**被拦的动作不会自动补发**；要恢复原身份：改回 profile 配置 → `close` → `open`。
- `/v1/act|observe|candidates` 同样受刹车保护，返回 `status:"blocked", code:"HALTED_ENV_CHANGED"`。

### 1.3 暂存注入（AI 审 → 下一动作原子生效）

```powershell
# 密钥不进命令行明文：值写 env:变量名
$env:MY_SID = "..."
bk.cmd inject stage -p acc1 --cookie sid=env:MY_SID --storage theme=dark --init-script "window.__x=1"
# 回执里 staged 只显示 <from env> / ***；可 list / drop --index 0 / clear
bk.cmd click -p acc1 e3        # 动作前原子应用 → 回执带 applied{id,ok,applied[]}
```

- TTL 120s，过期返回 `applied:{ok:false, code:"STAGED_EXPIRED"}`（不阻断动作），需重新 stage。
- 一次性：应用后即清空，避免「不知道写过什么」的隐式状态。
- init_script 同时 `ctx.add_init_script`（后续导航也生效）并立即在页面执行一次。
- 支持 op：`cookie`（url 或 domain+path）、`storage`（localStorage）、`init_script`。上限 20 条。

### 1.4 页面侧 `window.__bkClock`

只读冻结对象：`{turn, now, last_action_at, since_last_action_ms, page_age_ms, nav_count}`。
用途：给页面内脚本/前端安全校验的节奏线索（例如你写 init_script 时按 `window.__bkClock.page_age_ms` 决定行为），
**不伪造 `Date.now` / `performance.now`**；`profile.clock_inject=false` 可关。

---

## 2. 怎么最大化利用

1. **把 `session_clock` 当节奏依据**：`since_last_turn_ms` 很大（比如 >60s）说明账号闲置了一阵，先 `scroll`/`hover` 再提交；`page_age_ms` 很小就点击容易被识别为脚本，可加一个短暂停留；`idle_ms` 大说明离开页面很久，先 `snap` 再行动（ref 很可能过期）。
2. **`changes` 一出现就停手**：看到 critical 的 `paused` 不要「再试一次」，先判断要 `ack`（接受新环境）还是 `close`（回原身份）。同一账号跨出口或切换环境配置是触发站点安全校验的最高风险点，刹车就是把「错误请求」挡在发出去之前。
3. **登录/令牌更新用 staged 注入，不直接 `eval localStorage.setItem`**：staged 有回执、有 TTL、有密钥脱敏、有一次性语义，还能被 AI 在 `staged` 里先审（drop 掉不需要的 op）。
4. **`ax` 当「页面地图」用**：`snap` 找可操作 ref，`ax` 看语义结构（landmark/heading/form/button）；让 AI 先读 `ax` 决定走哪条路，再 `snap` 拿 ref，可显著省 token。
5. **改版韧性**：对关键按钮/输入框跑一次 `adapt save`（支持 `css=` 与 `xpath=`；把元素特征落库）；站点改版后旧选择器 0 命中会自动重定位，**只有高置信度（候选唯一 + score≥45% + 领先第二名≥10 分，可用 profile 的 `adaptive_min_score/adaptive_min_margin` 调）才会自动执行**；否则返回 `ADAPTIVE_LOW_CONFIDENCE` 拦截（不点击、不发请求、**不刷新特征库**），附 `candidate_list` 让你先 `snap` 核对。高置信度执行后自动刷新特征库（`refreshed:true`）。
6. **自动学习**：profile 设 `adaptive_autosave=true` 后，每次成功命中的 `#id` / `[data-testid=..]` / `[name=..]` 选择器首次会顺手存档（每个 URL+选择器只存一次），后续改版即自动重定位。
7. **先提取后开浏览器**：公开/静态页用 `bk fetch`（curl_cffi 请求特征兼容（impersonation）HTTP，无 JS），`--extract-css/--xpath/--text/--regex` 一步抓取+结构化；要登录态/JS 渲染/验证码再 `bk open + goto`，用 `bk extract -p P ...` 对当前页提取（支持 `--similar` 相似元素）。
8. **组合拳**：`bk inject stage ... && bk click e3`（注入+动作原子完成）→ 看回执 `applied` 与 `adaptive` 字段同时出现即表示「按特征找到的新元素，且带着新状态完成了动作」。
9. **任务收尾先复盘**：完成后跑 `bk logs stats --since 2h` 看 insights 与最慢动作，再 `bk logs export --format md --run <run_id>` 读时间线；把踩坑点（哪个选择器超时、哪次低置信被拦、哪次环境刹车）落回 `adapt save` / profile / SKILL，下一轮直接复用；过程中用 `bk logs note -p P "..."` 标注步骤意图，复盘时能看懂当时为什么这么做。

---

## 3. 无障碍树怎么搞（实现细节）

- **Chromium**：`ctx.new_cdp_session(page)` → `Accessibility.enable` → `Accessibility.getFullAXTree({depth:-1})` → 按 `childIds` 递归展平（带真实 `depth`），过滤 `none/generic/InlineTextBox/StaticText/LabelText/LineBreak/ListMarker` 噪声节点；输出 `role/name/depth`，heading 附 `level`，modal/disabled 也保留。
- **Camoufox / CDP 失败回退**：页面内 `AX_JS` 遍历可见元素，映射 ARIA `role` 或隐式语义（banner/navigation/main/contentinfo/complementary/heading(level)/img/list/listitem/table/link/button/textbox/checkbox/radio/combobox/searchbox/file/dialog），名字取 `aria-label / aria-labelledby / labels / alt / placeholder / title / name / innerText`；带 `data-bk-ref` 的元素附 `ref`。
- 输出统一 `{ok, source:"cdp"|"dom", generator, count, nodes, hint}`；`bk snap --ax` 把前 80 个节点附在快照 `ax` 字段里，一次调用同时拿 refs + 语义树。
- **边界**：CDP 树不保证有 ref；要点击请用 `snap` 的 ref。AX 树是「语义骨架」，不包含坐标；需要坐标/可见性判断用 snapshot 的 bbox 或截图。

---

## 4. Scrapling 集成（自适应 + 原生解析/抓取）

- **零侵入依赖**：Scrapling 0.5.4 单独装在 `tools/scrapling/.venv`，browserkit venv 不装它；运行时通过 `adaptive.py` 子进程 stdin/stdout JSON 调用（与验证码 provider 同一模式）。发现顺序：`BK_SCRAPLING_PY` → 同级 `tools/scrapling/.venv/{Scripts/python.exe|bin/python}`。数据库 `data/adaptive.db`。
  - 已装 `scrapling[fetchers]==0.5.4`（含 curl_cffi、playwright/patchright、browserforge 等），未下载额外浏览器二进制；Fetcher 不需要。
- **保存**：`Selector(html, url=url, adaptive=True, storage_args={"storage_file": db}).css(selector, identifier=id, auto_save=True)`；XPath 用 `xpath=` 前缀，`page.xpath(..., adaptive=True)`。
- **重定位**：`page.css/xpath(selector, identifier=id, adaptive=True, auto_save=False, percentage=30)`；`auto_save` 固定 False，helper 先解析 Scrapling DEBUG 日志得出 `score`（最高相似度%）与 `margin`（领先第二名分），**只有高置信度且调用方要求刷新时才 `page.save(element, id)`**，避免低置信拦截却污染特征库。结果用 `generate_css_selector` / `generate_full_xpath_selector` 转成浏览器可用路径。
- **评分门控**：`confidence = high` 条件：`candidates == 1` 且 `score ≥ adaptive_min_score(默认45)` 且 `margin ≥ adaptive_min_margin(默认10)`；`score` 拿不到时退回 `candidates == 1`。`low` → 动作不执行，返回 `ADAPTIVE_LOW_CONFIDENCE`（`blocked:true`、`candidate_list`、`thresholds`、`next_action:snapshot`）。
- **自动触发**：`click/fill/type/hover` 的 target 不是 ref 且 `locator.count()==0` 时自动 relocate；高置信才执行并回执 `adaptive{relocated:true,score,margin,refreshed:true,...}`；低置信直接拦截。
- **库管理**：`bk adapt list -p P [--limit N]` 列出 `data/adaptive.db` 里的 `{domain, identifier, tag, text}`；`bk adapt forget -p P [selector] [--domain D] [--all]` 删除。注意：**localhost/IP 站点没有 eTLD，Scrapling 会把 domain 记为 `"default"`**，删这类站点用 `--domain default` 或 `--all`（`forget` 删 0 条时回执 hint 会提示）。
- **结构化提取 `bk extract`**（对当前页）：
  - `--css SEL` / `--xpath XP`：返回命中元素的 `tag/text/attrs/css/xpath`；
  - `--text "关键词"`（Scrapling `find_by_text`）、`--regex "正则"`（`find_by_regex`）；
  - `--similar SEL [--threshold 0.3] [--match-text]`：在当前页找与 `SEL` 相似的元素（`find_similar`），适合改版后批量找同类卡片；
  - `--limit N`、`--include-html`；`MISSING_QUERY` 当没给查询条件。
- **HTTP 请求特征兼容抓取 `bk fetch URL`**（不需要 open 会话，不启动浏览器、无 JS）：
  - 走 Scrapling `Fetcher.get/post/put/delete`（curl_cffi 请求特征兼容（impersonation），`--impersonate chrome` 默认）；
  - 参数：`--method`、`--proxy`、`--timeout`、`--header K:V`（可多次）、`--param K=V`（可多次）、`--data`、`--json`、`--out FILE`（保存完整 HTML）、`--show-html`（回执内截断展示，`--max-chars` 默认 20000）、`--limit`；
  - 可同时带多个 `--extract-css/--extract-xpath/--extract-text/--extract-regex`，一次完成「抓取 + 结构化提取」；
  - 回执：`status/url/title/headers(set-cookie 显示 ***)/cookies_count/elapsed_ms/html_len/out/extracts`，`engine:"scrapling-fetcher(curl_cffi)"`；缺少 URL 返回 `MISSING_URL`，子进程缺失/超时返回失败并 `next_action` 提示改用 `bk open + goto`。
- **未接入**（Scrapling 上游仍有、browserkit 暂未封装）：`StealthyFetcher`/`AsyncFetcher`（可导入，依赖已装）、spiders 框架（`scrapling/spiders/`）、Scrapy 集成、官方 MCP server（需 `mcp` 包）、shell。
- **已知边界**（Scrapling 上游特性，不是 bug）：
  - 列表类选择器只恢复第一个匹配（批量找同类用 `extract --similar`）；
  - 页面加包装层/大改结构时相似度可能低于阈值（`--percentage` 可调低，但越低误中越高）；
  - 旧类名残留的相似卡片可能被误中，所以低置信/多候选必须人工或 `snap` 确认；
  - 原选择器有命中时不会走 adaptive；
  - `fetch` 拿到的 body 取决于站点返回（有的站点对非浏览器 UA / curl 请求特征返回精简或 JS 壳页面，表现为提取 0 命中），需登录/JS 时用浏览器；
  - `data/adaptive.db` 里 IP/localhost 归到 `default` 域。

---

## 5. 全量操作日志（v1.7.2，任务完成后复盘优化）

- **自动全量记录**：`open` / 每个 `action`（含失败、异常、被刹车拦截、低置信拦截）/ `close` / `/v1/*` / `note` / daemon 启动停止与未捕获异常 / `fetch` 全部落盘；CLI 本地命令（`profile`/`proxy`/`status`/`stop`/...）另写一份 cli 日志。默认开启，日志失败绝不影响主流程。
- **存储**（默认 `data/logs/`，可由 `BK_JOURNAL_DIR` 改根目录）：
  - `journal/YYYY-MM-DD.jsonl`：一行一条 JSON，含 `ts/time/kind/action/profile/run_id/step/duration_ms/ok/code/error/url/title/params/summary/receipt/truncated`。
  - `cli/YYYY-MM-DD.jsonl`：一行一次 CLI 调用，含 `argv(脱敏)/ok/code/error/duration_ms/result`。
  - 默认保留 14 天（`BK_JOURNAL_RETENTION_DAYS`），写入时自动清理过期文件；`BK_JOURNAL=0` 可整体关闭。
- **run_id 时间线**：`open` 成功时生成 `run_id`（形如 `r-20261224-203756-logtest-cffe`），写进 open/动作/note 回执与每条日志，最后 `close` 写一条 `kind=session_end`：`steps/ok_count/fail_count/actions/codes/adaptive{high,low}/captchas/blocked/duration_s`，一次任务一条时间线。
- **复盘查询**：
  ```powershell
  bk logs                          # 最近 30 条（tail），可 --run/--profile/--action/--errors/--since 2h/--full
  bk logs stats --since 24h        # 动作分布/成功率/错误码/最慢动作/自适应计数/自动 insights
  bk logs export --format md --since today --out report.md   # Markdown 时间线复盘（默认存 data\exports\logs-时间.md）
  bk logs export --format jsonl    # 原始条目导出
  bk logs note -p acc1 "已登录，下一步填表"   # 写备注到当前 run 时间线
  bk logs path / bk logs clear --older-than 30 / bk logs clear --all
  ```
- **脱敏（永不落明文）**：敏感键（password/passwd/pwd/secret/token/authorization/cookie/set-cookie/api_key/private_key/credential/session_id/sid/otp 等）→ `***`；cookie 对象 value → `***`；`fill/type` 目标像密码框 → 输入值 `***`（`params` 与 CLI `argv` 都处理）；`fetch` 表单/JSON 的敏感字段 → `***`；URL userinfo/敏感 query（token 等）→ `***`；proxy 的 `user:pass@` → `***`；`env:VAR` 原样保留；CLI `--cookie/--header Authorization/--proxy` 同样脱敏。
- **体积控制**：单字符串 4000 字符、列表 80 项、单条回执 16000 字符（`BK_JOURNAL_MAX_STR/MAX_LIST/MAX_RECEIPT` 可调）；超限时 `truncated:true`，回执里的 `refs/text/items/ax/...` 大字段以 `_omitted` 摘要替代，顶层 `summary` 仍保留 `adaptive/changes/captcha/next_action` 等关键复盘字段。
- **事后优化怎么用**：`bk logs stats --since 1d` 看 `insights`（失败码/低置信被拦/刹车/验证码/最慢动作）→ `bk logs export --format md --run <run_id>` 读时间线 → 针对性改选择器（`adapt save` 或把 target 换成回执里的 css）、调 profile（proxy/locale/headless/adaptive_min_score）、补 SKILL/提示词；用 `bk logs note` 把「为什么这么做/哪一步错了」写进时间线，方便下一轮自省。

---

## 6. 下载工具统一包装（v1.8.0）

把 agent gjb 里的下载工具一次性收进 `bk download`（别名 `bk dl`），CLI 与 MCP 工具 `browser_download` 同源。无需 `open` 浏览器也能用；需要登录态时用 `-p <profile>` 复用浏览器 cookies。

- **模式 → 能力 → 引擎顺序**（`mode` 可省略，默认 `auto` 按 URL 路由；直接 `bk download <url>` 等同于 auto）：

| mode | capability | 引擎顺序 | 用途 |
|---|---|---|---|
| `video` / `media` | `media.download` | yt-dlp → BBDown（仅 B 站）→ lux | 视频/音频站点，默认 `-f bv*+ba/b` |
| `info` | `media.info` | yt-dlp -J | 只看标题/作者/时长/简介，不下载 |
| `gallery` | `media.gallery` | gallery-dl | Pixiv/X/Reddit/微博等图库批量 |
| `xhs` | `media.xhs` | xhs-downloader | 小红书无水印图文/视频（多个 URL 空格拼成一个 `--url`） |
| `stream` | `stream.download` | N_m3u8DL-RE → yt-dlp | HLS(m3u8)/DASH(mpd)/MSS 分片流 |
| `record` | `stream.record` | streamlink → N_m3u8DL-RE | 直播录制（**阻塞**到流结束/停进程；可 `--timeout`） |
| `watch` | `stream.watch` | DouyinLiveRecorder | 多平台值守录制（先编辑 `tools/douyinliverecorder/src/config/URL_config.ini`，**阻塞**） |
| `file` | `file.download` | aria2（16 线程/分片/断点续传） | 直链大文件/模型/镜像/BT 磁力；`--header` 可重复、`--insecure` |

- **auto 路由规则**：`magnet:` → `file.download`；路径以 `.m3u8/.mpd/.ism` 结尾 → `stream.download`；xiaohongshu/xhslink → `media.xhs`；pixiv/x/twitter/reddit/weibo/instagram/pinterest/tumblr/danbooru/gelbooru/deviantart/flickr/bsky/threads → `media.gallery`；其余 → `media.download`。回执 `route_reason` 写明理由；想录直播请显式 `record`。
- **两个后端（自动选）**：`tbx`（优先：找到 `<agent gjb>/tbx/cli.py` 或 `BK_TBX_CLI`，复用 agent gjb 的引擎/代理/日志，实际命令在 `tbx_run_dir`）；`native`（找不到 tbx，或显式 `--backend native`：按同一份模板直接调用 `tools/<引擎>/...` 或 PATH 中的可执行文件，可用 `BK_DL_TOOLS_DIR` 指定 tools 目录）。两者返回同一套 JSON：`ok/capability/engine/backend/attempts/data/artifacts/out_dir/elapsed_ms/route_reason/proxy_mode`。
- **复用已登录浏览器 cookies（v1.8.2 改为默认关闭）**：仅给 `-p <profile>` 时只借该 profile 的代理/日志标记（`login_mode:"off"`），不再自动导出 cookies；需要复用登录态时**显式** `--use-cookies`（需先 `bk open -p P`）→ 调守护进程 `export_cookies` 导出 Netscape 文件（`data/downloads/tool/_cookies/<profile>.txt`）+ 拼 Cookie 头，喂给引擎：yt-dlp/gallery-dl `--cookies`、BBDown/xhs `--cookie`、stream `-H "Cookie: ..."`、aria2 `--header "Cookie: ..."`，`login_mode:"profile"`。会话未打开返回 `PROFILE_NOT_OPEN`；`--no-cookies` 强制关闭且优先于 `--use-cookies`；显式 `--cookies FILE` / `--cookie "k=v"` 优先（`login_mode:"explicit"`）；`--dry-run` 不真导出；给了 `-p` 但没开 `--use-cookies` 时回执带 `cookies_hint` 提醒。
- **代理（与浏览器同一套代理池）**：`--proxy direct|auto|label:渠道|id:节点|URL`；只传 `-p profile` 且该 profile 配置了代理时，按 proxyd `/v1/select`（consumer=`bk:download:<profile>`）选出口；否则直连。失败返回 `PROXY_ERROR/BAD_PROXY` 并提示改 `--proxy direct`。
- **产物与校验**：默认落 `data/downloads/tool/<时间戳>/`（`--out DIR` 覆盖）；回执 `artifacts[{path,bytes,kind,sha256}]`、`files/total_bytes`；已存在且未变化的旧文件不会混进 artifacts（运行前做目录快照）。落盘后可 `bk download caps` 看能力清单、`bk download doctor` 看 tbx/引擎是否就绪（`--dry-run` 打印实际 argv）。
- **日志与复盘**：每次 `bk download` 都进 `data/logs/cli/`（`--action download` 可筛），`result` 带 `capability/engine/backend/run_id/out_dir/files/total_bytes/artifacts`，`url` 单独记录；`--cookie/--header Cookie/Authorization` 等 argv 脱敏；`-p` 自动导出的 cookies 不进入命令行与日志，但导出文件本身是敏感文件（`_cookies/<profile>.txt`，用完可删）。`bk logs tail --action download` 可直接看下载历史。
- **常用示例**：
  ```powershell
  bk download "https://www.bilibili.com/video/BV1xx" -p bili          # auto + 复用 bili profile 的 cookies
  bk download info "https://www.bilibili.com/video/BV1xx"             # 先看元信息
  bk download file "https://example.com/model.bin" --name model.bin --proxy auto
  bk download file "magnet:?xt=urn:btih:..." --out D:\dl
  bk download xhs "https://www.xiaohongshu.com/explore/1 https://www.xiaohongshu.com/explore/2"
  bk download stream "https://example.com/index.m3u8" --name demo --header "Referer: https://example.com"
  bk download video "https://youtu.be/xxx" --dry-run                   # 只看命令，不下载
  bk download caps ; bk download doctor                               # 能力清单 / 引擎体检
  ```
- **错误码与提示**：`UNKNOWN_MODE`（列出可用模式）、`MISSING_URL`、`MULTI_URL_UNSUPPORTED`（仅 xhs 支持多 URL）、`BAD_PROXY/PROXY_ERROR`、`PROFILE_NOT_FOUND/PROFILE_NOT_OPEN`（提示 `bk open -p P` 或加 `--use-cookies`/`--cookies`）、`MISSING_PROFILE`（无 `-p` 却给 `--use-cookies`）、`TBX_NOT_FOUND/TBX_FAILED/TBX_BAD_OUTPUT`、`NO_ENGINE`、`DOWNLOAD_TIMEOUT`、`ALL_FAILED`（带 `attempts[{engine,ok,ms,error}]` 与 `hint` 分级建议）。失败也带 `next_action`。

---

## 6.1 页面资源嗅探、每回合自动注入与格式标注（v1.8.2）

> 参考市面标杆（cat-catch 扩展的 mediaExtensions 白名单 + 网络/文件头识别）后落地：候选/产物全部用短格式 token（`mp4/mp3/m3u8/jpg/pdf/bin…`）标注，并用多层识别确认真实格式。

### 6.1.1 嗅探 `bk download sniff`（CLI/MCP `browser_download mode=sniff`）

- **输入源合并**：守护进程 `netlog`（limit=0 全量）+ 页面 `SNIFF_JS`（DOM `<video>/<source>/<audio>`、`poster`、`<a href>`、`<img>`、`performance.getEntriesByType('resource')`、页面 URL/title 兜底）。
- **分类与排序**：stream（m3u8/mpd/ism）→ video → audio → image → file → page → segment；按 kind/confidence/source/bytes 排序；自动过滤 blob/failed/4xx/segment/小图（<2KB）/小文件（<50KB octet-stream），`--all` 查看；`--kind` 过滤（`stream|video|audio|image|file|page|media|any`）。
- **候选字段**：`id`（sha1(url)[:8]，稳定）、`format`（短格式）、`label`（如 `[mp4] 视频：页面标题 · clip.mp4`）、`kind`、`mode`（推荐下载模式）、`confidence`、`reason`、`sources`、`source_label`（`网络请求(media) + DOM <video>` 等）、`origin{page_url,page_title}`、`bytes/status/content_type`、`rank`。
- **下载选中候选**：`bk download sniff -p P --candidate <id>`（比 `--pick N` 稳定，支持唯一前缀）或 `--pick N`；自动加 `Referer: 页面URL`、按 URL 文件名命名；回执追加 `picked` 与 `media_origin{id,label,format,kind,origin,source,url}`；id 不存在/不唯一返回 `CANDIDATE_NOT_FOUND`，越界 `BAD_PICK`，无候选 `NO_SNIFFED_RESOURCE`，坏过滤 `BAD_KIND`。

### 6.1.2 每回合自动注入 `media_sniff`

- `Session.media_sniff(max_top=3, ttl=2.0)`：页面 `SNIFF_JS` 结果按 URL+TTL 缓存，合并会话 `netlog` 后调 `downloader.summarize_resources()`。
- daemon `_prepare_action` 在每个动作前把 `media_sniff` 放进 `extra` → `_decorate` 合并进回执（`click/fill/type/eval/snap/...` 全带）；`open` 两个分支写入 `snap`；导航类（`goto/back/forward/reload`）动作完成后清缓存重算并覆盖，保证是新页面结果。
- 摘要字段：`{videos,audios,streams,images,files,total,formats:{mp4:1,mp3:2,…},top:[{id,kind,format,mode,label,source,origin,url}],hint,at}`；`top` 优先 stream/video/audio/已知视频站点 page，否则 file；`hint` 直接给出 `bk download sniff -p <p> --candidate <id>` 用法。Agent 不读文档也能知道当前页嗅到几个音频/视频/流/图片/文件以及下载哪个。

### 6.1.3 格式标注与「最全格式工具」集成（`bk download probe`）

- **库/工具**：`python-magic-bin`（libmagic，全格式魔数库）+ `puremagic`（纯 Python 兜底）+ 已有 `ffprobe`（`agent gjb/tools/ffmpeg/bin/ffprobe.exe`，可用 `BK_FFPROBE` 或 `BK_DL_TOOLS_DIR` 指定）。
- **探测流水线 `probe_file(path)`**：libmagic MIME/描述 → 映射短格式（`FORMAT_EXT_MAP`）→ 无则 puremagic → 媒体类（MIME video/audio 或扩展名在 `MEDIA_FORMAT_EXT`）再跑 ffprobe 读容器/流/时长/码率 → 扩展名兜底；输出 `{path,size,ext,format,format_long,mime,category,methods[],streams[{type,codec,width?,height?,fps?,sample_rate?,channels?}],duration_s,bit_rate,tool}`。
- **入口**：`bk download probe <file> [file...]`（MCP `browser_download mode=probe`，`url/urls` 传文件路径）；`bk download doctor` 增加 `format_tools{libmagic,puremagic,ffprobe}`。
- **下载产物自动标注**：`collect_artifacts` 与 tbx 返回的产物都会补 `format/format_long/mime/category/duration_s/streams/format_tool`；候选阶段用 URL 后缀+Content-Type 预标注，落盘后用真实文件魔数复核（例如 `sample.bin` 实为 ASCII → artifact `format:"txt", mime:"text/plain"`）。
- **格式 token 规范**：候选/产物/`label`/日志统一小写短 token（mp4/mp3/m3u8/jpg/pdf/bin/txt/exe…），配 `category`（video/audio/image/stream/document/archive/binary）。

---

## 7. 红线与安全边界

- 注入内容仅来自用户自己的 profile/命令；密钥用 `env:` 引用，回执与日志不落明文。
- 下载导出的 cookies 文件（`data/downloads/tool/_cookies/<profile>.txt`）只在显式 `--use-cookies` 时生成，等同登录态，属于敏感文件：不要提交/外发，任务结束可删；回执与日志只记路径，不落内容。
- 刹车期间不跳过（换 profile 重开等于换身份，必须明确是用户意图）。
- 自适应定位不改变「先看后点」原则：低把握/多候选先 `snap`，**低置信度绝不自动点击**；危险按钮（支付/删除/提交）不闭眼点。
- 全为真实时间戳与真实环境值，不伪造 `Date.now`/IP。
- 仅用于合法合规场景（自有账号、授权自动化测试、授权采集）。