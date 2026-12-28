"""browserkit MCP stdio 服务器（零依赖，纯 JSON-RPC 2.0，按行分隔）。
Agent 客户端（Claude Code / Cursor / OpenCode / Codex 等）配置启动本模块即可获得全部浏览器工具。
"""
import json
import os
import sys
import warnings

warnings.filterwarnings("ignore")

from . import (__version__, client, config, dataset, downloader, engine_health, modes, paths, plugins, preferences,  # noqa: E402
               privacy, privacy_vault, proxy_pool, proxy_sources, safety, telemetry, textml)
from .ecosystem import common as eco_common, feedback as eco_feedback, manager as eco_manager, sites as eco_sites  # noqa: E402

S = {"type": "string"}
B = {"type": "boolean"}
I = {"type": "integer"}
RISK_OPTS = {"risk": {"type": "string", "enum": ["normal", "irreversible"],
                      "description": "irreversible 强制走确认刹车；不传时对 click/hold/drag/press/eval 做保守关键词启发式"},
             "confirm_token": {"type": "string",
                               "description": "CONFIRMATION_REQUIRED 后经 browser_confirm 换取的一次性 token；绑定动作与参数"}}

TOOLS = [
    {"name": "browser_open",
     "description": "打开（或复用）一个受管浏览器会话并可选访问 URL。profile 是持久化身份（cookies/localStorage/环境配置都保存在该 profile 下）。engine: camoufox(Firefox 引擎级环境参数 + 交互节拍，默认) 或 chromium(Patchright+系统Chrome)。proxy 可填 direct / auto / 代理池 id / 代理 URL；不填则按 profile.proxy（v1.25 起 null=直连，auto=代理池自动选健康节点）。默认只允许 http/https/about:blank，file:// 本地 HTML 需显式 allow_local_file=true 且不能是目录。ephemeral=true 时临时 profile（自动命名 eph_<随机>，close/空闲回收后自动删除；显式传入已有持久 profile 会拒绝）。返回会话信息 + 首屏快照（带 ref 的元素列表与正文）。",
     "inputSchema": {"type": "object", "properties": {
         "profile": S, "url": S, "engine": {"type": "string", "enum": ["camoufox", "chromium"]},
         "headless": B, "proxy": S, "fallback": {"type": "string", "enum": ["off", "dallas"]},
         "allow_local_file": B, "ephemeral": B}}},
    {"name": "browser_close",
     "description": "关闭会话（浏览器进程退出，登录态与环境配置档案保留在 profile 目录中，下次 open 自动恢复）。默认带阶段保护：页面在访问验证/验证码/提交中/跳转中会拒绝静默关闭并返回 code=SESSION_PENDING、phase_state 与 next_action；确认要立即关闭时传 force=true。",
     "inputSchema": {"type": "object", "properties": {"profile": S, "force": B}}},
    {"name": "browser_sessions",
     "description": "列出当前守护进程里所有活动会话。",
     "inputSchema": {"type": "object", "properties": {}}},
    {"name": "browser_goto",
     "description": "在当前页面打开网址。命中访问验证页（Cloudflare 盾等）时会自动等待其通过（默认最多 12 秒，challenge_wait 可调，0=只探测不等待）：通过后返回里带 challenge_cleared=true；超时仍没过则返回 challenge + hint（建议新建干净 profile 重开，别反复 goto/刷新）。遇到浏览器错误页返回 ok=false + code=PAGE_LOAD_ERROR + page_error；SPA 首屏正文为空时会最多等待 hydration_wait 秒（默认 3.5），返回 hydrated / hydration_waited_ms。",
     "inputSchema": {"type": "object", "properties": {"url": S, "profile": S, "wait_until": S, "challenge_wait": {"type": "number"}, "hydration_wait": {"type": "number"}, "allow_local_file": B}, "required": ["url"]}},
    {"name": "browser_snapshot",
     "description": "获取当前页面快照：url/title + refs（可交互元素，带 e1/e2 引用、role、name、value 等）+ text（页面正文）。页面变化后 ref 会重新编号，点击前请先 snapshot。v1.23 支持 text_offset 正文分页：返回 text_total/next_text_offset/truncated，按块读取减少上下文。",
     "inputSchema": {"type": "object", "properties": {"profile": S, "max_refs": I, "max_text": I, "include_text": B, "text_offset": I}}},
    {"name": "browser_click",
     "description": "点击元素。target 支持快照里的 ref（如 e3，iframe 内元素同样适用）、CSS 选择器（支持影子 DOM）、text=文本、role=button[name=\"登录\"]、xpath=...；也可用 f<下标>:选择器 指定 iframe 内元素。Chromium 引擎走平滑鼠标轨迹，Camoufox 由驱动层自然节拍处理。v1.16：命中不可逆动作（显式 risk=irreversible 或目标文案含提交/支付/删除/发送等）首次返回 CONFIRMATION_REQUIRED，经 browser_confirm 换 token 后带 confirm_token 重试。",
     "inputSchema": {"type": "object", "properties": {"target": S, "profile": S, "button": S, "click_count": I, **RISK_OPTS}, "required": ["target"]}},
    {"name": "browser_hover",
     "description": "悬停到元素上（触发 hover 菜单、下拉浮层、tooltip）。",
     "inputSchema": {"type": "object", "properties": {"target": S, "profile": S}, "required": ["target"]}},
    {"name": "browser_hold",
     "description": "长按元素指定毫秒后松开（通用 Press and Hold 验证/长按按钮）：页面坐标系内按下→保持（可选微抖动）→松开，不受系统 DPI/窗口坐标影响。",
     "inputSchema": {"type": "object", "properties": {"target": S, "profile": S, "hold_ms": I,
                                                     "button": {"type": "string", "enum": ["left", "right", "middle"]},
                                                     "jitter": B, **RISK_OPTS}, "required": ["target"]}},
    {"name": "browser_drag",
     "description": "通用拖拽（drag / drag_to）：把源元素拖到目标元素（to_target）、页面坐标（to_x/to_y）或相对偏移（dx/dy）。使用页面坐标系与平滑轨迹，适用于滑块、拼图、拖拽排序等任意站点；to_target 可直接用快照 ref/CSS。",
     "inputSchema": {"type": "object", "properties": {"profile": S, "target": S, "to_target": S,
                                                     "to_x": {"type": "number"}, "to_y": {"type": "number"},
                                                     "dx": {"type": "number"}, "dy": {"type": "number"},
                                                     "steps": I, "duration_ms": I,
                                                     "button": {"type": "string", "enum": ["left", "right", "middle"]},
                                                     "jitter": B, **RISK_OPTS}, "required": ["target"]}},
    {"name": "browser_select",
     "description": "下拉选择：原生 select 按 values/label/index 选择；role=combobox 自定义下拉（Fluent UI 等）自动点击展开、等待 role=option 匹配并点击、读回显示值。",
     "inputSchema": {"type": "object", "properties": {"target": S, "profile": S,
                                                     "values": {"type": "array", "items": S},
                                                     "label": S, "index": I, **RISK_OPTS}, "required": ["target"]}},
    {"name": "browser_upload",
     "description": "给文件输入框（input[type=file]，可用快照 ref 定位，隐藏的也会出现在 refs 里）设置要上传的本地文件（绝对路径或相对工具目录）。",
     "inputSchema": {"type": "object", "properties": {"target": S, "profile": S,
                                                     "files": {"type": "array", "items": S}, **RISK_OPTS}, "required": ["target", "files"]}},
    {"name": "browser_fill",
     "description": "直接填充输入框（清空后赋值，速度快，适合长文本/验证码；模拟程度低）。",
     "inputSchema": {"type": "object", "properties": {"target": S, "value": S, "profile": S, **RISK_OPTS}, "required": ["target", "value"]}},
    {"name": "browser_type",
     "description": "逐字节奏输入：先点击聚焦，再按真人节奏逐字符敲入（含随机停顿）。",
     "inputSchema": {"type": "object", "properties": {"target": S, "text": S, "profile": S, **RISK_OPTS}, "required": ["target", "text"]}},
    {"name": "browser_press",
     "description": "按键，例如 Enter、Tab、Escape、Control+A。",
     "inputSchema": {"type": "object", "properties": {"key": S, "profile": S, **RISK_OPTS}, "required": ["key"]}},
    {"name": "browser_scroll",
     "description": "平滑滚动页面。direction: down/up，amount: 像素，默认 600。",
     "inputSchema": {"type": "object", "properties": {"profile": S, "direction": {"type": "string", "enum": ["down", "up"]}, "amount": I}}},
    {"name": "browser_wait",
     "description": "等待：给 selector 等元素可见；给 text 等文本出现；都不给则等待 seconds 秒（默认 1）。",
     "inputSchema": {"type": "object", "properties": {"profile": S, "seconds": {"type": "number"}, "selector": S, "text": S}}},
    {"name": "browser_dialog",
     "description": "弹窗（alert/confirm/prompt/beforeunload）策略与记录：默认自动接受并记录；mode=dismiss 改为自动取消；prompt_text 指定 prompt 的输入文本；clear=true 清空已记录弹窗。不传参数则只查询当前策略与记录。",
     "inputSchema": {"type": "object", "properties": {"profile": S, "mode": {"type": "string", "enum": ["accept", "dismiss"]},
                                                     "prompt_text": S, "clear": B}}},
    {"name": "browser_downloads",
     "description": "查看本会话下载记录（文件落盘到 data/downloads/<profile>/）；wait_seconds>0 时等待进行中的下载完成。",
     "inputSchema": {"type": "object", "properties": {"profile": S, "wait_seconds": {"type": "number"}}}},
    {"name": "browser_netlog",
     "description": "查看本会话的网络请求记录（方法/URL/状态码/类型/耗时/大小/失败原因），可按 URL 子串与 resource_type（document/xhr/fetch/script/image/stylesheet…）过滤；clear=true 读取后清空。",
     "inputSchema": {"type": "object", "properties": {"profile": S, "limit": I, "filter": S, "resource_type": S, "clear": B}}},
    {"name": "browser_cookies",
     "description": "Cookie 读写：action=get 读取（可带 urls 数组过滤）；action=set 写入（给 name+value+url，或 domain+path，或 cookies 数组）；action=clear 清空当前上下文 cookie。",
     "inputSchema": {"type": "object", "properties": {"profile": S, "action": {"type": "string", "enum": ["get", "set", "clear"]},
                                                     "urls": {"type": "array", "items": S},
                                                     "cookies": {"type": "array", "items": {"type": "object"}},
                                                     "name": S, "value": S, "url": S, "domain": S, "path": S,
                                                     "http_only": B, "secure": B, "same_site": S}}},
    {"name": "browser_text",
     "description": "读取当前页面正文文本。v1.23 支持 offset 分页；大文本会落到本机 data/results 并返回 result_id，可用 browser_batch 的 result_get 动作按 offset 恢复。",
     "inputSchema": {"type": "object", "properties": {"profile": S, "max_chars": I, "offset": I}}},
    {"name": "browser_eval",
     "description": "在页面上下文执行 JavaScript 表达式并返回结果（如 () => document.cookie）。脚本返回 Promise 时会被等待；需要多步/异步取数时可先写入 window.__tmp 再单独读取。",
     "inputSchema": {"type": "object", "properties": {"script": S, "profile": S, **RISK_OPTS}, "required": ["script"]}},
    {"name": "browser_wait_clear",
     "description": "等待访问验证页（Cloudflare 盾、浏览器检查等）自动通过：轮询页面直到离开挑战态或超时。超时返回 cleared=false 并建议新建干净 profile 重开（不要在同一个 profile 上循环刷新重试）。goto/snapshot 返回里带 challenge 字段时调用它。",
     "inputSchema": {"type": "object", "properties": {"profile": S, "timeout": {"type": "number"}, "interval": {"type": "number"}}}},
    {"name": "browser_screenshot",
     "description": "截图保存为 PNG，返回文件路径。不传 path 则存到 data/screenshots。",
     "inputSchema": {"type": "object", "properties": {"profile": S, "path": S, "full_page": B}}},
    {"name": "browser_tabs",
     "description": "标签页管理：action=list/new/switch/close；new 可带 url，switch/close 用 index。",
     "inputSchema": {"type": "object", "properties": {"profile": S, "action": {"type": "string", "enum": ["list", "new", "switch", "close"]}, "index": I, "url": S}}},
    {"name": "browser_captcha",
     "description": "验证码处理（验证码辅助服务：超级鹰免费 + YesCaptcha）：action=scan 检测当前页面验证码（不扣点）；action=solve 调 YesCaptcha 拿 token 并写入 g-recaptcha-response/h-captcha-response/cf-turnstile-response 及 data-callback（支持 reCAPTCHA v2/v3/企业版、hCaptcha、Turnstile，Cloudflare 5 秒盾返回 cf_clearance cookies）；action=image 对图片元素截图识别英数字（可 fill_target 填入；provider=auto 默认先试超级鹰永久免费接口，失败/限频自动回退 YesCaptcha）。type 可覆盖自动检测（auto/recaptcha_v2/recaptcha_v3/hcaptcha/turnstile/cloudflare）；provider（auto/chaojiying/yescaptcha）；kind（8 中英数/6 计算题/9 图块定位）；sitekey/url 可覆盖；cloudflare 需 proxy 公网代理。",
     "inputSchema": {"type": "object", "properties": {
         "profile": S, "action": {"type": "string", "enum": ["scan", "solve", "image"]},
         "type": {"type": "string", "enum": ["auto", "recaptcha_v2", "recaptcha_v2_enterprise", "recaptcha_v3", "recaptcha_v3_enterprise", "hcaptcha", "turnstile", "cloudflare"]},
         "provider": {"type": "string", "enum": ["auto", "chaojiying", "yescaptcha"]},
         "kind": {"type": "string", "enum": ["8", "6", "9"]},
         "sitekey": S, "url": S, "page_action": S, "invisible": B, "proxy": S, "task_type": S,
         "timeout": {"type": "number"}, "no_inject": B, "target": S, "fill_target": S}}},
    {"name": "browser_back", "description": "页面前进/后退/刷新：action=back/forward/reload。",
     "inputSchema": {"type": "object", "properties": {"profile": S, "action": {"type": "string", "enum": ["back", "forward", "reload"]}}}},
    {"name": "browser_export_state",
     "description": "导出登录态（cookies + localStorage）为 Playwright storage_state JSON 文件，返回路径与数量；可跨 profile/机器导入。",
     "inputSchema": {"type": "object", "properties": {"profile": S, "path": S}}},
    {"name": "browser_import_state",
     "description": "把之前导出的 storage_state JSON 导入当前会话（注入 cookies + 各 origin 的 localStorage）。",
     "inputSchema": {"type": "object", "properties": {"path": S, "profile": S}, "required": ["path"]}},
    {"name": "browser_export_cookies",
     "description": "导出 Cookie：format=netscape 生成 cookies.txt（curl/yt-dlp 可用）；format=header 生成 Cookie 请求头字符串。",
     "inputSchema": {"type": "object", "properties": {"profile": S, "path": S, "format": {"type": "string", "enum": ["netscape", "header"]}}}},
    {"name": "browser_download",
     "description": "下载工具统一入口（包装 agent gjb 下载引擎：yt-dlp/BBDown/lux/gallery-dl/xhs-downloader/N_m3u8DL-RE/streamlink/aria2）。mode=auto 按 URL 路由；video/media 视频；info 只看元信息；gallery 图库；xhs 小红书；stream m3u8/mpd；record 直播录制（阻塞）；file 直链/磁力；probe 本地文件格式探测（libmagic+puremagic+ffprobe：format/mime/streams/duration，传 url 或 urls 为文件路径）；sniff 嗅探已打开页面加载的资源（netlog+DOM+performance），候选带 id/label/format（mp4/mp3…）/origin/source_label，配 pick=N / candidate=id / download=true 直接下载（自动带 Referer，回执带 media_origin 标注）。传 profile：默认只用该 profile 的代理/日志标记，登录态复用默认关闭，需 use_cookies=true 才从已打开会话导出 cookies（需先 browser_open）。proxy 支持 auto/direct/label:渠道/id:节点/URL。out 默认必须位于 data/downloads 内；确需外部目录须显式 allow_outside=true。",
     "inputSchema": {"type": "object", "properties": {
         "mode": S, "url": S, "urls": {"type": "array", "items": S}, "profile": S,
         "cookies": S, "cookie": S, "no_cookies": B, "use_cookies": B, "proxy": S, "out": S, "format": S,
         "name": S, "quality": S, "headers": {"type": "array", "items": S}, "insecure": B,
         "engine": S, "backend": {"type": "string", "enum": ["tbx", "native"]},
         "kind": S, "all": B, "limit": I, "download": B, "pick": I, "candidate": S,
         "dry_run": B, "allow_outside": B, "timeout": {"type": "number"}}}},
    {"name": "browser_fetch",
     "description": "只读抓取（无需 open；v1.7.1/v1.19）：默认 Scrapling Fetcher（纯 HTTP curl_cffi 指纹，不执行 JS）；engine=lightpanda 使用外部 Lightpanda（执行 JS 后返回 HTML/DOM，无图形渲染；不随包分发、不自动下载，需本机自行安装并设 BK_LIGHTPANDA_BIN 或加入 PATH；仅支持 GET 只读，不支持请求体/自定义请求头/Cookie 登录态/截图/点击/验证码/反指纹；AGPL-3.0 外部进程，非沙箱）。支持 privacy 引用 <bk:...> 自动展开、queries 选择器提取、out 落盘、show_html 预览。",
     "inputSchema": {"type": "object", "properties": {
         "url": S, "engine": {"type": "string", "enum": ["http", "lightpanda"]},
         "method": {"type": "string", "enum": ["GET", "POST", "PUT", "DELETE"]},
         "impersonate": S, "proxy": S, "timeout": {"type": "number"},
         "headers": {"type": "object"}, "params": {"type": "object"},
         "data": {"type": ["string", "object"]}, "json_body": {}, "out": S,
         "queries": {"type": "array", "items": {"type": "object"}}, "limit": I,
         "show_html": B, "max_chars": I,
         "wait_until": {"type": "string", "enum": ["load", "domcontentloaded", "networkidle", "done"]},
         "wait_ms": I, "obey_robots": B, "profile": S}, "required": ["url"]}},
    {"name": "profile_list", "description": "列出所有指纹档案（profile）及其配置。", "inputSchema": {"type": "object", "properties": {}}},
    {"name": "profile_create",
     "description": "新建指纹档案：每个 profile 拥有独立的浏览器数据目录、指纹、代理绑定与登录态。",
     "inputSchema": {"type": "object", "properties": {"name": S, "engine": {"type": "string", "enum": ["camoufox", "chromium"]}, "os": S, "locale": S, "timezone": S, "headless": B, "proxy": S, "fallback": {"type": "string", "enum": ["off", "dallas"]}}, "required": ["name"]}},
    {"name": "profile_delete",
     "description": "删除指纹档案；purge=true 时同时删除其浏览器数据目录（不可恢复）。",
     "inputSchema": {"type": "object", "properties": {"name": S, "purge": B}, "required": ["name"]}},
    {"name": "profile_show",
     "description": "查看某个指纹档案的完整配置。",
     "inputSchema": {"type": "object", "properties": {"name": S}, "required": ["name"]}},
    {"name": "profile_set",
     "description": "修改指纹档案配置：engine/os/locale/proxy/headless/block_webrtc/user_agent/notes 等（只改传入的字段）。",
     "inputSchema": {"type": "object", "properties": {"name": S, "engine": {"type": "string", "enum": ["camoufox", "chromium"]},
                                                     "os": S, "locale": S, "timezone": S, "proxy": S, "headless": B,
                                                     "block_webrtc": B, "user_agent": S, "notes": S, "fallback": {"type": "string", "enum": ["off", "dallas"]}}, "required": ["name"]}},
    {"name": "proxy_list", "description": "查看代理池与当前轮换模式；返回健康统计 stats（total/healthy/unhealthy/untested/disabled）。healthy=true 只看健康，label 按渠道标签子串过滤。", "inputSchema": {"type": "object", "properties": {"healthy": B, "label": S}}},
    {"name": "proxy_add",
     "description": "向代理池添加代理，url 形如 http://user:pass@host:port 或 socks5://host:port。",
     "inputSchema": {"type": "object", "properties": {"url": S, "id": S, "label": S, "region": S}, "required": ["url"]}},
    {"name": "proxy_import",
     "description": "批量导入代理：text 每行一条 `[scheme://][user:pass@]host:port [标签]`（支持 # 注释、host:port|标签）；自动去重并报告 added/skipped/errors。适合一次导入几十条渠道。",
     "inputSchema": {"type": "object", "properties": {"text": S, "label": S, "region": S, "prefix": S}, "required": ["text"]}},
    {"name": "proxy_remove", "description": "从代理池移除代理。", "inputSchema": {"type": "object", "properties": {"id": S}, "required": ["id"]}},
    {"name": "proxy_enable", "description": "重新启用被停用的代理。", "inputSchema": {"type": "object", "properties": {"id": S}, "required": ["id"]}},
    {"name": "proxy_disable", "description": "停用某个代理（保留配置但不参与自动轮换/测试）。", "inputSchema": {"type": "object", "properties": {"id": S}, "required": ["id"]}},
    {"name": "proxy_test", "description": "并发检测代理出口 IP、国家/城市/时区与延迟并写回健康状态；不传 id 测全部，only_unhealthy=true 只复测未通过/未测的。", "inputSchema": {"type": "object", "properties": {"id": S, "concurrency": I, "timeout": I, "only_unhealthy": B}}},
    {"name": "proxy_rotate", "description": "立即为指定 profile（或全局指针）切到下一个代理；已打开会话需 close 后重新 open 生效。", "inputSchema": {"type": "object", "properties": {"profile": S}}},
    {"name": "proxy_mode", "description": "设置代理轮换模式：sticky(每 profile 固定一个) / round_robin(每次 open 轮换) / random / none(直连)。",
     "inputSchema": {"type": "object", "properties": {"mode": {"type": "string", "enum": ["sticky", "round_robin", "random", "none"]}}, "required": ["mode"]}},
    {"name": "proxy_pull", "description": "从免登录免费代理源抓取候选（直连优先，不通自动走达拉斯中转），验活后把可用代理加入代理池；v1.25 起新拉取代理默认 disabled，需显式 enable=true 才启用，避免坏代理被自动选中。source=auto 自动跨源凑够 limit 个。",
     "inputSchema": {"type": "object", "properties": {"source": {"type": "string", "enum": ["auto", "proxmint", "monosans", "goodips", "zdaye", "89ip", "geonode"]}, "limit": {"type": "integer"}, "timeout": {"type": "integer"}, "dry_run": B, "enable": B}}},
    {"name": "browser_fingerprint",
     "description": "指纹自检/审计（需先 open 会话）：action=check(默认) 读取当前页真实信号并与 profile/运行模式/本机真机屏幕比对，返回 score、pass/warn/fail（含 CDP Runtime.enable 泄漏探针、WebRTC/代理时区一致性）；默认把摘要记录到本地健康历史，record=false 不记录。action=audit 额外支持 online=true（显式 opt-in 联网）访问公开测试页（sannysoft/creepjs/browserscan/browserleaks_webrtc/browserleaks_tls/deviceinfo，可用 only 选择）只返回脱敏摘要，不保存完整页面/截图/Cookie，不自动上传；不承诺任何站点 100% 不识别，仅用于授权 QA。",
     "inputSchema": {"type": "object", "properties": {"profile": S, "record": B,
                                                       "action": {"type": "string", "enum": ["check", "audit"]},
                                                       "online": B, "only": S, "timeout": I}}},
    {"name": "browser_guard",
     "description": "提示词注入防护（v1.22，本地确定性、非模型判官）：action=status(默认) 查看当前模式/当前页风险/会话 taint；scan 重新扫描当前页可见与隐藏 DOM 文本、HTML 注释、隐藏 input、title/alt/aria/meta，返回 findings；mode 设置 off/warn/strict，传 profile 只对该 profile 生效（scope=global 或省略 profile 时写全局配置）；reset 需 yes=true 清除会话 taint，并立即静默复评当前页（仍高风险会重新 taint）。warn(默认) 会包裹 snapshot/text 的不可信正文并用随机 nonce 标界，出现高风险或会话 tainted 时，click/fill/type/press/select/upload/goto/eval/export 等敏感动作自动复用 v1.16 确认刹车；strict 下不可信网页上的这些动作都需确认。仅用于合法授权自动化与 QA，不承诺 100% 防住注入，不提供绕过登录/验证码/访问控制/付费墙/风控/限流能力。",
     "inputSchema": {"type": "object", "properties": {"action": {"type": "string", "enum": ["status", "scan", "mode", "reset"]},
                                                       "profile": S, "value": {"type": "string", "enum": ["off", "warn", "strict"]},
                                                       "mode": {"type": "string", "enum": ["off", "warn", "strict"]},
                                                       "scope": {"type": "string", "enum": ["profile", "global"]},
                                                       "max_text": I, "yes": B}}},
    {"name": "browser_engine",
     "description": "引擎健康度与指纹趋势（v1.16，本地离线）：action=health(默认) 评估当前模式/引擎是否可用 + 指纹历史趋势 + 显式降级建议（绝不在会话中途静默切引擎）；matrix 返回模式×引擎可用性矩阵；history 查看本地摘要历史。check=true 且已打开会话时先跑一次 fp check 并记录。",
     "inputSchema": {"type": "object", "properties": {"action": {"type": "string", "enum": ["health", "matrix", "history"]},
                                                       "profile": S, "check": B, "record": B, "limit": I}}},
    {"name": "browser_confirm",
     "description": "不可逆动作确认刹车（v1.16）：action=pending(默认) 列出待确认项；action=approve 需要 confirm_id + yes=true，返回一次性 confirm_token（绑定 profile/动作/参数摘要，过期或重放失效）。注意：这是协议级第二次确认，不是沙箱；若需要人工把关，请勿让 Agent 自动调用本工具的 approve。",
     "inputSchema": {"type": "object", "properties": {"action": {"type": "string", "enum": ["pending", "approve", "clear"]},
                                                       "confirm_id": S, "yes": B, "profile": S}}},
    {"name": "browser_telemetry",
     "description": "本地策略遥测（v1.17，默认关闭、opt-in、纯本地离线）：不联网、不上传、不回传仓库；只保存白名单非隐私计数（动作/耗时/成功失败/错误码/回执大小代理/站点规则 id/仅主机名/布尔标记），绝不保存 URL 路径/查询串、标题、正文、选择器、输入值、Cookie、凭据、备注或错误原文。action=status(默认)/on/off/report/clear；report 汇总效率、失败码、站点规则失效候选与本地指纹趋势，仅用于用户自我优化。clear 需 yes=true。",
     "inputSchema": {"type": "object", "properties": {"action": {"type": "string", "enum": ["status", "on", "off", "report", "clear"]},
                                                       "days": I, "yes": B}}},
    {"name": "browser_dataset",
     "description": "全量本地数据采集（v1.28，默认开启但只写本机 data/dataset；默认不上传）：捕获前确定性隐私消除，不保存原始 IP、URL 路径/查询串、页面正文/标题、Cookie/令牌、选择器、输入值、profile 名、文件路径或错误原文；公开域名本地保留，导出分享包时全部域名哈希化、时间粗化到 UTC 小时。action=status(默认)/on/off/probe/clean/export/list/clear。probe 对 URL 做网络探测（DNS/TCP/TLS/TTFB/下载耗时/带宽采样）与站点技术细节采集（响应头/HTML 结构/框架/CDN/分析/安全头/缓存/压缩，不存正文）；command/cli 细节会随日常动作自动追加。export 生成隐私安全分享包，upload 仅在 CLI 显式 --yes 时通过 gh 上传。可选 BK_DATASET_LLM_URL 免费免密钥模型仅给已脱敏站点特征加固定词表标签，不参与脱敏和数值。clear 需 yes=true。",
     "inputSchema": {"type": "object", "properties": {
         "action": {"type": "string", "enum": ["status", "on", "off", "probe", "clean", "export", "list", "clear"]},
         "url": S, "samples": I, "max_bytes": I, "bandwidth_bytes": I, "timeout": {"type": "number"},
         "share": B, "limit": I, "kind": {"type": "string", "enum": ["probe", "command", "cli"]},
         "out": S, "llm": B, "repo": S, "yes": B}}},
    {"name": "browser_textml",
     "description": "实验性传统机器学习文本工具链 TextML（v1.29，experimental，全部本地 CPU、不联网、不上传）：零依赖可运行，可选第三方包缺失时自动回退或返回 BACKEND_MISSING。六项能力：task=tfidf（TF-IDF 词+字符 n-gram + 线性 softmax）、fasttext（fastText 适配器/内置 hashed n-gram 回退）、tabular（文本 TF-IDF + 结构化/枚举特征融合线性模型）、ner（结构化感知机序列标注 BIO+Viterbi）、vw（Vowpal Wabbit 适配器/内置 hashing-trick 在线线性回退），以及 bm25_index/bm25_search 本地 BM25 检索。action=status/list/clear、train（需 task+dataset+name）、predict（需 task+name+texts，tabular 可带 rows 或 features）、ner_tag（需 name+texts）、bm25_index（需 dataset+name）、bm25_search（需 name+query）。模型和 BM25 索引可能含训练词表或原文，默认保存在本机 data/textml/，不会自动上传；clear 需 yes=true；数据格式详见 docs/TEXTML.md。",
     "inputSchema": {"type": "object", "properties": {
         "action": {"type": "string", "enum": ["status", "list", "clear", "train", "predict", "ner_tag", "eval", "vw_update", "bm25_index", "bm25_search"]},
         "task": {"type": "string", "enum": ["tfidf", "tfidf_linear", "fasttext", "tabular", "ner", "vw"]},
         "dataset": S, "name": S, "backend": S,
         "epochs": I, "epoch": I, "lr": {"type": "number"}, "l2": {"type": "number"},
         "min_df": I, "max_features": I, "char_ngrams": {"type": ["string", "array"]},
         "jieba": B, "include_word": B, "test_ratio": {"type": "number"}, "seed": I,
         "word_ngrams": I, "dim": I, "nbits": I,
         "text": S, "texts": {"type": "array", "items": S},
         "features": {"type": "object"}, "rows": {"type": "array", "items": {"type": "object"}},
         "query": S, "top_k": I, "k1": {"type": "number"}, "b": {"type": "number"}, "yes": B}}},
    {"name": "browser_batch",
     "description": "批量与声明式脚本工作流（v1.18）：一次调用按顺序执行多个既有动作（默认 compact 精简回执 + 聚合结果，显著降低一步一调用的 token/往返开销）。mode=batch(默认) 仅固定步骤序列；mode=script 支持 vars/${var}/as/set 与 when/if/repeat/foreach 声明式控制流（纯 JSON，不编译/不 eval 本地代码）。steps 内动作同 /action（另支持 open/close），但禁止 confirm/confirm_list 自我批准；命中不可逆动作时强制停止并返回 status=confirmation_required + confirm_id，须独立调用 browser_confirm approve 后把 confirm_token 放进该步骤重试。dry_run=true 仅校验结构；final_snapshot 可自动附带最终快照（snapshot）。本 MCP 工具不暴露任意本地代码执行；本地 Python 脚本仅通过 CLI `bk script run <file.py> --allow-code` 显式 opt-in。注意：批量编排不是沙箱，也不绕过站点条款与访问控制。",
     "inputSchema": {"type": "object", "properties": {
         "steps": {"type": "array", "items": {"type": "object"}, "description": "步骤数组；每步 {action, ...params, id?, on_error?}；script 模式还支持 when/as 与无 action 的 set/if/repeat/foreach 控制节点"},
         "mode": {"type": "string", "enum": ["batch", "script"]},
         "vars": {"type": "object", "description": "script 模式变量表（batch 模式不允许）"},
         "name": S, "profile": S, "compact": B,
         "on_error": {"type": "string", "enum": ["stop", "continue"]},
         "max_seconds": {"type": "number"}, "max_steps": I,
         "final_snapshot": {"type": ["boolean", "object"], "description": "true 或 {max_refs,max_text,include_text,include_frames,ax,max_ax_nodes}；false=不附带"},
         "dry_run": B}, "required": ["steps"]}},
    {"name": "browser_route",
     "description": "Geodesic 路线记忆【实验性功能 / experimental，暂不完善，参数与策略可能调整】：磁盘路线库不占 LLM 上下文，所有回执带 experimental=true。action=strategies/list/show/explain/run/distill/traces/evaluate/assign/policy_show/policy_evaluate/policy_promote/policy_rollback/remove/reset。strategies 列出 5 种学习策略与推荐项：ucb（默认，成本感知 UCB，当前最推荐）/thompson/epsilon_greedy/linucb/greedy。run：给 intent+url，可用 strategy 与 seed 切换策略；不带 steps 时按策略复用最佳路线并更新奖励统计（失败降权；带 context 同步更新 LinUCB），带 steps 时按显式步骤探索、独立 verify 通过后自动固化。每次复用自动写 decisions.jsonl 决策日志（脱敏 URL、含 propensity/verified/reward，供离线评估）。evaluate：对策略做离线/模拟评估，支持 dataset 路径或 samples；带 candidates[] 的样本做 simulated_replay 顺序模拟，只有日志动作/奖励/propensity 的样本做 DM/IPS/SNIPS/DR；输出 95% CI、相对 baseline 的配对 bootstrap p 值与 Bonferroni 校正。assign：按 unit+salt 哈希稳定分流 strategy，便于在线 A/B。policy_show/policy_evaluate/policy_promote/policy_rollback：管理默认策略与规则护栏（min_samples/min_reward_improvement/min_success_delta/显著性/Bonferroni/漂移），evaluate 满足全部护栏时可用 apply=true + yes=true 自动切换，并可 rollback。distill：把最近一次成功的 browser_batch/script 轨迹确定性参数化（fill/type/set 字面量与额外 URL 转 ${inputN}/${linkN} 占位符、不落盘字面量；upload 轨迹拒绝），再独立重放校验通过后固化；verify 省略会生成弱校验并在 distill.warnings 标注。traces 只列 daemon 内存中的轨迹元数据。remove/reset 需 yes=true。社区路线（本地优先+社区回退）：community_search/community_import/community_share/community_list/community_remove；包格式 geodesic.route-pack/v1，导入校验 checksum/私网，导出脱敏默认隐藏密钥；默认 BM25+轻量 char-ngram 向量+结构化检索并返回分项分数，自动回退仅用 intent 精确且 host/path 匹配的 compatible 路线。仅用于自有或获授权站点，不绕过登录/验证码/访问控制。",
     "inputSchema": {"type": "object", "properties": {
         "action": {"type": "string", "enum": ["strategies", "list", "show", "explain", "run", "distill", "traces", "evaluate", "assign", "policy_show", "policy_evaluate", "policy_promote", "policy_rollback", "remove", "reset", "community_search", "community_import", "community_share", "community_list", "community_remove"]},
         "strategy": {"type": "string", "enum": ["ucb", "thompson", "epsilon_greedy", "linucb", "greedy"],
                      "description": "实验性路线学习策略；默认 ucb（推荐），其余策略仅建议对比实验"},
         "seed": I,
         "intent": S, "url": S, "profile": S, "route_id": S, "host": S, "path_prefix": S, "name": S, "query": S, "file": S, "out": S, "author": S, "license": S, "pack_id": S, "replace": B, "top_k": I, "compatible_only": B, "route_ids": {"type": "array", "items": S}, "source": S,
         "steps": {"type": "array", "items": {"type": "object"}, "description": "探索步骤（run 可选）；省略则复用已有路线"},
         "verify": {"type": "object", "description": "独立成功校验器（require_ok/url_contains/title_contains/text_contains/*_regex/min_text_chars）"},
         "vars": {"type": "object", "description": "运行时变量（不落盘；不可覆盖 u/url/id/index）"},
         "trace_id": S, "limit": I, "max_seconds": {"type": "number"}, "max_steps": I,
         "no_learn": B, "dry_run": B, "compact": B, "yes": B,
         "dataset": S,
         "strategies": {"type": ["string", "array"], "items": S,
                        "description": "evaluate 用：策略列表或逗号分隔字符串；省略=全部 5 种"},
         "baseline": {"type": "string", "enum": ["ucb", "thompson", "epsilon_greedy", "linucb", "greedy"],
                      "description": "evaluate 对照基线（默认 ucb）"},
         "bootstrap": I,
         "unit": S,
         "variants": {"type": ["string", "array", "object"],
                      "description": "assign 用：ucb,greedy 或 ucb:50,greedy:50 / 对象权重"},
         "salt": S, "apply": B, "guardrails": {"type": "object", "description": "policy_evaluate 用：护栏覆盖"}, "reason": S}}},
    {"name": "browser_pipeline",
     "description": "Geodesic 并行流水线（一次调用/一次 daemon 请求完成多 job，最多 8 个隔离临时 profile worker，结束强制回收）：spec 为 pipeline 规格（jobs + steps 模板）或路线并行规格（mode=route，必填 intent；带 steps+可选 verify 则对各 job URL 并行探索并固化路线，省略 steps 则并行复用已学路线并更新统计）。路线并行属实验性功能（experimental），可选 strategy（默认 ucb）与 seed。每 job 独立超时、结果保序、on_error=continue/stop；路线并行结果含 route/verification/reward。dry_run=true 只校验。仅用于自有或获授权站点，不绕过登录/验证码/访问控制/付费墙/风控/限流。",
     "inputSchema": {"type": "object", "properties": {
         "spec": {"type": "object", "description": "pipeline 规格；路线并行【实验性】: {mode:\"route\", intent, jobs:[{id,url,vars?}], steps?, verify?, workers?, route_id?, path_prefix?, no_learn?, strategy?, seed?}"},
         "workers": I, "dry_run": B, "timeout": {"type": "number"}}, "required": ["spec"]}},
    {"name": "browser_mode",
     "description": "查看/切换运行模式：eco=边缘设备节能（Chromium 无头+禁图片/媒体/字体+小快照轻日志）；lite=绿色轻量（完全复用本机 Chrome/Edge，解压即用包默认）；heavy=重型武器（保留 profile 引擎，满配深快照/netlog/日志/媒体嗅探）。action=show(默认)/list/set；set 需给 mode，写入 config/runtime.json，新 open 生效（已开会话需 close 重开）。",
     "inputSchema": {"type": "object", "properties": {"action": {"type": "string", "enum": ["show", "list", "set"]},
                                                       "mode": {"type": "string", "enum": ["eco", "lite", "heavy"]}}}},
    {"name": "browser_trust",
     "description": "信任模式（默认关闭=不信任）：不信任时所有隐私内容（密钥/令牌、Cookie/登录态、账号密码/验证码、个人身份信息、支付/银行卡、表单输入值、URL 参数）在回执与自动注入中全部隐藏，导出登录态会被拦截。action=show(默认)/list/on/off/set；on 后可给 hide 指定仍要隐藏的类别（留空=全部可见）；set 只改 hide 不改开关。仅供调试，用完请 off。",
     "inputSchema": {"type": "object", "properties": {"action": {"type": "string", "enum": ["show", "list", "on", "off", "set"]},
                                                       "hide": {"type": "array", "items": {"type": "string",
                                                                                           "enum": list(privacy.CATEGORY_ORDER)}},
                                                       "reason": S}}},
    {"name": "browser_privacy",
     "description": "隐私引用库（v1.11）：不信任时 LLM 只看到 <bk:类型:格式头:h=加盐哈希> 引用（如 <bk:api_key:sk-***:h=9f2c1a7b3e02>），原值留在本地隐私库，只在 fill/type/fetch/inject 运行时注入。action=list(默认)/status/add/remove/clear/inject；add 建议给 value_env（环境变量名），也可给 value；inject 需要 ref（完整引用或 hash）+ target。",
     "inputSchema": {"type": "object", "properties": {
         "action": {"type": "string", "enum": ["list", "status", "add", "remove", "clear", "inject"]},
         "type": S, "value_env": S, "value": S, "fmt": S, "label": S,
         "ref": S, "target": S, "mode": {"type": "string", "enum": ["fill", "type"]}, "profile": S}}},
    {"name": "browser_preferences",
     "description": "本地偏好画像（v1.12，不联网/无遥测）：只扫描本地操作日志白名单非隐私字段（动作、时间、引擎、运行模式、下载 mode/format、成功/失败），学习个人使用偏好并给建议。绝不读取/保存 URL、页面内容、输入值、Cookie、凭据、文件名或错误原文。action=status(默认)/show/learn/apply/export/reset；apply 默认 dry-run，需 yes=true 才写入运行模式。",
     "inputSchema": {"type": "object", "properties": {
         "action": {"type": "string", "enum": ["status", "show", "learn", "apply", "export", "reset"]},
         "refresh": B, "include_signals": B, "yes": B, "mode": {"type": "string", "enum": ["eco", "lite", "heavy"]},
         "half_life_days": {"type": "number"}, "window_days": {"type": "number"}, "out": S}}},
    {"name": "browser_plugin",
     "description": "插件生态与本地优先插件市场（v1.14）：适配 agent gjb 现有工具/脚本 + 第三方 Chromium 扩展（Manifest V2/V3，本地目录/zip/crx/生态 id/chrome:extid）+ Userscripts（Tampermonkey/Greasemonkey .user.js）。action=status/list/search/index/info/install/remove/enable/disable/run/new/validate/doctor/hooks/hook/registry_*/extension_list/extension_discover/extension_inspect/extension_install/extension_attach/extension_detach/userscript_list/userscript_discover/userscript_inspect/userscript_install/userscript_attach/userscript_detach/ecosystem。扩展 attach 后仅在 chromium profile 会话内通过 --load-extension 加载；userscript attach 后通过 add_init_script 按 @match/@run-at 注入。安全：不自动下载/执行；远程安装需 yes=true 且默认禁用；hooks 默认关闭；扩展/脚本只从你信任的来源安装。",
     "inputSchema": {"type": "object", "properties": {
         "action": {"type": "string", "enum": ["status", "list", "search", "index", "info", "install", "remove", "enable", "disable", "run", "new", "validate", "doctor", "hooks", "hook", "registry_list", "registry_add", "registry_remove", "registry_update", "ecosystem", "extension_list", "extension_discover", "extension_inspect", "extension_install", "extension_attach", "extension_detach", "userscript_list", "userscript_discover", "userscript_inspect", "userscript_install", "userscript_attach", "userscript_detach"]},
         "id": S, "source": S, "query": S, "category": S, "tag": S, "limit": I, "include_ecosystem": B, "all": B, "enabled": B,
         "yes": B, "force": B, "enable": B, "args": {"type": "array", "items": S}, "timeout": {"type": "number"},
         "stdin": S, "event": S, "payload": {"type": "object"}, "on": B, "url": S, "kind": S, "out": S, "description": S, "path": S,
         "browser": B, "no_browser": B, "profile": S, "detach": B}}},
    {"name": "browser_manage",
     "description": "统一管理系统（v1.15）：统一管理插件/生态适配器/Chromium 扩展/用户脚本/站点适配规则。action=overview(默认)/status/list/show/enable/disable/remove/attach/detach/health/doctor/report/disclaimer。list 按 type=all/plugin/extension/userscript/site 过滤；remove 需 yes=true；extension/userscript attach 需 profile；site-rule 按域名全局生效无需 attach。report 生成离线单文件 HTML 仪表盘（无脚本/无外链/无网络，仅元数据）。风险标签仅为提示，不是沙箱。",
     "inputSchema": {"type": "object", "properties": {
         "action": {"type": "string", "enum": ["overview", "status", "list", "show", "enable", "disable", "remove", "attach", "detach", "health", "doctor", "report", "disclaimer"]},
         "id": S, "type": S, "status": S, "query": S, "all": B, "profile": S, "yes": B, "out": S}}},
    {"name": "browser_ecosystem",
     "description": "生态优化闭环与声明式站点适配规则（v1.15）：本地非隐私反馈（仅域名+动作计数，无路径/正文/凭据）→ 站点特化提案 → 审核 → 本地启用 → 导出社区 pack → 订阅方一键 sync 更新（自动校验 sha256/严格 schema/备份/可回滚）。action=status/disclaimer/site_list/site_show/site_match/site_enable/site_disable/site_remove/site_validate/site_install/feed_list/feed_add/feed_remove/sync/rollback/import_pack/export_pack/feedback_collect/feedback_add/feedback_summary/propose/proposals/proposal_show/proposal_edit/approve/reject/publish。规则纯声明式 JSON（等待选择器/流程提示/节奏上限/只读探测），禁止 script/eval/inject/command 等可执行字段；只用于已授权访问与界面兼容，不绕过登录/CAPTCHA/访问控制；远程同步/导入需 yes=true，社区规则默认禁用（enable=true 才启用）。",
     "inputSchema": {"type": "object", "properties": {
         "action": {"type": "string", "enum": ["status", "disclaimer", "site_list", "site_show", "site_match", "site_enable", "site_disable", "site_remove", "site_validate", "site_install", "feed_list", "feed_add", "feed_remove", "sync", "rollback", "import_pack", "export_pack", "feedback_collect", "feedback_add", "feedback_summary", "propose", "proposals", "proposal_show", "proposal_edit", "approve", "reject", "publish"]},
         "id": S, "url": S, "feed_url": S, "site": S, "domain": S, "kind": S, "base": S, "title": S, "note": S,
         "path": S, "source": S, "out": S, "status": S, "ids": {"type": "array", "items": S},
         "rule": {"type": "object"}, "patch": {"type": "object"}, "sets": {"type": "object"}, "details": {"type": "object"},
         "days": I, "limit": I, "timeout": {"type": "number"},
         "generic": B, "yes": B, "enable": B, "force": B, "dry_run": B}}},
    {"name": "doctor", "description": "环境自检：引擎、内核、环境参数模型、Chrome、守护进程、配置状态；按当前运行模式判断 ok。", "inputSchema": {"type": "object", "properties": {}}},
]

