"""browserkit 验证码适配层（验证码辅助服务）：检测页面验证码 → 调 ../chaojiying（免费）或 ../yescaptcha → 把 token/文字注入页面。

动作（bk captcha <action>）：
  scan  只检测当前页面的验证码（不扣点）：reCAPTCHA v2/v3/企业版、hCaptcha、Turnstile、Cloudflare 5秒盾、图片验证码候选
  solve 检测（或按 --type/--sitekey 指定）后调用 YesCaptcha 拿 token/结果，并注入隐藏字段/回调
  image 对指定图片元素截图 → 验证码辅助服务识别 → 可选 --fill 填入输入框

验证码辅助服务（--provider）：
  auto（默认）  图片验证码先试 超级鹰免费接口（tools/chaojiying，0 费用，1 次/分钟）→ 失败/限频自动回退 YesCaptcha
  chaojiying    只用超级鹰免费接口（--kind 8 中英数 / 6 计算题 / 9 图块定位）
  yescaptcha    只用 YesCaptcha（token 类 solve 只支持它）
依赖 tools/chaojiying（永久免费识别，API_KEY 在其 config/config.json）与 tools/yescaptcha（clientKey 在其 config/config.json，账本/脱敏由它负责）。纯标准库子进程调用，
在 executor 里跑，不阻塞守护进程事件循环。
"""
from __future__ import annotations
from .log_utils import ignore as _log_ignore

import asyncio
import json
import os
import subprocess
import time
from pathlib import Path
from urllib.parse import urlsplit

from . import paths

YC_DIR = paths.ROOT.parent / "yescaptcha"
YC_PY = Path(os.environ.get("BK_YESCAPTCHA_PY") or (YC_DIR / ".venv" / "Scripts" / "python.exe"))
CJ_DIR = paths.ROOT.parent / "chaojiying"
CJ_PY = Path(os.environ.get("BK_CHAOJIYING_PY") or (CJ_DIR / ".venv" / "Scripts" / "python.exe"))
CJ_KIND_NAME = {"8": "中英数识别", "6": "计算题", "9": "字块图形块定位"}

