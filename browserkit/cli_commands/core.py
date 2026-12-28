"""CLI 参数注册：会话生命周期、页面动作、验证码、登录态、抓取/下载与日志。"""
import argparse
import os

from .common import add_confirm_opts as _add_confirm_opts, add_profile_opt as _add_profile_opt





def _register_session(sub):
    """注册会话生命周期相关 CLI 参数。"""
    # --- 会话生命周期 ---
    p = sub.add_parser("open", help="打开浏览器会话（自动拉起守护进程）")
    p.add_argument("profile_pos", nargs="?", help="profile 名称（默认 default）")
    p.add_argument("--url", help="打开后立即访问的地址")
    p.add_argument("--engine", choices=["camoufox", "chromium"], help="临时覆盖引擎")
    g = p.add_mutually_exclusive_group()
    g.add_argument("--headless", dest="headless", action="store_true", default=None, help="无头模式")
    g.add_argument("--headed", dest="headless", action="store_false", help="有头模式（默认）")
    p.add_argument("--proxy", help="代理：direct / auto / 代理池 id / 代理 URL；默认按 profile.proxy（null=直连）")
    p.add_argument("--fallback", choices=["off", "dallas"], help="已全局自动关闭 IP 回退；兼容保留该参数，传入 dallas 也会被规范化成 off")
    p.add_argument("--allow-local-file", dest="allow_local_file", action="store_true", help="显式允许打开本机 HTML 文件（file://；默认禁止，目录列举始终禁止）")
    p.add_argument("--ephemeral", action="store_true", help="临时 profile：不传名称时自动生成 eph_<随机>，close/空闲回收/daemon 重启时自动删除；显式已有持久 profile 会报 EPHEMERAL_PROFILE_EXISTS")
    p.add_argument("--no-snapshot", action="store_true", help="不返回首屏快照，只返回会话信息")
    p.add_argument("-p", "--profile", default=None, help=argparse.SUPPRESS)

    p = _add_profile_opt(sub.add_parser("close", help="关闭会话（浏览器进程退出，profile 数据保留）"))
    p.add_argument("--force", action="store_true", help="忽略验证/提交/跳转阶段保护，强制关闭会话")

    sub.add_parser("sessions", help="列出守护进程里的活动会话")
    sub.add_parser("status", help="查看守护进程状态")
    p = sub.add_parser("serve", help="前台运行守护进程（通常不需要手动执行）")
    p.add_argument("--port", type=int, default=int(os.environ.get("BK_PORT", "8765")))
    sub.add_parser("stop", help="停止守护进程并关闭所有浏览器")


