"""v1.26：失败分类与自诊断证据包（仅本地落盘，不自动上传）。"""
from __future__ import annotations
from .log_utils import ignore as _log_ignore

import asyncio
import json
import re
import secrets
import time
from pathlib import Path

from . import paths

_DIAG_TEXT_LIMIT = 1200
_CANDIDATE_HTML_LIMIT = 320
_CANDIDATE_LIMIT = 3

_CANDIDATE_JS = r"""
(target) => {
  const lim = 3;
  const clean = (s, n) => (s || "").replace(/\s+/g, " ").trim().slice(0, n);
  const tag = (el) => (el.tagName || "").toLowerCase();
  let els = [];
  let t = String(target || "").replace(/^@/, "");
  if (t.startsWith("css=")) t = t.slice(4);
  const refMatch = t.match(/^(?:ref=)?([er]\d+)$/);
  if (refMatch) {
    try { els = Array.from(document.querySelectorAll(`[data-bk-ref="${refMatch[1]}"]`)); } catch (e) {}
  }
  if (!els.length) {
    try { els = Array.from(document.querySelectorAll(t)).slice(0, lim); } catch (e) {}
  }
  if (!els.length) {
    const actionables = Array.from(document.querySelectorAll("a,button,input,textarea,select,[role=button],[role=link],[data-testid]"));
    let needle = t.replace(/^text=/, "").replace(/^role=[^\[]*\[name=["']?/, "").replace(/["'\]]+$/g, "").toLowerCase().trim();
    if (needle) {
      els = actionables.filter((el) => {
        const hay = [el.innerText || "", el.value || "", el.getAttribute("aria-label") || "", el.id || "", el.name || "", el.getAttribute("data-testid") || ""].join(" ").toLowerCase();
        return hay.includes(needle);
      }).slice(0, lim);
    }
    if (!els.length) els = actionables.slice(0, lim);
  }
  return els.slice(0, lim).map((el) => {
    const id = el.id || "";
    const name = el.getAttribute("name") || "";
    const tagName = tag(el);
    let css = "";
    if (id) css = "#" + id;
    else if (name) css = `${tagName}[name="${name}"]`;
    else if (el.getAttribute("data-testid")) css = `[data-testid="${el.getAttribute("data-testid")}"]`;
    return {
      tag: tagName,
      id,
      name,
      role: el.getAttribute("role") || "",
      text: clean(el.innerText || el.value || el.getAttribute("aria-label") || el.getAttribute("title") || "", 100),
      css,
      outer_html: clean(el.outerHTML || "", __HTML_LIMIT__),
    };
  });
}
""".replace("__HTML_LIMIT__", str(_CANDIDATE_HTML_LIMIT))


def classify_failure(code: str = "", message: str = "") -> tuple[str, bool]:
    """把错误码/错误文本映射为稳定的 failure_class 与 env_related。

    env_related=True 仅表示高概率与运行环境（网络/DNS/代理/引擎启动）有关，
    不是把问题甩给环境；元素定位类错误一律 False。
    """
    c = str(code or "").strip().upper()
    msg = str(message or "").lower()
    if c in ("PROXY_UNAVAILABLE", "PROXY_UNREACHABLE", "PROXY_ERROR"):
        return "NETWORK", True
    if c in ("DAEMON_VERSION_MISMATCH",):
        return "ENVIRONMENT", True
    if c in ("OPEN_FAILED", "BROWSER_OPEN_FAILED"):
        if any(k in msg for k in ("proxy", "timeout", "timed out", "geoip", "network")):
            return "NETWORK", True
        return "ENVIRONMENT", True
    if c in ("STALE_HANDLE", "STALE_SNAPSHOT", "SNAPSHOT_REQUIRED"):
        return "ELEMENT_STALE", False
    if c in ("TARGET_NOT_FOUND", "NOT_VISIBLE", "ELEMENT_NOT_ACTIONABLE", "OCCLUDED",
             "OUT_OF_VIEWPORT", "HIT_TEST_FAILED"):
        return "ELEMENT_NOT_FOUND" if c in ("TARGET_NOT_FOUND", "NOT_VISIBLE") else "ELEMENT_BLOCKED", False
    if c in ("AMBIGUOUS_TARGET",):
        return "ELEMENT_AMBIGUOUS", False
    if c in ("TIMEOUT",):
        return "TIMEOUT", False
    if c in ("CAPTCHA", "TWO_FACTOR", "LOGIN_REQUIRED", "CHALLENGE", "RISK_CONFIRM"):
        return "ANTIBOT_OR_BLOCKED", False
    if c in ("NAVIGATION_IN_PROGRESS",):
        return "NAVIGATION", False
    if c in ("TARGET_REQUIRED", "URL_REQUIRED", "INVALID_ACTION", "INVALID_URL", "URL_SCHEME_NOT_ALLOWED",
             "LOCAL_FILE_HOST_NOT_ALLOWED", "LOCAL_DIRECTORY_NOT_ALLOWED", "INVALID_PROFILE",
             "INVALID_PROFILE_NAME", "PROFILE_NOT_FOUND", "EPHEMERAL_PROFILE_EXISTS"):
        return "INVALID_ARGS", False
    if c in ("SESSION_DEAD", "NOT_OPEN", "SESSION_PENDING"):
        return "SESSION", False
    if any(k in msg for k in ("err_name_not_resolved", "name or service not known", "dns", "getaddrinfo")):
        return "DNS", True
    if any(k in msg for k in ("err_connection", "connection refused", "connection reset", "proxy", "tunnel connection")) and c != "TIMEOUT":
        return "NETWORK", True
    if c in ("TARGET_NOT_FOUND",):
        return "ELEMENT_NOT_FOUND", False
    return "ACTION_FAILED", False