DETECT_JS = r"""
() => {
  const out = { url: location.href, title: document.title || '', widgets: [], cloudflare_challenge: false, image_candidates: [] };
  if (!document.documentElement) return out;
  const seen = new Set();
  const add = (w) => {
    if (!w || !w.sitekey) return;
    const k = w.type + '|' + w.sitekey;
    if (seen.has(k)) return;
    seen.add(k);
    out.widgets.push(w);
  };
  const clsOf = (el) => (typeof el.className === 'string' ? el.className : (el.getAttribute && el.getAttribute('class')) || '');
  let hasEnterprise = false;
  document.querySelectorAll('script[src]').forEach((s) => { if (/recaptcha/i.test(s.getAttribute('src') || '') && /enterprise/i.test(s.getAttribute('src') || '')) hasEnterprise = true; });
  // 1) 带 data-sitekey 的显式元素
  document.querySelectorAll('[data-sitekey]').forEach((el) => {
    const sk = el.getAttribute('data-sitekey');
    const cls = clsOf(el);
    if (!sk) return;
    if (/(^|\s)h-captcha(\s|$)/.test(cls) || el.hasAttribute('data-hcaptcha-widget-id')) {
      add({ type: 'hcaptcha', sitekey: sk, invisible: el.getAttribute('data-size') === 'invisible', callback: el.getAttribute('data-callback') || null, source: 'element' });
    } else if (/cf-turnstile/.test(cls) || el.hasAttribute('data-turnstile-callback')) {
      add({ type: 'turnstile', sitekey: sk, callback: el.getAttribute('data-callback') || null, response_field: el.getAttribute('data-response-field-name') || 'cf-turnstile-response', source: 'element' });
    } else if (/g-recaptcha/.test(cls)) {
      add({ type: hasEnterprise ? 'recaptcha_v2_enterprise' : 'recaptcha_v2', sitekey: sk, invisible: el.getAttribute('data-size') === 'invisible', callback: el.getAttribute('data-callback') || null, source: 'element' });
    }
  });
  // 2) iframe 里的 sitekey
  document.querySelectorAll('iframe').forEach((f) => {
    const src = f.getAttribute('src') || f.src || '';
    if (/recaptcha/i.test(src)) {
      const k = (src.match(/[?&]k=([^&]+)/) || [])[1];
      if (k) add({ type: hasEnterprise ? 'recaptcha_v2_enterprise' : 'recaptcha_v2', sitekey: decodeURIComponent(k), invisible: false, callback: null, source: 'iframe' });
      const r = (src.match(/[?&]render=([^&]+)/) || [])[1];
      if (r && r !== 'explicit') add({ type: hasEnterprise ? 'recaptcha_v3_enterprise' : 'recaptcha_v3', sitekey: decodeURIComponent(r), callback: null, source: 'iframe' });
    }
    if (/hcaptcha\.com/i.test(src)) {
      const m = src.match(/[?&]sitekey=([^&]+)/) || src.match(/sitekey%3D([^&%]+)/i) || src.match(/sitekey[=\/]([0-9a-f-]{20,})/i);
      if (m) add({ type: 'hcaptcha', sitekey: decodeURIComponent(m[1]), invisible: /invisible/i.test(src), callback: null, source: 'iframe' });
    }
    if (/challenges\.cloudflare\.com/i.test(src) && /turnstile/i.test(src)) {
      const k = (src.match(/[?&]sitekey=([^&]+)/) || src.match(/\/turnstile\/[^/]+\/([^/?]+)/) || [])[1];
      if (k) add({ type: 'turnstile', sitekey: decodeURIComponent(k), callback: null, response_field: 'cf-turnstile-response', source: 'iframe' });
    }
  });
  // 3) api.js?render=SITEKEY（v3 / 企业版 v3）
  document.querySelectorAll('script[src]').forEach((s) => {
    const src = s.getAttribute('src') || '';
    if (/recaptcha/i.test(src)) {
      const m = src.match(/[?&]render=([^&]+)/);
      if (m && m[1] !== 'explicit') {
        add({ type: /enterprise/i.test(src) ? 'recaptcha_v3_enterprise' : 'recaptcha_v3', sitekey: decodeURIComponent(m[1]), callback: null, source: 'script' });
      }
    }
  });
  // 4) Cloudflare 5 秒盾整页拦截（排除 Turnstile 表单组件）
  try {
    const t = ((document.title || '') + ' ' + ((document.body && document.body.innerText) || '').slice(0, 800)).toLowerCase();
    const cfEl = document.querySelector('#challenge-running, #cf-challenge-running, #challenge-stage, #cf-please-wait, .cf-browser-verification');
    const hasWidget = document.querySelector('[data-sitekey], .cf-turnstile, .g-recaptcha, .h-captcha');
    if (cfEl || (/just a moment|请稍候|checking your browser|attention required/.test(t) && !hasWidget)) out.cloudflare_challenge = true;
  } catch (e) {}
  // 5) 图片验证码候选（顺带找最近的可见文本输入框，供自动识别后回填）
  const imgRe = /captcha|verify|验证码|verification|checkcode|vcode|seccode|imgcode|authcode|randcode|yzm|code\.(jpg|jpeg|png|gif|bmp|webp|php|asp|aspx|jsp|do)/i;
  const IN_HINT = /验证码|captcha|verify|vcode|seccode|imgcode|imgtxt|authcode|yzm/i;
  const IN_SEL = 'input:not([type="hidden"]):not([type="submit"]):not([type="button"]):not([type="reset"]):not([type="checkbox"]):not([type="radio"]):not([type="file"]):not([type="image"])';
  const visBox = (el) => {
    try {
      const st = window.getComputedStyle(el);
      if (st.visibility === 'hidden' || st.display === 'none' || parseFloat(st.opacity || '1') === 0) return null;
      const r = el.getBoundingClientRect();
      if (r.width < 60 || r.height < 16) return null;
      return r;
    } catch (e) { return null; }
  };
  const nearInput = (im, r) => {
    const icx = r.left + r.width / 2, icy = r.top + r.height / 2;
    let best = null, bestD = 1e18;
    const pool = new Set();
    try {
      const form = im.closest('form');
      if (form) form.querySelectorAll(IN_SEL).forEach((el) => pool.add(el));
      let box = im.parentElement;
      for (let d = 0; d < 5 && box && box !== document.body; d++, box = box.parentElement) {
        box.querySelectorAll(IN_SEL).forEach((el) => pool.add(el));
      }
      if (!pool.size) document.querySelectorAll(IN_SEL).forEach((el) => pool.add(el));
    } catch (e) {}
    pool.forEach((el) => {
      const ir = visBox(el);
      if (!ir) return;
      const dx = (ir.left + ir.width / 2) - icx, dy = (ir.top + ir.height / 2) - icy;
      const d2 = dx * dx + dy * dy;
      if (d2 < bestD) { bestD = d2; best = el; }
    });
    return best;
  };
  const inputHint = (el) => {
    try {
      return IN_HINT.test([el.id || '', el.getAttribute('name') || '', el.getAttribute('placeholder') || '',
                           typeof el.className === 'string' ? el.className : ''].join(' '));
    } catch (e) { return false; }
  };
  let imgIdx = 0;
  document.querySelectorAll('img').forEach((im) => {
    const sig = [im.id, im.name, im.className, im.alt, im.title, im.getAttribute('src') || ''].join(' ');
    const r = im.getBoundingClientRect();
    const broken = !im.complete || im.naturalWidth === 0;
    const nameHit = imgRe.test(sig);
    // 裂图（加载失败变成 16×16 图标）只在 src 明确像验证码时保留为候选，交给上层自动重载
    if ((r.width < 20 || r.height < 12) && !(broken && nameHit)) return;
    // 命中方式 a：图片自身标识像验证码；命中方式 b（站点无关的结构启发式）：
    // 图片尺寸像验证码（40~520 × 16~180）且紧邻的可见输入框 name/placeholder/id 含 验证码/captcha/imgtxt/vcode 等字样
    let hit = nameHit;
    let inp = null;
    if (hit) {
      inp = nearInput(im, r);
    } else if (r.width >= 40 && r.width <= 520 && r.height >= 16 && r.height <= 180) {
      const cand = nearInput(im, r);
      if (cand && inputHint(cand)) { hit = true; inp = cand; }
    }
    if (!hit) return;
    const idx = imgIdx++;
    try { im.setAttribute('data-bk-capimg', String(idx)); } catch (e) {}
    if (inp) { try { inp.setAttribute('data-bk-capin', String(idx)); } catch (e) {} }
    // 像素指纹（同源图片才可读 canvas）：验证码「换一张」后 src 常常不变但位图变了，用它区分是不是同一张图
    let fp = '';
    try {
      const cv = document.createElement('canvas'); cv.width = 16; cv.height = 16;
      const g = cv.getContext('2d');
      g.drawImage(im, 0, 0, 16, 16);
      const d = g.getImageData(0, 0, 16, 16).data;
      let s = 0;
      for (let k = 0; k < d.length; k += 4) s = (Math.imul(s, 31) + d[k] + d[k + 1] * 3 + d[k + 2] * 7) >>> 0;
      fp = s.toString(16);
    } catch (e) { fp = ''; }
    out.image_candidates.push({
      src: (im.currentSrc || im.src || '').slice(0, 200),
      id: im.id || '', alt: im.alt || '', class: clsOf(im).slice(0, 80),
      width: Math.round(r.width), height: Math.round(r.height),
      ref: im.getAttribute('data-bk-ref') || null,
      attr: idx,
      auto_target: 'img[data-bk-capimg="' + idx + '"]',
      auto_fill: inp ? ('input[data-bk-capin="' + idx + '"]') : null,
      has_input: !!inp,
      fp: fp,
      broken: !im.complete || im.naturalWidth === 0,
      input: inp ? { id: inp.id || '', name: inp.getAttribute('name') || '', placeholder: inp.getAttribute('placeholder') || '' } : null
    });
  });
  return out;
}
"""