def _register_page_core(sub):
    """注册页面核心动作相关 CLI 参数。"""
    # --- 页面动作 ---
    p = _add_profile_opt(sub.add_parser("goto", help="打开网址（命中访问验证页时自动等待其通过，默认最多 12 秒）"))
    p.add_argument("url")
    p.add_argument("--wait-until", default="domcontentloaded", choices=["commit", "domcontentloaded", "load", "networkidle"])
    p.add_argument("--timeout", type=int, default=45000)
    p.add_argument("--challenge-wait", dest="challenge_wait", type=float, default=12.0,
                   help="命中访问挑战页时自动等待通过的秒数（默认 12；0=只探测不等待）")
    p.add_argument("--hydration-wait", dest="hydration_wait", type=float, default=3.5,
                   help="SPA 首屏正文为空时等待 hydration 的秒数（默认 3.5；0=不等待；普通有正文页面不额外等待）")
    p.add_argument("--allow-local-file", dest="allow_local_file", action="store_true", help="显式允许导航到本机 HTML 文件（file://；默认禁止）")

    p = _add_profile_opt(sub.add_parser("snap", help="获取页面快照（带 ref 的可交互元素 + 正文）"))
    p.add_argument("--max-refs", type=int, default=None, help="最多返回交互元素数（默认按运行模式：eco 40 / lite 120 / heavy 400；显式传值只能收紧）")
    p.add_argument("--max-text", type=int, default=None, help="正文最大字符数（默认按运行模式：eco 1500 / lite 3000 / heavy 12000；显式传值只能收紧）")
    p.add_argument("--no-text", action="store_true")
    p.add_argument("--ax", action="store_true", help="同时附带无障碍树（role/name 语义骨架，给 AI 省 token）")
    p.add_argument("--max-ax-nodes", type=int, default=80, help="--ax 时最多返回的无障碍节点数")
    p.add_argument("--text-offset", type=int, default=0, help="正文分页起始字符偏移（v1.23；配合 next_text_offset 继续读）")

    p = _add_profile_opt(sub.add_parser("click", help="点击元素（target 支持 e1 / CSS / text= / role= / xpath=）"))
    p.add_argument("target")
    p.add_argument("--button", default="left", choices=["left", "right", "middle"])
    p.add_argument("--count", type=int, default=1)
    _add_confirm_opts(p)

    p = _add_profile_opt(sub.add_parser("hover", help="悬停元素（触发 hover 菜单/提示）"))
    p.add_argument("target")

    p = _add_profile_opt(sub.add_parser("hold", help="长按元素指定毫秒（Press and Hold 验证/长按按钮，通用动作）"))
    p.add_argument("target")
    p.add_argument("--ms", type=int, default=5000, help="按住毫秒数（默认 5000）")
    p.add_argument("--button", default="left", choices=["left", "right", "middle"])
    p.add_argument("--no-jitter", action="store_true", help="按住期间不做微抖动")
    _add_confirm_opts(p)

    p = _add_profile_opt(sub.add_parser("drag", help="通用拖拽：源元素/坐标拖到目标元素/坐标/偏移"))
    p.add_argument("source", nargs="?", help="源元素 ref/CSS/text=/role=，或配合 --from-x/--from-y 省略")
    p.add_argument("dest", nargs="?", help="目标元素 ref/CSS/text=/role=（可选）")
    p.add_argument("--to-target", dest="to_target", help="目标元素（未给位置参数 dest 时使用）")
    p.add_argument("--to-x", type=float, help="目标页面 x 坐标（与 --to-y 配对）")
    p.add_argument("--to-y", type=float, help="目标页面 y 坐标（与 --to-x 配对）")
    p.add_argument("--from-x", type=float, help="源页面 x 坐标（与 --from-y 配对，可替代 source）")
    p.add_argument("--from-y", type=float, help="源页面 y 坐标")
    p.add_argument("--dx", type=float, help="相对源点水平偏移")
    p.add_argument("--dy", type=float, help="相对源点垂直偏移")
    p.add_argument("--steps", type=int, help="移动步数（越多越平滑）")
    p.add_argument("--duration-ms", type=int, help="移动轨迹总耗时毫秒（可选）")
    p.add_argument("--button", default="left", choices=["left", "right", "middle"])
    p.add_argument("--no-jitter", action="store_true", help="关闭轻微弧线/抖动")
    _add_confirm_opts(p)

    p = _add_profile_opt(sub.add_parser("phase", help="探测当前会话阶段（challenge / submitting / navigating / downloading / idle）"))

    p = _add_profile_opt(sub.add_parser("select", help="下拉框选择：按 value / --label 可见文字 / --index 下标"))
    p.add_argument("target")
    p.add_argument("values", nargs="+")
    p.add_argument("--label", action="store_true", help="按选项可见文字选择")
    p.add_argument("--index", action="store_true", help="按选项下标选择")
    _add_confirm_opts(p)

    p = _add_profile_opt(sub.add_parser("upload", help="给 file input 设置上传文件（可多个；target 可用 ref 或 CSS）"))
    p.add_argument("target")
    p.add_argument("files", nargs="+")
    _add_confirm_opts(p)

    p = _add_profile_opt(sub.add_parser("fill", help="直接填充输入框（快）"))
    p.add_argument("target")
    p.add_argument("value")

    p = _add_profile_opt(sub.add_parser("type", help="逐字节奏输入（较慢，适合登录/安全校验步骤）"))
    p.add_argument("target")
    p.add_argument("text")

    p = _add_profile_opt(sub.add_parser("press", help="按键，如 Enter / Control+A"))
    p.add_argument("key")
    _add_confirm_opts(p)

    p = _add_profile_opt(sub.add_parser("scroll", help="平滑滚动"))
    p.add_argument("--direction", default="down", choices=["down", "up"])
    p.add_argument("--amount", type=int, default=600)

    p = _add_profile_opt(sub.add_parser("text", help="读取页面正文文本（支持 --offset 分页；大文本自动存 result_id）"))
    p.add_argument("--max-chars", type=int, default=8000)
    p.add_argument("--offset", type=int, default=0, help="起始字符偏移（配合 next_offset 翻页）")
    p.add_argument("--no-save", dest="save", action="store_false", help="不把完整正文写入本机 data/results 结果句柄")

    p = _add_profile_opt(sub.add_parser("eval", help="执行 JS 表达式；脚本含括号/竖线等特殊字符时用 --file 或 - 从 stdin 读，避免 Windows 命令行转义"))
    p.add_argument("script", nargs="?", help="JS 表达式（与 --file 二选一）")
    p.add_argument("--file", "-f", dest="script_file", help="从 UTF-8 文件读取 JS 脚本；'-' 表示从标准输入读")
    _add_confirm_opts(p)


