"""v1.7.0 presence/runtime state：

1. session_clock —— 每回合时给 AI 的「会话时钟」（turn / last_action_at / since_last_turn_ms / page_age_ms / idle_ms …）
2. changes + 自动刹车 —— 环境指纹（引擎/指纹开关/代理出口）变更即刻进入回执；critical 变更直接把会话置为 paused，
   下一条动作不执行、不发请求，返回 HALTED_ENV_CHANGED，直到 bk ack（或 close/open）。
3. staged → applied —— 可变注入（cookie / localStorage / init_script）先暂存、随下一动作原子应用，回执带 applied。
4. __bkClock —— 可选把同一份时钟冻结写进页面（window.__bkClock），给页面侧节奏线索。

所有值都是真实值；只做「陈述与拦截」，不伪造时间/IP。
"""
from __future__ import annotations
from .log_utils import ignore as _log_ignore

import hashlib
import os
import time
import uuid
from urllib.parse import urlsplit

from . import config, modes, privacy_vault

STAGED_TTL_S = 120
MAX_STAGED_OPS = 20

# 变更即刹车的环境键（会话中途变化 = 换了个人/换了出口）
CRITICAL_KINDS = {
    "identity.mode_changed",
    "identity.engine_changed",
    "identity.headless_changed",
    "identity.humanize_changed",
    "identity.locale_changed",
    "identity.timezone_changed",
    "proxy.changed",
    "proxy.node_changed",
    "proxy.fallback_activated",
}

HINTS = {
    "identity.mode_changed": "运行模式（eco/lite/heavy）中途切换了，启动参数/资源拦截/限额已不一致；已阻止后续动作，请 close 后重新 open。",
    "identity.engine_changed": "会话引擎被切换（profile 配置变了），指纹档已不一致；已阻止后续动作，请 close 后重新 open。",
    "identity.headless_changed": "profile 的 headless 开关变了，浏览器窗口形态与指纹不一致；已阻止后续动作。",
    "identity.humanize_changed": "profile 的交互节拍（humanize）开关变了；已阻止后续动作，确认后 ack。",
    "identity.locale_changed": "profile 的 locale 变了，页面语言/日期格式可能与已登录会话不一致；已阻止后续动作。",
    "identity.timezone_changed": "profile 的 timezone 变了；已阻止后续动作。",
    "proxy.changed": "会话代理节点变了（同账号出口改变，站点安全校验高风险）；已阻止后续动作，建议 close 后用同一 sticky 代理重开。",
    "proxy.node_changed": "会话代理出口 URL/节点哈希变了；已阻止后续动作以避免用错出口发请求。",
    "proxy.fallback_activated": "触发了 IP 回退/换出口；已阻止后续动作。",
}

# 动作后页面环境事实说明
_TARGET_STR_LIMIT = 60


def _ms(ts: float | None = None) -> int:
    return int((ts if ts is not None else time.time()) * 1000)


def mask_url(url: str | None) -> str | None:
    if not url:
        return None
    try:
        u = urlsplit(url)
        host = u.hostname or ""
        if ":" in host and not host.startswith("["):
            host = f"[{host}]"
        port = f":{u.port}" if u.port else ""
        user = "***@" if u.username else ""
        return f"{u.scheme}://{user}{host}{port}"
    except Exception:
        return "<masked>"


def mask_ip(ip: str | None) -> str | None:
    if not ip:
        return None
    parts = str(ip).split(".")
    if len(parts) == 4:
        return f"{parts[0]}.{parts[1]}.x.x"
    return str(ip)[:6] + "…" if len(str(ip)) > 7 else str(ip)


def build_env(session) -> dict:
    """当前会话环境指纹（内部原始值，输出前必须过 _display）。"""
    try:
        cfg = modes.effective_profile(session.profile)
    except Exception:
        try:
            cfg = config.get_profile(session.profile)
        except Exception:
            cfg = {}
    proxy = session.proxy if isinstance(session.proxy, dict) else {}
    p_url = proxy.get("url")
    return {
        "runtime_mode": getattr(session, "runtime_mode", None) or cfg.get("runtime_mode"),
        "engine": session.engine_kind,
        "profile_engine": cfg.get("engine"),
        "headless": bool(session.headless),
        "humanize": bool(cfg.get("humanize", True)),
        "locale": cfg.get("locale"),
        "timezone": cfg.get("timezone"),
        "proxy": proxy.get("id"),
        "proxy_url_hash": hashlib.sha1((p_url or "").encode("utf-8")).hexdigest()[:10] if p_url else None,
        "fallback_active": bool(getattr(session, "fallback_active", False)),
    }


def _display(key: str, val):
    if key == "proxy_url_hash":
        return (val[:6] + "…") if val else None
    return val


def _now_ms() -> int:
    return int(time.time() * 1000)


