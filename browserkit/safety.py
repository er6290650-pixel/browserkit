"""v1.16 不可逆动作确认刹车（local confirmation brake）。

定位：本地协议护栏（local protocol guardrail），不是沙箱、不是反渗透、不阻止用户自己操作。
- 调用方可显式传 `risk="irreversible"`（或 `irreversible=true`）；
- 对 click/hold/drag/press/eval 等动作，结合目标可见文本/aria-label/title/值做保守关键词启发式；
- 命中后第一次调用返回 `CONFIRMATION_REQUIRED`（不执行动作），创建一次性 `confirm_id`；
- 需要独立调用 `bk confirm <confirm_id> --yes`（MCP: browser_confirm）换取一次性 `confirm_token`；
- 原动作带 `confirm_token` 重试，校验 (profile, action, payload_digest) 并消费后执行；
- token 绑定参数摘要，不能挪用到其他动作/参数；过期/错误/重放均拒绝；
- 不因信任模式自动绕过（信任模式只影响隐私隐藏，不影响动作刹车）。
"""
from __future__ import annotations
from .log_utils import ignore as _log_ignore

import hashlib
import json
import os
import re
import secrets
import threading
import time
from pathlib import Path

from . import paths

_LOCK = threading.RLock()
_DEFAULT_TTL = 120
_ALPHABET_RE = None
_RISK_ACTIONS = {"click", "hold", "drag", "drag_to", "press", "select", "upload", "eval"}

_ZH_KEYWORDS = (
    "提交", "支付", "付款", "购买", "下单", "确认", "确定", "删除", "移除", "发送", "转账",
    "发布", "注销", "销毁", "清空", "授权", "同意", "立即购买", "立即支付", "提交订单",
)
_EN_KEYWORDS = (
    "submit", "pay", "payment", "pay now", "checkout", "purchase", "buy", "buy now", "place order",
    "delete", "remove", "send", "transfer", "publish", "confirm", "authorize", "deactivate",
    "terminate", "unsubscribe", "place_order",
)
_ZH_RE = re.compile("|".join(re.escape(k) for k in _ZH_KEYWORDS), re.I)
_EN_RE = re.compile(r"(?<![a-z])(" + "|".join(re.escape(k).replace(r"\ ", r"\s+") for k in _EN_KEYWORDS) + r")(?![a-z])", re.I)
_EVAL_RE = re.compile(r"\.submit\s*\(|requestSubmit\s*\(|placeOrder|checkout|deleteAccount|confirmPayment", re.I)

SHORT_DESCRIPTION_ZH = "不可逆动作需先确认：首次返回 CONFIRMATION_REQUIRED，bk confirm <id> --yes 后用 confirm_token 重试。"
SHORT_DESCRIPTION_EN = ("Irreversible actions require confirmation: first call returns CONFIRMATION_REQUIRED; "
                        "run `bk confirm <id> --yes`, then retry with confirm_token.")


def _ttl() -> int:
    try:
        v = int(str(os.environ.get("BK_CONFIRM_TTL", "")).strip())
        return max(1, v)
    except Exception:
        return _DEFAULT_TTL


def store_path() -> Path:
    custom = os.environ.get("BK_CONFIRM_FILE")
    return Path(custom) if custom else (paths.DATA_DIR / "confirmations.json")


def _load() -> dict:
    p = store_path()
    if not p.exists():
        return {"pending": {}, "tokens": {}}
    try:
        doc = json.loads(p.read_text(encoding="utf-8"))
        if not isinstance(doc, dict):
            raise ValueError("bad store")
        doc.setdefault("pending", {})
        doc.setdefault("tokens", {})
        if not isinstance(doc["pending"], dict) or not isinstance(doc["tokens"], dict):
            raise ValueError("bad store")
        return doc
    except Exception:
        return {"pending": {}, "tokens": {}}