def _register_page_aux(sub):
    """注册页面辅助动作相关 CLI 参数。"""
    p = _add_profile_opt(sub.add_parser("wait-clear", help="等待访问验证页（Cloudflare 盾等）自动通过；超时会建议换新 profile"))
    p.add_argument("--timeout", type=float, default=25, help="最长等待秒数（默认 25，上限 120）")
    p.add_argument("--interval", type=float, default=2.0, help="轮询间隔秒数（默认 2）")

    p = _add_profile_opt(sub.add_parser("shot", help="截图"))
    p.add_argument("path", nargs="?")
    p.add_argument("--full", action="store_true", help="整页截图")

    p = _add_profile_opt(sub.add_parser("tabs", help="标签页管理：list / new / switch / close"))
    p.add_argument("action", nargs="?", default="list", choices=["list", "new", "switch", "close"])
    p.add_argument("--index", type=int, default=0)
    p.add_argument("--url")

    p = _add_profile_opt(sub.add_parser("back", help="后退"))
    p = _add_profile_opt(sub.add_parser("forward", help="前进"))
    p = _add_profile_opt(sub.add_parser("reload", help="刷新"))

    p = _add_profile_opt(sub.add_parser("wait", help="等待：秒数 / 选择器 / 文本"))
    p.add_argument("--seconds", type=float)
    p.add_argument("--selector")
    p.add_argument("--text")
    p.add_argument("--timeout", type=int, default=30000)

    p = _add_profile_opt(sub.add_parser("dialog", help="弹窗策略与记录：--mode accept|dismiss、--prompt-text、--clear"))
    p.add_argument("--mode", choices=["accept", "dismiss"])
    p.add_argument("--prompt-text")
    p.add_argument("--clear", action="store_true")

    p = _add_profile_opt(sub.add_parser("downloads", help="查看下载记录（落盘在 data\\downloads\\<profile>\\）"))
    p.add_argument("--wait", type=float, default=0, help="等待进行中的下载完成的最长秒数")

    p = _add_profile_opt(sub.add_parser("netlog", help="查看本会话的网络请求记录"))
    p.add_argument("--limit", type=int, default=100)
    p.add_argument("--filter", help="URL 子串过滤")
    p.add_argument("--resource-type", dest="resource_type", help="资源类型过滤：document/script/xhr/fetch/image/stylesheet...")
    p.add_argument("--clear", action="store_true", help="读取后清空记录")

    p = _add_profile_opt(sub.add_parser("cookies", help="Cookie：get（默认）/ set NAME VALUE --url URL / clear"))
    p.add_argument("cookie_action", nargs="?", default="get", choices=["get", "set", "clear"])
    p.add_argument("name", nargs="?")
    p.add_argument("value", nargs="?")
    p.add_argument("--url", action="append", dest="urls", help="URL（get 可多次过滤；set 用 --url 指定归属，如 https://example.com）")
    p.add_argument("--domain", help="set 时按 domain 设置（path 默认 /）")
    p.add_argument("--path", dest="cookie_path")
    p.add_argument("--http-only", action="store_true", default=None)
    p.add_argument("--secure", action="store_true", default=None)