INJECT_JS = r"""
(args) => {
  const setVal = (el, v) => {
    const proto = el.tagName === 'TEXTAREA' ? window.HTMLTextAreaElement.prototype : window.HTMLInputElement.prototype;
    const desc = Object.getOwnPropertyDescriptor(proto, 'value');
    try { desc.set.call(el, v); } catch (e) { el.value = v; }
    el.dispatchEvent(new Event('input', { bubbles: true }));
    el.dispatchEvent(new Event('change', { bubbles: true }));
  };
  const ensureField = (name) => {
    let els = Array.from(document.querySelectorAll('textarea[name="' + name + '"], textarea#' + name + ', input[name="' + name + '"], input#' + name + ''));
    if (!els.length) {
      const ta = document.createElement('textarea');
      ta.id = name; ta.name = name; ta.style.display = 'none';
      document.body.appendChild(ta);
      els = [ta];
    }
    return els;
  };
  const res = { fields: {}, callback: null, callbackCalled: false, callbackMode: null, error: null };
  try {
    for (const name of (args.fields || [])) {
      const els = ensureField(name);
      els.forEach(el => setVal(el, args.token));
      res.fields[name] = els.length;
    }
    let cbName = args.callback || null;
    if (!cbName && args.callbackSelector) {
      const w = document.querySelector(args.callbackSelector);
      if (w) cbName = w.getAttribute('data-callback');
    }
    if (cbName) {
      res.callback = cbName;
      try {
        const fn = window[cbName];
        if (typeof fn === 'function') { fn(args.token); res.callbackCalled = true; res.callbackMode = 'direct'; }
      } catch (e) { res.error = 'callback: ' + String(e); }
      // browserkit 的 Chromium evaluate 运行在隔离世界，拿不到页面主世界的 data-callback 函数，
      // 交由上层用 eval_main（CDP 主世界）补调用。
    }
  } catch (e) { res.error = String(e); }
  return res;
}
"""

TYPE_TASK = {
    "recaptcha_v2": "NoCaptchaTaskProxyless",
    "recaptcha_v2_enterprise": "RecaptchaV2EnterpriseTaskProxyless",
    "recaptcha_v3": "RecaptchaV3TaskProxyless",
    "recaptcha_v3_enterprise": "RecaptchaV3EnterpriseTask",
    "hcaptcha": "HCaptchaTaskProxyless",
    "turnstile": "TurnstileTaskProxyless",
    "cloudflare": "CloudFlareTaskS3",
}

INJECT_FIELDS = {
    "recaptcha_v2": ["g-recaptcha-response"],
    "recaptcha_v2_enterprise": ["g-recaptcha-response"],
    "recaptcha_v3": ["g-recaptcha-response"],
    "recaptcha_v3_enterprise": ["g-recaptcha-response"],
    "hcaptcha": ["h-captcha-response", "g-recaptcha-response"],
    "turnstile": ["cf-turnstile-response"],
}

CALLBACK_SEL = {
    "recaptcha_v2": ".g-recaptcha[data-callback]",
    "recaptcha_v2_enterprise": ".g-recaptcha[data-callback]",
    "recaptcha_v3": ".g-recaptcha[data-callback]",
    "recaptcha_v3_enterprise": ".g-recaptcha[data-callback]",
    "hcaptcha": ".h-captcha[data-callback]",
    "turnstile": ".cf-turnstile[data-callback]",
}


CAPTCHA_RULE = ("验证码统一交给验证码辅助服务处理，不要截图读字、手动输入、手算坐标或反复试错："
                "返回里有 captcha_alert 就照 next_cmd 执行；图片码 auto 会自动免费识别并回填，失败才回退 YesCaptcha。")

_AUTO_IMG_MIN_W = 40
_AUTO_IMG_MIN_H = 16


