"""v1.9 指纹一致性自检：把页面真实信号与 profile 声明/当前运行模式逐项比对。

v1.20.1 增补：对齐真机屏幕/DPR、保留原生 UA-CH、增加主世界/Worker/iframe 一致性与真机屏幕基线对照。
不是「伪造更多指纹」，而是回答：这个会话对外看起来是不是自洽、是否与真机一致？
检查项：webdriver、UA/platform/声明的 OS、locale/languages、时区、Client Hints、屏幕/硬件、WebGL、
canvas、Worker/iframe 一致性、UA-CH 高熵元数据、窗口外框；输出 score + pass/warn/fail 明细。
"""
from __future__ import annotations

import re
import time

SIGNALS_JS = r"""
async () => {
  const safe = (fn, d = null) => { try { return fn(); } catch (e) { return d; } };
  const safeAsync = async (fn, d = null) => { try { return await fn(); } catch (e) { return d; } };
  const nav = window.navigator || {};
  const out = {
    secureContext: !!window.isSecureContext,
    ua: nav.userAgent || "",
    platform: nav.platform || "",
    language: nav.language || "",
    languages: Array.from(nav.languages || []),
    webdriver: !!nav.webdriver,
    hardwareConcurrency: nav.hardwareConcurrency || null,
    deviceMemory: (typeof nav.deviceMemory === "undefined") ? null : nav.deviceMemory,
    maxTouchPoints: nav.maxTouchPoints || 0,
    timezone: safe(() => Intl.DateTimeFormat().resolvedOptions().timeZone, null),
    timezoneOffsetMin: safe(() => new Date().getTimezoneOffset(), null),
    screen: {
      width: safe(() => screen.width, 0),
      height: safe(() => screen.height, 0),
      availWidth: safe(() => screen.availWidth, 0),
      availHeight: safe(() => screen.availHeight, 0),
      colorDepth: safe(() => screen.colorDepth, 0),
      pixelDepth: safe(() => screen.pixelDepth, 0),
      dpr: safe(() => window.devicePixelRatio, 0),
    },
    window: {
      innerWidth: safe(() => window.innerWidth, 0),
      innerHeight: safe(() => window.innerHeight, 0),
      outerWidth: safe(() => window.outerWidth, 0),
      outerHeight: safe(() => window.outerHeight, 0),
    },
    uaData: nav.userAgentData ? {
      brands: safe(() => Array.from(nav.userAgentData.brands || []), []),
      mobile: safe(() => !!nav.userAgentData.mobile, false),
      platform: safe(() => nav.userAgentData.platform || "", ""),
    } : null,
    page: { url: safe(() => location.href, ""), title: safe(() => document.title, "") },
  };
  out.uaHigh = await safeAsync(async () => {
    if (!window.isSecureContext || !nav.userAgentData || typeof nav.userAgentData.getHighEntropyValues !== "function") return null;
    const h = await nav.userAgentData.getHighEntropyValues(["architecture", "bitness", "brands", "fullVersionList", "mobile", "model", "platform", "platformVersion", "uaFullVersion", "wow64"]);
    return {
      brands: Array.from(h.brands || []),
      fullVersionList: Array.from(h.fullVersionList || []),
      fullVersion: h.uaFullVersion || "",
      platform: h.platform || "",
      platformVersion: h.platformVersion || "",
      architecture: h.architecture || "",
      model: h.model || "",
      mobile: !!h.mobile,
      bitness: h.bitness || "",
      wow64: !!h.wow64,
    };
  }, null);
  out.worker = await safeAsync(() => new Promise((resolve) => {
    try {
      const src = "self.onmessage=()=>postMessage({language:navigator.language,languages:Array.from(navigator.languages||[]),ua:navigator.userAgent,platform:navigator.platform,hardwareConcurrency:navigator.hardwareConcurrency});";
      const w = new Worker(URL.createObjectURL(new Blob([src], { type: "text/javascript" })));
      let done = false;
      const fin = (v) => { if (done) return; done = true; try { w.terminate(); } catch (e) {} resolve(v); };
      w.onmessage = (e) => fin((e && e.data) || null);
      w.onerror = () => fin(null);
      w.postMessage(1);
      setTimeout(() => fin(null), 1200);
    } catch (e) { resolve(null); }
  }), null);
  out.iframe = await safeAsync(() => {
    const f = document.createElement("iframe");
    f.style.display = "none";
    (document.body || document.documentElement).appendChild(f);
    const n = f.contentWindow.navigator;
    const o = {
      language: n.language || "",
      languages: Array.from(n.languages || []),
      ua: n.userAgent || "",
      platform: n.platform || "",
      webdriver: !!n.webdriver,
    };
    f.remove();
    return o;
  }, null);
  out.webgl = safe(() => {
    const c = document.createElement("canvas");
    const gl = c.getContext("webgl") || c.getContext("experimental-webgl");
    if (!gl) return null;
    const dbg = gl.getExtension("WEBGL_debug_renderer_info");
    return {
      vendor: dbg ? gl.getParameter(dbg.UNMASKED_VENDOR_WEBGL) : gl.getParameter(gl.VENDOR),
      renderer: dbg ? gl.getParameter(dbg.UNMASKED_RENDERER_WEBGL) : gl.getParameter(gl.RENDERER),
    };
  }, null);
  out.canvas = safe(() => {
    const c = document.createElement("canvas");
    c.width = 140; c.height = 40;
    const x = c.getContext("2d");
    if (!x) return null;
    x.fillStyle = "#f60"; x.fillRect(0, 0, 140, 40);
    x.fillStyle = "#069"; x.font = "bold 14px Arial";
    x.fillText("browserkit-fp", 8, 26);
    const s = c.toDataURL();
    let h = 0;
    for (let i = 0; i < s.length; i++) { h = ((h << 5) - h + s.charCodeAt(i)) | 0; }
    return String(h >>> 0);
  }, null);
  // v1.21：CDP 协议层离线探针（Runtime.enable 的 Error.stack getter 侧效应 + 常见自动化全局变量 + getter 原生性）
  out.cdp = safe(() => {
    const r = { runtimeEnableLeak: null, automationGlobals: [], webdriverGetterNative: null, error: null };
    try {
      let accessed = false;
      const err = new Error("bk-cdp-probe");
      Object.defineProperty(err, "stack", {
        configurable: true, enumerable: false,
        get() { accessed = true; return ""; }
      });
      console.debug(err);
      r.runtimeEnableLeak = !!accessed;
    } catch (e) { r.error = String(e).slice(0, 160); }
    try {
      const keys = Object.getOwnPropertyNames(window);
      r.automationGlobals = keys.filter((k) => /^(__playwright|__pw|__puppeteer|__selenium|cdc_|domAutomation|_selenium|__webdriver)/i.test(k) || /playwright/i.test(k)).slice(0, 20);
    } catch (e) {}
    try {
      const d = Object.getOwnPropertyDescriptor(Navigator.prototype, "webdriver");
      if (d && d.get) r.webdriverGetterNative = /\[native code\]/.test(Function.prototype.toString.call(d.get));
    } catch (e) {}
    return r;
  }, null);
  // v1.21：WebRTC 候选探针（仅本地空 STUN，不访问外部服务器；用于发现代理会话暴露内网/真实 IP）
  out.webrtc = await safeAsync(() => new Promise((resolve) => {
    if (typeof RTCPeerConnection === "undefined") { resolve({ available: false, blocked: true, candidates: [], privateIps: [], publicIps: [], mdns: [], error: null }); return; }
    const res = { available: true, blocked: false, candidates: [], privateIps: [], publicIps: [], mdns: [], error: null };
    let pc = null, done = false, timer = null;
    const finish = (v) => {
      if (done) return; done = true;
      if (timer) { try { clearTimeout(timer); } catch (e) {} }
      try { if (pc) pc.close(); } catch (e) {}
      resolve(v || res);
    };
    try {
      pc = new RTCPeerConnection({ iceServers: [] });
      pc.createDataChannel("bk-probe");
      pc.onicecandidate = (e) => {
        try {
          if (!e || !e.candidate) { finish(res); return; }
          const c = String(e.candidate.candidate || "");
          res.candidates.push(c.slice(0, 300));
          const parts = c.trim().split(/\s+/);
          const addr = parts[4] || "";
          const typ = parts[7] || "";
          const isMdns = /\.local$/i.test(addr);
          const priv = /^(10\.|192\.168\.|172\.(1[6-9]|2\d|3[0-1])\.|127\.|169\.254\.)/.test(addr) || /^(fc|fd|fe80|::1)/i.test(addr);
          if (isMdns) { if (!res.mdns.includes(addr)) res.mdns.push(addr); }
          else if (priv) { if (!res.privateIps.includes(addr)) res.privateIps.push(addr); }
          else if (addr && /[0-9a-f]/i.test(addr)) { if (!res.publicIps.includes(addr)) res.publicIps.push(addr); }
          if (typ === "relay") res.relay = true;
        } catch (e) {}
      };
      pc.createOffer().then((o) => pc.setLocalDescription(o)).catch((e) => { res.error = String(e).slice(0, 160); finish(res); });
      timer = setTimeout(() => finish(res), 1200);
    } catch (e) {
      res.blocked = true; res.error = String(e).slice(0, 160); finish(res);
    }
  }), null);
  return out;
}
"""