def _save(doc: dict) -> None:
    p = store_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(p.name + f".tmp.{os.getpid()}.{threading.get_ident()}")
    tmp.write_text(json.dumps(doc, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, p)


def _cleanup(doc: dict, now: float | None = None) -> None:
    now = time.time() if now is None else now
    for key in ("pending", "tokens"):
        bucket = doc.get(key) or {}
        for k in [k for k, v in bucket.items() if float(v.get("expires_at", 0)) <= now]:
            bucket.pop(k, None)


def _digest(profile: str, action: str, payload: dict) -> str:
    clean = {k: v for k, v in (payload or {}).items()
             if k not in ("profile", "action", "confirm_token", "risk", "irreversible")}
    blob = json.dumps({"profile": profile or "default", "action": action, "params": clean},
                      sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()[:32]


def _scan(text: str):
    """返回 (matched_keyword, matched_text_snippet) 或 (None, None)。"""
    if not text:
        return None, None
    s = str(text)
    m = _ZH_RE.search(s)
    if m:
        return m.group(0), s[:120]
    m = _EN_RE.search(s)
    if m:
        return m.group(0).lower(), s[:120]
    return None, None


def classify(action: str, payload: dict | None = None, context_text: str = "") -> dict:
    """纯函数：判断动作是否不可逆（显式 risk 优先，其次保守关键词启发式）。"""
    payload = payload or {}
    act = str(action or "").lower()
    risk_in = str(payload.get("risk") or "").strip().lower()
    explicit = risk_in in ("irreversible", "high", "critical") or payload.get("irreversible") is True
    if explicit:
        return {"irreversible": True, "risk": "irreversible", "action": act,
                "source": "explicit", "matched": None, "reasons": ["explicit risk=irreversible"]}
    if act not in _RISK_ACTIONS:
        return {"irreversible": False, "risk": "normal", "action": act, "source": "none",
                "matched": None, "reasons": []}
    if act == "press":
        key = str(payload.get("key") or "").strip().lower()
        if key not in ("enter", "numpadenter", "return"):
            return {"irreversible": False, "risk": "normal", "action": act, "source": "none",
                    "matched": None, "reasons": []}
    if act in ("select", "upload"):
        return {"irreversible": False, "risk": "normal", "action": act, "source": "none",
                "matched": None, "reasons": []}
    target = " ".join(str(x) for x in (payload.get("target"), payload.get("selector"), payload.get("to_target"), payload.get("to")) if x)
    if act == "eval":
        code = str(payload.get("script") or payload.get("code") or payload.get("js") or "")
        m = _EVAL_RE.search(code)
        if m:
            return {"irreversible": True, "risk": "irreversible", "action": act, "source": "heuristic",
                    "matched": m.group(0), "reasons": [f"eval 脚本包含高风险调用: {m.group(0)}"]}
        return {"irreversible": False, "risk": "normal", "action": act, "source": "none",
                "matched": None, "reasons": []}
    combined = " ".join(x for x in (target, context_text or "") if x)
    kw, snippet = _scan(combined)
    if kw:
        return {"irreversible": True, "risk": "irreversible", "action": act, "source": "heuristic",
                "matched": kw, "snippet": snippet,
                "reasons": [f"目标/页面文案包含高风险关键词: {kw}"]}
    return {"irreversible": False, "risk": "normal", "action": act, "source": "none",
            "matched": None, "reasons": []}


async def _safe_dom_context(session, action: str, payload: dict) -> str:
    """尽力读取目标元素的可读文本/aria-label/title/value；失败静默降级为空串（不阻塞动作）。"""
    parts = []
    try:
        page = getattr(session, "page", None)
        if page is None:
            return ""
        if action == "press":
            info = await page.evaluate("""() => {
              const el = document.activeElement;
              if (!el || el.tagName === 'BODY' || el.tagName === 'HTML') return null;
              return {tag: (el.tagName||''), text: (el.innerText||'').slice(0,160),
                      aria: el.getAttribute('aria-label')||'', title: el.getAttribute('title')||'',
                      value: (el.value||'').slice(0,120), type: el.getAttribute('type')||''};
            }""")
            if isinstance(info, dict):
                parts.extend([info.get("text") or "", info.get("aria") or "", info.get("title") or "",
                              info.get("value") or "", info.get("type") or ""])
            return " ".join(parts)
        target = payload.get("target") or payload.get("selector") or payload.get("to_target") or payload.get("to")
        if not target:
            return ""
        loc = session._resolve(target)
        for call in (
            lambda: loc.inner_text(timeout=600),
            lambda: loc.get_attribute("aria-label", timeout=600),
            lambda: loc.get_attribute("title", timeout=600),
            lambda: loc.get_attribute("value", timeout=600),
            lambda: loc.get_attribute("type", timeout=600),
            lambda: loc.get_attribute("name", timeout=600),
        ):
            try:
                v = await call()
                if v:
                    parts.append(str(v)[:160])
            except Exception:
                _log_ignore(__name__, "line 191")
    except Exception:
        return ""
    return " ".join(parts)[:400]


async def inspect_action(session, action: str, payload: dict) -> dict:
    """结合页面可见文案做风险判定（失败安全：无法读取 DOM 时只按显式 risk 判定）。"""
    payload = payload or {}
    try:
        dom = await _safe_dom_context(session, str(action or "").lower(), payload)
    except Exception:
        dom = ""
    return classify(action, payload, dom)


def request_confirmation(profile: str, action: str, payload: dict, risk: dict) -> dict:
    with _LOCK:
        doc = _load()
        now = time.time()
        _cleanup(doc, now)
        ttl = _ttl()
        dig = _digest(profile, action, payload)
        # 同一 (profile, action, params) 未过期时复用 confirm_id，重复调用不会刷屏
        cid = None
        for k, v in doc["pending"].items():
            if (v.get("profile") == profile and v.get("action") == action and v.get("digest") == dig
                    and float(v.get("expires_at", 0)) > now):
                cid = k
                break
        if cid is None:
            cid = "cf-" + secrets.token_hex(4)
            while cid in doc["pending"] or cid in doc["tokens"]:
                cid = "cf-" + secrets.token_hex(4)
            doc["pending"][cid] = {
                "profile": profile or "default", "action": action, "digest": dig,
                "risk": risk or {}, "created_at": now, "expires_at": now + ttl,
            }
            _save(doc)
        else:
            ttl = max(1, int(round(float(doc["pending"][cid]["expires_at"]) - now)))
        return {
            "ok": True, "confirm_id": cid, "profile": profile or "default", "action": action,
            "expires_in": ttl, "risk": risk or {},
        }


def approve_confirmation(confirm_id: str, yes: bool = False) -> dict:
    cid = str(confirm_id or "").strip()
    if not yes:
        return {"ok": False, "code": "CONFIRM_YES_REQUIRED",
                "error": "确认不可逆动作必须显式传 --yes（MCP: yes=true）",
                "hint": "bk confirm <confirm_id> --yes"}
    if not cid:
        return {"ok": False, "code": "MISSING_CONFIRM_ID", "error": "缺少 confirm_id"}
    with _LOCK:
        doc = _load()
        now = time.time()
        _cleanup(doc, now)
        pending = doc["pending"].get(cid)
        if not pending:
            return {"ok": False, "code": "CONFIRM_NOT_FOUND",
                    "error": "confirm_id 不存在、已使用或已过期",
                    "hint": "重新发起原动作获取新的 CONFIRMATION_REQUIRED 回执"}
        ttl = _ttl()
        token = "ct-" + secrets.token_urlsafe(24)
        doc["tokens"][token] = {
            "confirm_id": cid, "profile": pending.get("profile"), "action": pending.get("action"),
            "digest": pending.get("digest"), "created_at": now, "expires_at": now + ttl,
        }
        doc["pending"].pop(cid, None)
        _save(doc)
        return {
            "ok": True, "confirm_id": cid, "confirm_token": token, "expires_in": ttl,
            "profile": pending.get("profile"), "action": pending.get("action"),
            "hint": ("把 confirm_token 带入原动作重试（一次性、绑定 profile/action/参数摘要，"
                     "过期或换参数需重新确认）。"),
        }


def verify_confirmation(profile: str, action: str, payload: dict, token: str) -> dict:
    tok = str(token or "").strip()
    if not tok:
        return {"ok": False, "code": "CONFIRMATION_REQUIRED", "error": "缺少 confirm_token"}
    with _LOCK:
        doc = _load()
        now = time.time()
        _cleanup(doc, now)
        rec = doc["tokens"].get(tok)
        if not rec:
            return {"ok": False, "code": "CONFIRM_INVALID",
                    "error": "confirm_token 无效、已使用或已过期；请重新发起原动作获取新的确认。"}
        dig = _digest(profile, action, payload)
        if (rec.get("profile") != (profile or "default") or rec.get("action") != action
                or rec.get("digest") != dig):
            return {"ok": False, "code": "CONFIRM_INVALID",
                    "error": "confirm_token 与当前 profile/动作/参数不匹配；换参数或换动作需重新确认。"}
        doc["tokens"].pop(tok, None)
        _save(doc)
        return {"ok": True, "confirm_id": rec.get("confirm_id")}


def list_pending() -> dict:
    with _LOCK:
        doc = _load()
        now = time.time()
        _cleanup(doc, now)
        _save(doc)
        pending = []
        for cid, v in doc["pending"].items():
            pending.append({
                "confirm_id": cid, "profile": v.get("profile"), "action": v.get("action"),
                "expires_in": max(0, int(round(float(v.get("expires_at", now)) - now))),
                "risk": v.get("risk"),
            })
        return {"ok": True, "pending": pending, "count": len(pending), "store": str(store_path())}


def clear() -> dict:
    with _LOCK:
        doc = _load()
        n = len(doc.get("pending") or {}) + len(doc.get("tokens") or {})
        _save({"pending": {}, "tokens": {}})
        return {"ok": True, "cleared": n}