def run_yc(args: list, timeout: float = 240) -> dict:
    """同步调用 tools/yescaptcha（python -m yescaptcha），返回解析后的 JSON。"""
    if not YC_PY.exists():
        return {"ok": False, "errorCode": "YESCAPTCHA_MISSING",
                "errorDescription": f"未找到 yescaptcha provider ({YC_PY})；安装同级的 yescaptcha 工具，或用环境变量 BK_YESCAPTCHA_PY 指定其 python 入口"}
    env = dict(os.environ)
    env.update({"PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8", "PYTHONWARNINGS": "ignore"})
    cmd = [str(YC_PY), "-W", "ignore", "-m", "yescaptcha", *[str(a) for a in args]]
    try:
        p = subprocess.run(
            cmd, cwd=str(YC_DIR), capture_output=True, timeout=timeout, env=env,
            creationflags=(0x08000000 if os.name == "nt" else 0),
        )
    except subprocess.TimeoutExpired:
        return {"ok": False, "errorCode": "LOCAL_PROCESS_TIMEOUT",
                "errorDescription": f"yescaptcha 子进程超过 {timeout:g}s 未返回"}
    out = (p.stdout or b"").decode("utf-8", errors="replace").strip()
    err = (p.stderr or b"").decode("utf-8", errors="replace").strip()
    try:
        return json.loads(out)
    except Exception:
        i, j = out.find("{"), out.rfind("}")
        if i >= 0 and j > i:
            try:
                return json.loads(out[i:j + 1])
            except Exception:
                _log_ignore(__name__, "line 296")
    return {"ok": False, "errorCode": "YESCAPTCHA_BAD_OUTPUT", "errorDescription": f"stdout={out[:300]} stderr={err[:300]}"}


async def yc_call(args: list, timeout: float = 240) -> dict:
    return await asyncio.get_running_loop().run_in_executor(None, lambda: run_yc(args, timeout))


def run_cjy(args: list, timeout: float = 90) -> dict:
    """同步调用 tools/chaojiying（python -m chaojiying），返回解析后的 JSON（免费接口，1 次/分钟）。"""
    if not CJ_PY.exists():
        return {"ok": False, "errorCode": "CHAOJIYING_MISSING",
                "errorDescription": f"未找到 chaojiying provider ({CJ_PY})；安装同级的 chaojiying 工具，或用环境变量 BK_CHAOJIYING_PY 指定其 python 入口"}
    env = dict(os.environ)
    env.update({"PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8", "PYTHONWARNINGS": "ignore"})
    cmd = [str(CJ_PY), "-W", "ignore", "-m", "chaojiying", *[str(a) for a in args]]
    try:
        p = subprocess.run(
            cmd, cwd=str(CJ_DIR), capture_output=True, timeout=timeout, env=env,
            creationflags=(0x08000000 if os.name == "nt" else 0),
        )
    except subprocess.TimeoutExpired:
        return {"ok": False, "errorCode": "LOCAL_PROCESS_TIMEOUT",
                "errorDescription": f"chaojiying 子进程超过 {timeout:g}s 未返回"}
    out = (p.stdout or b"").decode("utf-8", errors="replace").strip()
    err = (p.stderr or b"").decode("utf-8", errors="replace").strip()
    try:
        return json.loads(out)
    except Exception:
        i, j = out.find("{"), out.rfind("}")
        if i >= 0 and j > i:
            try:
                return json.loads(out[i:j + 1])
            except Exception:
                _log_ignore(__name__, "line 330")
    return {"ok": False, "errorCode": "CHAOJIYING_BAD_OUTPUT", "errorDescription": f"stdout={out[:300]} stderr={err[:300]}"}


async def cjy_call(args: list, timeout: float = 90) -> dict:
    return await asyncio.get_running_loop().run_in_executor(None, lambda: run_cjy(args, timeout))


async def scan_page(session) -> dict:
    data = await session.page.evaluate(DETECT_JS)
    if not isinstance(data, dict):
        data = {}
    return data


def _pick_widget(detect: dict, captcha_type: str) -> dict | None:
    widgets = detect.get("widgets") or []
    if captcha_type and captcha_type != "auto":
        for w in widgets:
            if w.get("type") == captcha_type:
                return w
        return None
    return widgets[0] if widgets else None


async def action_scan(session, **_kw) -> dict:
    detect = await scan_page(session)
    widgets = detect.get("widgets") or []
    rec = None
    if widgets:
        w = widgets[0]
        rec = {"action": "solve", "type": w.get("type"), "sitekey": w.get("sitekey"),
               "tip": f"bk.cmd captcha -p {session.profile} solve --type {w.get('type')}"}
    elif detect.get("cloudflare_challenge"):
        rec = {"action": "solve", "type": "cloudflare", "sitekey": None,
               "tip": f"bk.cmd captcha -p {session.profile} solve --proxy http://user:pass@host:port"}
    elif detect.get("image_candidates"):
        c0 = detect["image_candidates"][0]
        rec = {"action": "image", "type": "image", "target": c0.get("auto_target") or "<img 选择器>",
               "fill": c0.get("auto_fill"),
               "tip": f"bk.cmd captcha -p {session.profile} image --target {c0.get('auto_target') or '<img>'}"
                      + (f" --fill {c0.get('auto_fill')}" if c0.get("auto_fill") else "")}
    return {
        "ok": True, "action": "scan", "profile": session.profile,
        "url": detect.get("url") or session.page.url, "title": detect.get("title") or "",
        "widgets": widgets,
        "cloudflare_challenge": bool(detect.get("cloudflare_challenge")),
        "image_candidates": detect.get("image_candidates") or [],
        "recommendation": rec,
        "rule": CAPTCHA_RULE,
    }