_OS_EXPECT = {
    "windows": {"platform": {"win32"}, "ua": ("windows",), "ch": "windows"},
    "macos": {"platform": {"macintel", "macppc", "mac68k"}, "ua": ("macintosh", "mac os x"), "ch": "macos"},
    "linux": {"platform": {"linux x86_64", "linux i686", "linux aarch64", "linux"}, "ua": ("linux",), "ch": "linux"},
}


def _norm(v):
    return str(v or "").strip().lower()


def _check(key, level, expected, actual, hint=""):
    return {"key": key, "level": level, "ok": level != "fail",
            "expected": expected, "actual": actual, "hint": hint}


def _summarize_checks(checks):
    """给调用方/AI 的扁平问题摘要（保留 expected/actual 与可读 detail，避免只给分数）。"""
    return [
        {"key": c.get("key"), "level": c.get("level", "fail"),
         "expected": c.get("expected"), "actual": c.get("actual"), "hint": c.get("hint"),
         "detail": f"expected={c.get('expected')}; actual={c.get('actual')}"}
        for c in checks
    ]


def _same_langs(a, b):
    return [_norm(x) for x in (a or [])] == [_norm(x) for x in (b or [])]


def analyze(signals, cfg, engine_kind="chromium", mode=None, proxy=None, profile=None, host_screen=None):
    """signals = SIGNALS_JS 的返回值；cfg = 生效 profile（含 mode 合并）。

    host_screen（可选，v1.20.1）：本机主屏逻辑尺寸/DPR（来自 hostinfo.screen_metrics()）；
    传入后对 Chromium 增加真机屏幕基线比对；纯函数，可离线单测。
    """
    s = signals if isinstance(signals, dict) else {}
    cfg = cfg or {}
    os_name = _norm(cfg.get("os") or "windows")
    locale = str(cfg.get("locale") or "").strip()
    ua = str(s.get("ua") or "")
    platform = str(s.get("platform") or "")
    checks = []

    # 1) webdriver
    wd = bool(s.get("webdriver"))
    checks.append(_check("webdriver", "fail" if wd else "pass", False, wd,
                         "navigator.webdriver=true 是最高信号的自动化标记；先确认引擎启动参数。"))

    # 2) UA 里的 Headless 标记
    hl_ua = "headlesschrome" in _norm(ua)
    checks.append(_check("ua_not_headless", "fail" if hl_ua else "pass", "no HeadlessChrome", ua[:160],
                         "UA 带 HeadlessChrome：改用有头或 heavy/Camoufox。"))

    # 3) 声明的 OS vs platform / UA
    exp = _OS_EXPECT.get(os_name)
    if exp:
        plat_ok = _norm(platform) in exp["platform"]
        checks.append(_check("platform", "pass" if plat_ok else "fail", f"os={os_name} -> {sorted(exp['platform'])}",
                             platform, "navigator.platform 与 profile.os 不一致，容易触发站点安全校验。"))
        ua_ok = any(tok in _norm(ua) for tok in exp["ua"])
        checks.append(_check("ua_os", "pass" if ua_ok else "fail", f"UA 含 {exp['ua']} 之一", ua[:160],
                             "UA 声明的系统与 profile.os 不一致。"))
    else:
        checks.append(_check("platform", "warn", "os=windows/macos/linux", os_name,
                             "profile.os 不是 windows/macos/linux，跳过平台比对。"))

    # 4) 手动 UA 覆盖是否生效
    manual_ua = str(cfg.get("user_agent") or "").strip()
    if manual_ua:
        checks.append(_check("manual_user_agent", "pass" if ua == manual_ua else "warn", manual_ua,
                             ua[:160], "profile.user_agent 与页面实际 UA 不一致。"))

    # 5) locale / languages
    if locale:
        primary = locale.split("-")[0].lower()
        lang = _norm(s.get("language"))
        lang_ok = bool(lang) and (lang == _norm(locale) or lang.split("-")[0] == primary)
        checks.append(_check("language", "pass" if lang_ok else "fail", locale, s.get("language"),
                             "navigator.language 与 profile.locale 不一致。"))
        langs = list(s.get("languages") or [])
        langs_ok = bool(langs) and any(_norm(x) == _norm(locale) or _norm(x).split("-")[0] == primary for x in langs)
        checks.append(_check("languages", "pass" if langs_ok else "warn", f"含 {locale}", langs[:5],
                             "navigator.languages 缺失或不含 profile.locale，可能造成主世界/Worker 不一致。"))
    else:
        checks.append(_check("language", "warn", "profile.locale 未设置", s.get("language"),
                             "建议给 profile 设置 locale（如 zh-CN）再跑自检。"))

    # 6) 时区（profile.timezone > 代理出口时区）
    expect_tz = cfg.get("timezone") or (proxy or {}).get("timezone")
    actual_tz = s.get("timezone")
    if expect_tz:
        tz_ok = _norm(actual_tz) == _norm(expect_tz)
        checks.append(_check("timezone", "pass" if tz_ok else "fail", expect_tz, actual_tz,
                             "时区与出口/profile 不一致（常见：海外代理 + Asia/Shanghai）。"))
    else:
        checks.append(_check("timezone", "pass", "auto", actual_tz[-64:] if actual_tz else actual_tz,
                             "未显式指定时区：按浏览器/系统实际值，仅记录。"))

    # 7) Client Hints：Chromium 应有 uaData，Camoufox(Firefox) 不应有
    ua_data = s.get("uaData")
    if engine_kind == "chromium":
        if not ua_data:
            checks.append(_check("client_hints", "warn", "navigator.userAgentData 存在", None,
                                 "Chromium 缺少 Client Hints，部分站点访问校验可能视为异常；检查 Chrome 版本/无痕设置。"))
        else:
            brands = " ".join(str(b.get("brand") or "") for b in (ua_data.get("brands") or []))
            ch_ok = ("chromium" in brands.lower()) or ("chrome" in brands.lower())
            checks.append(_check("client_hints", "pass" if ch_ok else "warn", "brands 含 Chromium/Chrome",
                                 brands[:120], "Client Hints 品牌列表异常。"))
    else:
        checks.append(_check("client_hints", "pass" if not ua_data else "warn",
                             "Firefox/Camoufox 无 userAgentData", bool(ua_data),
                             "Firefox 内核出现 Chromium 的 userAgentData 反而不自洽。"))

    # 7b) 高熵 Client Hints（v1.20.1）：版本/平台/移动端标记与 UA 自洽
    ua_high = s.get("uaHigh")
    if isinstance(ua_high, dict) and ua_high:
        hplat = _norm(ua_high.get("platform"))
        exp_ch = (exp or {}).get("ch", "")
        pf_ok = (not exp_ch) or (exp_ch in hplat) or (exp_ch == "macos" and "mac" in hplat)
        mob_ok = not bool(ua_high.get("mobile"))
        chrome_ver = ""
        for b in (ua_high.get("fullVersionList") or []):
            if isinstance(b, dict) and _norm(b.get("brand")) in ("google chrome", "chromium", "microsoft edge"):
                chrome_ver = str(b.get("version") or "")
                break
        m = re.search(r"(?:Chrome|Chromium)/(\d+)", ua)
        ua_major = m.group(1) if m else ""
        ver_ok = True if not (ua_major and chrome_ver) else (chrome_ver.split(".")[0] == ua_major)
        pv_ok = bool(str(ua_high.get("platformVersion") or "").strip())
        high_ok = pf_ok and mob_ok and ver_ok and pv_ok
        why = []
        if not pf_ok:
            why.append("UA-CH platform 与 profile.os 不一致")
        if not mob_ok:
            why.append("桌面端出现 mobile=true")
        if not ver_ok:
            why.append("UA 主版本与 fullVersionList 不一致")
        if not pv_ok:
            why.append("platformVersion 为空")
        checks.append(_check("client_hints_high", "pass" if high_ok else "fail",
                             "UA-CH 高熵元数据与 UA/OS 一致",
                             {"platform": ua_high.get("platform"), "platformVersion": ua_high.get("platformVersion"),
                              "fullVersionList": ua_high.get("fullVersionList"), "mobile": ua_high.get("mobile")},
                             "；".join(why) or "高熵 Client Hints 与主 UA/OS 自洽。"))
    elif engine_kind == "chromium" and ua_data and s.get("secureContext"):
        checks.append(_check("client_hints_high", "warn", "高熵 Client Hints 可读", None,
                             "高熵 Client Hints 不可用（可能被浏览器策略/扩展拦截）。"))

    # 7c) Worker 一致性（v1.20.1）：主世界与 Web Worker 的 navigator 必须一致
    worker = s.get("worker")
    if isinstance(worker, dict):
        issues = []
        if _norm(worker.get("language")) != _norm(s.get("language")):
            issues.append("language")
        if not _same_langs(worker.get("languages"), s.get("languages")):
            issues.append("languages")
        if str(worker.get("ua") or "") != ua:
            issues.append("userAgent")
        if _norm(worker.get("platform")) != _norm(platform):
            issues.append("platform")
        if worker.get("hardwareConcurrency") != s.get("hardwareConcurrency"):
            issues.append("hardwareConcurrency")
        checks.append(_check("worker_consistency", "pass" if not issues else "fail",
                             "主世界与 Worker 的 navigator 一致",
                             {"issues": issues, "worker": worker},
                             "主世界与 Web Worker 不一致（常见于只覆盖页面 navigator 的伪装有；" +
                             ("不一致项：" + ", ".join(issues) if issues else "已一致") + "）。"))

    # 7d) iframe 一致性（v1.20.1）：同源 iframe 的 navigator 必须与主世界一致
    iframe = s.get("iframe")
    if isinstance(iframe, dict):
        issues = []
        if _norm(iframe.get("language")) != _norm(s.get("language")):
            issues.append("language")
        if not _same_langs(iframe.get("languages"), s.get("languages")):
            issues.append("languages")
        if str(iframe.get("ua") or "") != ua:
            issues.append("userAgent")
        if _norm(iframe.get("platform")) != _norm(platform):
            issues.append("platform")
        if bool(iframe.get("webdriver")):
            issues.append("webdriver")
        checks.append(_check("iframe_consistency", "pass" if not issues else "fail",
                             "同源 iframe 的 navigator 与主世界一致",
                             {"issues": issues, "iframe": iframe},
                             "同源 iframe 与主世界不一致（常见于只对顶层页面注入的伪装）：" + (", ".join(issues) or "已一致")))

    # 7e) 窗口外框/内容区（v1.20.1）：outer == inner 且无边框，是固定 viewport/无头模拟的高信号
    win = s.get("window")
    if isinstance(win, dict):
        iw, ih = win.get("innerWidth") or 0, win.get("innerHeight") or 0
        ow, oh = win.get("outerWidth") or 0, win.get("outerHeight") or 0
        win_ok = iw > 0 and ih > 0 and ow >= iw and oh >= ih
        same_box = ow == iw and oh == ih
        if not win_ok:
            checks.append(_check("window_metrics", "fail", "outer >= inner > 0", win,
                                 "窗口尺寸异常（inner/outer 为 0 或 outer < inner），可能是无头/固定 viewport 模拟。"))
        elif same_box:
            checks.append(_check("window_metrics", "warn", "有浏览器外框（outer > inner）", win,
                                 "outerWidth/outerHeight 与 innerWidth/innerHeight 完全相等：真实桌面浏览器通常有标签栏/边框。" ))
        else:
            checks.append(_check("window_metrics", "pass", "outer >= inner > 0", win))

    # 8) 屏幕 / 硬件
    scr = s.get("screen") or {}
    w, h, cd = scr.get("width") or 0, scr.get("height") or 0, scr.get("colorDepth") or 0
    scr_ok = w > 0 and h > 0
    checks.append(_check("screen", "pass" if scr_ok else "fail", "width/height > 0",
                         {"width": w, "height": h, "colorDepth": cd, "dpr": scr.get("dpr")},
                         "屏幕尺寸为 0：典型的无头/最小化窗口异常。"))
    checks.append(_check("color_depth", "pass" if cd >= 24 else "warn", ">= 24", cd,
                         "色深过低不像真实桌面浏览器。"))
    hc = s.get("hardwareConcurrency")
    checks.append(_check("hardware_concurrency", "pass" if (isinstance(hc, (int, float)) and hc >= 1) else "warn",
                         ">= 1", hc, "CPU 核数缺失/为 0。"))
    dm = s.get("deviceMemory")
    if dm is not None:
        checks.append(_check("device_memory", "pass" if (isinstance(dm, (int, float)) and dm >= 1) else "warn",
                             ">= 1", dm, "deviceMemory 异常。"))

    # 8b) 真机屏幕基线对照（v1.20.1）：Chromium 应保持本机主屏逻辑尺寸/DPR
    if engine_kind == "chromium" and isinstance(host_screen, dict) and host_screen.get("width") and host_screen.get("height"):
        hw, hh = int(host_screen["width"]), int(host_screen["height"])
        hdpr = float(host_screen.get("dpr") or 1.0)
        sdpr = float(scr.get("dpr") or 0)
        host_ok = int(w or 0) == hw and int(h or 0) == hh and abs(sdpr - hdpr) <= 0.02
        checks.append(_check("host_screen", "pass" if host_ok else "fail",
                             {"width": hw, "height": hh, "dpr": hdpr},
                             {"width": w, "height": h, "dpr": sdpr},
                             "页面屏幕与真机主屏不一致：无头默认 800x600/dpr=1 或固定 viewport 属于高信号模拟；" +
                             ("已对齐本机真机基线。" if host_ok else "可关闭会话后重开（v1.20.1 无头会自动对齐）或改用有头模式。")))

    # 9) WebGL（eco 主动禁 WebGL 时跳过；SwiftShader/llvmpipe/软件渲染给出警告）
    blocking = bool(cfg.get("block_webgl"))
    webgl = s.get("webgl")
    if blocking and not webgl:
        checks.append(_check("webgl", "pass", "eco 已禁用 WebGL", None,
                             "eco 模式主动关闭 WebGL：普通自动化没问题，强校验站点建议切 lite/heavy。"))
    elif not webgl:
        checks.append(_check("webgl", "warn", "可用", None,
                             "WebGL 不可用：无头/禁用 GPU 时常见，强校验站点可能扣分。"))
    else:
        rend = str(webgl.get("renderer") or "")
        soft = any(t in rend.lower() for t in ("swiftshader", "llvmpipe", "software"))
        checks.append(_check("webgl", "warn" if soft else "pass", "硬件渲染器", rend[:160],
                             "检测到软件渲染器（SwiftShader/llvmpipe/Software）：无头或禁用 GPU 时常见；"
                             "若本机正常 Chrome 同为 Basic Render Driver 等真机特征则无需伪造 GPU。"))

    # 10) canvas 可读性（只记录 hash，不做真实性断言）
    canvas = s.get("canvas")
    checks.append(_check("canvas", "pass" if canvas else "warn", "可读", canvas,
                         "canvas 不可读或返回空：可能被隐私扩展/无头环境影响（只作提示）。"))

    # 11) v1.21：CDP 协议层泄漏探针（Runtime.enable 的 console preview 侧效应 + 自动化全局变量）
    cdp = s.get("cdp")
    if isinstance(cdp, dict):
        leak = cdp.get("runtimeEnableLeak")
        if leak is True:
            checks.append(_check("cdp_runtime_leak", "fail", "console.debug(error) 不触发 Error.stack getter",
                                 {"runtimeEnableLeak": True, "error": cdp.get("error")},
                                 "CDP Runtime.enable 泄漏探针触发：console.debug(error) 读取了页面定义的 stack getter，"
                                 "说明有客户端在监听 Runtime 域；优先确认使用 Patchright（不调用 Runtime.enable）。"))
        elif leak is False:
            checks.append(_check("cdp_runtime_leak", "pass", "console.debug(error) 不触发 Error.stack getter",
                                 {"runtimeEnableLeak": False}, "Runtime.enable 泄漏探针未触发。"))
        else:
            checks.append(_check("cdp_runtime_leak", "warn", "探针可运行", cdp, "CDP 探针未返回结果（页面可能限制 console 或对象定义）。"))
        globals_ = cdp.get("automationGlobals")
        if isinstance(globals_, list):
            checks.append(_check("automation_globals", "fail" if globals_ else "pass",
                                 "无 Playwright/Puppeteer/Selenium 全局痕迹", globals_[:10],
                                 "发现常见自动化全局变量/绑定名，可能是驱动注入痕迹或页面自身变量；请先确认来源。"))
        wd_native = cdp.get("webdriverGetterNative")
        if wd_native is False:
            checks.append(_check("webdriver_native", "warn", "navigator.webdriver getter 为原生函数", False,
                                 "navigator.webdriver getter 不是原生函数（被 JS 覆写），部分检测页会检查 toString/descriptor。"))
        elif wd_native is True:
            checks.append(_check("webdriver_native", "pass", "navigator.webdriver getter 为原生函数", True))

    # 12) v1.21：WebRTC 候选检查与代理时区一致性
    proxy = proxy if isinstance(proxy, dict) else {}
    webrtc = s.get("webrtc")
    if isinstance(webrtc, dict):
        cands = list(webrtc.get("candidates") or [])
        priv_ips = list(webrtc.get("privateIps") or [])
        pub_ips = list(webrtc.get("publicIps") or [])
        mdns = list(webrtc.get("mdns") or [])
        blocked = bool(webrtc.get("blocked")) or (not webrtc.get("available", True))
        guard = bool(cfg.get("block_webrtc"))
        proxy_active = bool(proxy.get("url") or proxy.get("id"))
        if guard and (priv_ips or pub_ips):
            checks.append(_check("webrtc_leak", "fail", "block_webrtc 后不暴露内网/公网 IP",
                                 {"privateIps": priv_ips, "publicIps": pub_ips, "mdns": mdns},
                                 "已启用 WebRTC 防泄漏但仍暴露 IP 候选：检查引擎/启动参数是否生效。"))
        elif guard and mdns:
            checks.append(_check("webrtc_leak", "pass", "WebRTC 防泄漏：仅 mDNS 随机名",
                                 {"mdns": mdns}, "WebRTC 仅产生 mDNS 随机名候选，未暴露真实 IP。"))
        elif proxy_active and priv_ips:
            checks.append(_check("webrtc_leak", "fail", "代理会话不暴露内网/真实 IP",
                                 {"privateIps": priv_ips, "publicIps": pub_ips, "mdns": mdns},
                                 "代理会话的 WebRTC 暴露了内网/本机 IP；v1.21 起 Chromium 代理会自动使用 "
                                 "--force-webrtc-ip-handling-policy=disable_non_proxied_udp，若仍出现请会话外重开确认版本。"))
        elif proxy_active and pub_ips:
            checks.append(_check("webrtc_leak", "warn", "代理会话 WebRTC 候选应为代理出口或 mDNS",
                                 {"publicIps": pub_ips, "mdns": mdns},
                                 "代理会话出现公网 srflx 候选：请确认该 IP 等于代理出口 IP（Camoufox 会改写为代理 IP，Chromium 代理应无候选）。"))
        elif blocked or not cands:
            checks.append(_check("webrtc_leak", "pass", "无 WebRTC 候选/已阻止",
                                 {"blocked": blocked, "candidates": len(cands)}, "WebRTC 未暴露候选。"))
        elif priv_ips:
            checks.append(_check("webrtc_leak", "warn" if not guard else "fail", "直连会话默认 mDNS 或代理屏蔽",
                                 {"privateIps": priv_ips, "mdns": mdns},
                                 "直连时 WebRTC 暴露局域网 IP（真实 Chrome 通常优先 mDNS .local）；可设 profile.block_webrtc=true 屏蔽。"))
        else:
            checks.append(_check("webrtc_leak", "pass", "无内网 IP 暴露", {"mdns": mdns, "publicIps": pub_ips}))
    if proxy.get("timezone"):
        ptz = str(proxy.get("timezone")).strip()
        ctz = str(cfg.get("timezone") or "").strip()
        if ctz and _norm(ctz) != _norm(ptz):
            checks.append(_check("proxy_timezone", "fail", f"profile.timezone 与代理出口一致 ({ptz})",
                                 f"profile.timezone={ctz}, proxy.timezone={ptz}",
                                 "代理出口记录的时区与 profile 显式时区不一致：美国 IP + Asia/Shanghai 是典型高信号。"))
        else:
            checks.append(_check("proxy_timezone", "pass", f"代理出口时区 {ptz}", ctz or ptz))

    fails = [c for c in checks if c["level"] == "fail"]
    warns = [c for c in checks if c["level"] == "warn"]
    score = max(0, min(100, 100 - 20 * len(fails) - 5 * len(warns)))
    top_hints = [c["hint"] for c in (fails + warns) if c.get("hint")][:5]
    return {
        "ok": len(fails) == 0,
        "profile": profile or cfg.get("name") or cfg.get("profile"),
        "engine": engine_kind,
        "mode": mode or cfg.get("runtime_mode"),
        "score": score,
        "grade": "A" if score >= 95 else ("B" if score >= 80 else ("C" if score >= 60 else "D")),
        "failed": len(fails),
        "warned": len(warns),
        "checks": checks,
        "failed_checks": _summarize_checks(fails),
        "warned_checks": _summarize_checks(warns),
        "hints": top_hints,
        "signals": {
            "ua": ua,
            "platform": platform,
            "language": s.get("language"),
            "languages": list(s.get("languages") or [])[:6],
            "timezone": actual_tz,
            "timezone_offset_min": s.get("timezoneOffsetMin"),
            "webdriver": wd,
            "screen": scr,
            "window": win,
            "hardwareConcurrency": hc,
            "deviceMemory": dm,
            "webgl": webgl,
            "uaData": ua_data,
            "uaHigh": ua_high,
            "worker": worker,
            "iframe": iframe,
            "canvas": canvas,
            "cdp": cdp,
            "webrtc": webrtc,
            "page": s.get("page"),
        },
        "host_screen": host_screen if isinstance(host_screen, dict) else None,
        "checked_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "hint": ("环境配置自洽" if not fails else "发现硬伤：先关闭会话重开干净 profile，确认引擎/OS/locale/时区一致后再访问强校验站点。"),
    }