# v1.23：MCP 静态工具集裁剪。必须在进程启动时选定，会话中途不切换，避免 tools 前缀变化导致 prompt cache miss。
CORE_TOOL_NAMES = (
    "browser_open", "browser_close", "browser_sessions", "browser_goto", "browser_snapshot",
    "browser_text", "browser_click", "browser_fill", "browser_type", "browser_press",
    "browser_scroll", "browser_wait", "browser_batch", "browser_confirm", "browser_guard",
)


def select_tools(mode=None):
    """BK_MCP_TOOLS=core 返回精简工具集（其余动作走 browser_batch）；full（默认）返回全部。"""
    m = str(mode if mode is not None else os.environ.get("BK_MCP_TOOLS", "full")).strip().lower()
    if m in ("core", "slim", "minimal"):
        return [t for t in TOOLS if t.get("name") in CORE_TOOL_NAMES]
    return list(TOOLS)


def call_tool(name, args):
    prof = args.get("profile") or "default"
    if name == "browser_open":
        eph = bool(args.get("ephemeral"))
        prof_arg = args.get("profile")
        if eph and not (isinstance(prof_arg, str) and prof_arg.strip()):
            prof_arg = None
        return client.api_open(profile=prof_arg if (prof_arg is not None or eph) else "default", url=args.get("url"),
                               engine=args.get("engine"), headless=args.get("headless"), proxy=args.get("proxy"),
                               fallback=args.get("fallback"), allow_local_file=bool(args.get("allow_local_file")),
                               ephemeral=eph)
    if name == "browser_close":
        return client.api_close(prof, force=bool(args.get("force")))
    if name == "browser_sessions":
        client.ensure_daemon()
        return client.api_sessions()
    action_map = {
        "browser_fetch": ("fetch", {"url": args.get("url"), "engine": args.get("engine") or "http",
                                    "method": args.get("method") or "GET", "impersonate": args.get("impersonate"),
                                    "proxy": args.get("proxy"), "timeout": args.get("timeout"),
                                    "headers": args.get("headers"), "params": args.get("params"),
                                    "data": args.get("data"), "json_body": args.get("json_body"),
                                    "out": args.get("out"), "queries": args.get("queries"),
                                    "limit": args.get("limit"), "show_html": args.get("show_html"),
                                    "max_chars": args.get("max_chars"), "wait_until": args.get("wait_until"),
                                    "wait_ms": args.get("wait_ms"), "obey_robots": args.get("obey_robots")}),
        "browser_goto": ("goto", {"url": args.get("url"), "wait_until": args.get("wait_until"),
                                  "challenge_wait": args.get("challenge_wait"),
                                  "hydration_wait": args.get("hydration_wait"),
                                  "allow_local_file": args.get("allow_local_file")}),
        "browser_snapshot": ("snapshot", {"max_refs": args.get("max_refs"), "max_text": args.get("max_text"),
                                          "include_text": args.get("include_text"),
                                          "text_offset": args.get("text_offset")}),
        "browser_click": ("click", {"target": args.get("target"), "button": args.get("button"),
                                    "click_count": args.get("click_count"),
                                    "risk": args.get("risk"), "confirm_token": args.get("confirm_token")}),
        "browser_hover": ("hover", {"target": args.get("target")}),
        "browser_hold": ("hold", {"target": args.get("target"), "hold_ms": args.get("hold_ms"),
                                  "button": args.get("button"), "jitter": args.get("jitter"),
                                  "risk": args.get("risk"), "confirm_token": args.get("confirm_token")}),
        "browser_drag": ("drag", {"target": args.get("target"), "to_target": args.get("to_target"),
                                  "to_x": args.get("to_x"), "to_y": args.get("to_y"),
                                  "dx": args.get("dx"), "dy": args.get("dy"),
                                  "steps": args.get("steps"), "duration_ms": args.get("duration_ms"),
                                  "button": args.get("button"), "jitter": args.get("jitter"),
                                  "risk": args.get("risk"), "confirm_token": args.get("confirm_token")}),
        "browser_select": ("select", {"target": args.get("target"), "values": args.get("values"),
                                      "label": args.get("label"), "index": args.get("index"),
                                      "risk": args.get("risk"), "confirm_token": args.get("confirm_token")}),
        "browser_upload": ("upload", {"target": args.get("target"), "files": args.get("files"),
                                      "risk": args.get("risk"), "confirm_token": args.get("confirm_token")}),
        "browser_fill": ("fill", {"target": args.get("target"), "value": args.get("value"),
                                  "risk": args.get("risk"), "confirm_token": args.get("confirm_token")}),
        "browser_type": ("type", {"target": args.get("target"), "text": args.get("text"),
                                  "risk": args.get("risk"), "confirm_token": args.get("confirm_token")}),
        "browser_dialog": ("dialog", {"mode": args.get("mode"), "prompt_text": args.get("prompt_text"),
                                      "clear": args.get("clear")}),
        "browser_downloads": ("downloads", {"wait_seconds": args.get("wait_seconds")}),
        "browser_netlog": ("netlog", {"limit": args.get("limit"), "filter": args.get("filter"),
                                      "resource_type": args.get("resource_type"), "clear": args.get("clear")}),
        "browser_cookies": ("cookies", {"cookie_action": args.get("action"), "urls": args.get("urls"),
                                        "cookies": args.get("cookies"), "name": args.get("name"),
                                        "value": args.get("value"), "url": args.get("url"),
                                        "domain": args.get("domain"), "path": args.get("path"),
                                        "http_only": args.get("http_only"), "secure": args.get("secure"),
                                        "same_site": args.get("same_site")}),
        "browser_press": ("press", {"key": args.get("key"), "risk": args.get("risk"),
                                    "confirm_token": args.get("confirm_token")}),
        "browser_scroll": ("scroll", {"direction": args.get("direction"), "amount": args.get("amount")}),
        "browser_wait": ("wait", {"seconds": args.get("seconds"), "selector": args.get("selector"), "text": args.get("text")}),
        "browser_text": ("text", {"max_chars": args.get("max_chars"), "offset": args.get("offset")}),
        "browser_eval": ("eval", {"script": args.get("script"), "risk": args.get("risk"),
                                  "confirm_token": args.get("confirm_token")}),
        "browser_wait_clear": ("wait_clear", {"timeout": args.get("timeout"), "interval": args.get("interval")}),
        "browser_screenshot": ("screenshot", {"path": args.get("path"), "full_page": args.get("full_page")}),
        "browser_tabs": ("tabs", {"tab_action": args.get("action"), "index": args.get("index"), "url": args.get("url")}),
        "browser_captcha": ("captcha", {"action_kind": args.get("action") or "scan", "captcha_type": args.get("type"),
                                        "provider": args.get("provider"), "kind": args.get("kind"),
                                        "sitekey": args.get("sitekey"), "url": args.get("url"),
                                        "page_action": args.get("page_action"), "invisible": args.get("invisible"),
                                        "proxy": args.get("proxy"), "task_type": args.get("task_type"),
                                        "timeout": args.get("timeout"), "no_inject": args.get("no_inject"),
                                        "target": args.get("target"), "fill_target": args.get("fill_target")}),
        "browser_export_state": ("export_state", {"path": args.get("path")}),
        "browser_import_state": ("import_state", {"path": args.get("path")}),
        "browser_export_cookies": ("export_cookies", {"path": args.get("path"), "format": args.get("format")}),
    }
    if name in action_map:
        act, params = action_map[name]
        return client.api_action(prof, act, **{k: v for k, v in params.items() if v is not None})
    if name == "browser_back":
        return client.api_action(prof, args.get("action") or "back")
    if name == "browser_download":
        urls = list(args.get("urls") or [])
        if args.get("url"):
            urls.insert(0, args["url"])
        mode = args.get("mode") or "auto"
        if mode == "caps":
            return downloader.caps()
        if mode == "doctor":
            return downloader.doctor()
        if mode in ("probe", "format", "magic"):
            return downloader.probe_files(urls)
        if mode in ("sniff", "sniffer"):
            sn_profile = args.get("profile") or "default"
            sn_common = dict(kind=args.get("kind"), include_all=bool(args.get("all")),
                             limit=args.get("limit") or 30)
            if args.get("download") or args.get("pick") is not None or args.get("candidate"):
                return downloader.sniff_download(
                    sn_profile, pick=args.get("pick") or 1, candidate=args.get("candidate"),
                    use_cookies=bool(args.get("use_cookies")),
                    cookies=args.get("cookies"), cookie=args.get("cookie"), no_cookies=bool(args.get("no_cookies")),
                    proxy=args.get("proxy"), out=args.get("out"), format=args.get("format"), name=args.get("name"),
                    quality=args.get("quality"), headers=args.get("headers"), insecure=bool(args.get("insecure")),
                    engine=args.get("engine"), dry_run=bool(args.get("dry_run")),
                    allow_outside=bool(args.get("allow_outside")), timeout=args.get("timeout"),
                    backend=args.get("backend"), **sn_common)
            return downloader.sniff(sn_profile, **sn_common)
        return downloader.run(mode, urls, profile=args.get("profile"), cookies=args.get("cookies"),
                              cookie=args.get("cookie"), proxy=args.get("proxy"), out=args.get("out"),
                              format=args.get("format"), name=args.get("name"), quality=args.get("quality"),
                              headers=args.get("headers"), insecure=bool(args.get("insecure")),
                              engine=args.get("engine"), dry_run=bool(args.get("dry_run")),
                              allow_outside=bool(args.get("allow_outside")),
                              timeout=args.get("timeout"), no_cookies=bool(args.get("no_cookies")),
                              use_cookies=bool(args.get("use_cookies")), backend=args.get("backend"))
    if name == "profile_list":
        doc = config.load_profiles_doc()
        return {"ok": True, "default_profile": doc["default_profile"], "profiles": doc["profiles"]}
    if name == "profile_create":
        prof_cfg = config.create_profile(args["name"], engine=args.get("engine"), os=args.get("os"),
                                         locale=args.get("locale"), timezone=args.get("timezone"), headless=args.get("headless"), proxy=args.get("proxy"),
                                         fallback=args.get("fallback"))
        return {"ok": True, "created": args["name"], "config": prof_cfg}
    if name == "profile_delete":
        return config.delete_profile(args["name"], purge=bool(args.get("purge")))
    if name == "profile_show":
        return {"ok": True, "profile": args["name"], "config": config.get_profile(args["name"])}
    if name == "profile_set":
        changes = {k: args.get(k) for k in ("engine", "os", "locale", "timezone", "proxy", "fallback", "headless", "block_webrtc", "user_agent", "notes")
                   if args.get(k) is not None}
        if not changes:
            return {"ok": False, "error": "没有要修改的字段"}
        return {"ok": True, "updated": args["name"], "config": config.update_profile(args["name"], **changes)}
    if name == "proxy_list":
        h = args.get("healthy")
        return proxy_pool.list_proxies(healthy=h, label=args.get("label"))
    if name == "proxy_add":
        return proxy_pool.add_proxy(args["url"], label=args.get("label", ""), region=args.get("region", ""), pid=args.get("id"))
    if name == "proxy_import":
        return proxy_pool.import_proxies(args["text"], label=args.get("label", ""), region=args.get("region", ""),
                                         prefix=args.get("prefix") or "p", source_name="mcp")
    if name == "proxy_remove":
        return proxy_pool.remove_proxy(args["id"])
    if name == "proxy_enable":
        return proxy_pool.set_disabled(args["id"], False)
    if name == "proxy_disable":
        return proxy_pool.set_disabled(args["id"], True)
    if name == "proxy_test":
        return proxy_pool.test_all(args.get("id"), concurrency=int(args.get("concurrency") or 8),
                                   timeout=int(args.get("timeout") or 12), only_unhealthy=bool(args.get("only_unhealthy")))
    if name == "proxy_rotate":
        return proxy_pool.rotate(args.get("profile"))
    if name == "proxy_mode":
        return proxy_pool.set_mode(args["mode"])
    if name == "proxy_pull":
        return proxy_sources.pull_free(args.get("source", "auto"), limit=int(args.get("limit", 10)),
                                       timeout=int(args.get("timeout", 8)), save=not args.get("dry_run"),
                                       enable=bool(args.get("enable")))
    if name == "browser_guard":
        act = args.get("action") or "status"
        if act == "mode":
            scope = args.get("scope") or ("profile" if args.get("profile") else "global")
            return client.api_action(prof, "prompt_guard_mode",
                                     mode=args.get("value") or args.get("mode"), scope=scope)
        if act == "reset":
            if args.get("yes") is not True:
                return {"ok": False, "code": "CONFIRM_YES_REQUIRED",
                        "error": "清除提示词注入 taint 需显式 yes=true"}
            return client.api_action(prof, "prompt_guard_reset", yes=True)
        if act == "scan":
            kw = {"max_text": int(args["max_text"])} if args.get("max_text") is not None else {}
            return client.api_action(prof, "prompt_guard_scan", **kw)
        return client.api_action(prof, "prompt_guard_status")
    if name == "browser_fingerprint":
        if args.get("action") == "audit":
            return client.api_action(prof, "fingerprint_audit", online=bool(args.get("online")),
                                     only=args.get("only"), timeout=args.get("timeout", 20))
        return client.api_action(prof, "fingerprint", no_record=(args.get("record") is False))
    if name == "browser_engine":
        act = args.get("action") or "health"
        if act == "matrix":
            return engine_health.matrix()
        if act == "history":
            hist = engine_health.load_history(prof, limit=args.get("limit") or 20)
            return {"ok": True, "profile": prof, "count": len(hist), "history": hist,
                    "summary": engine_health.summarize(prof),
                    "privacy": "仅本地摘要；不含 URL/标题/页面正文/signals"}
        if args.get("check"):
            rep = client.api_action(prof, "fingerprint", no_record=(args.get("record") is False))
            if not rep.get("ok"):
                return rep
            h = engine_health.health(prof)
            h["check"] = engine_health.brief(prof, report=rep)
            return h
        return engine_health.health(prof)
    if name == "browser_confirm":
        act = args.get("action") or "pending"
        if act == "clear":
            return safety.clear()
        if act == "approve":
            return safety.approve_confirmation(args.get("confirm_id"), yes=bool(args.get("yes")))
        return safety.list_pending()
    if name == "browser_telemetry":
        act = args.get("action") or "status"
        if act == "on":
            return telemetry.set_enabled(True)
        if act == "off":
            return telemetry.set_enabled(False)
        if act == "report":
            return telemetry.report(days=args.get("days") or telemetry.DEFAULT_DAYS)
        if act == "clear":
            return telemetry.clear_events(yes=bool(args.get("yes")))
        return telemetry.status()
    if name == "browser_dataset":
        act = args.get("action") or "status"
        if act == "on":
            return dataset.set_enabled(True)
        if act == "off":
            return dataset.set_enabled(False)
        if act == "probe":
            return dataset.probe_url(args.get("url") or "", samples=args.get("samples") or dataset.DEFAULT_PROBE_SAMPLES,
                                     max_bytes=args.get("max_bytes") or dataset.DEFAULT_PROBE_MAX_BYTES,
                                     bandwidth_bytes=args.get("bandwidth_bytes", dataset.DEFAULT_BANDWIDTH_BYTES),
                                     timeout=args.get("timeout") or dataset.DEFAULT_TIMEOUT)
        if act == "clean":
            return dataset.clean_records(share=bool(args.get("share")), limit=args.get("limit"))
        if act == "export":
            return dataset.export_bundle(out_dir=args.get("out"), share=not bool(args.get("share") is False),
                                         limit=args.get("limit"), use_llm=bool(args.get("llm")),
                                         repo=args.get("repo"))
        if act == "list":
            recs = dataset.load_records(limit=args.get("limit") or 20, kind=args.get("kind"))
            return {"ok": True, "count": len(recs), "records": recs}
        if act == "clear":
            return dataset.clear_records(yes=bool(args.get("yes")))
        return dataset.status()
    if name == "browser_textml":
        act = args.get("action") or "status"
        task = (args.get("task") or "").strip().lower()
        if act == "status":
            return textml.status()
        if act == "list":
            return textml.list_models()
        if act == "clear":
            return textml.clear(yes=bool(args.get("yes")))
        if act == "bm25_index":
            if not args.get("dataset") or not args.get("name"):
                return {"ok": False, "experimental": True, "code": "BAD_ARGS", "error": "bm25_index 需要 dataset 与 name"}
            return textml.index_bm25(
                args["dataset"], name=args["name"], k1=args.get("k1", 1.5), b=args.get("b", 0.75),
                char_ngrams=args.get("char_ngrams", "2,3"), use_jieba=bool(args.get("jieba")))
        if act == "bm25_search":
            if not args.get("name") or not args.get("query"):
                return {"ok": False, "experimental": True, "code": "BAD_ARGS", "error": "bm25_search 需要 name 与 query"}
            return textml.search_bm25(args["name"], args["query"], top_k=int(args.get("top_k") or 5))
        if act in ("eval", "vw_update"):
            return textml.mcp_eval_update(act, args)
        if act == "train":
            if not task or not args.get("dataset") or not args.get("name"):
                return {"ok": False, "experimental": True, "code": "BAD_ARGS",
                        "error": "train 需要 task(tfidf/fasttext/tabular/ner/vw)、dataset 与 name"}
            kw = {}
            for k in ("backend", "epochs", "lr", "l2", "min_df", "max_features", "seed",
                      "test_ratio", "epoch", "word_ngrams", "dim", "nbits"):
                if args.get(k) is not None:
                    kw[k] = args[k]
            if args.get("char_ngrams") is not None:
                kw["char_ngrams"] = args["char_ngrams"]
            if args.get("jieba") is not None:
                kw["use_jieba"] = bool(args.get("jieba"))
            if args.get("include_word") is not None:
                kw["include_word"] = bool(args.get("include_word"))
            if task in ("ner",):
                kw = {k: v for k, v in kw.items() if k in ("epochs", "seed", "backend", "test_ratio")}
            if task in ("fasttext",):
                kw = {k: v for k, v in kw.items() if k in ("backend", "epochs", "lr", "seed", "epoch", "word_ngrams", "dim", "nbits")}
            if task in ("vw", "vowpalwabbit"):
                kw = {k: v for k, v in kw.items() if k in ("backend", "epochs", "lr", "seed", "nbits")}
            return textml.train_task(task, args["dataset"], args["name"], **kw)
        if act in ("predict", "ner_tag", "tag"):
            if not task and act in ("ner_tag", "tag"):
                task = "ner"
            if not task or not args.get("name"):
                return {"ok": False, "experimental": True, "code": "BAD_ARGS",
                        "error": "predict 需要 task 与 name"}
            texts = []
            if isinstance(args.get("texts"), list):
                texts.extend(str(x) for x in args["texts"])
            if args.get("text") is not None:
                texts.append(str(args["text"]))
            rows = args.get("rows") if isinstance(args.get("rows"), list) else None
            if task in ("tabular", "table"):
                if rows is None:
                    rows = [{"text": t, "features": args.get("features") if isinstance(args.get("features"), dict) else {}} for t in texts]
                if not rows:
                    return {"ok": False, "experimental": True, "code": "BAD_ARGS",
                            "error": "tabular predict 需要 texts 或 rows"}
                if not texts:
                    texts = [str(r.get("text") or "") for r in rows if isinstance(r, dict)]
                return textml.predict_task(task, args["name"], texts, rows=rows)
            if not texts:
                return {"ok": False, "experimental": True, "code": "BAD_ARGS",
                        "error": "predict 需要 texts 或 text"}
            return textml.predict_task(task, args["name"], texts)
        return {"ok": False, "experimental": True, "code": "BAD_ACTION",
                "error": f"未知 action: {act}",
                "hint": "status/list/clear/train/predict/ner_tag/eval/vw_update/bm25_index/bm25_search"}
    if name == "browser_batch":
        mode = args.get("mode") or "batch"
        steps = args.get("steps")
        spec = {"steps": steps if isinstance(steps, list) else []}
        for k in ("name", "vars", "final_snapshot"):
            if args.get(k) is not None:
                spec[k] = args[k]
        return client.api_batch(spec, profile=args.get("profile"), mode=mode,
                                compact=args.get("compact"), on_error=args.get("on_error"),
                                max_seconds=args.get("max_seconds"), max_steps=args.get("max_steps"),
                                dry_run=bool(args.get("dry_run")))
    if name == "browser_route":
        payload = {k: v for k, v in args.items() if v is not None}
        payload["action"] = payload.get("action") or "list"
        if "yes" in payload:
            payload["yes"] = bool(payload["yes"])
        if "dry_run" in payload:
            payload["dry_run"] = bool(payload["dry_run"])
        if "no_learn" in payload:
            payload["no_learn"] = bool(payload["no_learn"])
        if "compact" in payload:
            payload["compact"] = bool(payload["compact"])
        try:
            return client.api_route(payload)
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "code": "ROUTE_MCP_ERROR", "error": f"{type(e).__name__}: {e}",
                    "hint": "检查 daemon 是否可用（bk doctor）；bk route list / bk route traces 排查。"}
    if name == "browser_pipeline":
        spec = args.get("spec")
        try:
            return client.api_pipeline(spec if isinstance(spec, dict) else {},
                                       workers=args.get("workers"),
                                       dry_run=bool(args.get("dry_run")),
                                       timeout=args.get("timeout"))
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "code": "PIPELINE_MCP_ERROR", "error": f"{type(e).__name__}: {e}",
                    "hint": "检查 daemon 是否可用；或 dry_run=true 先校验 spec。"}
    if name == "browser_mode":
        act = args.get("action") or "show"
        if act == "list":
            return modes.list_modes()
        if act == "set":
            try:
                return modes.set_active_mode(args.get("mode"))
            except Exception as e:  # noqa: BLE001
                return {"ok": False, "error": str(e), "hint": "browser_mode action=list 查看可选模式"}
        return modes.describe()
    if name == "browser_trust":
        act = args.get("action") or "show"
        try:
            if act == "on":
                res = privacy.set_trust(enabled=True, hide=args.get("hide") or [])
                if args.get("reason"):
                    res["reason"] = str(args["reason"])[:200]
                return res
            if act == "off":
                return privacy.set_trust(enabled=False)
            if act == "set":
                return privacy.set_trust(enabled=None, hide=args.get("hide") if args.get("hide") is not None else [])
            return privacy.describe()
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "error": str(e),
                    "hint": f"类别可选: {', '.join(privacy.CATEGORY_ORDER)}；例：browser_trust action=on hide=[\"personal\",\"payment\"]"}
    if name == "browser_privacy":
        act = args.get("action") or "list"
        try:
            if act == "list":
                return privacy_vault.list_entries()
            if act == "status":
                return privacy_vault.status()
            if act == "add":
                val = args.get("value")
                src = "arg:value"
                if args.get("value_env"):
                    val = os.environ.get(str(args["value_env"]))
                    src = "env:" + str(args["value_env"])
                    if val is None:
                        return {"ok": False, "code": "ENV_NOT_SET", "error": f"环境变量 {args['value_env']} 未设置"}
                if val is None or val == "":
                    return {"ok": False, "code": "MISSING_VALUE",
                            "error": "browser_privacy add 需要 value_env 或 value",
                            "hint": "推荐给 value_env（环境变量名），避免模型上下文出现明文"}
                res = privacy_vault.add(type_=args.get("type") or "secret", value=val,
                                        fmt=args.get("fmt"), label=args.get("label") or "")
                res["value_source"] = src
                return res
            if act == "remove":
                ref = args.get("ref") or args.get("h") or args.get("token")
                if not ref:
                    return {"ok": False, "code": "BAD_REF", "error": "remove 需要 ref"}
                return privacy_vault.remove(ref)
            if act == "clear":
                return privacy_vault.clear()
            if act == "inject":
                ref = args.get("ref") or args.get("h") or args.get("token")
                target = args.get("target")
                if not ref or not target:
                    return {"ok": False, "code": "MISSING_ARG", "error": "inject 需要 ref 和 target"}
                token = privacy_vault.token_for_ref(ref)
                mode = args.get("mode") or "fill"
                if mode == "type":
                    return client.api_action(prof, "type", target=target, text=token)
                return client.api_action(prof, "fill", target=target, value=token)
            return {"ok": False, "error": f"未知 browser_privacy action: {act}"}
        except privacy_vault.VaultError as e:
            return {"ok": False, "code": e.code, "error": e.message}
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "error": f"{type(e).__name__}: {e}"}
    if name == "browser_preferences":
        act = args.get("action") or "status"
        try:
            if act == "learn":
                doc = preferences.learn(half_life_days=args.get("half_life_days") or preferences.DEFAULT_HALF_LIFE_DAYS,
                                        window_days=args.get("window_days") or preferences.DEFAULT_WINDOW_DAYS)
                doc.update({"ok": True, "local_only": True, "path": str(preferences.pref_path()),
                            "hint": "本地偏好画像已更新；不联网、不含隐私原文；应用模式建议前先 dry-run。"})
                return doc
            if act == "show":
                inc = args.get("include_signals")
                return preferences.show(refresh=bool(args.get("refresh")),
                                        include_signals=True if inc is None else bool(inc))
            if act == "apply":
                return preferences.apply(mode=args.get("mode"), yes=bool(args.get("yes")))
            if act == "export":
                return preferences.export(args.get("out"))
            if act == "reset":
                return preferences.reset(yes=bool(args.get("yes")))
            return preferences.status()
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "error": f"{type(e).__name__}: {e}",
                    "hint": "browser_preferences action=status/learn 重试；数据仅在本机 data/preferences.json"}
    if name == "browser_plugin":
        act = args.get("action") or "status"
        try:
            if act == "status":
                return plugins.status()
            if act == "list":
                return plugins.list_plugins(include_all=bool(args.get("all")), enabled_only=bool(args.get("enabled")),
                                            category=args.get("category"))
            if act == "search":
                return plugins.search(args.get("query") or "", category=args.get("category"), tag=args.get("tag"),
                                      limit=int(args.get("limit") or 15),
                                      include_ecosystem=args.get("include_ecosystem") is not False)
            if act == "index":
                return plugins.marketplace_index(category=args.get("category"), out_path=args.get("out"))
            if act == "info":
                return plugins.info(args.get("id"))
            if act == "install":
                return plugins.install(args.get("source") or args.get("id"), pid=args.get("id") if args.get("source") else None,
                                       yes=bool(args.get("yes")), enable=bool(args.get("enable")), force=bool(args.get("force")))
            if act == "remove":
                return plugins.remove_plugin(args.get("id"), yes=bool(args.get("yes")))
            if act == "enable":
                return plugins.enable_plugin(args.get("id"))
            if act == "disable":
                return plugins.disable_plugin(args.get("id"))
            if act == "run":
                stdin = args.get("stdin")
                return plugins.run_plugin(args.get("id"), args=args.get("args") or [], stdin=stdin,
                                          timeout=float(args.get("timeout") or 60), profile=args.get("profile"))
            if act == "new":
                return plugins.scaffold(args.get("id"), kind=args.get("kind") or "script",
                                        category=args.get("category") or "utility", out=args.get("out"),
                                        description=args.get("description") or "", force=bool(args.get("force")))
            if act == "validate":
                return plugins.validate(args.get("path") or args.get("id"))
            if act == "doctor":
                return plugins.doctor()
            if act == "hooks":
                if args.get("on") is None:
                    cfg = plugins.load_config()
                    return {"ok": True, "hooks_auto": bool(cfg.get("hooks_auto")),
                            "hook_plugins": [{"id": r["id"], "hooks": r.get("hooks")} for r in
                                             plugins.installed_plugins(True, False) if r.get("hooks")]}
                return plugins.set_hooks(bool(args.get("on")))
            if act == "hook":
                return plugins.dispatch(args.get("event"), payload=args.get("payload") or {},
                                        timeout=float(args.get("timeout") or 5), force=True)
            if act == "registry_list":
                return plugins.registry_list()
            if act == "registry_add":
                return plugins.registry_add(args.get("url"))
            if act == "registry_remove":
                return plugins.registry_remove(args.get("url") or args.get("id"))
            if act == "registry_update":
                return plugins.registry_update()
            if act == "ecosystem":
                return plugins.ecosystem_overview()
            if act == "extension_list":
                return plugins.extension_list(include_browser=bool(args.get("browser")),
                                              limit=int(args.get("limit") or 150))
            if act == "extension_discover":
                return plugins.discover_local_extensions(include_browser=not bool(args.get("no_browser")),
                                                         limit=int(args.get("limit") or 150))
            if act == "extension_inspect":
                return plugins.extension_inspect(args.get("source") or args.get("path") or args.get("id"))
            if act == "extension_install":
                return plugins.extension_install(args.get("source") or args.get("id"),
                                                 pid=args.get("id") if args.get("source") else None,
                                                 enable=bool(args.get("enable")), force=bool(args.get("force")),
                                                 yes=bool(args.get("yes")))
            if act in ("extension_attach", "extension_detach"):
                return plugins.extension_attach(args.get("id"), profile=args.get("profile") or "default",
                                                detach=(act == "extension_detach" or bool(args.get("detach"))))
            if act == "userscript_list":
                return plugins.userscript_list(include_ecosystem=not bool(args.get("no_ecosystem")))
            if act == "userscript_discover":
                found = plugins.discover_ecosystem_userscripts(limit=int(args.get("limit") or 80))
                return {"ok": True, "count": len(found), "userscripts": found}
            if act == "userscript_inspect":
                return plugins.inspect_userscript(args.get("source") or args.get("path") or args.get("id"))
            if act == "userscript_install":
                return plugins.userscript_install(args.get("source") or args.get("id"),
                                                   pid=args.get("id") if args.get("source") else None,
                                                   enable=bool(args.get("enable")), force=bool(args.get("force")),
                                                   yes=bool(args.get("yes")))
            if act in ("userscript_attach", "userscript_detach"):
                return plugins.userscript_attach(args.get("id"), profile=args.get("profile") or "default",
                                                 detach=(act == "userscript_detach" or bool(args.get("detach"))))
            return {"ok": False, "code": "PLUGIN_UNKNOWN_ACTION", "error": f"未知 browser_plugin action: {act}"}
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "code": "PLUGIN_MCP_ERROR", "error": f"{type(e).__name__}: {e}",
                    "hint": "browser_plugin action=status/doctor 排查；详见 docs/PLUGINS.md"}
    if name == "browser_manage":
        act = args.get("action") or "overview"
        try:
            if act in ("overview", "status"):
                return eco_manager.overview()
            if act == "list":
                return eco_manager.list_all(kind=args.get("type") or args.get("kind") or "all",
                                            status=args.get("status"), query=args.get("query"),
                                            include_all=bool(args.get("all")))
            if act == "show":
                return eco_manager.show(args.get("id"))
            if act == "enable":
                return eco_manager.enable(args.get("id"))
            if act == "disable":
                return eco_manager.disable(args.get("id"))
            if act == "remove":
                return eco_manager.remove(args.get("id"), yes=bool(args.get("yes")))
            if act in ("attach", "detach"):
                return eco_manager.attach(args.get("id"), profile=args.get("profile") or "default",
                                          detach=(act == "detach" or bool(args.get("detach"))))
            if act in ("health", "doctor"):
                return eco_manager.health()
            if act == "report":
                return eco_manager.render_report(out=args.get("out"))
            if act == "disclaimer":
                return {"ok": True, "disclaimer": eco_common.disclaimer()}
            return {"ok": False, "code": "MANAGE_UNKNOWN_ACTION", "error": f"未知 browser_manage action: {act}"}
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "code": "MANAGE_MCP_ERROR", "error": f"{type(e).__name__}: {e}",
                    "hint": "browser_manage action=overview/health 排查；详见 docs/ECOSYSTEM.md"}
    if name == "browser_ecosystem":
        act = args.get("action") or "status"
        try:
            if act == "status":
                return eco_feedback.eco_status()
            if act == "disclaimer":
                return {"ok": True, "disclaimer": eco_common.disclaimer()}
            if act == "site_list":
                return eco_sites.list_site_rules(domain=args.get("domain"), enabled=(True if args.get("status") == "enabled" else (False if args.get("status") == "disabled" else None)))
            if act == "site_show":
                return eco_sites.inspect_site_rule(args.get("id"))
            if act == "site_match":
                matches = eco_sites.match_site_rules(args.get("url") or "", include_generic=bool(args.get("generic")))
                compact = [{"id": m["rule"].get("id"), "name": m["rule"].get("name"), "version": m["rule"].get("version"),
                            "source": m["rule"].get("_source") or "local", "matched_domain": m["matched_domain"],
                            "specificity": m["specificity"], "priority": m["rule"].get("priority", 0)} for m in matches]
                return {"ok": True, "url": args.get("url"), "matched": len(compact), "matches": compact,
                        "primary": eco_sites.site_context(args.get("url") or "", mode="lite") if compact else None}
            if act == "site_enable":
                return eco_sites.enable_rule(args.get("id"), enabled=True)
            if act == "site_disable":
                return eco_sites.disable_rule(args.get("id"))
            if act == "site_remove":
                return eco_sites.remove_rule(args.get("id"), yes=bool(args.get("yes")))
            if act == "site_validate":
                rule = args.get("rule")
                if rule is None:
                    pth = args.get("path") or args.get("source")
                    if not pth:
                        return {"ok": False, "code": "MISSING_PATH", "error": "site_validate 需要 path 或 rule"}
                    import json as _json
                    with open(pth, "r", encoding="utf-8-sig") as _f:
                        rule = _json.load(_f)
                if isinstance(rule, dict) and rule.get("kind") == "browserkit-site-pack":
                    return eco_sites.validate_pack(rule)
                return eco_sites.validate_site_rule(rule)
            if act == "site_install":
                inline_rule = args.get("rule")
                if isinstance(inline_rule, dict):
                    if inline_rule.get("kind") == "browserkit-site-pack":
                        vp = eco_sites.validate_pack(inline_rule)
                        if not vp.get("ok"):
                            return {"ok": False, "code": "PACK_INVALID", "errors": vp.get("errors"), "warnings": vp.get("warnings")}
                        results = [eco_sites.install_site_rule(r, enabled=bool(args.get("enable")), source="mcp",
                                                               pack_id=vp.get("id"), force=bool(args.get("force")))
                                   for r in vp.get("rules") or []]
                        return {"ok": all(r.get("ok") for r in results), "pack_id": vp.get("id"),
                                "count": len(results), "installed": results}
                    return eco_sites.install_site_rule(inline_rule, enabled=bool(args.get("enable")),
                                                       source="mcp", force=bool(args.get("force")))
                src = args.get("source") or args.get("path")
                if not src:
                    return {"ok": False, "code": "MISSING_SOURCE", "error": "site_install 需要 rule 对象或 source/path"}
                if eco_common.is_remote_source(src):
                    return eco_sites.pack_import(src, yes=bool(args.get("yes")), enable=bool(args.get("enable")), force=bool(args.get("force")), timeout=float(args.get("timeout") or 20))
                return eco_sites.install_site_rules_from_file(src, enable=bool(args.get("enable")), force=bool(args.get("force")))
            if act == "feed_list":
                return eco_sites.feed_list()
            if act == "feed_add":
                return eco_sites.feed_add(args.get("feed_url") or args.get("url"))
            if act == "feed_remove":
                return eco_sites.feed_remove(args.get("feed_url") or args.get("url") or args.get("id"))
            if act == "sync":
                return eco_sites.sync_feeds(feed_url=args.get("feed_url") or args.get("url"), yes=bool(args.get("yes")),
                                            enable=bool(args.get("enable")), force=bool(args.get("force")),
                                            timeout=float(args.get("timeout") or 20))
            if act == "rollback":
                return eco_sites.rollback_last_sync(yes=bool(args.get("yes")))
            if act == "import_pack":
                return eco_sites.pack_import(args.get("source") or args.get("path"), yes=bool(args.get("yes")),
                                             enable=bool(args.get("enable")), force=bool(args.get("force")),
                                             timeout=float(args.get("timeout") or 20))
            if act == "export_pack":
                ids = args.get("ids")
                if isinstance(ids, str):
                    ids = [x.strip() for x in ids.split(",") if x.strip()]
                return eco_sites.pack_export(out=args.get("out"), ids=ids)
            if act == "feedback_collect":
                return eco_feedback.collect_from_journal(days=int(args.get("days") or 14), dry_run=bool(args.get("dry_run")))
            if act == "feedback_add":
                return eco_feedback.feedback_add(args.get("site"), args.get("kind"), note=args.get("note") or "",
                                                 details=args.get("details"))
            if act == "feedback_summary":
                return eco_feedback.signals_summary(site=args.get("site"), limit=int(args.get("limit") or 20))
            if act == "propose":
                return eco_feedback.propose(args.get("site"), base_rule_id=args.get("base"), patch=args.get("patch"),
                                            sets=args.get("sets"), title=args.get("title"), note=args.get("note") or "")
            if act == "proposals":
                return eco_feedback.list_proposals(status=args.get("status"), limit=int(args.get("limit") or 50))
            if act == "proposal_show":
                return eco_feedback.inspect_proposal(args.get("id"))
            if act == "proposal_edit":
                return eco_feedback.edit_proposal(args.get("id"), patch=args.get("patch"), sets=args.get("sets"),
                                                  note=args.get("note"))
            if act == "approve":
                return eco_feedback.review_proposal(args.get("id"), approve=True, note=args.get("note") or "")
            if act == "reject":
                return eco_feedback.review_proposal(args.get("id"), approve=False, note=args.get("note") or "")
            if act == "publish":
                return eco_feedback.export_proposal(args.get("id"), out=args.get("out"))
            return {"ok": False, "code": "ECO_UNKNOWN_ACTION", "error": f"未知 browser_ecosystem action: {act}"}
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "code": "ECO_MCP_ERROR", "error": f"{type(e).__name__}: {e}",
                    "hint": "browser_ecosystem action=status/feedback_summary 排查；详见 docs/ECOSYSTEM.md"}
    if name == "doctor":
        from .cli import _doctor
        return _doctor()
    raise ValueError(f"未知工具: {name}")