def _register_captcha_state(sub):
    """注册验证码与登录态相关 CLI 参数。"""
    # --- 验证码（验证码辅助服务：超级鹰免费 + YesCaptcha） ---
    p = _add_profile_opt(sub.add_parser("captcha", help="验证码辅助服务：scan 检测（不扣点）/ solve 出 token 并注入（YesCaptcha）/ image 图片识别并可选填入（默认先试超级鹰免费接口，失败回退 YesCaptcha）"))
    p.add_argument("action", nargs="?", default="scan", choices=["scan", "solve", "image"])
    p.add_argument("--type", dest="captcha_type", default="auto",
                   choices=["auto", "recaptcha_v2", "recaptcha_v2_enterprise", "recaptcha_v3", "recaptcha_v3_enterprise", "hcaptcha", "turnstile", "cloudflare"])
    p.add_argument("--provider", default="auto", choices=["auto", "chaojiying", "yescaptcha"],
                   help="验证码辅助服务选择：auto（默认，image 先试超级鹰免费再回退 YesCaptcha）/ chaojiying（只用超级鹰免费）/ yescaptcha（只用 YesCaptcha）")
    p.add_argument("--kind", default="8", choices=["8", "6", "9"],
                   help="超级鹰免费接口类型：8 中英数（默认）/ 6 计算题 / 9 字块图形块定位")
    p.add_argument("--sitekey")
    p.add_argument("--url", help="覆盖 websiteURL（默认当前页面 URL）")
    p.add_argument("--page-action", dest="page_action", help="reCAPTCHA v3 的 action")
    p.add_argument("--invisible", action="store_true", default=None)
    p.add_argument("--proxy", help="Cloudflare 5 秒盾任务用的公网代理 URL（不填则尝试会话代理）")
    p.add_argument("--task-type", dest="task_type", help="直接指定 YesCaptcha 原始任务类型，如 TurnstileTaskProxylessLite")
    p.add_argument("--timeout", type=float, default=170, help="识别/轮询超时秒数（YesCaptcha 上限 210）")
    p.add_argument("--no-inject", dest="no_inject", action="store_true", help="只返回结果不注入页面")
    p.add_argument("--target", help="image 动作：图片元素的 ref 或 CSS 选择器")
    p.add_argument("--fill", dest="fill_target", help="image 动作：识别后填入的输入框 ref 或选择器")

    # --- 登录态 ---
    p = _add_profile_opt(sub.add_parser("export-state", help="导出登录态（cookies + localStorage）为 JSON"))
    p.add_argument("path", nargs="?")
    p = _add_profile_opt(sub.add_parser("import-state", help="导入登录态 JSON 到当前 profile"))
    p.add_argument("path")
    p = _add_profile_opt(sub.add_parser("export-cookies", help="导出 cookies：netscape(cookies.txt) 或 header"))
    p.add_argument("path", nargs="?")
    p.add_argument("--format", default="netscape", choices=["netscape", "header"])


