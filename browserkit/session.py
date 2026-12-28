"""会话层：统一封装两个引擎的页面操作，对上层（CLI/REST/MCP）暴露一致的 action。"""
import asyncio
import collections
import hashlib
import json
import os
import random
import re
import socket
import time
from pathlib import Path
from urllib.parse import urlsplit

from . import (adaptive, axtree, config, fingerprint, fp_audit, hostinfo, humanize, modes, paths, plugins,
               privacy, prompt_guard, result_store, runtime, state, ui)
from .ecosystem import sites as site_rules
from .config import get_profile, normalize_fallback
from .engines import open_engine
from .proxy_pool import parse_proxy_url, select_proxy, report_proxy
from .proxy_sources import dallas_proxies
from .url_guard import validate_navigation_url

_UNSET = object()
_BAD_FILENAME = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
# 浏览器错误页识别（v1.27.1）：Firefox/Chromium 在部分网络错误下会返回页面而不是抛异常
_NAV_ERROR_URL_RE = re.compile(r"^(?:about:neterror|about:blocked|chrome-error://|edge-error://)", re.I)
_NAV_ERROR_TITLE_RE = re.compile(
    r"^(?:problem loading page|origin is unreachable|this site can(?:'|’)?t be reached|server not found|"
    r"unable to connect|secure connection failed|the connection has timed out|web page not available|"
    r"site cannot be reached|unable to access (?:the )?site|no internet|not connected|"
    r"无法访问此网站|无法访问此页面|此网站无法访问|找不到服务器|连接超时|连接失败|页面加载失败|"
    r"载入页面时.*(?:重置|失败))(?:\s+[-–—|].*)?$", re.I)
_NAV_ERROR_CODE_RE = re.compile(
    r"\b(?:ERR_(?:NAME_NOT_RESOLVED|CONNECTION_REFUSED|CONNECTION_RESET|CONNECTION_CLOSED|"
    r"CONNECTION_TIMED_OUT|TIMED_OUT|INTERNET_DISCONNECTED|TOO_MANY_REDIRECTS|SSL_PROTOCOL_ERROR|"
    r"CERT_[A-Z_]+|ADDRESS_UNREACHABLE|TUNNEL_CONNECTION_FAILED|DNS_[A-Z_]+|EMPTY_RESPONSE|"
    r"FILE_NOT_FOUND|INVALID_URL|BLOCKED_BY_CLIENT|FAILED)|NS_ERROR_[A-Z_]+|PR_[A-Z_]+)\b")
CONTEXT_MODES = ("delta", "full", "off")
DEFAULT_CONTEXT_MODE = "delta"
DEFAULT_CLOSE_TIMEOUT = 8.0  # P0：浏览器关闭超时（秒），可用 BK_CLOSE_TIMEOUT 覆盖


def get_context_mode() -> str:
    """v1.23 自动上下文注入模式：BK_CONTEXT_MODE > runtime.json.context_mode > delta。"""
    env = str(os.environ.get("BK_CONTEXT_MODE") or "").strip().lower()
    if env in CONTEXT_MODES:
        return env
    try:
        val = str((config.load_runtime() or {}).get("context_mode") or "").strip().lower()
        if val in CONTEXT_MODES:
            return val
    except Exception:
        pass
    return DEFAULT_CONTEXT_MODE


def set_context_mode(value) -> dict:
    val = str(value or "").strip().lower()
    if val not in CONTEXT_MODES:
        return {"ok": False, "code": "BAD_CONTEXT_MODE",
                "error": f"context_mode 只能是 {'/'.join(CONTEXT_MODES)}，收到: {value}",
                "choices": list(CONTEXT_MODES)}
    try:
        rt = config.load_runtime() or {}
        rt["context_mode"] = val
        config.save_runtime(rt)
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "code": "CONTEXT_MODE_SAVE_FAILED",
                "error": f"{type(e).__name__}: {e}"[:200]}
    env = str(os.environ.get("BK_CONTEXT_MODE") or "").strip().lower()
    out = {"ok": True, "context_mode": val, "saved_to": "config/runtime.json",
           "effective": env if env in CONTEXT_MODES else val,
           "note": "delta=只回变化块（默认）；full=每回合全量；off=不自动注入。环境变量 BK_CONTEXT_MODE 优先于配置文件。"}
    if env in CONTEXT_MODES and env != val:
        out["warning"] = f"当前环境变量 BK_CONTEXT_MODE={env} 会覆盖该设置。"
    return out


def context_mode_status() -> dict:
    env = str(os.environ.get("BK_CONTEXT_MODE") or "").strip().lower()
    cfg = None
    try:
        cfg = (config.load_runtime() or {}).get("context_mode")
    except Exception:
        pass
    return {"ok": True, "context_mode": get_context_mode(), "default": DEFAULT_CONTEXT_MODE,
            "env": env if env in CONTEXT_MODES else None, "runtime": cfg if cfg in CONTEXT_MODES else None,
            "choices": list(CONTEXT_MODES),
            "hint": "bk context mode delta|full|off；delta 只在块变化时回传 trust/blockers/media/net/errors/downloads/site_rule。"}
_NET_MAX = 1000
_NET_INDEX_MAX = 3000
_DIALOG_MAX = 50

# 通用访问验证页特征（站点无关）：Cloudflare 盾、浏览器检查、人机验证页
_CHALLENGE_TITLE_HINTS = (
    "just a moment", "just a second", "checking your browser", "verify you are human",
    "attention required", "security check", "human verification",
    "请稍候", "正在验证", "检查您的浏览器", "安全验证", "人机验证",
)
_CHALLENGE_URL_HINTS = ("/cdn-cgi/challenge-platform", "challenges.cloudflare.com", "__cf_chl")
CHALLENGE_DOM_SEL = ('iframe[src*="challenges.cloudflare.com"], #challenge-form, #cf-challenge-running, '
                     '#challenge-running, #challenge-stage, .cf-turnstile, [id*="cf-chl"]')
_CHALLENGE_HINT = ("页面疑似/仍停在访问验证页：可先用 bk wait-clear -p <profile> --timeout 25 等它自动通过（不要盲目循环刷新）；"
                   "≤20 秒仍未通过时不要在同一个 profile 上继续重试，直接新建一个干净 profile 重新 open（新身份通常 10 秒左右自动通过，之后需重新登录一次）。")

# 会话阶段探测：只读取页面状态，不操作页面、不扣点。用于 close 前保护，避免把验证/提交/跳转中的会话静默关掉。
PHASE_JS = r"""
() => {
  const isVis = (el) => {
    try {
      const st = window.getComputedStyle(el);
      if (st.visibility === 'hidden' || st.display === 'none' || parseFloat(st.opacity || '1') === 0) return false;
      const r = el.getBoundingClientRect();
      return r.width >= 2 && r.height >= 2;
    } catch (e) { return false; }
  };
  const oneLine = (s, n) => String(s || '').replace(/\s+/g, ' ').trim().slice(0, n || 100);
  const captcha = [];
  for (const f of document.querySelectorAll('iframe')) {
    if (!isVis(f)) continue;
    const src = ((f.getAttribute('src') || '') + ' ' + (f.getAttribute('title') || '')).toLowerCase();
    if (src.includes('recaptcha')) captcha.push('recaptcha');
    else if (src.includes('hcaptcha')) captcha.push('hcaptcha');
    else if (src.includes('challenges.cloudflare.com') || src.includes('turnstile')) captcha.push('cloudflare_turnstile');
    else if (src.includes('aliyun') || src.includes('aliyuncaptcha')) captcha.push('aliyun_seamless');
  }
  for (const el of document.querySelectorAll('[id],[class]')) {
    if (!isVis(el)) continue;
    const tag = ((el.id || '') + ' ' + String(el.className || '')).toLowerCase();
    if (tag.includes('aliyuncaptcha')) captcha.push('aliyun_seamless');
    else if (tag.includes('g-recaptcha')) captcha.push('recaptcha');
    else if (tag.includes('h-captcha')) captcha.push('hcaptcha');
    else if (tag.includes('cf-turnstile')) captcha.push('cloudflare_turnstile');
  }
  let hold = '';
  const holdRe = /press\s*(?:&|and)?\s*hold|press\s*again|长按|按住/i;
  const ctxRe = /challenge|human|verify|captcha|accessib|验证|人机/i;
  let hasVisibleIframe = false;
  try { hasVisibleIframe = Array.from(document.querySelectorAll('iframe')).some(isVis); } catch (e) {}
  for (const el of document.querySelectorAll('button,[role="button"],a,[tabindex],label')) {
    if (!isVis(el)) continue;
    const label = oneLine((el.getAttribute('aria-label') || '') + ' ' + (el.getAttribute('title') || '') + ' ' + (el.innerText || el.textContent || ''), 160);
    if (label && holdRe.test(label) && (ctxRe.test(label) || hasVisibleIframe)) { hold = label; break; }
  }
  let busy = false, busyText = '';
  for (const el of document.querySelectorAll('[aria-busy="true"]')) {
    if (!isVis(el)) continue;
    busy = true;
    busyText = oneLine(el.getAttribute('aria-label') || el.innerText || el.textContent || '', 100);
    break;
  }
  return {
    ready: document.readyState || '',
    busy: busy,
    busy_text: busyText,
    captcha: Array.from(new Set(captcha)).slice(0, 4),
    hold: hold,
    url: location.href || '',
    title: document.title || ''
  };
}
"""


# v1.10：每回合自动注入用的轻量页面上下文（页面状态 + 阻塞项；不替代 snap/ax）
CONTEXT_JS = r"""
() => {
  const vis = (el) => {
    try {
      const st = window.getComputedStyle(el);
      if (st.visibility === 'hidden' || st.display === 'none' || parseFloat(st.opacity || '1') === 0) return false;
      const r = el.getBoundingClientRect();
      return r.width >= 2 && r.height >= 2;
    } catch (e) { return false; }
  };
  const clean = (s, n) => String(s || '').replace(/\s+/g, ' ').trim().slice(0, n || 120);
  const textOf = (el) => clean(el ? (el.innerText || el.textContent || '') : '', 120);
  const out = {url: String(location.href || ''), title: String(document.title || ''), ready: String(document.readyState || ''), frames: window.frames ? window.frames.length : 0, blockers: [], js_errors: []};
  const add = (type, confidence, text, el) => {
    if (out.blockers.some(b => b.type === type)) return;
    const item = {type: type, confidence: confidence, text: clean(text, 120)};
    if (el) { try { const ref = el.getAttribute && el.getAttribute('data-bk-ref'); if (ref) item.ref = ref; } catch (e) {} }
    out.blockers.push(item);
  };
  try {
    const capSel = 'iframe[src*="captcha" i], iframe[src*="hcaptcha" i], iframe[src*="turnstile" i], .g-recaptcha, .h-captcha, .cf-turnstile, [id*="captcha" i], [class*="captcha" i], input[name*="captcha" i]';
    for (const el of Array.from(document.querySelectorAll(capSel))) {
      if (vis(el)) { add('captcha', 0.9, textOf(el) || '检测到验证码元素', el); break; }
    }
    const pwd = Array.from(document.querySelectorAll('input[type="password"]')).find(vis);
    if (pwd) add('login_form', 0.8, textOf(pwd.form || pwd.parentElement) || '页面包含密码输入框', pwd);
    const consentSel = '[id*="cookie" i],[class*="cookie" i],[id*="consent" i],[class*="consent" i],[class*="privacy" i],[id*="privacy" i]';
    for (const el of Array.from(document.querySelectorAll(consentSel))) {
      if (!vis(el)) continue;
      const txt = textOf(el);
      if (txt.length < 8 || txt.length > 500) continue;
      if (!/(cookie|隐私|同意|接受|accept|consent|privacy)/i.test(txt)) continue;
      const r = el.getBoundingClientRect();
      const vw = window.innerWidth || 1, vh = window.innerHeight || 1;
      if ((r.width * r.height) > vw * vh * 0.75) continue;
      add('cookie_consent', 0.65, txt, el); break;
    }
    const modal = Array.from(document.querySelectorAll('[role="dialog"], dialog[open], [aria-modal="true"]')).find(el => vis(el) && textOf(el).length > 0);
    if (modal) add('modal', 0.7, textOf(modal), modal);
    const title = String(document.title || '');
    const body = clean((document.body && document.body.innerText) || '', 1200);
    if (/(429|too many requests|请求过于频繁|访问太频繁)/i.test(title + ' ' + body.slice(0, 400))) {
      add('rate_limit', 0.7, title || '请求过于频繁', null);
    } else if (/^(403|404|500|502|503|504)\b/.test(title.trim()) || /(access denied|禁止访问|拒绝访问|页面不存在|not found|internal server error)/i.test(title + ' ' + body.slice(0, 300))) {
      add('error_page', 0.6, title || body.slice(0, 80), null);
    }
    if (/(paywall|subscribe to continue|订阅后查看|付费阅读)/i.test(title + ' ' + body.slice(0, 300))) {
      add('paywall', 0.55, title || '付费墙', null);
    }
  } catch (e) {}
  return out;
}"""


def _frame_name(fr):
    try:
        return fr.name or ""
    except Exception:
        return ""