class RuntimeState:
    """挂在 Session 上的会话运行时状态。"""

    def __init__(self, session):
        now = time.time()
        self.opened_at = now
        self.turn = 0
        self.last_turn_at = None          # 上一个回合的时间（秒）
        self.last_action = None           # {"kind": ..., "target": ..., "at": ms}
        self.last_action_at = now
        self.nav_count = 0
        self.page_loaded_at = now
        self.domain = None
        # 环境基线
        self.env = None
        # 刹车
        self.paused = None                # {"reason","from","to","at","hint"}
        self.pending = []                 # 待随下一次回执交出的 changes
        self.sticky = []                  # critical 变更，一直挂到 ack
        # 暂存注入
        self.staged = None                # {"id","ops","created_at","expires_at","url"}

    # ---------- 时钟 ----------
    def tick(self, session, action: str | None = None):
        """每个用户回合开始调用：推进 turn 并给出 session_clock。"""
        now = time.time()
        since_last_turn = None if self.last_turn_at is None else int((now - self.last_turn_at) * 1000)
        self.last_turn_at = now
        self.turn += 1
        try:
            url = session.page.url if session.page is not None else None
        except Exception:
            url = None
        clk = {
            "turn": self.turn,
            "now": _ms(now),
            "since_last_turn_ms": since_last_turn,
            "page_age_ms": int((now - self.page_loaded_at) * 1000) if self.page_loaded_at else None,
            "idle_ms": int((now - self.last_action_at) * 1000),
            "nav_count": self.nav_count,
            "last_action": self.last_action,
            "url": url,
        }
        return clk

    def clock_view(self) -> dict:
        now = time.time()
        return {
            "turn": self.turn,
            "now": _ms(now),
            "last_action_at": _ms(self.last_action_at),
            "since_last_action_ms": int((now - self.last_action_at) * 1000),
            "page_age_ms": int((now - self.page_loaded_at) * 1000) if self.page_loaded_at else None,
            "nav_count": self.nav_count,
        }

    def note_action(self, action: str, target=None):
        now = time.time()
        rec = {"kind": action, "at": _ms(now)}
        if target is not None:
            rec["target"] = str(target)[:_TARGET_STR_LIMIT]
        self.last_action = rec
        self.last_action_at = now

    def note_nav(self, url: str | None, at: float | None = None):
        now = at or time.time()
        self.nav_count += 1
        self.page_loaded_at = now
        dom = None
        try:
            dom = urlsplit(url or "").hostname
        except Exception:
            _log_ignore(__name__, "line 188")
        if dom and self.domain and dom != self.domain:
            self.pending.append({
                "kind": "nav.domain_changed", "from": self.domain, "to": dom,
                "at": _ms(now), "severity": "info",
                "hint": f"页面从 {self.domain} 跳到了 {dom}：登录态/cookie 域可能不同，操作前先确认。",
            })
        if dom:
            self.domain = dom

    # ---------- 环境变更检测 / 刹车 ----------
    def check_env(self, session) -> list[dict]:
        new = build_env(session)
        if self.env is None:
            self.env = new
            return []
        old, changes = self.env, []
        key_map = [
            ("runtime_mode", "identity.mode_changed"),
            ("engine", "identity.engine_changed"),
            ("profile_engine", "identity.engine_changed"),
            ("headless", "identity.headless_changed"),
            ("humanize", "identity.humanize_changed"),
            ("locale", "identity.locale_changed"),
            ("timezone", "identity.timezone_changed"),
            ("proxy", "proxy.changed"),
            ("proxy_url_hash", "proxy.node_changed"),
            ("fallback_active", "proxy.fallback_activated"),
        ]
        seen = set()
        for key, kind in key_map:
            if new.get(key) != old.get(key):
                if kind == "identity.engine_changed":
                    # engine 和 profile_engine 任一变化只报一次，展示实际生效引擎
                    frm, to = old.get("engine"), new.get("engine")
                    if frm == to:
                        frm, to = old.get("profile_engine"), new.get("profile_engine")
                else:
                    frm, to = old.get(key), new.get(key)
                if kind in seen:
                    continue
                seen.add(kind)
                severity = "critical" if kind in CRITICAL_KINDS else "warn"
                changes.append({
                    "kind": kind,
                    "from": _display(key, frm),
                    "to": _display(key, to),
                    "at": _now_ms(),
                    "severity": severity,
                    "sticky": severity == "critical",
                    "hint": HINTS.get(kind, "会话环境发生变更，请确认后再继续。"),
                })
        self.env = new
        for c in changes:
            self.pending.append(c)
            if c.get("sticky"):
                self.sticky.append(c)
                if self.paused is None:
                    self.paused = {
                        "reason": c["kind"], "from": c["from"], "to": c["to"],
                        "at": c["at"], "hint": c["hint"],
                        "resume_with": "bk ack -p <profile>（确认继续）或 bk close 后重开",
                    }
        return changes

    def resume(self, session=None):
        self.paused = None
        self.sticky = []
        if session is not None:
            self.env = build_env(session)

    def drain(self) -> list[dict]:
        out, self.pending = self.pending, []
        return out

    # ---------- 暂存注入 ----------
    def stage(self, ops: list[dict], url: str | None = None) -> dict:
        ops = list(ops or [])[:MAX_STAGED_OPS]
        now = time.time()
        st = {
            "id": "st_" + uuid.uuid4().hex[:6],
            "ops": ops,
            "created_at": _ms(now),
            "expires_at": int(now + STAGED_TTL_S),
            "url": url,
        }
        self.staged = st
        return st

    @staticmethod
    def _op_view(op: dict) -> dict:
        out = dict(op)
        if out.get("op") in ("cookie", "storage"):
            raw = str(out.get("value", "") or "")
            if out.get("value_env") or raw.startswith("env:"):
                out["value"] = "<from env>"
            elif privacy_vault.has_token(raw):
                out["value"] = raw
            else:
                try:
                    shown = privacy_vault.tokenize_text(raw)
                except Exception:
                    shown = raw
                out["value"] = shown if shown != raw else "***"
        if out.get("op") == "init_script" and isinstance(out.get("script"), str):
            out["script"] = out["script"][:80] + ("…" if len(out["script"]) > 80 else "")
        return out

    def staged_view(self) -> dict | None:
        if not self.staged:
            return None
        st = self.staged
        left = max(0, int(st["expires_at"] - time.time()))
        return {
            "id": st["id"],
            "ops": [self._op_view(o) for o in st["ops"]],
            "count": len(st["ops"]),
            "expires_in_s": left,
            "hint": "下一次动作（click/fill/type/goto/…）会自动带上并应用；可 bk inject drop/clear 修改。",
        }