def _register_adapt_fetch(sub):
    """注册体感注入、无障碍与抓取相关 CLI 参数。"""
    # --- v1.7：体感 / 注入 / 无障碍树 / 自适应定位 ---
    _add_profile_opt(sub.add_parser("ack", help="确认环境关键变更并解除自动刹车（恢复会话，刷新环境基线）"))

    p = _add_profile_opt(sub.add_parser("inject", help="暂存注入：stage 暂存 cookie/localStorage/init_script → 下一动作自动应用；list/drop/clear 管理"))
    p.add_argument("inject_action", nargs="?", default="stage", choices=["stage", "list", "drop", "clear"])
    p.add_argument("--cookie", action="append", default=[], metavar="NAME=VALUE", help="可多次；值写 env:变量名 表示运行时从环境变量取（密钥不落回执）")
    p.add_argument("--storage", action="append", default=[], metavar="KEY=VALUE", help="localStorage 键值，可多次")
    p.add_argument("--init-script", action="append", default=[], metavar="JS|@文件", help="文档启动即执行的脚本；@路径 从文件读")
    p.add_argument("--url", default=None, help="cookie 绑定 URL（默认当前页面 URL）")
    p.add_argument("--domain", default=None, help="cookie 绑定域名（替代 --url）")
    p.add_argument("--cookie-url", default=None, help="仅 cookie 用 URL")
    p.add_argument("--index", type=int, default=None, help="drop 时删除第几条（0 起，负数从后数）")

    p = _add_profile_opt(sub.add_parser("ax", help="读取无障碍树（Chromium 走 CDP Accessibility.getFullAXTree；其他引擎回退 DOM/ARIA 语义树）"))
    p.add_argument("--max-nodes", type=int, default=200)

    p = _add_profile_opt(sub.add_parser("adapt", help="Scrapling 自适应定位：save 存元素特征 / relocate 按特征找回（带评分与置信度）/ list / forget 管理特征库"))
    p.add_argument("adapt_action", choices=["save", "relocate", "list", "forget"])
    p.add_argument("selector", nargs="?", default=None, help="CSS（'#login-btn'）或 XPath（'xpath=//button'）；可省略：list 不需要，forget 可用 --all/--domain")
    p.add_argument("--id", dest="identifier", default=None, help="特征存档 ID（默认同 selector）")
    p.add_argument("--kind", choices=["css", "xpath"], default=None, help="选择器类型（默认按 selector 前缀自动判断）")
    p.add_argument("--percentage", type=int, default=30, help="relocate 匹配阈值百分比（默认 30）")
    p.add_argument("--refresh", action="store_true", help="relocate 成功后顺便刷新特征库（存回新元素特征）")
    p.add_argument("--limit", type=int, default=50, help="list 最多返回条数")
    p.add_argument("--all", action="store_true", help="forget 时清空整个特征库")
    p.add_argument("--domain", default=None, help="forget 时按域名（如 127.0.0.1 或 example.com）删除")

    p = _add_profile_opt(sub.add_parser("extract", help="Scrapling 结构化提取（当前打开页面）：--css / --xpath / --text / --regex / --similar"))
    p.add_argument("--css", default=None, help="CSS 选择器，如 '#list li'")
    p.add_argument("--xpath", default=None, help="XPath 选择器")
    p.add_argument("--text", default=None, help="按可见文本找元素（partial 包含匹配）")
    p.add_argument("--regex", default=None, help="按文本正则找元素，如 '¥\\d+'")
    p.add_argument("--similar", default=None, help="以首个匹配该 CSS 的元素为样本，找结构相似的元素（适合列表/卡片）")
    p.add_argument("--threshold", type=float, default=0.3, help="--similar 的相似度阈值（0~1，默认 0.3）")
    p.add_argument("--match-text", action="store_true", help="--similar 时同时比较文本")
    p.add_argument("--limit", type=int, default=50, help="最多返回条数（上限 200）")
    p.add_argument("--include-html", action="store_true", help="每项附带 html 片段（默认只给 tag/text/attrs/css/xpath）")

    p = sub.add_parser("fetch", help="抓取（无需 open）：默认 Scrapling Fetcher 纯 HTTP；--engine lightpanda 用外部 Lightpanda 执行 JS 后抓 HTML（只读/无渲染，不随包分发）")
    p.add_argument("url")
    p.add_argument("--engine", choices=["http", "lightpanda"], default="http",
                   help="抓取后端：http=默认 Scrapling Fetcher(curl_cffi)；lightpanda=外部 Lightpanda（仅 GET 只读、执行 JS、无渲染/截图/登录态；需自行安装并设 BK_LIGHTPANDA_BIN）")
    p.add_argument("--method", default="GET", choices=["GET", "POST", "PUT", "DELETE"], help="默认 GET（lightpanda 仅支持 GET）")
    p.add_argument("--impersonate", default="chrome", help="TLS/UA 指纹（默认 chrome；可 chrome124 / safari 等；仅 http 引擎）")
    p.add_argument("--proxy", default=None, help="单个代理 URL，如 http://user:pass@host:port")
    p.add_argument("--timeout", type=float, default=25, help="请求/子进程超时秒数")
    p.add_argument("--wait-until", choices=["load", "domcontentloaded", "networkidle", "done"], default=None,
                   help="仅 lightpanda：等待事件，默认 done")
    p.add_argument("--wait-ms", type=int, default=None, help="仅 lightpanda：最长等待毫秒（默认 5000，范围 100-60000）")
    p.add_argument("--obey-robots", action="store_true", help="仅 lightpanda：抓取前读取并遵守目标站 robots.txt（默认关）")
    p.add_argument("--header", action="append", default=[], metavar="K: V", help="附加请求头，可多次")
    p.add_argument("--param", action="append", default=[], metavar="K=V", help="URL 查询参数，可多次")
    p.add_argument("--data", default=None, help="POST/PUT 表单 body（字符串，如 a=1&b=2）")
    p.add_argument("--json", dest="json_body", default=None, help="POST/PUT JSON body（JSON 字符串）")
    p.add_argument("--out", default=None, help="把 HTML 存到该文件")
    p.add_argument("--extract-css", action="append", default=[], help="抓完顺手提取（可多次）")
    p.add_argument("--extract-xpath", action="append", default=[], help="抓完顺手按 XPath 提取（可多次）")
    p.add_argument("--extract-text", action="append", default=[], help="抓完顺手按文本提取（可多次）")
    p.add_argument("--extract-regex", action="append", default=[], help="抓完顺手按正则提取（可多次）")
    p.add_argument("--limit", type=int, default=30, help="每项提取最多返回条数")
    p.add_argument("--show-html", action="store_true", help="回执里带 html 预览（默认不返回，避免刷屏）")
    p.add_argument("--max-chars", type=int, default=20000, help="--show-html 时最多返回字符数")