def _is_local_target(url):
    """本机/内网地址不走达拉斯回退（外部代理也够不到）。"""
    try:
        host = (urlsplit(url).hostname or "").lower()
    except Exception:
        return False
    if not host:
        return False
    if host in ("localhost", "::1") or host.startswith(("127.", "10.", "192.168.")):
        return True
    return bool(re.match(r"^172\.(1[6-9]|2\d|3[01])\.", host))


def _safe_filename(name):
    name = _BAD_FILENAME.sub("_", str(name or "download.bin").strip()) or "download.bin"
    return name[:120]


# 在页面里给可交互元素打上 data-bk-ref="e1/e2..." 标记，并返回精简快照。
# args: max_refs(本 frame 最多分配多少 ref) / max_text / base(全局 ref 起始编号) / frame_index
# 1.1.0 起：支持 open shadow DOM（递归遍历 shadowRoot）、label[for] 取名、file input 即使隐藏也纳入快照。
SNAPSHOT_JS = r"""
(args) => {
  const MAXR = (args.max_refs === undefined || args.max_refs === null) ? 150 : args.max_refs;
  const MT = (args.max_text === undefined || args.max_text === null) ? 4000 : args.max_text;
  const TOFF = Math.max(0, Number(args.text_offset) || 0);
  const BASE = args.base || 0;
  const FRAME = args.frame_index || 0;
  const SEL = 'a[href],button,input:not([type=hidden]),textarea,select,summary,[role=button],[role=link],[role=textbox],[role=checkbox],[role=radio],[role=combobox],[role=tab],[role=menuitem],[role=option],[contenteditable=""],[contenteditable="true"],[onclick]';
  const roots = [];
  const walk = (root) => {
    roots.push(root);
    let all = [];
    try { all = root.querySelectorAll('*'); } catch (e) {}
    for (const el of all) { if (el.shadowRoot) walk(el.shadowRoot); }
  };
  walk(document);
  for (const root of roots) {
    try { root.querySelectorAll('[data-bk-ref]').forEach(el => el.removeAttribute('data-bk-ref')); } catch (e) {}
  }
  const roleOf = el => {
    const r = el.getAttribute('role'); if (r) return r;
    const t = el.tagName.toLowerCase(); const ty = (el.getAttribute('type') || '').toLowerCase();
    if (t === 'a') return 'link';
    if (t === 'button' || t === 'summary') return 'button';
    if (t === 'select') return 'combobox';
    if (t === 'textarea') return 'textbox';
    if (t === 'input') {
      if (ty === 'submit' || ty === 'button' || ty === 'reset') return 'button';
      if (ty === 'checkbox') return 'checkbox';
      if (ty === 'radio') return 'radio';
      if (ty === 'file') return 'file';
      return 'textbox';
    }
    if (el.isContentEditable) return 'textbox';
    return t;
  };
  const nameOf = el => {
    const t = el.tagName.toLowerCase(); const ty = (el.getAttribute('type') || '').toLowerCase();
    let n = (el.getAttribute('aria-label') || '').trim();
    if (!n) {
      const lb = el.getAttribute('aria-labelledby');
      if (lb) {
        const rn = el.getRootNode ? el.getRootNode() : null;
        n = lb.split(/\s+/).map(id => {
          const x = (rn && rn.getElementById ? rn.getElementById(id) : null) || document.getElementById(id);
          return x ? (x.innerText || '') : '';
        }).join(' ').trim();
      }
    }
    if (!n && el.labels && el.labels.length) {
      n = Array.from(el.labels).map(x => (x.innerText || '').trim()).join(' ').replace(/\s+/g, ' ').trim();
    }
    if (!n && t === 'input' && (ty === 'submit' || ty === 'button' || ty === 'reset')) n = el.value || '';
    if (!n) n = el.getAttribute('placeholder') || '';
    if (!n) n = (el.innerText || '').trim().replace(/\s+/g, ' ');
    if (!n) n = el.getAttribute('title') || el.getAttribute('name') || el.getAttribute('alt') || '';
    return String(n).trim().slice(0, 100);
  };
  const refs = [];
  let i = BASE;
  let full = false;
  for (const root of roots) {
    let els = [];
    try { els = root.querySelectorAll(SEL); } catch (e) { continue; }
    for (const el of els) {
      if (refs.length >= MAXR) { full = true; break; }
      if (el.disabled || el.getAttribute('aria-disabled') === 'true') continue;
      const isFileInput = el.tagName === 'INPUT' && (el.getAttribute('type') || '').toLowerCase() === 'file';
      const st = window.getComputedStyle(el);
      const r = el.getBoundingClientRect();
      const invisible = st.visibility === 'hidden' || st.display === 'none' || r.width < 2 || r.height < 2;
      if (invisible && !isFileInput) continue;
      const ref = 'e' + (++i);
      el.setAttribute('data-bk-ref', ref);
      const item = {ref: ref, role: roleOf(el), name: nameOf(el)};
      if (FRAME) item.frame = FRAME;
      if (isFileInput) {
        const acc = el.getAttribute('accept');
        if (acc) item.accept = acc;
        if (invisible) item.hidden = true;
      }
      if (el.tagName === 'A') { const h = el.getAttribute('href') || ''; if (h) item.href = h.slice(0, 120); }
      if (el.tagName === 'INPUT' || el.tagName === 'TEXTAREA' || el.tagName === 'SELECT') {
        if (el.type) item.type = el.type;
        if (el.value) item.value = String(el.value).slice(0, 50);
        if (el.checked) item.checked = true;
      }
      if (r.bottom < 0 || r.top > window.innerHeight) item.offscreen = true;
      refs.push(item);
    }
    if (full) break;
  }
  const bodyText = (FRAME === 0 && document.body) ? document.body.innerText : '';
  const allText = String(bodyText || '').replace(/\n{3,}/g, '\n\n').trim();
  const textTotal = allText.length;
  const textPart = allText.slice(TOFF, TOFF + MT);
  const textEnd = TOFF + textPart.length;
  return {
    url: location.href,
    title: document.title,
    refs: refs,
    next_ref: i,
    text: textPart,
    text_total: textTotal,
    next_text_offset: textEnd < textTotal ? textEnd : null
  };
}
"""

PREFIXES = ("css=", "text=", "xpath=", "role=", "placeholder=", "label=", "alt=",
            "title=", "data-testid=", "id=")


def _json_size(obj) -> int:
    try:
        return len(json.dumps(obj, ensure_ascii=False, default=str).encode("utf-8"))
    except Exception:
        return 0


def _fit_auto_context(out: dict, max_bytes: int) -> dict:
    """v1.10：按运行模式的注入 JSON 预算裁剪（先丢细节，保留 counts / top 核心）。"""
    if not max_bytes or _json_size(out) <= max_bytes:
        return out
    # 1) net API 明细 -> 只留计数
    nd = out.get("net_digest")
    if isinstance(nd, dict) and nd.get("apis"):
        nd.pop("apis", None)
        if _json_size(out) <= max_bytes:
            return out
    # 2) errors 明细
    ed = out.get("errors_digest")
    if isinstance(ed, dict) and ed.get("items"):
        ed.pop("items", None)
        if _json_size(out) <= max_bytes:
            return out
    # 3) media top 从后往前删（至少留 1 个候选）
    ms = out.get("media_sniff")
    if isinstance(ms, dict) and isinstance(ms.get("top"), list):
        while len(ms["top"]) > 1 and _json_size(out) > max_bytes:
            ms["top"].pop()
        if _json_size(out) <= max_bytes:
            return out
        ms.pop("hint", None)
    # 4) blockers 从后往前删
    bl = out.get("blockers")
    if isinstance(bl, list):
        while len(bl) > 1 and _json_size(out) > max_bytes:
            bl.pop()
    # 5) 丢弃可选块（humanity 是低字节高优先级告警，不参与丢弃）
    for key in ("downloads_digest", "errors_digest", "net_digest", "blockers", "dataset_digest"):
        if _json_size(out) <= max_bytes:
            break
        if key in out:
            out.pop(key, None)
    # 6) media top 只留 id/kind/format/label/source 精简字段
    if isinstance(ms, dict) and isinstance(ms.get("top"), list):
        slim = []
        for c in ms["top"][:1]:
            slim.append({k: c.get(k) for k in ("id", "kind", "format", "mode", "label", "source") if c.get(k) is not None})
        ms["top"] = slim
        ms.pop("hint", None)
    if _json_size(out) > max_bytes and isinstance(ms, dict) and "top" in ms:
        ms.pop("top", None)
    return out


class StaleRefError(ValueError):
    """旧接口的 ref 不在当前快照映射中；应立即提示重新 snapshot，而不是走 CSS 等待。"""
    code = "STALE_HANDLE"


class ProxyUnreachableError(OSError):
    code = "PROXY_UNREACHABLE"


