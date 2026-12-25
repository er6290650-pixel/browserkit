"""双引擎启动器：camoufox（Camoucat/Camoufox Firefox 内核）与 chromium（Patchright + 系统 Chrome/Edge）。"""
import json
import platform
import re
import sys
import warnings
from pathlib import Path

warnings.filterwarnings("ignore")

_VER_DIR_RE = re.compile(r"^(\d+)\.(\d+)\.(\d+)\.(\d+)$")


def _chrome_app_dir(channel):
    if channel == "msedge":
        cands = EDGE_CANDIDATES
    else:
        cands = CHROME_CANDIDATES
    for p in cands:
        d = Path(p).parent
        if d.exists():
            return d
    return None


def _browser_major_version(channel):
    """从 Chrome/Edge 安装目录的版本子目录取主版本号（用于无头 UA 去 Headless 标记）。"""
    try:
        d = _chrome_app_dir(channel)
        if d is None:
            return None
        vers = []
        for sub in d.iterdir():
            if sub.is_dir():
                m = _VER_DIR_RE.match(sub.name)
                if m:
                    vers.append((tuple(int(x) for x in m.groups()), int(m.group(1))))
        return max(vers)[1] if vers else None
    except Exception:
        return None


def _headless_user_agent(channel):
    """v1.9：Chrome 无头 UA 会带 HeadlessChrome/xxx，是最高信号的自动化标记之一；
    按本机真实浏览器版本构造 Chrome 标准 UA，仅用于 headless 且 profile 未手动指定 UA 时。"""
    major = _browser_major_version(channel)
    if not major:
        return None
    sysname = platform.system()
    if sysname == "Windows":
        plat = "Windows NT 10.0; Win64; x64"
    elif sysname == "Darwin":
        plat = "Macintosh; Intel Mac OS X 10_15_7"
    else:
        plat = "X11; Linux x86_64"
    return (f"Mozilla/5.0 ({plat}) AppleWebKit/537.36 (KHTML, like Gecko) "
            f"Chrome/{major}.0.0.0 Safari/537.36")


def _merge_chromium_prefs(user_dir: Path, updates: dict) -> None:
    """在启动前写入 Chromium Preferences：默认禁用密码保存弹层，避免独立顶层窗口阻塞自动化输入。

    额外支持写入 intl.accept_languages（v1.6.1）：让 Chrome 的「真实」Accept-Language 与
    profile 的 locale 对齐——Web Worker 的 navigator.language(s) 取的是浏览器真实语言，
    只靠 Playwright 的 locale 参数（主世界 override）会造成「主世界 zh-CN / Worker 还是系统语言」
    的不一致，被 are_you_a_bot / rebrowser 的 workerConsistency 命中。
    """
    try:
        prefs_path = Path(user_dir) / "Default" / "Preferences"
        prefs_path.parent.mkdir(parents=True, exist_ok=True)
        data = {}
        if prefs_path.exists():
            try:
                data = json.loads(prefs_path.read_text(encoding="utf-8"))
                if not isinstance(data, dict):
                    data = {}
            except Exception:
                data = {}
        prof = data.setdefault("profile", {})
        if isinstance(prof, dict):
            for k, v in updates.get("profile", {}).items():
                prof.setdefault(k, v)
        cred = data.setdefault("credentials_enable_service", updates.get("credentials_enable_service", False))
        if updates.get("credentials_enable_service") is False:
            data["credentials_enable_service"] = cred if cred is False else False
        intl_updates = updates.get("intl")
        if isinstance(intl_updates, dict) and intl_updates:
            intl = data.setdefault("intl", {})
            if isinstance(intl, dict):
                for k, v in intl_updates.items():
                    intl[k] = v
        prefs_path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    except Exception:
        pass


def _locale_accept_chain(locale):
    """profile locale → Chrome 真实语言链：zh-CN → 'zh-CN,zh'，en → 'en'。"""
    loc = (locale or "").strip()
    if not loc:
        return None
    lang = loc.split("-")[0].lower()
    if lang == loc.lower():
        return loc
    return f"{loc},{lang}"

CHROME_CANDIDATES = [
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
]
EDGE_CANDIDATES = [
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
]


class EngineHandle:
    def __init__(self, kind, ctx, manager=None, pw=None):
        self.kind = kind
        self.ctx = ctx
        self.manager = manager  # AsyncCamoufox 上下文管理器
        self.pw = pw            # patchright async_playwright 实例

    async def close(self):
        errs = []
        try:
            await self.ctx.close()
        except Exception as e:  # noqa: BLE001
            errs.append(str(e))
        if self.manager is not None:
            try:
                await self.manager.__aexit__(None, None, None)
            except Exception as e:  # noqa: BLE001
                errs.append(str(e))
        if self.pw is not None:
            try:
                await self.pw.stop()
            except Exception as e:  # noqa: BLE001
                errs.append(str(e))
        return errs