def _register_download(sub):
    """注册下载工具相关 CLI 参数。"""
    # --- v1.8.0 下载工具（包装 agent gjb 的 yt-dlp/bbdown/lux/gallery-dl/xhs/N_m3u8DL-RE/streamlink/aria2） ---
    p = sub.add_parser("download", aliases=["dl"],
                       help="下载：视频/图库/小红书/流/直播/直链磁力（agent gjb 下载工具统一包装；auto 按 URL 路由；sniff 嗅探已打开页面资源）")
    p.add_argument("mode", nargs="?", default="auto",
                   help="auto（默认，按 URL 路由）/ video(media) / info / gallery / xhs / stream / record / watch / file / sniff / probe（本地文件格式探测）/ caps / doctor")
    p.add_argument("urls", nargs="*", help="下载链接（xhs 可多个；其余一次一个；也可省略 url 直接 bk download <url>）")
    p.add_argument("-p", "--profile", default=None, help="借用该 profile 的代理/日志标记（sniff 时默认 default）；登录态复用默认关闭，加 --use-cookies 才导出该已打开会话的 cookies")
    p.add_argument("--use-cookies", action="store_true", help="配合 -p：从该已打开的浏览器会话导出 cookies 复用登录态（默认关闭；需先 bk open -p P）")
    p.add_argument("--cookies", default=None, help="Netscape cookies.txt 路径（显式传入优先于 --use-cookies）")
    p.add_argument("--cookie", default=None, help="Cookie 字符串（BBDown / 小红书 / stream / file 用），如 SESSDATA=...; bili_jct=...")
    p.add_argument("--no-cookies", action="store_true", help="配合 -p：强制不复用 cookies（默认即关闭；与 --use-cookies 同给时以 --no-cookies 为准）")
    p.add_argument("--kind", default=None, help="sniff 过滤资源类型：stream / video / audio / image / file / page / media / any")
    p.add_argument("--all", action="store_true", help="sniff：包含低置信/失败/分片/小图等默认被过滤的项")
    p.add_argument("--limit", type=int, default=None, help="sniff：最多返回 N 个候选（默认 30）")
    p.add_argument("--download", action="store_true", help="sniff：嗅探后直接下载候选资源（默认第 1 个，可配 --pick / --candidate）")
    p.add_argument("--pick", type=int, default=None, help="sniff：选择第 N 个候选下载（rank 从 1 开始；隐含 --download）")
    p.add_argument("--candidate", default=None, help="sniff：按候选 id（8 位）或前缀下载（比 --pick 稳定；隐含 --download）")
    p.add_argument("--proxy", default=None, help="代理：direct / auto / label:渠道 / id:节点 / 显式 URL（默认：带 -p 且 profile 配了代理则按 profile，否则直连）")
    p.add_argument("--out", default=None, help="输出目录（默认 data\\downloads\\tool\\<时间戳>；默认禁止越出下载目录）")
    p.add_argument("--allow-outside", action="store_true", help="显式允许 --out 写到 data\\downloads 之外（默认拒绝）")
    p.add_argument("--format", default=None, help="视频格式选择器（media/stream，默认 bv*+ba/b）")
    p.add_argument("--name", default=None, help="保存文件名（stream/record 不含扩展名；file 含扩展名）")
    p.add_argument("--quality", default=None, help="直播录制画质（record，默认 best）")
    p.add_argument("--header", action="append", default=[], metavar="Key: Value", help="附加请求头，可重复（file 支持多个；stream 只用第一个）")
    p.add_argument("--insecure", action="store_true", help="file：跳过 TLS 证书校验")
    p.add_argument("--engine", default=None, help="强制引擎：ytdlp / bbdown / lux / gallery-dl / xhs / n-m3u8dl-re / streamlink / aria2")
    p.add_argument("--backend", choices=["tbx", "native"], default=None, help="后端：tbx（默认优先）/ native（直调本地引擎）")
    p.add_argument("--dry-run", action="store_true", help="只返回将要执行的引擎与参数，不实际下载")
    p.add_argument("--timeout", type=float, default=None, help="超时秒数（默认不限；record/watch 阻塞到流结束或停进程）")