class Session:
    def __init__(self, profile, engine_kind, handle, proxy_entry, proxy_mode, profile_dir, headless=False, fallback="off",
                 mode_cfg=None, allow_local_file=False):
        self.profile = profile
        # v1.9：三档运行模式（eco/lite/heavy）及本会话生效上限
        self.mode_cfg = mode_cfg or modes.get_mode()
        self.runtime_mode = self.mode_cfg.get("id") or modes.DEFAULT_MODE
        self.engine_kind = engine_kind
        self.handle = handle
        self.ctx = handle.ctx
        self.page = None
        self.proxy = proxy_entry
        self.proxy_mode = proxy_mode
        self.profile_dir = profile_dir
        self.headless = bool(headless)
        self.allow_local_file = bool(allow_local_file)
        self.fallback = normalize_fallback(fallback)
        self.fallback_active = False
        self.opened_at = time.time()
        self.last_used = self.opened_at
        self.lock = asyncio.Lock()
        # v1.14：本次会话加载的第三方扩展 / 用户脚本及生态告警
        self.extensions_info = []
        self.userscripts_info = []
        self.userscript_warnings = []
        self.ecosystem_warnings = []
        # v1.15：最近一次导航命中的声明式站点适配规则（用于自动上下文）
        self.last_site_rule = None
        self._site_rule_url = ""
        # 快照 ref -> 所在 Frame（支持 iframe 内元素直接按 ref 操作）
        self._ref_map = {}
        self._ref_next = 0
        self._snapshot_url = None
        # 事件监听
        self._attached = []
        self._tasks = set()
        self.dialogs = []
        self.dialog_mode = "accept"
        self.dialog_prompt_text = None
        self.downloads = []
        self._pending_downloads = set()
        self.net = collections.deque(maxlen=int(self.mode_cfg.get("net_max") or _NET_MAX))
        self._net_index = {}
        self._net_seq = 0
        # 验证码：最近一次探测/自动处理结果；已自动尝试过的图片验证码 key→结果（防重复扣点）
        self.last_captcha = None
        self._cap_auto_done = {}
        # v1.7：会话时钟 / 环境变更 / 暂存注入 / 自动刹车（daemon 与 session 共用同一份状态）
        self.rt = runtime.RuntimeState(self)
        # v1.8.2：每回合自动注入的页面媒体嗅探摘要缓存（TTL 内复用 DOM 采集结果）
        self._media_cache = None
        # v1.10：自动注入上下文（页面/阻塞/网络/错误/下载）状态
        self._errors = collections.deque(maxlen=60)
        self._error_seq = 0
        self._error_seen = 0
        self._last_context_url = ""
        self._auto_ctx_prev = {}
        self._cdp = []
        self._cdp_attaching = set()

    async def media_sniff(self, max_top: int | None = None, ttl: float | None = None):
        """采集当前页 DOM/performance 资源 + 本会话 netlog，返回精简媒体摘要（供每回合自动注入）。
        v1.9：按运行模式限额（eco top1/ttl8，lite top3/ttl2.5，heavy top6/ttl1.2）。"""
        try:
            from . import downloader as _dl
            caps = (self.mode_cfg or {}).get("media_sniff") or {}
            if not caps.get("auto", True):
                return None
            max_top = int(caps.get("max_top", max_top if max_top is not None else 3))
            ttl = float(caps.get("ttl", ttl if ttl is not None else 2.0))
            now = time.time()
            cur_url = ""
            try:
                cur_url = getattr(self.page, "url", "") or ""
            except Exception:
                cur_url = ""
            cache = self._media_cache
            if cache and (now - cache[0]) < ttl and (cache[1].get("url") or "") == cur_url:
                dom = cache[1]
            else:
                try:
                    r = await self.page.evaluate(_dl.SNIFF_JS)
                    dom = r if isinstance(r, dict) else {}
                except Exception as exc:  # noqa: BLE001
                    dom = {"url": cur_url, "error": f"{type(exc).__name__}: {exc}"[:200]}
                # v1.10：按模式限额合并 iframe 里的媒体/资源（eco 0 / lite 1 / heavy 3）
                try:
                    mf = int(caps.get("max_frames", 0) or 0)
                except Exception:
                    mf = 0
                if mf > 0:
                    for idx, fr in enumerate(self._frames()[1:mf + 1], start=1):
                        try:
                            if fr.is_detached():
                                continue
                            fd = await fr.evaluate(_dl.SNIFF_JS)
                        except Exception:
                            continue
                        if not isinstance(fd, dict):
                            continue
                        farea = f"iframe[{idx}]:{str(fd.get('url') or '')[:120]}"
                        for m in (fd.get("media") or []):
                            if isinstance(m, dict):
                                pl = dict(m.get("place") or {})
                                pl["area"] = farea
                                m["place"] = pl
                                dom.setdefault("media", []).append(m)
                        for r2 in (fd.get("resources") or []):
                            dom.setdefault("resources", []).append(r2)
                self._media_cache = (now, dom)
            summary = _dl.summarize_resources(list(self.net), dom, max_top=max_top)
            if summary is not None:
                summary["at"] = round(now, 3)
            return summary
        except Exception:
            return None

    # ---------- v1.10：每回合自动注入上下文 ----------
    def _inject_caps(self):
        return (self.mode_cfg or {}).get("inject") or {}

    def net_digest(self):
        """网络摘要：请求数/失败数 + 去重后的 JSON/XHR API（按模式限额）。"""
        caps = self._inject_caps()
        try:
            limit = int(caps.get("net_apis", 2))
        except Exception:
            limit = 2
        entries = list(self.net)
        failed = 0
        for e in entries:
            st = e.get("status")
            if e.get("failed") or (isinstance(st, int) and st >= 400):
                failed += 1
        out = {"requests": len(entries), "failed": failed}
        if limit > 0:
            apis, seen = [], set()
            for e in reversed(entries):
                rt = str(e.get("resource_type") or "").lower()
                ct = str(e.get("content_type") or "").lower()
                if rt not in ("xhr", "fetch") and "json" not in ct:
                    continue
                try:
                    u = urlsplit(str(e.get("url") or ""))
                except Exception:
                    continue
                method = str(e.get("method") or "GET").upper()
                key = (method, u.netloc, u.path or "/")
                if key in seen:
                    continue
                seen.add(key)
                apis.append({"m": method, "host": u.netloc, "path": u.path or "/",
                             "status": e.get("status"),
                             "mime": ct.split(";", 1)[0].strip() or None,
                             "size": int(e.get("bytes") or 0)})
                if len(apis) >= limit:
                    break
            if apis:
                out["apis"] = apis
        return out

    def errors_digest(self):
        """自上次注入以来新增的 console/page error（按模式限额）。"""
        caps = self._inject_caps()
        try:
            limit = int(caps.get("errors", 2))
        except Exception:
            limit = 2
        items = [e for e in self._errors if int(e.get("seq") or 0) > self._error_seen]
        if not items:
            return None
        self._error_seen = self._error_seq
        out = {"count": self._error_seq, "new": len(items)}
        if limit > 0:
            out["items"] = [{"type": e.get("type"), "text": str(e.get("text") or "")[:200]}
                            for e in items[-limit:]]
        return out

    def downloads_digest(self):
        if not self.downloads and not self._pending_downloads:
            return None
        out = {"pending": len(self._pending_downloads), "count": len(self.downloads)}
        if self.downloads:
            last = self.downloads[-1]
            out["last"] = {"name": last.get("name"), "status": last.get("status"), "size": last.get("size")}
        return out

    def dataset_digest(self):
        """v1.30：dataset 精简运行摘要自动注入（仅本地计数/分位/错误码；BK_DATASET_INJECT=0 可关）。"""
        from . import dataset
        if not dataset.inject_enabled():
            return None
        caps = self._inject_caps()
        try:
            max_errors = int(caps.get("dataset_errors", 2))
        except Exception:
            max_errors = 2
        try:
            max_bytes = int(caps.get("dataset_bytes", 0))
        except Exception:
            max_bytes = 0
        return dataset.runtime_digest(max_errors=max_errors, max_bytes=max_bytes)

    def humanity_alert(self):
        """v1.31：仅在拟人度显著变化/新来源告警时返回管家提示；正常静默，不每回合输出分数。"""
        from . import humanity
        if not humanity.enabled():
            return None
        try:
            cur_url = getattr(self.page, "url", "") or ""
        except Exception:
            cur_url = ""
        try:
            return humanity.check_alert(profile=self.profile, url=cur_url)
        except Exception:
            return None

    async def context_summary(self, action: str | None = None):
        """v1.10：每回合自动注入的统一上下文（page_state/blockers/media_sniff/net_digest/errors/downloads/trust/dataset）。"""
        t0 = time.perf_counter()
        try:
            ctx = await self.page.evaluate(CONTEXT_JS)
            if not isinstance(ctx, dict):
                ctx = {}
        except Exception as exc:  # noqa: BLE001
            try:
                cur = getattr(self.page, "url", "") or ""
            except Exception:
                cur = ""
            ctx = {"url": cur, "title": "", "ready": "unknown", "frames": 1, "blockers": [],
                   "error": f"{type(exc).__name__}: {exc}"[:120]}
        cur_url = str(ctx.get("url") or "")
        prev_url = self._last_context_url
        nav = bool(action in ("goto", "back", "forward", "reload", "open") or
                   (prev_url and cur_url and cur_url.split("#", 1)[0] != prev_url.split("#", 1)[0]))
        self._last_context_url = cur_url
        title = str(ctx.get("title") or "")
        ready = str(ctx.get("ready") or "")
        try:
            frames = int(ctx.get("frames") or 1)
        except Exception:
            frames = 1
        rev = hashlib.sha1(f"{cur_url}|{title}|{ready}|{frames}".encode("utf-8", "replace")).hexdigest()[:8]
        out = {
            "page_state": {"url": cur_url, "title": title, "ready": ready, "loading": ready == "loading",
                           "frames": frames, "nav": nav, "rev": rev},
        }
        try:
            out["trust"] = privacy.compact()
        except Exception:
            pass
        try:
            blocks = [b for b in (ctx.get("blockers") or []) if isinstance(b, dict)]
            if blocks:
                try:
                    blim = int(self._inject_caps().get("blockers", 3))
                except Exception:
                    blim = 3
                out["blockers"] = blocks[:max(1, blim)]
        except Exception:
            pass
        try:
            ms = await self.media_sniff()
            if ms:
                out["media_sniff"] = ms
        except Exception:
            pass
        try:
            nd = self.net_digest()
            if nd and (nd.get("requests") or nd.get("failed")):
                out["net_digest"] = nd
        except Exception:
            pass
        try:
            ed = self.errors_digest()
            if ed:
                out["errors_digest"] = ed
        except Exception:
            pass
        try:
            dd = self.downloads_digest()
            if dd:
                out["downloads_digest"] = dd
        except Exception:
            pass
        try:
            ds = self.dataset_digest()
            if ds:
                out["dataset_digest"] = ds
        except Exception:
            pass
        try:
            ha = self.humanity_alert()
            if ha:
                out["humanity"] = ha
        except Exception:
            pass
        try:
            # v1.15：站点适配规则自动注入（仅启用的具体域名规则；含等待结果与流程提示）
            applied = None
            if getattr(self, "last_site_rule", None) and getattr(self, "_site_rule_url", ""):
                try:
                    cur_host = (urlsplit(cur_url).hostname or "").lower().removeprefix("www.")
                    prev_host = (urlsplit(self._site_rule_url).hostname or "").lower().removeprefix("www.")
                    if cur_host and cur_url and cur_host == prev_host:
                        applied = self.last_site_rule
                except Exception:
                    applied = None
            sr = site_rules.site_context(cur_url, mode=self.runtime_mode, applied=applied)
            if sr:
                out["site_rule"] = sr
        except Exception:
            pass
        try:
            mb = int(self._inject_caps().get("max_bytes", 0) or 0)
        except Exception:
            mb = 0
        out = _fit_auto_context(out, mb)
        try:
            full_bytes = _json_size(out)
            mode = get_context_mode()
            if mode == "off":
                self._auto_ctx_prev = {}
                return {}
            if mode == "delta":
                out = self._delta_auto_context(out)
            out["auto_meta"] = {"ms": round((time.perf_counter() - t0) * 1000, 1),
                                "bytes": _json_size(out), "full_bytes": full_bytes,
                                "context_mode": mode}
        except Exception:
            pass
        return out

    @staticmethod
    def _ctx_sig(value) -> str:
        try:
            return json.dumps(value, ensure_ascii=False, sort_keys=True, default=str, separators=(",", ":"))
        except Exception:
            return repr(value)

    def _delta_auto_context(self, full: dict) -> dict:
        """v1.23：只回传发生变化的可选块；page_state 始终保留，避免 agent 丢失当前页定位。"""
        prev = getattr(self, "_auto_ctx_prev", None) or {}
        delta = {}
        changed, removed = [], []
        sigs = {}
        for k, v in full.items():
            if k == "auto_meta":
                continue
            sig = self._ctx_sig(v)
            sigs[k] = sig
            if k == "page_state":
                delta[k] = v
                continue
            if k not in prev:
                delta[k] = v
                changed.append(k)
            elif prev[k] != sig:
                delta[k] = v
                changed.append(k)
        for k in prev:
            if k not in sigs:
                removed.append(k)
        self._auto_ctx_prev = sigs
        # 让 agent 明确知道这次是增量：没有出现的可选块表示与上次相同
        delta["auto_delta"] = {"mode": "delta", "changed": changed, "removed": removed}
        return delta

    async def prompt_guard_scan(self, max_text=None):
        """v1.22：重新扫描当前页面可见/隐藏 DOM 的提示词注入信号并更新会话 taint 状态。"""
        try:
            if self.page is None:
                self.ensure_live_page()
            mt = None if max_text is None else int(max_text)
            scan = await prompt_guard.inspect_page(self, force=True, max_text=mt)
            meta = prompt_guard.state_summary(self, include_findings=True)
            meta.update({"ok": True, "profile": self.profile, "url": scan.get("url") or "",
                         "frames": scan.get("frames"),
                         "tldr": (f"扫描到 {len(scan.get('findings') or [])} 个注入信号，"
                                  f"最高风险 {meta.get('risk')}，隐藏文本 {meta.get('hidden_count', 0)} 条。"),
                         "disclaimer": {"zh": prompt_guard.DISCLAIMER_ZH, "en": prompt_guard.DISCLAIMER_EN}})
            return meta
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "code": "PROMPT_GUARD_SCAN_FAILED", "profile": self.profile,
                    "error": f"{type(e).__name__}: {e}"[:200],
                    "hint": "先 bk open 并确认页面可用后重试；strict 模式下扫描失败会默认要求确认。"}

    async def prompt_guard_status(self):
        """v1.22：查看提示词注入防护模式、当前页风险与会话 taint 状态。"""
        try:
            if self.page is None:
                self.ensure_live_page()
            return await prompt_guard.status(self)
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "code": "PROMPT_GUARD_STATUS_FAILED", "profile": self.profile,
                    "error": f"{type(e).__name__}: {e}"[:200]}

    async def fingerprint_check(self):
        """v1.9：指纹一致性自检（页面真实信号 vs profile 声明 / 当前模式）。"""
        try:
            if self.page is None:
                self.ensure_live_page()
            signals = await self.page.evaluate(fingerprint.SIGNALS_JS)
            cfg = modes.effective_profile(self.profile, self.runtime_mode)
            host_screen = None
            if self.engine_kind == "chromium":
                try:
                    host_screen = hostinfo.screen_metrics()
                except Exception:
                    host_screen = None
            return fingerprint.analyze(signals if isinstance(signals, dict) else {},
                                       cfg, self.engine_kind, mode=self.runtime_mode,
                                       proxy=self.proxy, profile=self.profile, host_screen=host_screen)
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "code": "FINGERPRINT_FAILED", "profile": self.profile,
                    "error": f"{type(e).__name__}: {e}"[:240],
                    "hint": "先 bk open 并确认页面可用后重试；若浏览器已崩请 bk close 后重开。"}

    async def fingerprint_audit(self, online=False, only=None, timeout=20):
        """v1.21：外部基准审计（显式 online 才访问公开测试页；只返回脱敏摘要）。"""
        local = await self.fingerprint_check()
        if local.get("code") == "FINGERPRINT_FAILED":
            return fp_audit.build_report(local, online_requested=False)
        if not online:
            return fp_audit.build_report(local, online_requested=False)
        try:
            names = fp_audit.select_sites(only)
        except ValueError as e:
            return {"ok": False, "code": "AUDIT_BAD_SITE", "error": str(e),
                    "hint": "可选站点: " + ", ".join(fp_audit.SITES) + " 或 all"}
        try:
            timeout = max(5, min(60, int(timeout or 20)))
        except Exception:
            timeout = 20
        rows = []
        audit_page = None
        online_error = None
        try:
            audit_page = await self.ctx.new_page()
            await asyncio.sleep(0.2)  # 让无头 Chromium 的 page 级 CDP 真机对齐先应用
            for name in names:
                site = fp_audit.SITES[name]
                t0 = time.perf_counter()
                status = None
                err = None
                data = {}
                try:
                    resp = await audit_page.goto(site["url"], wait_until="domcontentloaded", timeout=timeout * 1000)
                    status = resp.status if resp is not None else None
                    wait_ms = max(500, min(int(site.get("wait_ms") or 4000), 15000))
                    await audit_page.wait_for_timeout(wait_ms)
                    data = await audit_page.evaluate(fp_audit.AUDIT_EXTRACT_JS)
                except Exception as e:  # noqa: BLE001
                    err = f"{type(e).__name__}: {e}"[:220]
                rows.append(fp_audit.summarize_site(name, site, status=status, extracted=data,
                                                    elapsed_ms=(time.perf_counter() - t0) * 1000, error=err))
        except Exception as e:  # noqa: BLE001
            online_error = f"{type(e).__name__}: {e}"[:220]
        finally:
            if audit_page is not None:
                try:
                    await audit_page.close()
                except Exception:
                    pass
        return fp_audit.build_report(local, online_requested=True, sites=rows, online_error=online_error)

    # ---------- 初始化与事件挂载 ----------
    async def init(self):
        try:
            self.ctx.on("page", self._attach_page)
        except Exception:
            pass
        pages = self.ctx.pages
        self.page = pages[0] if pages else await self.ctx.new_page()
        for p in list(self.ctx.pages):
            self._attach_page(p, attach_cdp=False)
        await self._attach_cdp(self.page)
        try:
            await self.page.bring_to_front()
        except Exception:
            pass

    def _attach_page(self, page, attach_cdp=True):
        try:
            if not any(p is page for p in self._attached):
                self._attached.append(page)
                page.on("dialog", self._on_dialog_event)
                page.on("download", self._on_download_event)
                page.on("request", self._on_request)
                page.on("response", self._on_response)
                page.on("requestfailed", self._on_request_failed)
                page.on("console", self._on_console_event)
                page.on("pageerror", self._on_page_error)
            if attach_cdp:
                self._spawn(self._attach_cdp(page))
        except Exception:
            pass

    async def _attach_cdp(self, page):
        """v1.10：补丁版 Chromium 的 page.on('console'/'pageerror') 不透出页面 console.* / 未捕获异常，
        通过 CDP Runtime 通道补齐（不启用 Log.entryAdded，避免与 page.on('console') 的资源错误重复）。"""
        try:
            if any(p is page for p, _ in self._cdp) or id(page) in self._cdp_attaching:
                return
            self._cdp_attaching.add(id(page))
            try:
                cdp = await self.ctx.new_cdp_session(page)
                cdp.on("Runtime.consoleAPICalled", self._on_cdp_console)
                cdp.on("Runtime.exceptionThrown", self._on_cdp_exception)
                await cdp.send("Runtime.enable")
                self._cdp.append((page, cdp))
            finally:
                self._cdp_attaching.discard(id(page))
        except Exception:
            pass

    def _on_cdp_console(self, ev):
        try:
            if str((ev or {}).get("type") or "").lower() != "error":
                return
            parts = []
            for a in (ev.get("args") or []):
                if not isinstance(a, dict):
                    continue
                val = a.get("value")
                if val is None:
                    val = a.get("description")
                if val is not None:
                    parts.append(str(val))
            if parts:
                self._record_error("console", " ".join(parts))
        except Exception:
            pass

    def _on_cdp_exception(self, ev):
        try:
            d = (ev or {}).get("exceptionDetails") or {}
            ex = d.get("exception") or {}
            txt = ex.get("description") or d.get("text") or "Uncaught exception"
            self._record_error("pageerror", str(txt).splitlines()[0] if str(txt) else "pageerror")
        except Exception:
            pass

    def _spawn(self, coro):
        try:
            task = asyncio.ensure_future(coro)
            self._tasks.add(task)
            task.add_done_callback(self._tasks.discard)
            return task
        except Exception:
            return None

    # ---------- 存活检测 ----------
    def alive(self):
        try:
            return any(not p.is_closed() for p in self.ctx.pages)
        except Exception:
            return False

    def ensure_live_page(self):
        try:
            if self.page is not None and not self.page.is_closed():
                return
        except Exception:
            pass
        try:
            pages = [p for p in self.ctx.pages if not p.is_closed()]
            if pages:
                self.page = pages[-1]
                self._attach_page(self.page)
        except Exception:
            pass

    def info(self):
        extra = {}
        if getattr(self, "extensions_info", None):
            extra["extensions"] = list(self.extensions_info)
        if getattr(self, "userscripts_info", None):
            extra["userscripts"] = list(self.userscripts_info)
        if getattr(self, "ecosystem_warnings", None):
            extra["ecosystem_warnings"] = list(self.ecosystem_warnings)
        return {
            **extra,
            "profile": self.profile,
            "engine": self.engine_kind,
            "runtime_mode": self.runtime_mode,
            "mode_name": self.mode_cfg.get("name"),
            "mode_features": list(self.mode_cfg.get("features") or [])[:8],
            "proxy": (self.proxy or {}).get("id") if self.proxy else None,
            "proxy_mode": self.proxy_mode,
            "fallback": self.fallback,
            "fallback_active": self.fallback_active,
            "last_nav": getattr(self, "last_nav", None),
            **({"last_challenge": self.last_challenge} if getattr(self, "last_challenge", None) else {}),
            "pages": len(self.ctx.pages),
            "opened_at": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(self.opened_at)),
        }

    async def _safe_title(self, page=None):
        try:
            return await (page or self.page).title()
        except Exception:
            return ""

    async def _page_error_info(self):
        """识别浏览器错误页（Problem loading page / Origin is unreachable / about:neterror 等）。"""
        try:
            url = str(self.page.url or "")
        except Exception:
            url = ""
        title = await self._safe_title()
        url_hit = bool(_NAV_ERROR_URL_RE.match(url))
        title_hit = bool(_NAV_ERROR_TITLE_RE.match((title or "").strip()))
        body = ""
        code_hit = False
        if not url_hit and not title_hit:
            try:
                body = str(await self.page.evaluate(
                    "() => document.body ? (document.body.innerText || '').slice(0, 2000) : ''") or "")
            except Exception:
                body = ""
            stripped = body.strip()
            if stripped and len(stripped) <= 1200 and _NAV_ERROR_CODE_RE.search(stripped):
                code_hit = True
        elif not _NAV_ERROR_CODE_RE.search(title or ""):
            # 已命中错误页标题/URL 时补读正文以提取 ERR_* / NS_ERROR_* 错误码
            try:
                body = str(await self.page.evaluate(
                    "() => document.body ? (document.body.innerText || '').slice(0, 2000) : ''") or "")
            except Exception:
                body = ""
        if not (url_hit or title_hit or code_hit):
            return None
        m = _NAV_ERROR_CODE_RE.search(title or "") or _NAV_ERROR_CODE_RE.search(body or "")
        error_code = m.group(0) if m else None
        if url_hit:
            reason = "url_error_page"
        elif title_hit:
            reason = "error_title"
        else:
            reason = "error_code_in_short_body"
        return {"type": "navigation_error", "url": url, "title": title,
                "error_code": error_code, "reason": reason}

    async def _apply_page_error(self, res):
        """把浏览器错误页回执改为 ok=false + code=PAGE_LOAD_ERROR + page_error。"""
        info = await self._page_error_info()
        if not info:
            return False
        title = info.get("title") or "(无标题)"
        code = info.get("error_code")
        res["ok"] = False
        res["code"] = "PAGE_LOAD_ERROR"
        res["error"] = f"页面加载失败：{title}" + (f" ({code})" if code else "")
        res["page_error"] = info
        res["retryable"] = True
        res["hint"] = ("浏览器停留在错误页，页面正文不可用；请检查 URL 是否可访问、代理/DNS/网络，稍后可重试。"
                       "不要仅凭返回过 ok 或 title 判断加载成功。")
        res["warning"] = "检测到浏览器错误页；已返回 ok=false，避免把错误页当作正常页面继续抓取。"
        return True

    async def _apply_hydration(self, res, hydration_wait=3.5):
        """SPA 首屏空正文时轮询等待 hydration；仅在 body.innerText 为空时等待，避免拖慢普通页面。"""
        url = str(res.get("url") or "")
        if not re.match(r"^https?://", url, re.I):
            return res
        try:
            wait = max(0.0, min(15.0, float(hydration_wait if hydration_wait is not None else 3.5)))
        except Exception:
            wait = 3.5
        res["hydrated"] = True
        res["hydration_waited_ms"] = 0
        if wait <= 0:
            return res

        async def _body_text():
            try:
                return str(await self.page.evaluate(
                    "() => document.body ? (document.body.innerText || '') : ''") or "")
            except Exception:
                return ""

        if (await _body_text()).strip():
            return res
        t0 = time.perf_counter()
        while True:
            elapsed = time.perf_counter() - t0
            if elapsed >= wait:
                break
            await asyncio.sleep(min(0.35, max(0.05, wait - elapsed)))
            if (await _body_text()).strip():
                res["hydrated"] = True
                res["hydration_waited_ms"] = round((time.perf_counter() - t0) * 1000)
                return res
        waited_ms = round((time.perf_counter() - t0) * 1000)
        res["hydrated"] = False
        res["hydration_waited_ms"] = waited_ms
        warn = f"页面加载完成但 {waited_ms}ms 内正文仍为空（可能是 SPA 尚未渲染）；可稍后重试 text/eval 或增大 hydration_wait。"
        old = res.get("warning")
        res["warning"] = f"{old}；{warn}" if old else warn
        return res

    # ---------- 事件：弹窗 / 下载 / 网络 ----------
    def _record_error(self, kind, text):
        try:
            t = str(text or "").strip()
            if not t:
                return
            self._error_seq += 1
            self._errors.append({"seq": self._error_seq, "type": kind, "text": t[:300],
                                 "at": time.strftime("%H:%M:%S")})
        except Exception:
            pass

    def _on_console_event(self, msg):
        try:
            if str(getattr(msg, "type", "") or "").lower() != "error":
                return
            txt = getattr(msg, "text", None)
            if callable(txt):
                txt = txt()
            self._record_error("console", txt or str(msg))
        except Exception:
            pass

    def _on_page_error(self, err):
        self._record_error("pageerror", err)

    def _on_dialog_event(self, dialog):
        self._spawn(self._handle_dialog(dialog))

    async def _handle_dialog(self, dialog):
        rec = {"type": getattr(dialog, "type", "alert"), "message": getattr(dialog, "message", ""),
               "default_value": getattr(dialog, "default_value", ""), "at": time.strftime("%Y-%m-%d %H:%M:%S")}
        try:
            if self.dialog_mode == "dismiss":
                await dialog.dismiss()
                rec["action"] = "dismissed"
            elif rec["type"] == "prompt":
                val = self.dialog_prompt_text if self.dialog_prompt_text is not None else (rec.get("default_value") or "")
                await dialog.accept(val)
                rec["action"] = "accepted"
                rec["value"] = val
            else:
                await dialog.accept()
                rec["action"] = "accepted"
        except Exception as e:  # noqa: BLE001
            rec["error"] = str(e)[:200]
        self.dialogs.append(rec)
        if len(self.dialogs) > _DIALOG_MAX:
            del self.dialogs[:-_DIALOG_MAX]

    def dialog_config(self, mode=None, prompt_text=None, clear=False):
        if mode:
            if mode not in ("accept", "dismiss"):
                raise ValueError("dialog mode 只能是 accept / dismiss")
            self.dialog_mode = mode
        if prompt_text is not None:
            self.dialog_prompt_text = str(prompt_text)
        if clear:
            self.dialogs.clear()
        return {"ok": True, "mode": self.dialog_mode, "prompt_text": self.dialog_prompt_text,
                "count": len(self.dialogs), "dialogs": list(self.dialogs)}

    def _download_dir(self):
        d = paths.DOWNLOADS_DIR / self.profile
        d.mkdir(parents=True, exist_ok=True)
        return d

    def _on_download_event(self, download):
        try:
            rec = {"name": _safe_filename(getattr(download, "suggested_filename", "") or "download.bin"),
                   "url": (getattr(download, "url", "") or "")[:300],
                   "status": "downloading", "path": None, "size": None,
                   "at": time.strftime("%Y-%m-%d %H:%M:%S")}
            self.downloads.append(rec)
            task = asyncio.ensure_future(self._save_download(download, rec))
            self._pending_downloads.add(task)
            task.add_done_callback(self._pending_downloads.discard)
        except Exception:
            pass

    async def _save_download(self, download, rec):
        try:
            d = self._download_dir()
            target = d / rec["name"]
            if target.exists():
                stem, suf = target.stem, target.suffix
                n = 1
                while (d / f"{stem}-{n}{suf}").exists():
                    n += 1
                target = d / f"{stem}-{n}{suf}"
            await download.save_as(str(target))
            rec.update(status="done", path=str(target), size=target.stat().st_size if target.exists() else None)
        except Exception as e:  # noqa: BLE001
            rec.update(status="failed", error=str(e)[:200])

    async def get_downloads(self, wait_seconds=0):
        deadline = time.time() + max(0.0, float(wait_seconds or 0))
        wait_for_new = (not self.downloads) and deadline > time.time()
        while time.time() < deadline:
            if self._pending_downloads:
                await asyncio.wait(list(self._pending_downloads), timeout=max(0.05, deadline - time.time()))
                continue
            if wait_for_new and not self.downloads:
                # Camoufox(humanize) 等场景下载事件可能晚 1~3 秒才到：尚无记录时等一等新下载出现
                await asyncio.sleep(0.2)
                continue
            break
        return {"ok": True, "dir": str(paths.DOWNLOADS_DIR / self.profile),
                "pending": len(self._pending_downloads), "downloads": list(self.downloads)}

    @staticmethod
    def _net_key(req):
        return getattr(req, "_guid", None) or id(req)

    def _new_net_entry(self, req, now):
        entry = {"seq": self._net_seq, "method": getattr(req, "method", ""), "url": (getattr(req, "url", "") or "")[:500],
                 "resource_type": getattr(req, "resource_type", ""), "status": None, "at": round(now - self.opened_at, 3)}
        self._net_seq += 1
        self.net.append(entry)
        if len(self._net_index) > _NET_INDEX_MAX:
            live = set(id(e) for e in self.net)
            self._net_index = {k: v for k, v in self._net_index.items() if id(v["entry"]) in live}
        return entry

    def _on_request(self, req):
        try:
            key = self._net_key(req)
            if key in self._net_index:
                return
            now = time.time()
            entry = self._new_net_entry(req, now)
            self._net_index[key] = {"entry": entry, "t0": now}
        except Exception:
            pass

    def _on_response(self, resp):
        try:
            req = resp.request
            key = self._net_key(req)
            slot = self._net_index.get(key)
            if slot is None:
                now = time.time()
                entry = self._new_net_entry(req, now)
                slot = {"entry": entry, "t0": now}
                self._net_index[key] = slot
            entry = slot["entry"]
            entry["status"] = resp.status
            entry["ok"] = bool(resp.ok)
            try:
                ct = (resp.headers or {}).get("content-type", "")
                if ct:
                    entry["content_type"] = ct[:80]
            except Exception:
                pass
            entry["duration_ms"] = int((time.time() - slot["t0"]) * 1000)
            self._spawn(self._fill_sizes(req, entry))
        except Exception:
            pass

    async def _fill_sizes(self, req, entry):
        try:
            s = await req.sizes()
            entry["bytes"] = int(s.get("responseBodySize", 0) or 0) + int(s.get("responseHeadersSize", 0) or 0)
        except Exception:
            pass

    def _on_request_failed(self, req):
        try:
            slot = self._net_index.get(self._net_key(req))
            if slot is not None:
                slot["entry"]["failed"] = str(getattr(req, "failure", "") or "failed")[:200]
        except Exception:
            pass

    def netlog(self, limit=100, filter=None, resource_type=None, clear=False):
        entries = list(self.net)
        if filter:
            fl = str(filter).lower()
            entries = [e for e in entries if fl in (e.get("url") or "").lower()]
        if resource_type:
            entries = [e for e in entries if (e.get("resource_type") or "").lower() == str(resource_type).lower()]
        total = len(entries)
        if limit is None or int(limit) <= 0:
            out = entries
        else:
            out = entries[-int(limit):]
        if clear:
            self.net.clear()
            self._net_index.clear()
        return {"ok": True, "total": total, "count": len(out), "entries": out}

    # ---------- 选择器解析 ----------
    def _frames(self):
        try:
            main = self.page.main_frame
            others = [f for f in self.page.frames if f is not main]
            return [main] + others
        except Exception:
            return []

    def _resolve(self, target):
        t = str(target).strip()
        if t.startswith("@"):
            t = t[1:]
        if re.fullmatch(r"[er]\d+", t):
            t = "ref=" + t
        if t.startswith("ref="):
            ref = t[4:]
            try:
                cur_url = self.page.url if self.page is not None else None
            except Exception:
                cur_url = None
            if getattr(self, "_snapshot_url", None) and cur_url and cur_url != self._snapshot_url:
                snap_url = self._snapshot_url
                self._invalidate_refs()
                raise StaleRefError(f"ref {ref} 属于旧页面 {snap_url}，当前已导航到 {cur_url}；请重新 snapshot")
            fr = self._ref_map.get(ref)
            if fr is not None:
                try:
                    if not fr.is_detached():
                        return fr.locator(f'[data-bk-ref="{ref}"]').first
                except Exception:
                    pass
            raise StaleRefError(f"未知或已失效的 ref: {ref}；请重新 snapshot 获取新 ref")
        m = re.match(r"^f(\d+):(.+)$", t)
        if m:
            frames = self._frames()
            idx = int(m.group(1))
            if idx < 0 or idx >= len(frames):
                raise IndexError(f"frame 下标 {idx} 超出范围（共 {len(frames)} 个 frame）")
            return frames[idx].locator(m.group(2)).first
        if t.startswith(PREFIXES):
            return self.page.locator(t).first
        return self.page.locator(t).first

    # ---------- v1.7：自适应定位 / 无障碍树 / Scrapling 提取 ----------
    @staticmethod
    def _split_kind(target):
        t = str(target).strip().lstrip("@")
        if t.startswith("xpath="):
            return "xpath", t[6:].strip()
        if t.startswith("css="):
            return "css", t[4:].strip()
        return "css", t

    async def adaptive_save(self, selector, identifier=None, kind=None):
        if kind is None:
            kind, selector = self._split_kind(selector)
        try:
            html = await self.page.content()
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "code": "NO_PAGE", "error": str(e)[:160]}
        return adaptive.save(html, self.page.url, selector, identifier, kind=kind)

    async def adaptive_relocate(self, selector, identifier=None, percentage=30, kind=None, refresh=False,
                                min_score=None, min_margin=None):
        if kind is None:
            kind, selector = self._split_kind(selector)
        if min_score is None or min_margin is None:
            ds, dm = self._adaptive_thresholds()
            min_score = ds if min_score is None else min_score
            min_margin = dm if min_margin is None else min_margin
        try:
            html = await self.page.content()
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "code": "NO_PAGE", "error": str(e)[:160]}
        return adaptive.relocate(html, self.page.url, selector, identifier, percentage, kind=kind, refresh=refresh,
                                 min_score=min_score, min_margin=min_margin)

    async def adaptive_extract(self, query, limit=50, include_html=False):
        try:
            html = await self.page.content()
            url = self.page.url
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "code": "NO_PAGE", "error": str(e)[:160]}
        out = adaptive.extract(html, url, query, limit=limit, include_html=include_html)
        if out.get("ok"):
            out["url"] = url
            out["hint"] = "items 每项带 tag/text/attrs/css/xpath；css/xpath 可直接当 target 用（ref 另需 snap）"
        return out

    async def ax(self, max_nodes=200):
        return await axtree.ax_tree(self, max_nodes)

    def _adaptive_thresholds(self):
        try:
            cfg = get_profile(self.profile)
        except Exception:
            cfg = {}
        return (float(cfg.get("adaptive_min_score", 45) or 45),
                float(cfg.get("adaptive_min_margin", 10) or 10))

    def _adaptive_conf(self, score, margin, count):
        """评分→置信度：high 才允许自动执行；其余只给候选。阈值可用 profile 的 adaptive_min_score / adaptive_min_margin 覆盖。"""
        min_score, min_margin = self._adaptive_thresholds()
        if score is None:
            return ("high" if count == 1 else "low"), min_score, min_margin
        if count == 1 and score >= min_score and (margin is None or margin >= min_margin):
            return "high", min_score, min_margin
        return "low", min_score, min_margin

    async def _maybe_autosave(self, target):
        """profile.adaptive_autosave=true 时，对易碎选择器（#id / data-testid / [name=]）首次命中自动存档。"""
        try:
            cfg = get_profile(self.profile)
            if not cfg.get("adaptive_autosave", False) or not adaptive.available():
                return
        except Exception:
            return
        if not (target.startswith("#") or "data-testid" in target or target.startswith("[id=") or target.startswith("[name=")):
            return
        cache = getattr(self, "_adapt_saved", None)
        if cache is None:
            cache = self._adapt_saved = set()
        key = (self.page.url, target)
        if key in cache:
            return
        cache.add(key)
        try:
            html = await self.page.content()
            adaptive.save(html, self.page.url, target, None, kind="css", timeout=20)
        except Exception:
            pass

    async def _loc_or_relocate(self, target):
        """解析 target；CSS/XPath 选择器 0 命中时用 Scrapling 自适应重定位。
        返回 (loc, adapt)：低置信度时 loc=None、adapt 为可直接返回给调用方的 ADAPTIVE_LOW_CONFIDENCE 载荷。"""
        loc = self._resolve(target)
        t = str(target).strip().lstrip("@")
        is_ref = bool(re.fullmatch(r"[er]\d+", t)) or t.startswith("ref=") or bool(re.match(r"^f\d+:", t))
        if is_ref:
            return loc, None
        try:
            cnt = await loc.count()
        except Exception:
            cnt = 1
        if cnt > 0:
            await self._maybe_autosave(t)
            return loc, None
        kind, sel = self._split_kind(t)
        info = await self.adaptive_relocate(sel, percentage=30, kind=kind, refresh=True)
        if info.get("ok") and info.get("items"):
            items = info["items"]
            score, margin = info.get("score"), info.get("margin")
            conf, min_score, min_margin = self._adaptive_conf(score, margin, len(items))
            cand_list = [{"css": it.get("css"), "xpath": it.get("xpath"), "tag": it.get("tag"), "text": it.get("text")}
                         for it in items[:5]]
            first = items[0]
            css = first.get("css")
            adapt = {
                "relocated": conf == "high", "from": t, "kind": kind,
                "css": css, "xpath": first.get("xpath"), "tag": first.get("tag"), "text": first.get("text"),
                "score": score, "margin": margin, "top_scores": info.get("top_scores"),
                "candidates": len(items), "candidate_list": cand_list,
                "confidence": conf, "refreshed": info.get("refreshed"),
                "thresholds": {"min_score": min_score, "min_margin": min_margin},
            }
            if conf == "high" and css:
                adapt["hint"] = "旧选择器 0 命中，已按元素特征高置信度重定位并执行；特征库已自动刷新"
                return self._resolve("css=" + css), adapt
            adapt.update({
                "ok": False, "blocked": True, "code": "ADAPTIVE_LOW_CONFIDENCE",
                "error": (f"旧选择器 0 命中；自适应最高相似度 {score}%（门槛 {min_score}%）、"
                          f"领先第二名 {margin} 分（门槛 {min_margin} 分）、候选 {len(items)} 个，置信不足，未自动操作"),
                "next_action": {"action": "snapshot", "params": {"profile": self.profile}},
                "hint": ("请先 bk snap 核对页面，再用 candidate_list[].css 当 target（如 bk click -p P 'css=...'），"
                         "或 bk adapt relocate 手动确认；确认无误后可 bk adapt save 更新存档（低置信被拦截时特征库不会被改动）。"),
            })
            return None, adapt
        return loc, None

    # ---------- 页面动作 ----------
    async def _reopen_with_proxy(self, proxy_url):
        """关闭当前引擎，用指定代理重新打开同一 profile（登录态/指纹仍在 profile 目录）。"""
        cfg = get_profile(self.profile)
        try:
            await self.handle.close()
        except Exception:
            pass
        handle = await open_engine(self.profile, cfg, self.engine_kind, parse_proxy_url(proxy_url),
                                   self.headless, self.profile_dir)
        self.handle = handle
        self.ctx = handle.ctx
        self.page = None
        self.proxy = {"id": f"dallas-{urlsplit(proxy_url).port}", "url": proxy_url, "label": "dallas-fallback"}
        self.proxy_mode = "fallback"
        self.fallback_active = True
        self._attached = []
        self._invalidate_refs()
        await self.init()

    def _invalidate_refs(self):
        """导航/换页后使上一页 ref 全部失效（编号全局递增，不复用）。"""
        self._ref_map = {}
        self._snapshot_url = None

    async def goto(self, url, wait_until="domcontentloaded", timeout=45000, challenge_wait=12.0,
                   allow_local_file=None, hydration_wait=3.5):
        allow_local = self.allow_local_file if allow_local_file is None else bool(allow_local_file)
        url = validate_navigation_url(url, allow_local_file=allow_local)
        self._invalidate_refs()
        t0 = time.perf_counter()
        direct_error = None
        try:
            resp = await self.page.goto(url, wait_until=wait_until, timeout=int(timeout))
            self.last_nav = {
                "url": self.page.url,
                "mode": "direct",
                "fallback_used": False,
                "direct_error": None,
                "elapsed_ms": round((time.perf_counter() - t0) * 1000, 1),
            }
        except Exception as e:  # 当前路由访问失败：按开关决定是否切达拉斯（粘性入口优先，依次兜底）
            direct_error = f"{type(e).__name__}: {e}"[:300]
            original_proxy = self.proxy
            if self.fallback != "dallas" or self.fallback_active or _is_local_target(url):
                self.last_nav = {
                    "url": url,
                    "mode": "failed",
                    "fallback_used": False,
                    "direct_error": direct_error,
                    "elapsed_ms": round((time.perf_counter() - t0) * 1000, 1),
                }
                raise
            proxies = dallas_proxies()
            if not proxies:
                self.last_nav = {
                    "url": url,
                    "mode": "failed",
                    "fallback_used": False,
                    "direct_error": direct_error,
                    "error": "没有可用的达拉斯回退入口",
                    "elapsed_ms": round((time.perf_counter() - t0) * 1000, 1),
                }
                raise
            last = e
            for proxy_url in proxies:
                try:
                    await self._reopen_with_proxy(proxy_url)
                    resp = await self.page.goto(url, wait_until=wait_until, timeout=min(int(timeout), 30000))
                except Exception as e2:  # noqa: BLE001
                    last = e2
                    continue
                if original_proxy and original_proxy.get("id") not in (None, "adhoc"):
                    try:
                        report_proxy(original_proxy["id"], ok=False, error=str(e)[:200], consumer=self.profile)
                    except Exception:
                        pass
                await asyncio.sleep(0.15)
                self.last_nav = {
                    "url": self.page.url,
                    "mode": "fallback",
                    "fallback_used": True,
                    "fallback_entry": (self.proxy or {}).get("id"),
                    "direct_error": direct_error,
                    "elapsed_ms": round((time.perf_counter() - t0) * 1000, 1),
                }
                res = {"ok": True, "url": self.page.url, "title": await self._safe_title(),
                       "status": resp.status if resp else None, "fallback": self.proxy.get("id")}
                return await self._finalize_nav(res, challenge_wait, hydration_wait)
            self.last_nav = {
                "url": url,
                "mode": "failed",
                "fallback_used": False,
                "direct_error": direct_error,
                "fallback_error": f"{type(last).__name__}: {last}"[:300],
                "elapsed_ms": round((time.perf_counter() - t0) * 1000, 1),
            }
            raise RuntimeError(f"直连失败（{type(e).__name__}），达拉斯回退也失败: {last}") from e
        await asyncio.sleep(0.15)
        res = {"ok": True, "url": self.page.url, "title": await self._safe_title(),
               "status": resp.status if resp else None}
        return await self._finalize_nav(res, challenge_wait, hydration_wait)

    async def _finalize_nav(self, res, challenge_wait=12.0, hydration_wait=3.5):
        """导航收尾（v1.6.3）：先做访问挑战页等待（core），错误页不应用站点规则，最后挂验证码告警。"""
        res = await self._finalize_nav_core(res, challenge_wait, hydration_wait)
        if res.get("ok") is False:
            return await self._attach_captcha_alert(res)
        # v1.15：站点适配规则（声明式，有界等待 + settle + 只读 probes；失败绝不影响导航）
        try:
            sr = await site_rules.apply_after_nav(self, self.page.url)
            if sr:
                self.last_site_rule = sr
                self._site_rule_url = self.page.url
                res["site_rule"] = sr
        except Exception as e:  # noqa: BLE001
            self.ecosystem_warnings.append(f"站点规则应用失败: {type(e).__name__}: {e}")
        return await self._attach_captcha_alert(res)

    async def _finalize_nav_core(self, res, challenge_wait=12.0, hydration_wait=3.5):
        """导航收尾：先探测访问验证页并等待，再识别浏览器错误页，最后对空正文做 SPA hydration 等待。"""
        ch = await self.challenge_probe()
        if not ch:
            self.last_challenge = None
        else:
            try:
                cw = float(challenge_wait if challenge_wait is not None else 12.0)
            except Exception:
                cw = 12.0
            if cw <= 0:
                self.last_challenge = {"detected": True, "cleared": None, "waited_s": 0.0, "kind": ch.get("kind")}
                res["challenge"] = ch
                res["hint"] = _CHALLENGE_HINT
            else:
                wc = await self.wait_clear(timeout=cw, interval=1.5)
                self.last_challenge = {"detected": True, "cleared": bool(wc.get("cleared")),
                                       "waited_s": wc.get("waited_s", 0.0), "kind": ch.get("kind")}
                res["challenge_detected"] = True
                res["challenge_cleared"] = bool(wc.get("cleared"))
                res["challenge_waited_s"] = wc.get("waited_s", 0.0)
                if wc.get("cleared"):
                    res["url"] = self.page.url
                    res["title"] = await self._safe_title()
                    res["note"] = f"页面曾停在访问验证页，已自动等待 {wc.get('waited_s', 0)}s 后通过"
                else:
                    res["challenge"] = wc.get("challenge") or ch
                    res["hint"] = wc.get("hint") or _CHALLENGE_HINT
        if await self._apply_page_error(res):
            return res
        return await self._apply_hydration(res, hydration_wait)

    async def snapshot(self, max_refs=None, max_text=None, include_text=True, include_frames=None, max_frames=None,
                       text_offset=0):
        # v1.9：默认值按运行模式取（eco 40/1500/无 iframe，lite 120/3000，heavy 400/12000）；显式传参只收紧不放大
        # v1.23：text_offset 支持正文分页，返回 text_total/next_text_offset，便于按块读取/压缩后恢复
        caps = (self.mode_cfg or {}).get("snapshot") or {}
        cap_refs = int(caps.get("max_refs") or 150)
        cap_text = int(caps.get("max_text") or 4000)
        cap_frames = int(caps.get("max_frames") or 10)
        max_refs = cap_refs if max_refs is None else min(int(max_refs), cap_refs)
        max_text = cap_text if max_text is None else min(int(max_text), cap_text)
        max_frames = cap_frames if max_frames is None else min(int(max_frames), cap_frames)
        if include_frames is None:
            include_frames = bool(caps.get("include_frames", True))
        if caps.get("include_frames") is False:
            include_frames = False
        try:
            text_offset = max(0, int(text_offset or 0))
        except Exception:
            text_offset = 0
        max_refs = int(max_refs)
        frames = self._frames()
        if include_frames:
            frames = frames[:max(1, int(max_frames))]
        else:
            frames = frames[:1]
        if not frames:
            raise RuntimeError("页面没有可用 frame（浏览器可能已关闭）")
        all_refs = []
        ref_map = {}
        frames_info = []
        base = int(getattr(self, "_ref_next", 0) or 0)
        main_data = None
        for idx, fr in enumerate(frames):
            try:
                if fr.is_detached():
                    continue
            except Exception:
                continue
            remain = max(0, max_refs - len(all_refs))
            if idx > 0 and remain <= 0:
                break
            try:
                data = await fr.evaluate(SNAPSHOT_JS, {
                    "max_refs": remain,
                    "max_text": int(max_text) if idx == 0 else 0,
                    "text_offset": text_offset if idx == 0 else 0,
                    "base": base,
                    "frame_index": idx,
                })
            except Exception as e:  # noqa: BLE001
                if idx == 0:
                    raise
                frames_info.append({"index": idx, "error": str(e)[:160]})
                continue
            got = data.get("refs", []) or []
            base = int(data.get("next_ref", base + len(got)))
            for r in got:
                ref_map[r["ref"]] = fr
            all_refs.extend(got)
            if idx > 0:
                frames_info.append({"index": idx, "url": data.get("url"), "name": _frame_name(fr),
                                    "refs_count": len(got)})
            else:
                main_data = data
        self._ref_map = ref_map
        self._ref_next = max(int(getattr(self, "_ref_next", 0) or 0), int(base))
        try:
            self._snapshot_url = self.page.url
        except Exception:
            self._snapshot_url = None
        if main_data is None:
            raise RuntimeError("主文档快照失败（浏览器可能已关闭）")
        main_data["refs"] = all_refs
        if not include_text:
            for k in ("text", "text_total", "next_text_offset", "total_chars", "next_offset"):
                main_data.pop(k, None)
        else:
            main_data["text_offset"] = text_offset
            main_data["text_total"] = int(main_data.get("text_total") or 0)
            main_data["total_chars"] = main_data["text_total"]
            next_off = main_data.get("next_text_offset")
            if next_off is None:
                main_data.pop("next_text_offset", None)
                main_data.pop("next_offset", None)
                main_data["truncated"] = False
            else:
                main_data["next_text_offset"] = int(next_off)
                main_data["next_offset"] = int(next_off)
                main_data["truncated"] = True
        main_data["refs_count"] = len(all_refs)
        if frames_info:
            main_data["frames"] = frames_info
        main_data["hint"] = ("用 ref（如 e3）或 CSS/text=/role= 选择器作为 target；iframe 内元素也可用 ref（带 frame 字段）"
                             "或 f<下标>:选择器；页面变化后请重新 snapshot")
        ch = await self.challenge_probe()
        if ch:
            main_data["challenge"] = ch
            main_data["hint"] = _CHALLENGE_HINT
        return await self._attach_captcha_alert(main_data)

    async def click(self, target, button="left", click_count=1, timeout=15000):
        loc, adapt = await self._loc_or_relocate(target)
        if loc is None:
            return await self._attach_captcha_alert(adapt)
        await loc.wait_for(state="visible", timeout=int(timeout))
        if self.engine_kind == "chromium" and button == "left" and int(click_count) == 1:
            await humanize.human_click(self.page, loc)
        else:
            await loc.click(button=button, click_count=int(click_count), timeout=int(timeout))
        await asyncio.sleep(0.25)
        res = {"ok": True, "clicked": str(target), "url": self.page.url, "title": await self._safe_title()}
        if adapt:
            res["adaptive"] = adapt
        return await self._attach_captcha_alert(res)

    async def hover(self, target, timeout=15000):
        loc, adapt = await self._loc_or_relocate(target)
        if loc is None:
            return adapt
        await loc.wait_for(state="visible", timeout=int(timeout))
        if self.engine_kind == "chromium":
            done = False
            try:
                await loc.scroll_into_view_if_needed(timeout=5000)
                box = await loc.bounding_box()
                if box:
                    tx = box["x"] + box["width"] * random.uniform(0.35, 0.65)
                    ty = box["y"] + box["height"] * random.uniform(0.35, 0.65)
                    await humanize.human_move(self.page, tx, ty)
                    done = True
            except Exception:
                done = False
            if not done:
                await loc.hover(timeout=int(timeout))
        else:
            await loc.hover(timeout=int(timeout))
        await asyncio.sleep(0.2)
        res = {"ok": True, "hovered": str(target), "url": self.page.url}
        if adapt:
            res["adaptive"] = adapt
        return res

    async def fill(self, target, value, timeout=15000):
        await runtime.inject_clock(self)
        loc, adapt = await self._loc_or_relocate(target)
        if loc is None:
            return adapt
        await loc.wait_for(state="visible", timeout=int(timeout))
        await loc.fill(str(value), timeout=int(timeout))
        res = {"ok": True, "filled": str(target), "chars": len(str(value))}
        if adapt:
            res["adaptive"] = adapt
        return res

    async def type(self, target, text, timeout=15000):
        await runtime.inject_clock(self)
        loc, adapt = await self._loc_or_relocate(target)
        if loc is None:
            return adapt
        await loc.wait_for(state="visible", timeout=int(timeout))
        # 聚焦优先走 DOM focus：页面偶发浮层/轮播覆盖输入框时，真实点击会被阻断；
        # focus 之后的键盘事件仍是真实按键事件（能正确触发 React/Vue 输入状态）。
        try:
            await loc.focus(timeout=min(int(timeout), 5000))
        except Exception:
            await loc.click(timeout=int(timeout))
        if self.engine_kind == "chromium":
            await humanize.human_type(self.page, str(text))
        else:
            # Camoufox 驱动层自然节拍：逐字符事件
            await loc.press_sequentially(str(text), timeout=max(int(timeout), 30000))
        res = {"ok": True, "typed": len(str(text)), "target": str(target)}
        if adapt:
            res["adaptive"] = adapt
        return res

    async def select(self, target, values=None, label=None, index=None, timeout=15000):
        loc = self._resolve(target)
        res = await ui.select_control(
            self.page, loc, values=values, label=label, index=index,
            timeout_ms=int(timeout), engine_kind=self.engine_kind,
        )
        if not res.get("ok"):
            raise ValueError(res.get("error") or "下拉选择失败")
        res["target"] = str(target)
        return res

    async def hold(self, target, hold_ms=5000, button="left", jitter=True, timeout=15000):
        """长按一个元素指定毫秒数（通用 press-and-hold 动作）。"""
        loc = self._resolve(target)
        res = await ui.perform_hold(
            self.page, loc, hold_ms=int(hold_ms or 5000), button=button, jitter=bool(jitter),
            timeout_ms=int(timeout), engine_kind=self.engine_kind,
        )
        res["target"] = str(target)
        res["url"] = self.page.url
        res["title"] = await self._safe_title()
        return res

    async def drag(self, target=None, to_target=None, *, to_x=None, to_y=None,
                   from_x=None, from_y=None, dx=None, dy=None, steps=None,
                   duration_ms=None, button="left", jitter=True, timeout=15000):
        """通用拖拽：源元素/坐标 → 目标元素/坐标/偏移（页面坐标系 + 平滑轨迹）。"""
        src_loc = self._resolve(target) if target else None
        dst_loc = self._resolve(to_target) if to_target else None
        src_pt = (from_x, from_y) if (from_x is not None and from_y is not None) else None
        dst_pt = (to_x, to_y) if (to_x is not None and to_y is not None) else None
        if src_loc is None and src_pt is None:
            raise ValueError("drag 需要源元素 target（选择器/ref）或 from_x+from_y")
        if dst_loc is None and dst_pt is None and dx is None and dy is None:
            raise ValueError("drag 需要 to_target、to_x+to_y 或 dx+dy 之一")
        res = await ui.perform_drag(
            self.page, src_loc,
            dest_locator=dst_loc, source_point=src_pt, dest_point=dst_pt, dx=dx, dy=dy,
            steps=steps, duration_ms=duration_ms, button=button, jitter=bool(jitter),
            timeout_ms=int(timeout), engine_kind=self.engine_kind,
        )
        if target:
            res["target"] = str(target)
        if to_target:
            res["to_target"] = str(to_target)
        res["url"] = self.page.url
        res["title"] = await self._safe_title()
        return res

    async def upload(self, target, files, timeout=15000):
        if isinstance(files, (str, Path)):
            files = [files]
        resolved = []
        for f in files or []:
            p = Path(str(f))
            if not p.is_absolute():
                p = paths.ROOT / p
            p = p.resolve()
            if not p.exists():
                raise FileNotFoundError(f"待上传文件不存在: {p}")
            resolved.append(str(p))
        if not resolved:
            raise ValueError("upload 需要至少一个文件路径")
        loc = self._resolve(target)
        await loc.wait_for(state="attached", timeout=int(timeout))
        await loc.set_input_files(resolved, timeout=int(timeout))
        return {"ok": True, "uploaded": [Path(x).name for x in resolved], "count": len(resolved), "target": str(target)}

    async def press(self, key):
        await self.page.keyboard.press(key)
        await asyncio.sleep(0.15)
        return await self._attach_captcha_alert({"ok": True, "key": key, "url": self.page.url})

    async def scroll(self, direction="down", amount=600):
        dy = abs(int(amount)) * (1 if str(direction).lower() != "up" else -1)
        # 惯性分段滚动 + 阅读停顿（Chromium/Camoufox 都走统一交互节拍实现）
        await humanize.human_scroll(self.page, dy)
        await asyncio.sleep(0.3)
        pos = await self.page.evaluate("() => ({x: Math.round(window.scrollX), y: Math.round(window.scrollY)})")
        return {"ok": True, "scrolled_y": pos.get("y"), "scrolled_x": pos.get("x")}

    async def wait(self, seconds=None, selector=None, text=None, timeout=30000):
        if selector:
            await self.page.wait_for_selector(selector, state="visible", timeout=int(timeout))
            return {"ok": True, "waited_for": f"selector:{selector}"}
        if text:
            await self.page.wait_for_selector(f"text={text}", state="visible", timeout=int(timeout))
            return {"ok": True, "waited_for": f"text:{text}"}
        sec = 1.0 if seconds is None else float(seconds)
        await asyncio.sleep(min(sec, 120))
        return {"ok": True, "waited_seconds": sec}

    async def challenge_probe(self):
        """检测当前页面是否停在访问验证页（Cloudflare 盾、浏览器检查等）。只读，不扣点、不操作页面。
        返回 None 表示未检测到；否则返回 {kind, title, url, markers}。"""
        try:
            url = self.page.url or ""
            title = await self._safe_title() or ""
            body = ""
            try:
                body = await self.page.evaluate("() => (document.body ? document.body.innerText : '').slice(0, 1200)") or ""
            except Exception:
                pass
            tl, bt, bl = title.lower(), (body or "").lower(), (url or "").lower()
            markers = [f"title:{h}" for h in _CHALLENGE_TITLE_HINTS if h in tl]
            markers += [f"text:{h}" for h in _CHALLENGE_TITLE_HINTS if h in bt and h not in tl]
            markers += [f"url:{h}" for h in _CHALLENGE_URL_HINTS if h in bl]
            if "cloudflare" in bt and ("verify" in bt or "checking" in bt or "验证" in body or "检查" in body):
                markers.append("text:cloudflare")
            try:
                dom = await self.page.evaluate(
                    "(sel) => { try { return !!document.querySelector(sel); } catch (e) { return false; } }",
                    CHALLENGE_DOM_SEL)
                if dom:
                    markers.append("dom:cf-challenge")
            except Exception:
                pass
            if not markers:
                return None
            kind = "cloudflare" if any(("cloudflare" in m) or ("just a moment" in m) or ("cf-" in m) for m in markers) else "challenge"
            return {"kind": kind, "title": title[:120], "url": url[:300], "markers": markers[:8]}
        except Exception:
            return None

    async def phase_probe(self):
        """探测当前会话是否处于不可静默关闭的阶段（challenge / submitting / navigating / downloading）。
        只读页面与网络记录，不操作页面；返回 {active, phase, reason, signals, next_action, hint, can_force}。"""
        info = {}
        try:
            info = await self.page.evaluate(PHASE_JS) or {}
        except Exception:
            info = {}
        ch = await self.challenge_probe()
        url = info.get("url") or getattr(self.page, "url", "")
        title = info.get("title") or await self._safe_title()

        def result(active, phase, reason, signals, next_action, hint):
            out = {
                "active": bool(active),
                "phase": phase,
                "reason": reason,
                "signals": signals,
                "url": url[:300],
                "title": title[:120],
                "can_force": True,
            }
            if active:
                out["next_action"] = next_action
                out["hint"] = hint
            return out

        if ch is not None:
            return result(
                True, "challenge", "anti_bot_challenge",
                {"markers": ch.get("markers") or [], "kind": ch.get("kind")},
                {"action": "wait_clear", "params": {"timeout": 25},
                 "why": "页面正停在访问挑战页，等待自动通过后再关闭；如果确认放弃则显式 force=true"},
                "会话正停在访问验证页，已拒绝静默关闭；先 wait_clear 等待通过，或显式 force=true 强制关闭。",
            )
        captcha = info.get("captcha") or []
        if captcha:
            return result(
                True, "challenge", "human_verification",
                {"widgets": captcha},
                {"action": "wait_or_solve_captcha", "params": {"family": captcha[0]},
                 "why": "页面存在可见验证码/人机验证，先完成验证后再关闭"},
                f"页面仍有可见验证码（{captcha[0]}），已拒绝静默关闭；完成验证后再 close，或显式 force=true。",
            )
        hold = info.get("hold") or ""
        if hold:
            return result(
                True, "challenge", "press_and_hold",
                {"widget": "press_and_hold", "label": hold},
                {"action": "hold", "params": {"duration_ms": 5000},
                 "why": "页面有长按类人机验证，先完成长按再关闭"},
                "页面停在长按类人机验证，已拒绝静默关闭；完成验证后再 close，或显式 force=true。",
            )
        if info.get("busy"):
            return result(
                True, "submitting", "aria_busy",
                {"busy_text": info.get("busy_text") or ""},
                {"action": "wait_and_observe", "params": {"seconds": 2},
                 "why": "页面标记 aria-busy=true，说明正在提交/处理中"},
                "页面正在提交/处理中（aria-busy=true），已拒绝静默关闭；等待完成后再 close，或显式 force=true。",
            )
        # 最近仍未完成的请求：只把 document 导航或写请求（POST/PUT/PATCH/DELETE）当作阶段信号，避免 GET 轮询误伤。
        pending = []
        try:
            rel_now = time.time() - self.opened_at
            for e in list(self.net)[-200:]:
                if e.get("status") is not None or e.get("failed"):
                    continue
                age = rel_now - float(e.get("at") or 0)
                rt = (e.get("resource_type") or "").lower()
                method = (e.get("method") or "").upper()
                if age <= 3.0 and (rt == "document" or method in ("POST", "PUT", "PATCH", "DELETE")):
                    pending.append({"method": method, "resource_type": rt,
                                    "url": (e.get("url") or "")[:180], "age_s": round(age, 1)})
        except Exception:
            pending = []
        loading = info.get("ready") == "loading"
        if info.get("ready") == "loading" or pending:
            phase = "submitting" if any(p.get("method") in ("POST", "PUT", "PATCH", "DELETE") for p in pending) else "navigating"
            return result(
                True, phase, "document_loading" if loading and not pending else "pending_request",
                {"ready": info.get("ready") or "", "pending_requests": pending[:3]},
                {"action": "wait_for_load_state", "params": {"state": "domcontentloaded", "timeout_ms": 5000},
                 "why": "页面正在跳转/提交请求，等新页面或响应完成后再关闭"},
                f"会话正在{'提交' if phase == 'submitting' else '跳转/加载'}（{info.get('ready') or 'pending request'}），已拒绝静默关闭；等待稳定后再 close，或显式 force=true。",
            )
        if getattr(self, "_pending_downloads", None):
            return result(
                True, "downloading", "download_in_progress",
                {"pending_downloads": len(self._pending_downloads)},
                {"action": "downloads", "params": {"wait_seconds": 10},
                 "why": "还有下载任务在落盘，等待完成后再关闭"},
                "会话还有下载任务未完成，已拒绝静默关闭；先等待 downloads 落盘，或显式 force=true。",
            )
        return result(False, "idle", "none", {}, None, "")

    async def wait_clear(self, timeout=25, interval=2.0):
        """等待访问验证页自动通过（最多 timeout 秒）。用于取代「盲目循环刷新」：
        轮询 challenge_probe 直到页面离开挑战态；超时返回 cleared=false + 下一步建议。"""
        timeout = max(1.0, min(float(timeout or 25), 120.0))
        interval = max(0.5, min(float(interval or 2.0), 10.0))
        t0 = time.perf_counter()
        ch = await self.challenge_probe()
        if ch is None:
            return {"ok": True, "cleared": True, "waited_s": 0.0, "polls": 0,
                    "url": self.page.url, "title": await self._safe_title(),
                    "note": "当前页面没有检测到挑战页特征"}
        polls = 0
        while True:
            elapsed = time.perf_counter() - t0
            if elapsed >= timeout:
                return {"ok": True, "cleared": False, "waited_s": round(elapsed, 1), "polls": polls,
                        "challenge": ch, "url": self.page.url, "title": await self._safe_title(),
                        "hint": "超时仍未通过：不要再在同一 profile 上刷新/重试。直接新建干净 profile 重新 open（如 bk open <新profile> --url ...），"
                                "新身份通常 10 秒左右自动通过，之后重新登录一次即可。"}
            await asyncio.sleep(min(interval, max(0.05, timeout - elapsed)))
            polls += 1
            ch = await self.challenge_probe()
            if ch is None:
                return {"ok": True, "cleared": True, "waited_s": round(time.perf_counter() - t0, 1), "polls": polls,
                        "url": self.page.url, "title": await self._safe_title()}

    async def text(self, max_chars=8000, offset=0, save=True):
        # v1.23：正文分页 + 大文本本机结果句柄（result_id），方便压缩上下文后按 offset 恢复
        t = await self.page.evaluate("() => document.body ? document.body.innerText : ''")
        full = str(t or "").strip()
        total = len(full)
        try:
            off = max(0, min(int(offset or 0), total))
        except Exception:
            off = 0
        try:
            mc = max(1, min(50000, int(max_chars or 8000)))
        except Exception:
            mc = 8000
        part = full[off:off + mc]
        end = off + len(part)
        has_more = end < total
        title = await self._safe_title()
        out = {"ok": True, "url": self.page.url, "title": title,
               "text": part, "truncated": has_more, "has_more": has_more,
               "offset": off, "text_offset": off, "max_chars": mc,
               "total_chars": total, "text_total": total}
        if has_more:
            out["next_offset"] = end
            out["next_text_offset"] = end
        if save and total > mc and off == 0:
            st = result_store.save_text(self, action="text", text=full,
                                        meta={"url": self.page.url, "title": title, "total_chars": total})
            if st.get("ok"):
                out["result_id"] = st["id"]
                out["result_path"] = st["path"]
        return out

    async def privacy_context(self):
        """返回当前页面真实 cookie/storage 名与值，供 eval 结果按内容脱敏（v1.25）。"""
        names, values = set(), set()
        try:
            for c in await self.ctx.cookies():
                if not isinstance(c, dict):
                    continue
                if c.get("name"):
                    names.add(str(c["name"]))
                if c.get("value") is not None and str(c.get("value")).strip():
                    values.add(str(c["value"]))
        except Exception:  # noqa: BLE001
            pass
        try:
            pairs = await asyncio.wait_for(self.page.evaluate(
                "() => { const out = []; for (const st of [localStorage, sessionStorage]) {"
                " try { for (let i = 0; i < st.length; i++) { const k = st.key(i);"
                " const v = st.getItem(k); if (k != null) out.push([String(k), v == null ? '' : String(v)]); }"
                " } catch (e) {} } return out; }"), timeout=1.5)
            for k, v in (pairs or []):
                if k:
                    names.add(str(k))
                if v:
                    values.add(str(v))
        except Exception:  # noqa: BLE001
            pass
        return {"cookie_names": sorted(names), "secret_values": sorted(values)}

    async def eval_main(self, expression):
        """在页面主世界执行 JS（Chromium 走 CDP Runtime.evaluate；其余引擎退回 page.evaluate）。"""
        try:
            if self.engine_kind == "chromium":
                cdp = await self.ctx.new_cdp_session(self.page)
                try:
                    r = await cdp.send("Runtime.evaluate", {"expression": expression, "returnByValue": True, "awaitPromise": True})
                    if r.get("exceptionDetails"):
                        return {"ok": False, "error": str(r.get("exceptionDetails"))[:500]}
                    return {"ok": True, "result": (r.get("result") or {}).get("value")}
                finally:
                    try:
                        await cdp.detach()
                    except Exception:
                        pass
            res = await self.page.evaluate(expression)
            return {"ok": True, "result": res}
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}

    async def eval(self, script):
        try:
            res = await self.page.evaluate(script)
        except Exception as exc:  # noqa: BLE001
            msg = f"{type(exc).__name__}: {exc}"
            low = msg.lower()
            syntax_like = any(k in low for k in (
                "syntaxerror", "missing )", "unexpected token", "unexpected end", "expected expression",
                "missing }", "missing ;", "unterminated", "invalid or unexpected token", "unexpected identifier"))
            out = {"ok": False, "error": msg[:800]}
            if syntax_like:
                out["hint"] = ("页面报 JS 语法错误：在 Windows 下经 PowerShell → bk.cmd（.cmd 包装）裸传脚本时，"
                               "括号 / 竖线 / & / > 等字符可能被吞掉或截断。把脚本存成 .js 文件后改用："
                               "bk eval -p <profile> --file 脚本.js（或 --file - 从 stdin 读，PowerShell 用 here-string 管道）。"
                               "脚本须是表达式形式，如 () => ({...}) 或 async () => {...}。")
            return out
        try:
            json.dumps(res, ensure_ascii=False)
        except Exception:
            res = str(res)
        return {"ok": True, "result": res}

    async def _attach_captcha_alert(self, res, auto=True):
        """v1.6.3：给动作返回体挂 captcha_alert（发现验证码就报警 + 图片码自动走验证码辅助服务识别回填），
        让 Agent 在返回值里一眼看到、不用自己想起来，也不要手动处理。出错一律吞掉，不影响主流程。"""
        try:
            from . import captcha as _captcha
            alert = await _captcha.auto_handle(self) if auto else None
        except Exception:
            alert = None
        if not alert or not isinstance(res, dict):
            return res
        res["captcha_alert"] = alert
        st = alert.get("status")
        if st == "auto_solved":
            add = (f"【验证码已自动处理】页面有图片验证码，验证码辅助服务（{alert.get('provider')}）识别为「{alert.get('text')}」"
                   f"并已填入输入框，直接继续提交即可。")
        elif st == "auto_solved_previously":
            add = (f"【验证码已自动处理过】该图片验证码本会话已识别为「{alert.get('text')}」并填入，直接继续提交；"
                   f"若提示验证码错误就先换图再 snap。")
        elif alert.get("next_cmd"):
            add = (f"【检测到验证码 {alert.get('type')}】不要截图读字、手算或手点，立刻执行：{alert.get('next_cmd')}"
                   f"（详见 captcha_alert）")
        else:
            add = ""
        if add:
            res["hint"] = (str(res.get("hint")) + " ｜ " + add) if res.get("hint") else add
        return res

    async def captcha(self, action="scan", **kwargs):
        """验证码：scan / solve / image，实现见 captcha.py（调用 tools/chaojiying + tools/yescaptcha）。"""
        from . import captcha as _captcha
        return await _captcha.captcha_action(self, action=action, **kwargs)

    async def screenshot(self, path=None, full_page=False):
        if path:
            p = Path(path)
            if not p.is_absolute():
                p = paths.ROOT / p
        else:
            paths.ensure_dirs()
            p = paths.SHOTS_DIR / f"{self.profile}-{time.strftime('%Y%m%d-%H%M%S')}.png"
        p.parent.mkdir(parents=True, exist_ok=True)
        await self.page.screenshot(path=str(p), full_page=bool(full_page))
        return {"ok": True, "path": str(p)}

    async def tabs(self, action="list", index=0, url=None):
        action = (action or "list").lower()
        pages = self.ctx.pages
        if action == "list":
            out = []
            for i, p in enumerate(pages):
                out.append({"index": i, "url": p.url, "title": await self._safe_title(p), "active": p is self.page})
            return {"ok": True, "tabs": out}
        if action == "new":
            if url:
                url = validate_navigation_url(url, allow_local_file=self.allow_local_file)
            np = await self.ctx.new_page()
            self._attach_page(np)
            self.page = np
            self._invalidate_refs()
            if url:
                await np.goto(url, wait_until="domcontentloaded", timeout=45000)
            return {"ok": True, "new_tab_index": len(self.ctx.pages) - 1, "url": self.page.url, "title": await self._safe_title()}
        if action == "switch":
            idx = int(index)
            if idx < 0 or idx >= len(pages):
                raise IndexError(f"tab index {idx} 超出范围（共 {len(pages)} 个标签页）")
            self.page = pages[idx]
            self._invalidate_refs()
            try:
                await self.page.bring_to_front()
            except Exception:
                pass
            return {"ok": True, "active_index": idx, "url": self.page.url, "title": await self._safe_title()}
        if action == "close":
            idx = int(index)
            if idx < 0 or idx >= len(pages):
                raise IndexError(f"tab index {idx} 超出范围（共 {len(pages)} 个标签页）")
            target = pages[idx]
            was_active = target is self.page
            await target.close()
            if not self.ctx.pages:
                await self.ctx.new_page()
            if was_active or self.page not in self.ctx.pages:
                self.page = self.ctx.pages[0]
            return {"ok": True, "closed_index": idx, "remaining": len(self.ctx.pages), "url": self.page.url}
        raise ValueError("tabs action 只能是 list / new / switch / close")

    async def history(self, action):
        if action == "back":
            await self.page.go_back(wait_until="domcontentloaded", timeout=45000)
        elif action == "forward":
            await self.page.go_forward(wait_until="domcontentloaded", timeout=45000)
        elif action == "reload":
            await self.page.reload(wait_until="domcontentloaded", timeout=45000)
        await asyncio.sleep(0.2)
        self._invalidate_refs()
        res = {"ok": True, "action": action, "url": self.page.url, "title": await self._safe_title()}
        await self._apply_page_error(res)
        return res

    # ---------- Cookie ----------
    async def cookies(self, cookie_action="get", urls=None, cookies=None, name=None, value=None,
                      url=None, domain=None, path=None, http_only=None, secure=None, same_site=None):
        act = str(cookie_action or "get").lower()
        if act == "get":
            if urls:
                hrefs = [urls] if isinstance(urls, str) else list(urls)
                cs = await self.ctx.cookies(hrefs)
            else:
                cs = await self.ctx.cookies()
            return {"ok": True, "count": len(cs), "cookies": cs}
        if act == "set":
            items = cookies if cookies else []
            if isinstance(items, dict):
                items = [items]
            if not items and name is not None:
                c = {"name": str(name), "value": "" if value is None else str(value)}
                if url:
                    c["url"] = url
                elif domain:
                    c["domain"] = domain
                    c["path"] = path or "/"
                if path and "path" not in c:
                    c["path"] = path
                if http_only is not None:
                    c["httpOnly"] = bool(http_only)
                if secure is not None:
                    c["secure"] = bool(secure)
                if same_site:
                    c["sameSite"] = same_site
                items = [c]
            if not items:
                raise ValueError("cookies set 需要 name/value（配 url 或 domain），或 cookies 数组")
            sanitized = [state._sanitize_cookie(c) for c in items if isinstance(c, dict) and c.get("name")]
            if not sanitized:
                raise ValueError("cookies 数组里没有合法条目（每条至少要有 name/value 及 url 或 domain）")
            try:
                await self.ctx.add_cookies(sanitized)
                added = len(sanitized)
            except Exception:
                added = 0
                for c in sanitized:
                    try:
                        await self.ctx.add_cookies([c])
                        added += 1
                    except Exception:
                        pass
            return {"ok": True, "added": added, "requested": len(sanitized)}
        if act == "clear":
            await self.ctx.clear_cookies()
            return {"ok": True, "cleared": True}
        raise ValueError("cookies action 只能是 get / set / clear")

    # ---------- 登录态导出/导入 ----------
    async def export_state(self, path=None):
        return await state.export_state(self.ctx, self.profile, path)

    async def import_state(self, path):
        return await state.import_state(self.ctx, path)

    async def export_cookies(self, path=None, fmt="netscape"):
        return await state.export_cookies(self.ctx, self.profile, path, fmt)

    def _release_refs(self):
        """关闭后释放会话内缓存引用，避免已关闭页面/文本对象被会话长时间持有。"""
        for attr in ("page", "_media_cache", "last_site_rule", "_site_rule_url",
                     "_snapshot_url", "dialog_prompt_text", "last_captcha"):
            try:
                setattr(self, attr, None)
            except Exception:  # noqa: BLE001
                pass
        for attr in ("_ref_map", "_net_index", "_cap_auto_done", "_auto_ctx_prev",
                     "dialogs", "downloads", "_attached"):
            try:
                getattr(self, attr).clear()
            except Exception:  # noqa: BLE001
                pass
        try:
            self.net.clear()
        except Exception:  # noqa: BLE001
            pass
        try:
            self._errors.clear()
        except Exception:  # noqa: BLE001
            pass
        try:
            self._cdp.clear()
            self._cdp_attaching.clear()
        except Exception:  # noqa: BLE001
            pass

    async def close(self, timeout: float | None = None):
        for t in list(self._pending_downloads):
            try:
                t.cancel()
            except Exception:
                pass
        for t in list(self._tasks):
            try:
                t.cancel()
            except Exception:
                pass
        try:
            tmo = float(os.environ.get("BK_CLOSE_TIMEOUT", DEFAULT_CLOSE_TIMEOUT) or DEFAULT_CLOSE_TIMEOUT)
        except Exception:  # noqa: BLE001
            tmo = DEFAULT_CLOSE_TIMEOUT
        if timeout is not None:
            tmo = float(timeout)
        tmo = max(0.2, tmo)
        task = asyncio.create_task(self.handle.close())
        try:
            done, pending = await asyncio.wait({task}, timeout=tmo)
            if pending:
                task.cancel()
                try:
                    await asyncio.wait({task}, timeout=1.0)
                except Exception:  # noqa: BLE001
                    pass
                raise TimeoutError(f"浏览器关闭超时（{tmo:.1f}s），已中止等待")
            return task.result()
        finally:
            self._release_refs()