async def open_engine(profile_name, cfg, engine_kind, proxy_dict, headless, profile_data_dir, proxy_entry=None):
    """按引擎类型启动持久化浏览器上下文（每个 profile 独立 user-data-dir）。"""
    user_dir = Path(profile_data_dir) / engine_kind / "profile"
    user_dir.mkdir(parents=True, exist_ok=True)
    if engine_kind == "camoufox":
        return await _open_camoufox(cfg, proxy_dict, headless, user_dir)
    if engine_kind == "chromium":
        return await _open_chromium(cfg, proxy_dict, headless, user_dir, proxy_entry=proxy_entry)
    raise ValueError(f"未知引擎 '{engine_kind}'，可选: camoufox, chromium")


async def _open_camoufox(cfg, proxy_dict, headless, user_dir):
    from camoufox.async_api import AsyncCamoufox  # Camoucat 的兼容别名

    kwargs = {
        "headless": bool(headless),
        "persistent_context": True,
        "user_data_dir": str(user_dir),
        "humanize": bool(cfg.get("humanize", True)),
        "telemetry": False,  # 关闭代理遥测上报
        "accept_downloads": True,  # 允许下载；下载事件由 session 接管并落盘到 data/downloads/<profile>/
    }
    if cfg.get("os"):
        kwargs["os"] = cfg["os"]
    if cfg.get("locale"):
        kwargs["locale"] = cfg["locale"]
        # 已知内核兼容性问题：Camoucat/Camoufox 的 Firefox 只内置 en-US 界面语言包，
        # 若把界面语言（intl.locale.requested）也设成 zh-CN 等非英文 locale，点击 <a download>
        # 时下载会被静默吞掉（不发起请求，Playwright 收不到 download 事件）。
        # 这里保留 locale（Accept-Language、navigator.language、navigator.languages 仍是 zh-CN），
        # 只把界面语言固定为 en-US，下载即可正常触发。
        prefs = dict(cfg.get("firefox_user_prefs") or {})
        if str(cfg["locale"]).lower() != "en-us":
            prefs.setdefault("intl.locale.requested", "en-US")
        if prefs:
            kwargs["firefox_user_prefs"] = prefs
    elif cfg.get("firefox_user_prefs"):
        kwargs["firefox_user_prefs"] = dict(cfg["firefox_user_prefs"])
    # 通用：关闭 Firefox 的保存密码提示，减少独立弹层/工具条干扰
    try:
        firefox_prefs = dict(kwargs.get("firefox_user_prefs") or {})
        firefox_prefs.setdefault("signon.rememberSignons", False)
        kwargs["firefox_user_prefs"] = firefox_prefs
    except Exception:
        pass
    if proxy_dict:
        kwargs["proxy"] = proxy_dict
    # geoip：配置为 None 且本次有代理 → 自动开启（按出口 IP 匹配时区/语言/地理位置，需本地 GeoIP 库，已随内核缓存）
    geo_pref = cfg.get("geoip")
    auto_geo = False
    if geo_pref is None and proxy_dict:
        geo_pref, auto_geo = True, True
    if geo_pref is not None:
        kwargs["geoip"] = geo_pref
    for k in ("block_webrtc", "block_images", "block_webgl"):
        if cfg.get(k):
            kwargs[k] = True
    cm = AsyncCamoufox(**kwargs)
    try:
        ctx = await cm.__aenter__()
    except Exception as e:  # noqa: BLE001
        if auto_geo:
            # GeoIP 自动匹配失败（缺库/查出口超时）时退回不启用 geoip，保证会话仍能打开
            kwargs.pop("geoip", None)
            cm = AsyncCamoufox(**kwargs)
            try:
                ctx = await cm.__aenter__()
            except Exception as e2:  # noqa: BLE001
                raise RuntimeError(
                    f"Camoufox 引擎启动失败: {e2}。可运行 `bk doctor` 检查内核/指纹模型是否完整"
                ) from e2
        else:
            raise RuntimeError(
                f"Camoufox 引擎启动失败: {e}。可运行 `bk doctor` 检查内核/指纹模型是否完整"
            ) from e
    return EngineHandle("camoufox", ctx, manager=cm)