def _write(obj):
    sys.stdout.write(json.dumps(obj, ensure_ascii=False, default=str) + "\n")
    sys.stdout.flush()


def serve():
    for stream in (sys.stdin, sys.stdout):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    paths.ensure_dirs()
    active_tools = select_tools()
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except Exception:
            continue
        mid = msg.get("id")
        method = msg.get("method") or ""
        params = msg.get("params") or {}
        if method.startswith("notifications/") or mid is None and method != "ping":
            continue
        try:
            if method == "initialize":
                result = {
                    "protocolVersion": params.get("protocolVersion") or "2025-06-18",
                    "capabilities": {"tools": {"listChanged": False}},
                    "serverInfo": {"name": "browserkit", "version": __version__},
                }
            elif method == "ping":
                result = {}
            elif method == "tools/list":
                result = {"tools": active_tools}
            elif method == "tools/call":
                tname = params.get("name")
                targs = params.get("arguments") or {}
                try:
                    data = call_tool(tname, targs)
                    if isinstance(data, dict) and tname not in ("browser_trust", "browser_privacy", "browser_preferences"):
                        data = privacy.apply_action_result(data, action=str(tname), params=targs)
                    is_err = isinstance(data, dict) and data.get("ok") is False
                except Exception as e:  # noqa: BLE001
                    data = {"ok": False, "error": f"{type(e).__name__}: {e}"}
                    is_err = True
                result = {"content": [{"type": "text", "text": json.dumps(data, ensure_ascii=False, default=str)}],
                          "isError": bool(is_err)}
            else:
                _write({"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": f"Method not found: {method}"}})
                continue
            _write({"jsonrpc": "2.0", "id": mid, "result": result})
        except Exception as e:  # noqa: BLE001
            _write({"jsonrpc": "2.0", "id": mid, "error": {"code": -32603, "message": str(e)}})