async def _preflight_proxy(url, timeout=2.5, proxy_id=None, profile_name=None):
    """启动内核前对代理做一次短 TCP 预检：端口不通 2.5s 内快速失败，避免 Camoufox 卡 135s+。"""
    try:
        parts = urlsplit(str(url))
        host = parts.hostname
        port = parts.port or (443 if parts.scheme == "https" else 1080 if parts.scheme.startswith("socks") else 80)
    except Exception:
        return
    if not host or not port:
        return

    def _tcp():
        with socket.create_connection((host, port), timeout=timeout):
            return True

    try:
        await asyncio.to_thread(_tcp)
    except Exception as e:  # noqa: BLE001
        if proxy_id not in (None, "adhoc"):
            try:
                report_proxy(proxy_id, ok=False, error=f"TCP preflight failed: {e}", consumer=profile_name or "")
            except Exception:
                pass
        raise ProxyUnreachableError(
            f"代理 {host}:{port} 无法建立 TCP 连接（{type(e).__name__}: {e}）；"
            "请 bk proxy test 检查或使用 --proxy direct，不是浏览器内核问题"
        ) from e


async def open_session(profile_name, url=None, engine=None, headless=None, proxy_override=None, fallback_override=None,
                       allow_local_file=False):
    if url:
        url = validate_navigation_url(url, allow_local_file=allow_local_file)
    mode_spec = modes.get_mode()
    cfg = modes.effective_profile(profile_name, mode_spec["id"])
    engine_kind = engine or cfg.get("engine") or "camoufox"
    hl = bool(cfg.get("headless", False)) if headless is None else bool(headless)
    raw_fb = cfg.get("fallback", "off") if fallback_override is None else fallback_override
    if raw_fb not in ("off", "dallas"):
        raise ValueError("fallback 只能是 off 或 dallas")
    fb = normalize_fallback(raw_fb)  # 全局策略当前强制 off
    entry, mode = select_proxy(profile_name, cfg, forced=proxy_override)
    if entry and entry.get("url"):
        await _preflight_proxy(entry["url"], proxy_id=entry.get("id"), profile_name=profile_name)
    proxy_dict = parse_proxy_url(entry["url"]) if entry else None
    profile_data_dir = paths.PROFILES_DIR / profile_name
    # v1.14：解析 profile.extensions（仅 chromium 生效；目录/启用状态校验后有告警不回滚会话）
    ext_cfg = dict(cfg)
    ext_cfg["engine"] = engine_kind
    ext_info = plugins.resolve_extensions(ext_cfg) if engine_kind == "chromium" else {
        "ids": [], "dirs": [], "warnings": (list(plugins.resolve_extensions(ext_cfg).get("warnings") or [])
                                            if cfg.get("extensions") else []),
    }
    engine_cfg = dict(cfg)
    engine_cfg["_extension_dirs"] = list(ext_info.get("dirs") or [])
    handle = await open_engine(profile_name, engine_cfg, engine_kind, proxy_dict, hl, profile_data_dir, proxy_entry=entry)
    s = Session(profile_name, engine_kind, handle, entry, mode, profile_data_dir, headless=hl, fallback=fb,
                mode_cfg=mode_spec, allow_local_file=allow_local_file)
    s.extensions_info = list(ext_info.get("ids") or [])
    s.ecosystem_warnings = list(ext_info.get("warnings") or [])
    await s.init()
    # v1.14：注入 profile.userscripts（context.add_init_script，脚本内自带 @match/@exclude/@run-at 守卫）
    try:
        us_info = plugins.resolve_userscripts(cfg)
        for inj in us_info.get("scripts") or []:
            await s.ctx.add_init_script(script=inj["code"])
        s.userscripts_info = list(us_info.get("ids") or [])
        s.userscript_warnings = list(us_info.get("warnings") or [])
        if s.userscript_warnings:
            s.ecosystem_warnings.extend(s.userscript_warnings)
    except Exception as e:  # noqa: BLE001
        s.ecosystem_warnings.append(f"用户脚本注入失败: {type(e).__name__}: {e}")
    if url:
        try:
            await s.goto(url)
        except Exception:
            try:
                await s.close()
            except Exception:
                pass
            raise
    return s