def _safe_name(s: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]+", "_", str(s or "default"))[:60] or "default"


def _diag_dir(profile: str) -> Path:
    d = paths.DATA_DIR / "diagnostics" / _safe_name(profile)
    d.mkdir(parents=True, exist_ok=True)
    return d


async def _aw(coro, timeout=3.0):
    return await asyncio.wait_for(coro, timeout=timeout)


async def capture(session, action: str, payload: dict | None, error=None, code: str = "") -> dict:
    """采集一次动作失败的本地证据包（容错，任何子步骤失败都不影响主错误返回）。"""
    payload = payload if isinstance(payload, dict) else {}
    msg = f"{type(error).__name__}: {error}" if error is not None else ""
    fc, env_rel = classify_failure(code, msg)
    diag = {
        "class": fc,
        "env_related": bool(env_rel),
        "action": str(action or ""),
        "saved_at": time.strftime("%Y-%m-%d %H:%M:%S"),
    }
    target = payload.get("target") or payload.get("selector")
    if target:
        diag["target"] = str(target)[:200]
    page = getattr(session, "page", None)
    if page is None:
        return diag
    profile = str(getattr(session, "profile", "default") or "default")
    stamp = time.strftime("%Y%m%d-%H%M%S") + "-" + secrets.token_hex(2)
    base = f"{_safe_name(str(action or 'action'))}-{stamp}"
    shots = {}
    try:
        d = _diag_dir(profile)
    except Exception:
        d = None

    # 页面基本信息
    try:
        url = getattr(page, "url", None) or ""
        title = ""
        try:
            title = await _aw(session._safe_title(), 1.5)
        except Exception:
            try:
                title = str(await _aw(page.title(), 1.5) or "")
            except Exception:
                title = ""
        ready = ""
        try:
            ready = str(await _aw(page.evaluate("document.readyState"), 1.5) or "")
        except Exception:
            _log_ignore(__name__, "line 164")
        diag["page"] = {"url": str(url)[:300], "title": str(title)[:200], "ready_state": ready}
    except Exception:
        _log_ignore(__name__, "line 167")

    # 视口截图
    if d is not None:
        try:
            vp = d / f"{base}-viewport.png"
            await _aw(page.screenshot(path=str(vp), full_page=False, timeout=3000), 4.0)
            if vp.exists() and vp.stat().st_size > 0:
                shots["viewport"] = str(vp)
        except Exception:
            _log_ignore(__name__, "line 177")

    # 元素证据 + Top3 候选
    if target:
        try:
            loc = None
            try:
                loc = session._resolve(str(target))
            except Exception:
                loc = None
            if loc is not None:
                try:
                    count = int(await _aw(loc.count(), 2.0))
                except Exception:
                    count = 0
                if count > 0:
                    first = loc.first if hasattr(loc, "first") else loc
                    el = {}
                    try:
                        html = await _aw(first.evaluate("el => el.outerHTML"), 2.0)
                        if html:
                            el["outer_html"] = str(html)[:_DIAG_TEXT_LIMIT]
                    except Exception:
                        _log_ignore(__name__, "line 200")
                    try:
                        txt = await _aw(first.inner_text(timeout=1000), 1.5)
                        if txt is not None:
                            el["text"] = str(txt).strip()[:300]
                    except Exception:
                        _log_ignore(__name__, "line 206")
                    try:
                        box = await _aw(first.bounding_box(), 1.5)
                        if box:
                            el["box"] = {k: round(float(v), 1) for k, v in box.items() if v is not None}
                    except Exception:
                        _log_ignore(__name__, "line 212")
                    if d is not None:
                        try:
                            ep = d / f"{base}-element.png"
                            await _aw(first.screenshot(path=str(ep), timeout=3000), 4.0)
                            if ep.exists() and ep.stat().st_size > 0:
                                shots["element"] = str(ep)
                        except Exception:
                            _log_ignore(__name__, "line 220")
                    el["matches"] = count
                    diag["element"] = el
        except Exception:
            _log_ignore(__name__, "line 224")
        try:
            cands = await _aw(page.evaluate(_CANDIDATE_JS, str(target)), 2.5)
            if isinstance(cands, list):
                diag["candidates"] = [c for c in cands if isinstance(c, dict)][:_CANDIDATE_LIMIT]
        except Exception:
            _log_ignore(__name__, "line 230")

    if shots:
        diag["screenshots"] = shots
    diag["note"] = "证据仅保存在本机 data/diagnostics/，不自动上传；截图可能含页面内容，请自行保管。"
    return diag


def write_report(profile: str, diag: dict) -> str | None:
    """把诊断摘要另存为本地 JSON（便于 Agent 按路径引用；失败返回 None）。"""
    try:
        d = _diag_dir(profile)
        p = d / (time.strftime("%Y%m%d-%H%M%S") + "-" + secrets.token_hex(2) + ".json")
        p.write_text(json.dumps(diag, ensure_ascii=False, indent=2), encoding="utf-8")
        return str(p)
    except Exception:
        return None