async def _open_chromium(cfg, proxy_dict, headless, user_dir, proxy_entry=None):
    from patchright.async_api import async_playwright

    pw = await async_playwright().start()
    locale = (cfg.get("locale") or "").strip()
    accept_lang = _locale_accept_chain(locale) if locale else None
    prefs_updates = {
        "profile": {
            "password_manager_enabled": False,
            "password_manager_leak_detection": False,
        },
        "credentials_enable_service": False,
    }
    if accept_lang:
        # intl.accept_languages：Chrome 的「真实」语言设置（navigator.languages / HTTP Accept-Language / Web Worker 共用）
        prefs_updates["intl"] = {"accept_languages": accept_lang, "selected_languages": locale}
    # 通用：关闭保存密码弹层（独立顶层窗口会抢焦点并阻塞 Agent 的页面输入）；有 locale 时同步写 intl
    _merge_chromium_prefs(Path(user_dir), prefs_updates)
    args = [
        "--disable-blink-features=AutomationControlled",
        "--no-first-run",
        "--no-default-browser-check",
        "--disable-save-password-bubble",
        "--password-store=basic",
        "--disable-features=PasswordManagerOnboarding,PasswordGeneration,AutofillServerCommunication",
    ]
    if locale:
        # v1.6.1 环境一致性修复：不再用 Playwright 的 locale 参数（它只 override 主世界 navigator.language/languages，
        # 且把 navigator.languages 压成单元素数组，而 Web Worker 的 navigator.languages 仍是浏览器真实值，
        # 造成 are_you_a_bot 的 hasInconsistentWorkerValues / rebrowser 的 workerConsistency 命中）。
        # 改为把 Chrome 自身的语言（--lang / --accept-lang / intl.accept_languages）设成 profile locale，
        # 主世界、Web Worker、HTTP 头三者天然一致。
        args.append(f"--lang={locale}")
        args.append(f"--accept-lang={accept_lang}")
    # v1.9：运行模式（eco）追加的 Chromium 启动参数，去重后合并
    for extra_arg in (cfg.get("mode_chromium_args") or []):
        if extra_arg and extra_arg not in args:
            args.append(str(extra_arg))
    # v1.14：第三方 Chromium 扩展（仅会话内加载，不改系统 Chrome；由 profile.extensions attach 后注入）
    ext_dirs = list(cfg.get("_extension_dirs") or [])
    if ext_dirs:
        from .plugins import extension_launch_args
        for a in extension_launch_args(ext_dirs):
            if a not in args:
                args.append(a)
    kwargs = {
        "user_data_dir": str(user_dir),
        "headless": bool(headless),
        "no_viewport": True,
        "accept_downloads": True,
        "ignore_default_args": ["--enable-automation"],
        "args": args,
    }
    if proxy_dict:
        kwargs["proxy"] = proxy_dict
    # v1.6.1 环境一致性增强：有代理且 proxyd 记录过出口时区时，把 Chromium 的时区也对齐到出口地区
    # （Playwright 的 timezone_id 走 CDP Emulation.setTimezoneOverride，实测主世界与 Web Worker 同时生效），
    # 避免「美国 IP + Asia/Shanghai 时区」这种高信号矛盾。Camoufox 由 geoip 自动处理。
    tz = cfg.get("timezone") or (proxy_entry or {}).get("timezone")
    if isinstance(tz, str) and tz.strip():
        kwargs["timezone_id"] = tz.strip()
    if cfg.get("user_agent"):
        kwargs["user_agent"] = cfg["user_agent"]
    channel = cfg.get("channel")
    if channel:
        kwargs["channel"] = channel
    elif any(Path(p).exists() for p in CHROME_CANDIDATES):
        kwargs["channel"] = "chrome"
        channel = "chrome"
    elif any(Path(p).exists() for p in EDGE_CANDIDATES):
        kwargs["channel"] = "msedge"
        channel = "msedge"
    if headless and not cfg.get("user_agent"):
        clean_ua = _headless_user_agent(channel)
        if clean_ua:
            kwargs["user_agent"] = clean_ua
    try:
        ctx = await pw.chromium.launch_persistent_context(**kwargs)
    except Exception as e:  # noqa: BLE001
        try:
            await pw.stop()
        except Exception:
            pass
        raise RuntimeError(
            f"Chromium(Patchright) 引擎启动失败: {e}。需本机安装 Chrome/Edge，或执行 `python -m patchright install chromium`"
        ) from e
    # v1.9 eco 节能：按资源类型拦截图片/媒体/字体（Route 级拦截，不依赖页面配合；不影响 HTML/JS/CSS/XHR）
    blocked_types = set()
    if cfg.get("block_images"):
        blocked_types.add("image")
    if cfg.get("block_media"):
        blocked_types.add("media")
    if cfg.get("block_fonts"):
        blocked_types.add("font")
    if blocked_types:
        async def _block_heavy_assets(route, request):
            try:
                if request.resource_type in blocked_types:
                    await route.abort()
                else:
                    await route.continue_()
            except Exception:
                try:
                    await route.continue_()
                except Exception:
                    pass
        try:
            await ctx.route("**/*", _block_heavy_assets)
        except Exception:
            pass
    return EngineHandle("chromium", ctx, pw=pw)