def _register_logs(sub):
    """注册操作日志相关 CLI 参数。"""
    # --- v1.7.2 全量操作日志（本地 JSONL 落盘 + 复盘） ---
    p = sub.add_parser("logs", help="全量操作日志（本地 JSONL）：tail 查看 / stats 统计 / export 导出复盘 / note 写备注 / path 路径 / clear 清理")
    p.add_argument("logs_cmd", nargs="?", default="tail", choices=["tail", "stats", "export", "note", "path", "clear"],
                   help="子命令，默认 tail")
    p.add_argument("-p", "--profile", default=None, help="按 profile 过滤（note 时默认 default）")
    p.add_argument("--run", dest="run_id", default=None, help="按会话 run_id 过滤（open 时生成，回执/日志里有）")
    p.add_argument("--action", default=None, help="按 action 过滤（click/goto/fetch/adapt...）")
    p.add_argument("--kind", default=None, help="按记录类型过滤（action/open/close/session_end/v1/note/cli/error/daemon）")
    p.add_argument("--errors", action="store_true", help="只看失败/被拦截（ok=false）")
    p.add_argument("--source", choices=["daemon", "cli", "all"], default="all", help="daemon=动作日志，cli=本地命令日志")
    p.add_argument("--since", default=None, help="起始时间：30m / 2h / 7d / today / YYYY-MM-DD[ HH:MM] / ISO")
    p.add_argument("--until", default=None, help="结束时间（同上格式）")
    p.add_argument("--limit", type=int, default=None, help="tail 默认 30 条；export 默认全部，填 N 只导出最近 N 条")
    p.add_argument("--format", choices=["md", "jsonl", "json"], default="md", help="export 格式（默认 md 复盘报告）")
    p.add_argument("--out", default=None, help="export 输出文件（默认 data\\exports\\logs-时间.md）")
    p.add_argument("--full", action="store_true", help="tail 时附带截断后的完整回执 receipt")
    p.add_argument("--older-than", type=int, default=None, help="clear：删除 N 天前的日志文件")
    p.add_argument("--all", action="store_true", help="clear：清空全部日志（配 --older-than 不用）")
    p.add_argument("--no-cli", action="store_true", help="统计/查询时不包含 CLI 本地命令日志")
    p.add_argument("text", nargs="*", help="note 的备注文字")


def register(sub):
    """注册 core CLI 参数组。"""
    _register_session(sub)
    _register_page_core(sub)
    _register_page_aux(sub)
    _register_captcha_state(sub)
    _register_adapt_fetch(sub)
    _register_download(sub)
    _register_logs(sub)