def _extract_token(solution: dict) -> str | None:
    for k in ("gRecaptchaResponse", "token", "text"):
        v = solution.get(k)
        if isinstance(v, str) and v:
            return v
    return None


async def _apply_cf_cookies(session, solution: dict, url: str) -> dict:
    cookies = solution.get("cookies") or {}
    if not isinstance(cookies, dict) or not cookies:
        return {"applied": 0, "names": [], "note": "solution.cookies 为空或格式未知"}
    host = urlsplit(url).hostname or ""
    items = []
    for name, value in cookies.items():
        if not isinstance(value, str):
            value = str(value)
        items.append({"name": str(name), "value": value, "domain": host, "path": "/"})
    try:
        await session.ctx.add_cookies(items)
        return {"applied": len(items), "names": list(cookies.keys()),
                "note": "已写入当前上下文 Cookie；cf_clearance 与返回的 user_agent(Linux Chrome) 及代理 IP 绑定，浏览器 UA/IP 不一致时可能仍被拦"}
    except Exception as exc:  # noqa: BLE001
        return {"applied": 0, "names": list(cookies.keys()), "error": str(exc)}


async def action_solve(session, captcha_type="auto", sitekey=None, url=None, page_action=None,
                       invisible=None, proxy=None, task_type=None, timeout=170, no_inject=False,
                       provider="auto", **_kw) -> dict:
    prov = str(provider or "auto").lower()
    if prov == "chaojiying":
        return {"ok": False, "action": "solve", "provider": "chaojiying", "errorCode": "PROVIDER_UNSUPPORTED",
                "errorDescription": "超级鹰免费接口只支持图片识别（image 动作：中英数/计算题/图块定位），"
                                    "reCAPTCHA/hCaptcha/Turnstile/Cloudflare 的 token 类请用 --provider yescaptcha 或 auto"}
    t0 = time.perf_counter()
    detect = await scan_page(session)
    widget = _pick_widget(detect, captcha_type or "auto")
    ctype = captcha_type if captcha_type and captcha_type != "auto" else (widget or {}).get("type")
    if not ctype and detect.get("cloudflare_challenge"):
        ctype = "cloudflare"
    if not ctype:
        return {"ok": False, "action": "solve", "errorCode": "NO_CAPTCHA_FOUND",
                "errorDescription": "当前页面未检测到可处理的验证码（可用 --type 指定，或先 scan 查看）",
                "url": session.page.url, "widgets": detect.get("widgets") or [],
                "image_candidates": detect.get("image_candidates") or []}

    sitekey = sitekey or (widget or {}).get("sitekey")
    if ctype != "cloudflare" and not sitekey:
        return {"ok": False, "action": "solve", "errorCode": "MISSING_SITEKEY",
                "errorDescription": f"{ctype} 需要 sitekey（页面没检测到，请传 --sitekey）"}
    page_url = url or session.page.url
    if ctype == "recaptcha_v2" and invisible is None and widget:
        invisible = bool(widget.get("invisible"))
    t = task_type or TYPE_TASK.get(ctype)
    if not t:
        return {"ok": False, "action": "solve", "errorCode": "UNKNOWN_CAPTCHA_TYPE",
                "errorDescription": f"不支持的验证码类型: {ctype}"}

    timeout = min(float(timeout or 170), 210)
    yc_args = ["solve", "--type", t, "--timeout", str(timeout)]
    if ctype == "cloudflare":
        px = proxy or (getattr(session, "proxy", None) or {}).get("url")
        if not px:
            return {"ok": False, "action": "solve", "errorCode": "MISSING_PROXY",
                    "errorDescription": "Cloudflare 5 秒盾任务需要带 --proxy http://user:pass@host:port（不能用本机/内网地址）"}
        yc_args += ["--url", page_url, "--proxy", px, "--param", 'requiredCookies=["cf_clearance"]']
    else:
        yc_args += ["--url", page_url, "--sitekey", sitekey]
        if page_action:
            yc_args += ["--action", page_action]
        if invisible:
            yc_args += ["--invisible"]
        if ctype == "hcaptcha":
            ua_res = await yc_call(["useragent"], timeout=30)
            if ua_res.get("ok") and ua_res.get("userAgent"):
                yc_args += ["--param", "userAgent=" + str(ua_res["userAgent"])]

    res = await yc_call(yc_args, timeout=timeout + 45)
    if not res.get("ok"):
        return {"ok": False, "action": "solve", "captcha_type": ctype, "taskType": t, "sitekey": sitekey,
                "errorCode": res.get("errorCode"), "errorDescription": res.get("errorDescription") or res.get("error"),
                "taskId": res.get("taskId")}

    solution = res.get("solution") or {}
    token = _extract_token(solution)
    out = {
        "ok": True, "action": "solve", "provider": "yescaptcha", "profile": session.profile, "url": page_url,
        "captcha_type": ctype, "taskType": t, "sitekey": sitekey,
        "taskId": res.get("taskId"), "mode": res.get("mode"), "status": res.get("status"),
        "elapsed_s": res.get("elapsed_s"), "price_points": res.get("price_points"),
        "price_cny": res.get("price_cny"), "solution": solution, "token": token,
    }
    if ctype == "hcaptcha" and solution.get("userAgent"):
        out["userAgent"] = solution.get("userAgent")
    if ctype == "turnstile" and solution.get("userAgent"):
        out["userAgent"] = solution.get("userAgent")

    if ctype == "cloudflare":
        out["cookies"] = await _apply_cf_cookies(session, solution, page_url)
        out["note"] = "如需页面内容可直接用 solution.content；Cookie 与返回的 user_agent、代理 IP 绑定"
        out["total_s"] = round(time.perf_counter() - t0, 2)
        return out

    if no_inject:
        out["injected"] = {"skipped": True}
        out["total_s"] = round(time.perf_counter() - t0, 2)
        return out
    if not token:
        out["injected"] = {"ok": False, "error": "solution 里没有可注入的 token"}
        out["total_s"] = round(time.perf_counter() - t0, 2)
        return out

    fields = list(INJECT_FIELDS.get(ctype) or ["g-recaptcha-response"])
    if ctype == "turnstile" and widget and widget.get("response_field"):
        fields = [widget.get("response_field")]
    inject_args = {"token": token, "fields": fields, "callback": (widget or {}).get("callback"),
                   "callbackSelector": CALLBACK_SEL.get(ctype)}
    try:
        injected = await session.page.evaluate(INJECT_JS, inject_args)
    except Exception as exc:  # noqa: BLE001
        injected = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
    if isinstance(injected, dict) and inject_args.get("callback") and not injected.get("callbackCalled"):
        # 隔离世界调不到主世界回调：用 CDP 主世界再调一次 data-callback
        cb_name = str(inject_args.get("callback") or "")
        expr = (
            "(function(){try{var f=window[" + json.dumps(cb_name) + "];"
            "if(typeof f==='function'){f(" + json.dumps(token) + ");return 'called';}"
            "return 'missing';}catch(e){return 'error:'+e;}})()"
        )
        mr = await session.eval_main(expr)
        st = mr.get("result") if mr.get("ok") else f"error:{mr.get('error')}"
        if st == "called":
            injected["callbackCalled"] = True
            injected["callbackMode"] = "main-world"
        else:
            injected["callbackMode"] = f"main-world:{st}"
    out["injected"] = injected
    out["total_s"] = round(time.perf_counter() - t0, 2)
    return out