def _resolve_value(op: dict):
    """取值：value_env / value="env:NAME" 从环境变量取；字符串里的 <bk:...> 引用在注入瞬间由隐私库展开。"""
    if op.get("value_env"):
        name = str(op["value_env"])
    elif isinstance(op.get("value"), str) and op["value"].startswith("env:"):
        name = op["value"][4:]
    else:
        val = op.get("value")
        if isinstance(val, str) and privacy_vault.has_token(val):
            return privacy_vault.expand(val, strict=True, context={"sink": "inject"})
        return val
    val = os.environ.get(name)
    if val is None:
        raise KeyError(f"环境变量 {name} 未设置")
    if isinstance(val, str) and privacy_vault.has_token(val):
        return privacy_vault.expand(val, strict=True, context={"sink": "inject"})
    return val


async def apply_staged(session) -> dict | None:
    """把暂存的 ops 原子应用到当前页面；返回 applied 摘要（失败不阻断主流程）。"""
    st = getattr(session.rt, "staged", None)
    if not st:
        return None
    if time.time() > st.get("expires_at", 0):
        session.rt.staged = None
        return {"ok": False, "code": "STAGED_EXPIRED", "id": st.get("id"),
                "hint": "暂存注入已过期，本次未应用；需要时重新 bk inject stage。"}
    results, errors = [], []
    for i, op in enumerate(st.get("ops", [])):
        kind = op.get("op")
        try:
            if kind == "cookie":
                val = _resolve_value(op)
                url = op.get("url") or st.get("url") or session.page.url
                if op.get("domain"):
                    ck = {"name": op["name"], "value": str(val), "domain": op["domain"], "path": op.get("path") or "/"}
                else:
                    ck = {"name": op["name"], "value": str(val), "url": url}
                await session.ctx.add_cookies([ck])
                results.append({"i": i, "op": "cookie", "name": op["name"], "ok": True})
            elif kind == "storage":
                val = _resolve_value(op)
                ok = await session.page.evaluate(
                    "([k, v]) => { try { localStorage.setItem(k, String(v)); return true; } catch (e) { return false; } }",
                    [op["key"], val],
                )
                results.append({"i": i, "op": "storage", "key": op["key"], "ok": bool(ok)})
            elif kind == "init_script":
                script = op.get("script") or ""
                await session.ctx.add_init_script(script=script)
                try:
                    await session.page.evaluate("(s) => { (0, eval)(s); }", script)
                except Exception:
                    _log_ignore(__name__, "line 364")
                results.append({"i": i, "op": "init_script", "ok": True})
            else:
                errors.append({"i": i, "error": f"未知 op: {kind}"})
        except Exception as e:  # noqa: BLE001
            errors.append({"i": i, "op": kind, "error": f"{type(e).__name__}: {e}"[:160]})
    session.rt.staged = None
    out = {"id": st.get("id"), "ok": not errors, "applied": results}
    if errors:
        out["errors"] = errors
    return out


CLOCK_DEFINE_JS = """
(d) => {
  try {
    const frozen = Object.freeze(d);
    Object.defineProperty(window, '__bkClock', { value: frozen, writable: true, configurable: true, enumerable: false });
    return true;
  } catch (e) { return false; }
}
"""


async def inject_clock(session) -> bool:
    """把会话时钟冻结写进页面 window.__bkClock（profile.clock_inject 控制）。"""
    try:
        cfg = config.get_profile(session.profile)
        if not cfg.get("clock_inject", True):
            return False
        if session.page is None or session.page.is_closed():
            return False
        await session.page.evaluate(CLOCK_DEFINE_JS, session.rt.clock_view())
        return True
    except Exception:
        return False