async def action_image(session, target=None, fill_target=None, task_type=None, timeout=120,
                       provider="auto", kind=None, **_kw) -> dict:
    if not target:
        return {"ok": False, "action": "image", "errorCode": "MISSING_TARGET",
                "errorDescription": "image 动作需要 --target <图片元素 ref 或 CSS 选择器>"}
    prov = str(provider or "auto").lower()
    if prov not in ("auto", "chaojiying", "yescaptcha"):
        return {"ok": False, "action": "image", "errorCode": "BAD_PROVIDER",
                "errorDescription": f"--provider 只支持 auto / chaojiying / yescaptcha，收到: {provider}"}
    cj_kind = str(kind or "8")
    if cj_kind not in CJ_KIND_NAME:
        return {"ok": False, "action": "image", "errorCode": "BAD_KIND",
                "errorDescription": f"--kind 只支持 8（中英数）/ 6（计算题）/ 9（图块定位），收到: {kind}"}
    t0 = time.perf_counter()
    loc = session._resolve(target)
    cap_dir = paths.DATA_DIR / "captcha"
    cap_dir.mkdir(parents=True, exist_ok=True)
    shot = cap_dir / f"{session.profile}-{int(time.time() * 1000)}.png"
    await loc.screenshot(path=str(shot))

    attempts: list[dict] = []
    cj: dict | None = None

    # 1) 验证码辅助服务优先：超级鹰免费接口（0 费用，1 次/分钟）
    if prov in ("auto", "chaojiying"):
        cj = await cjy_call(["solve", "--image", str(shot), "--kind", cj_kind], timeout=min(float(timeout or 60), 60) + 15)
        # auto 模式下被「1 次/分钟」本地限频卡住 → 等它恢复（最多 65s，免费接口窗口就是 1 次/分钟）再免费重试一次；
        # 不要急着回退 YesCaptcha：实测其 OCR 对花体字符码错误率高（返回重复串/多字），免费通道准确得多
        if prov == "auto" and not cj.get("ok") and cj.get("errorCode") == "RATE_LIMITED":
            ra = cj.get("retryAfter")
            try:
                wait_s = float(ra) if ra is not None else None
            except Exception:
                wait_s = None
            if wait_s is not None and 0 < wait_s <= 65:
                await asyncio.sleep(wait_s + 0.3)
                cj = await cjy_call(["solve", "--image", str(shot), "--kind", cj_kind], timeout=min(float(timeout or 60), 60) + 15)
        if cj.get("ok") and cj.get("text"):
            text = str(cj.get("text"))
            out = {
                "ok": True, "action": "image", "profile": session.profile, "provider": "chaojiying",
                "kind": cj_kind, "kind_name": CJ_KIND_NAME.get(cj_kind), "taskType": f"ChaojiyingFreeOCR{cj_kind}",
                "taskId": cj.get("pic_id"), "pic_id": cj.get("pic_id"), "err_no": cj.get("err_no", 0),
                "mode": "sync", "elapsed_s": cj.get("elapsed_s"), "ms": cj.get("ms"),
                "price_points": 0, "price_cny": 0.0,
                "solution": cj.get("solution") or {"text": text, "pic_id": cj.get("pic_id")},
                "text": text, "screenshot": str(shot),
            }
            if cj.get("objects"):
                out["objects"] = cj.get("objects")
            if prov == "auto":
                out["attempts"] = [{"provider": "chaojiying", "ok": True}]
            if fill_target and text:
                out["filled"] = await session.fill(fill_target, text)
            out["total_s"] = round(time.perf_counter() - t0, 2)
            return out
        attempts.append({"provider": "chaojiying", "kind": cj_kind, "ok": False,
                         "errorCode": cj.get("errorCode"), "errorDescription": cj.get("errorDescription"),
                         "retryAfter": cj.get("retryAfter")})
        if prov == "chaojiying":
            return {"ok": False, "action": "image", "provider": "chaojiying", "kind": cj_kind,
                    "taskType": f"ChaojiyingFreeOCR{cj_kind}", "screenshot": str(shot),
                    "errorCode": cj.get("errorCode"), "errorDescription": cj.get("errorDescription") or cj.get("error"),
                    "retryAfter": cj.get("retryAfter"), "attempts": attempts,
                    "total_s": round(time.perf_counter() - t0, 2)}

    # 2) 回退 / 指定：YesCaptcha
    t = task_type or "ImageToTextTaskOcrBase"
    timeout = min(float(timeout or 120), 210)
    res = await yc_call(["solve", "--type", t, "--image", str(shot), "--timeout", str(timeout)], timeout=timeout + 45)
    if not res.get("ok"):
        return {"ok": False, "action": "image", "provider": "yescaptcha", "taskType": t, "screenshot": str(shot),
                "errorCode": res.get("errorCode"), "errorDescription": res.get("errorDescription") or res.get("error"),
                "taskId": res.get("taskId"), "attempts": attempts,
                "total_s": round(time.perf_counter() - t0, 2)}
    solution = res.get("solution") or {}
    text = solution.get("text") if isinstance(solution, dict) else None
    out = {
        "ok": True, "action": "image", "provider": "yescaptcha", "profile": session.profile, "taskType": t,
        "taskId": res.get("taskId"), "mode": res.get("mode"), "elapsed_s": res.get("elapsed_s"),
        "price_points": res.get("price_points"), "price_cny": res.get("price_cny"),
        "solution": solution, "text": text, "screenshot": str(shot),
    }
    if prev_attempts := attempts:  # noqa: F821 — Python 3.8+ 海象
        out["attempts"] = prev_attempts
        out["fallback_from"] = "chaojiying"
    if fill_target and text:
        out["filled"] = await session.fill(fill_target, text)
    out["total_s"] = round(time.perf_counter() - t0, 2)
    return out


_WAIT_IMAGES_JS = r"""
(ms) => new Promise((res) => {
  try {
    const imgs = Array.from(document.images || []);
    const pending = imgs.filter(i => !i.complete || i.naturalWidth === 0);
    if (!pending.length) return res(0);
    let done = 0;
    const timer = setTimeout(() => res(done), ms);
    pending.forEach(i => {
      const f = () => { done++; if (done >= pending.length) { clearTimeout(timer); res(done); } };
      i.addEventListener('load', f, { once: true });
      i.addEventListener('error', f, { once: true });
    });
  } catch (e) { res(-1); }
})
"""


async def auto_handle(session, kind="8", provider="auto") -> dict | None:
    """goto / snapshot / click / press 之后自动跑：发现验证码就挂 captcha_alert。
       - 图片验证码（带可见输入框）→ 直接走验证码辅助服务（provider=auto：超级鹰免费→失败/限频回退 YesCaptcha）识别并回填输入框；
       - token 类（reCAPTCHA/hCaptcha/Turnstile）与 Cloudflare 盾 → 不自动扣点，只给 next_cmd 让 Agent 立即调用；
       同一会话同一 url+图片只自动尝试一次（失败不循环扣点）。只读探测，任何异常都吞掉、不影响主流程。"""
    try:
        # 「换一张」/ 首屏：验证码图可能还在加载（旧位图或 0×0），先等图片加载完再扫（全部已加载时立即返回）
        try:
            await session.page.evaluate(_WAIT_IMAGES_JS, 1500)
        except Exception:
            _log_ignore(__name__, "line 644")
        detect = await scan_page(session)
        # 「换一张」后验证码图偶尔加载失败（裂图：complete 但 naturalWidth=0，rect 16×16）→ 自动重设 src 再等它加载后重扫
        if isinstance(detect, dict) and not (detect.get("widgets") or detect.get("cloudflare_challenge")):
            _c0 = detect.get("image_candidates") or []
            _b = next((c for c in _c0 if c.get("broken")), None)
            if _b and not any((not c.get("broken")) and c.get("has_input") and int(c.get("width") or 0) >= _AUTO_IMG_MIN_W for c in _c0):
                try:
                    await session.page.evaluate(
                        "(sel) => { const im = document.querySelector(sel); if (im) { const u = new URL(im.src, location.href); u.searchParams.set('_bkr', String(Date.now())); im.src = u.toString(); } }",
                        _b.get("auto_target"))
                    await session.page.evaluate(_WAIT_IMAGES_JS, 2500)
                    d2 = await scan_page(session)
                    if isinstance(d2, dict):
                        detect = d2
                except Exception:
                    _log_ignore(__name__, "line 660")
    except Exception:
        return None
    if not isinstance(detect, dict):
        return None
    widgets = detect.get("widgets") or []
    cands = detect.get("image_candidates") or []
    cf = bool(detect.get("cloudflare_challenge"))
    if not widgets and not cands and not cf:
        try:
            session.last_captcha = None
        except Exception:
            _log_ignore(__name__, "line 672")
        return None
    url = detect.get("url") or getattr(session.page, "url", "")
    alert = None
    if widgets:
        w = widgets[0]
        typ = str(w.get("type") or "captcha")
        alert = {
            "detected": True, "kind": "token_widget", "type": typ, "sitekey": w.get("sitekey"),
            "status": "needs_solve", "next_cmd": f"bk.cmd captcha -p {session.profile} solve --type {typ}",
            "rule": CAPTCHA_RULE,
            "note": "token 类验证码由验证码辅助服务 solve 获取 token 并注入隐藏字段与回调（YesCaptcha 扣点），无需手动点击或查找 token",
        }
    elif cands:
        auto_c = None
        for c in cands:
            if c.get("has_input") and int(c.get("width") or 0) >= _AUTO_IMG_MIN_W and int(c.get("height") or 0) >= _AUTO_IMG_MIN_H:
                auto_c = c
                break
        entry = {
            "detected": True, "kind": "image", "type": "image", "count": len(cands),
            "candidates": [{k: c.get(k) for k in ("src", "id", "width", "height", "has_input", "auto_target", "auto_fill", "fp", "broken")}
                           for c in cands][:5],
            "rule": CAPTCHA_RULE,
        }
        if auto_c:
            target, fill_target = auto_c.get("auto_target"), auto_c.get("auto_fill")
            done = getattr(session, "_cap_auto_done", None)
            if done is None:
                done = {}
                session._cap_auto_done = done
            key = f"{url}|{auto_c.get('src')}|{auto_c.get('id')}|{auto_c.get('fp') or ''}"
            retry_cmd = (f"bk.cmd captcha -p {session.profile} image --target \"{target}\" --fill \"{fill_target}\" --kind {kind}")
            prev = done.get(key)
            if prev and prev.get("ok"):
                entry.update({
                    "status": "auto_solved_previously", "provider": prev.get("provider"), "text": prev.get("text"),
                    "price_points": prev.get("price_points"), "next_cmd": None,
                    "note": "这张图本次会话已自动识别并填入过（text 见上），直接继续提交；若页面提示验证码错误，先换图/刷新（点「换一张」）再 snap，别重试同一张",
                })
            elif prev:
                entry.update({"status": "already_attempted", "next_cmd": retry_cmd,
                              "note": "这张图片验证码本次会话已自动尝试过且失败，未重复扣点；换图/刷新后再 snap，或执行 next_cmd"})
            else:
                try:
                    r = await action_image(session, target=target, fill_target=fill_target,
                                           provider=provider, kind=kind, timeout=60)
                except Exception as e:  # noqa: BLE001
                    r = {"ok": False, "errorCode": "AUTO_IMAGE_ERROR", "errorDescription": f"{type(e).__name__}: {e}"}
                if r.get("ok") and r.get("text"):
                    done[key] = {"ok": True, "text": r.get("text"), "provider": r.get("provider"),
                                 "price_points": r.get("price_points")}
                    entry.update({
                        "status": "auto_solved", "provider": r.get("provider"), "text": r.get("text"),
                        "price_points": r.get("price_points"), "filled": r.get("filled"),
                        "attempts": r.get("attempts"), "elapsed_s": r.get("total_s"),
                        "next_cmd": None,
                        "note": "已自动用验证码辅助服务识别并填入输入框；直接继续提交即可（filled.ok 为 false 时用 bk fill 手动填 text）",
                    })
                else:
                    done[key] = {"ok": False, "errorCode": r.get("errorCode")}
                    entry.update({
                        "status": "auto_failed", "errorCode": r.get("errorCode"),
                        "errorDescription": r.get("errorDescription"), "attempts": r.get("attempts"),
                        "retryAfter": r.get("retryAfter"), "next_cmd": retry_cmd,
                    })
        else:
            c0 = cands[0]
            entry.update({
                "status": "needs_image",
                "next_cmd": f"bk.cmd captcha -p {session.profile} image --target \"{c0.get('auto_target') or '<img 选择器>'}\""
                            + (f" --fill \"{c0.get('auto_fill')}\"" if c0.get("auto_fill") else ""),
                "note": "检测到图片验证码但没找到紧邻的可见输入框，需要手动给 --target/--fill（先 bk.cmd captcha -p <profile> scan 看候选）",
            })
        alert = entry
    elif cf:
        alert = {
            "detected": True, "kind": "cloudflare", "type": "cloudflare", "status": "needs_wait",
            "next_cmd": f"bk.cmd wait-clear -p {session.profile} --timeout 25", "rule": CAPTCHA_RULE,
        }
    try:
        session.last_captcha = alert
    except Exception:
        _log_ignore(__name__, "line 755")
    return alert


async def captcha_action(session, action="scan", **kwargs) -> dict:
    act = (action or "scan").lower()
    if act == "scan":
        return await action_scan(session, **kwargs)
    if act == "solve":
        return await action_solve(session, **kwargs)
    if act == "image":
        return await action_image(session, **kwargs)
    return {"ok": False, "error": f"未知 captcha 动作: {action}（支持 scan / solve / image）"}
