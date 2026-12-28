"""v1.10 信任模式 / 隐私过滤。

默认「不信任」（trusted=False）：所有隐私类别全部隐藏，任何回执/自动注入都不把密钥、Cookie、
输入值、个人身份信息等明文交给 Agent。

只有显式开启信任模式（`bk trust on`）才放开；开启时可用 `--hide secrets,cookies,personal...`
勾选「仍然隐藏」的类别，方便调试时只放开需要的部分。

配置存 `config/runtime.json`：
  {"trust": {"enabled": false, "hide": ["secrets", ...]}}
优先级：环境变量 BK_TRUST / BK_TRUST_HIDE > config/runtime.json > 默认不信任。

注意：这是 Agent 回执层的隐私护栏（guardrail），不是操作系统级沙箱；截图、页面真实操作、
下载文件内容、浏览器进程本身不在文本过滤范围内。日志 journal 仍保持永久脱敏。
"""
from __future__ import annotations
from .log_utils import ignore as _log_ignore

import os
import re
import time
from copy import deepcopy
from urllib.parse import parse_qsl, quote_plus, urlencode, urlsplit, urlunsplit

from . import config, journal, privacy_vault

CATEGORIES = {
    "secrets": {
        "label": "密钥 / 令牌",
        "desc": "API Key、Token、Authorization/Cookie 头、私钥、代理凭据、密钥类 query 参数",
    },
    "cookies": {
        "label": "Cookie / 登录态",
        "desc": "Cookie 值、localStorage/sessionStorage、storage_state 导出文件",
    },
    "credentials": {
        "label": "账号密码 / 验证码",
        "desc": "密码框、PIN、OTP、CVV、安全码等凭据字段",
    },
    "personal": {
        "label": "个人身份信息",
        "desc": "邮箱、手机号、身份证号，以及姓名/地址/证件类字段",
    },
    "payment": {
        "label": "支付 / 银行卡",
        "desc": "银行卡号、有效期、CVV、银行账户、支付表单字段",
    },
    "form": {
        "label": "表单输入内容",
        "desc": "快照/读回中的输入框、文本域、下拉框当前值（非密码）",
    },
    "url": {
        "label": "URL 参数",
        "desc": "URL 的全部查询参数值、userinfo、fragment（防止搜索词/签名/会话参数泄露）",
    },
}
CATEGORY_ORDER = tuple(CATEGORIES.keys())
DEFAULT_HIDE = list(CATEGORY_ORDER)

_TRUTHY = ("1", "true", "yes", "on", "y")
_SECRET_KEYS_EXTRA = {
    "passcode", "pin", "cvv", "cvc", "cvv2", "security_code", "securitycode",
    "verification_code", "verify_code", "sms_code", "auth_code", "totp", "otp",
    "private_key", "privatekey", "client_secret", "refresh_token", "access_token",
    "id_token", "session_token", "csrf", "csrf_token", "xsrf_token",
}
_CRED_KEYS = {
    "password", "passwd", "pwd", "pass", "passcode", "pin", "otp", "totp",
    "cvv", "cvc", "cvv2", "security_code", "securitycode", "verification_code",
    "verify_code", "sms_code", "auth_code",
}
_PAYMENT_KEYS = {
    "card_number", "cardnumber", "card_no", "cardno", "card_num", "credit_card",
    "creditcard", "cvv", "cvc", "cvv2", "expiry", "expiry_date", "exp_month",
    "exp_year", "iban", "bank_account", "account_number", "payment_method",
}
_PERSONAL_KEYS = {
    "email", "e-mail", "mail", "phone", "mobile", "telephone", "tel", "cellphone",
    "address", "home_address", "realname", "real_name", "full_name", "fullname",
    "first_name", "last_name", "idcard", "id_card", "id_number", "idnumber",
    "passport", "passport_no", "birthday", "birth_date", "birthdate", "zipcode",
    "postal_code", "postcode", "ssn", "wechat", "wechat_id",
}
_COOKIE_CONTAINER_KEYS = {
    "cookie", "cookies", "set-cookie", "set_cookie", "storage", "localstorage",
    "sessionstorage", "storage_state", "origins", "local_storage", "session_storage",
}
_URL_KEYS = {
    "url", "href", "src", "page_url", "pageurl", "origin", "link", "proxy",
    "proxy_url", "base_url", "request_url", "current_url", "referer", "referrer",
}
_COOKIE_NAME_HINT = ("name", "domain", "path", "httponly", "samesite", "expires", "secure")

_EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
_PHONE_CN_RE = re.compile(r"(?<!\d)(?:\+?86[- ]?)?1[3-9]\d{9}(?!\d)")
_IDCARD_RE = re.compile(r"(?<![0-9A-Za-z])\d{17}[\dXx](?![0-9A-Za-z])")
_CARD_RE = re.compile(r"(?<!\d)(?:\d[ -]?){13,19}(?!\d)")
_URL_RE = re.compile(r"https?://[^\s\"'<>]+")
_COOKIE_HEADER_RE = re.compile(r"(?i)\b(cookie|set-cookie)\s*:\s*[^\r\n]+")
_COOKIE_PAIR_RE = re.compile(r"(?<![\w.-])([A-Za-z0-9_.\-]{1,128})=([^;\s\r\n]+)")
_REL_QUERY_RE = re.compile(r"^([^?\s]+)\?([^#\s]+)(?:#.*)?$")

_SECRET_VALUE_PATTERNS = [
    (re.compile(r"(?i)\b(bearer)\s+[A-Za-z0-9._~+/=-]{8,}"), r"\1 ***"),
    (re.compile(r"\bsk-[A-Za-z0-9_-]{12,}\b"), "***"),
    (re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}\b"), "***"),
    (re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}\b"), "***"),
    (re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}\b"), "***"),
    (re.compile(r"\bAKIA[0-9A-Z]{16}\b"), "***"),
    (re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\b"), "***"),
    (re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----", re.S), "***"),
    (re.compile(r"(?i)\b(authorization|proxy-authorization|x-api-key|api[_-]?key|access[_-]?token|"
                r"refresh[_-]?token|client[_-]?secret|password|passwd|pwd|secret)\b(\s*[:=]\s*)([^\s,;\"']+)"),
     r"\1\2***"),
]


def _truthy(v) -> bool:
    return str(v).strip().lower() in _TRUTHY


def parse_hide(value):
    """把 'personal,payment' / ['personal'] 解析成按固定顺序排列的类别列表；未知类别报错。"""
    if value is None:
        return []
    if isinstance(value, str):
        items = [x.strip() for x in value.replace("，", ",").split(",") if x.strip()]
    else:
        items = [str(x).strip() for x in value if str(x).strip()]
    unknown = [x for x in items if x not in CATEGORIES]
    if unknown:
        raise ValueError(f"未知隐藏类别: {', '.join(unknown)}；可选: {', '.join(CATEGORY_ORDER)}")
    picked = set(items)
    return [c for c in CATEGORY_ORDER if c in picked]


def load_policy() -> dict:
    rt = config.load_runtime()
    t = rt.get("trust") if isinstance(rt.get("trust"), dict) else {}
    enabled = bool(t.get("enabled", False))
    hide = parse_hide(t.get("hide")) if enabled and t.get("hide") is not None else ([] if enabled else list(DEFAULT_HIDE))
    source = "config/runtime.json" if t else "default"
    env_trust = os.environ.get("BK_TRUST")
    if env_trust is not None and str(env_trust).strip() != "":
        enabled = _truthy(env_trust)
        hide = [] if enabled else list(DEFAULT_HIDE)
        source = "env:BK_TRUST"
    env_hide = os.environ.get("BK_TRUST_HIDE")
    if env_hide is not None and str(env_hide).strip() != "":
        hide = parse_hide(env_hide)
        source = (source + "+env:BK_TRUST_HIDE") if source != "default" else "env:BK_TRUST_HIDE"
    if not enabled:
        hide = list(DEFAULT_HIDE)
    return {
        "enabled": bool(enabled),
        "trusted": bool(enabled),
        "hide": [c for c in CATEGORY_ORDER if c in set(hide)],
        "source": source,
    }


def compact(policy: dict | None = None) -> dict:
    p = policy or load_policy()
    return {"enabled": p["enabled"], "hide": p["hide"], "source": p["source"]}


def describe(policy: dict | None = None) -> dict:
    p = policy or load_policy()
    hidden = set(p["hide"])
    return {
        "ok": True,
        "enabled": p["enabled"],
        "trusted": p["enabled"],
        "source": p["source"],
        "hide": p["hide"],
        "visible": [c for c in CATEGORY_ORDER if c not in hidden],
        "categories": [
            {"id": c, "label": CATEGORIES[c]["label"], "description": CATEGORIES[c]["desc"],
             "hidden": c in hidden, "visible": c not in hidden}
            for c in CATEGORY_ORDER
        ],
        "note": ("默认不信任：全部隐私类别隐藏；已入库隐私（bk privacy add）以 <bk:类型:格式头:h=...> "
                 "加盐哈希引用显示，真值只在 fill/type/fetch/inject 运行时由隐私库注入。显式 `bk trust on` 后才放开；"
                 "开启时可用 `--hide a,b` 勾选仍要隐藏的类别。信任模式是 Agent 回执层护栏（不是系统沙箱），"
                 "截图/下载文件内容/页面真实操作不在文本过滤范围；日志 journal 始终脱敏。"),
        "vault": privacy_vault.status(),
        "antileak": privacy_vault.antileak_snapshot(),
        "usage": {
            "show": "bk trust show",
            "on_all": "bk trust on",
            "on_with_hide": "bk trust on --hide personal,payment",
            "off": "bk trust off",
            "set_hide": "bk trust set --hide secrets,cookies",
            "env": "BK_TRUST=1/0, BK_TRUST_HIDE=personal,payment",
            "privacy_add": "bk privacy add --type api_key --value-env OPENAI_KEY --label openai",
            "privacy_list": "bk privacy list",
        },
    }


def set_trust(enabled=None, hide=None) -> dict:
    """写 config/runtime.json；enabled=None 表示保持当前开关状态（仅改 hide）。"""
    rt = config.load_runtime()
    cur = rt.get("trust") if isinstance(rt.get("trust"), dict) else {}
    new_enabled = bool(cur.get("enabled", False)) if enabled is None else bool(enabled)
    if hide is not None:
        new_hide = parse_hide(hide)
    elif "hide" in cur:
        new_hide = parse_hide(cur.get("hide"))
    else:
        new_hide = [] if new_enabled else list(DEFAULT_HIDE)
    if not new_enabled:
        # 关掉信任时，存储里仍记录 hide 列表（供 show 展示自定义勾选）；实际生效仍是全部隐藏
        pass
    rt["trust"] = {
        "enabled": new_enabled,
        "hide": new_hide,
        "updated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
    }
    config.save_runtime(rt)
    active = load_policy()
    env_override = bool(os.environ.get("BK_TRUST") not in (None, "") or os.environ.get("BK_TRUST_HIDE") not in (None, ""))
    out = describe(active)
    out.update({
        "saved": {"enabled": new_enabled, "hide": new_hide},
        "env_override": env_override,
        "note": ("已写入 config/runtime.json，立即对后续回执/注入生效（无需重开浏览器）。"
                 + ("当前有 BK_TRUST / BK_TRUST_HIDE 环境变量覆盖，实际生效见 hide/visible。" if env_override else "")),
    })
    return out


def _mask_value_for_hide(value, hide, default="***"):
    """已知隐私值 → 隐私库 token；已是 token 则保留；否则用默认掩码（***）。"""
    if isinstance(value, str) and value:
        if privacy_vault.is_token(value):
            return value
        try:
            toks = privacy_vault.tokenize_text(value, hide=hide)
            if toks != value:
                return toks
        except Exception:
            _log_ignore(__name__, "line 243")
    return default


def _urlencode_pairs(pairs) -> str:
    """urlencode 但把隐私库 token 原样保留，方便 LLM 看到 <bk:...> 而不是 %3Cbk%3A...。"""
    q = urlencode(pairs)
    for _, v in pairs:
        if isinstance(v, str) and privacy_vault.has_token(v):
            q = q.replace(quote_plus(v), v)
    return q


# ---------- URL / 文本脱敏 ----------
def _mask_query(url: str, hide: set[str]) -> str:
    if not url or not isinstance(url, str):
        return url
    if not ("secrets" in hide or "url" in hide):
        return url
    try:
        if "://" not in url:
            m = _REL_QUERY_RE.match(url)
            if not m:
                return url
            prefix, query = m.group(1), m.group(2)
            pairs = parse_qsl(query, keep_blank_values=True)
            if not pairs:
                return url
            if "url" in hide:
                pairs = [(k, _mask_value_for_hide(v, hide)) for k, v in pairs]
            else:
                pairs = [(k, _mask_value_for_hide(v, hide) if journal._is_secret_key(k) else v) for k, v in pairs]
            return prefix + "?" + _urlencode_pairs(pairs)
        u = urlsplit(url)
        netloc = u.netloc
        if ("url" in hide or "secrets" in hide) and "@" in netloc:
            userinfo, host = netloc.rsplit("@", 1)
            netloc = _mask_value_for_hide(userinfo, hide) + "@" + host
        query = u.query
        if query:
            pairs = parse_qsl(query, keep_blank_values=True)
            if "url" in hide:
                pairs = [(k, _mask_value_for_hide(v, hide)) for k, v in pairs]
            elif "secrets" in hide:
                pairs = [(k, _mask_value_for_hide(v, hide) if journal._is_secret_key(k) else v) for k, v in pairs]
            query = _urlencode_pairs(pairs)
        return urlunsplit((u.scheme, netloc, u.path, query, "" if "url" in hide else u.fragment))
    except Exception:
        return url


def mask_url(url, hide=None):
    h = set(hide if hide is not None else load_policy()["hide"])
    return _mask_query(url, h) if isinstance(url, str) else url


def _luhn_ok(digits: str) -> bool:
    try:
        total, alt = 0, False
        for ch in reversed(digits):
            d = ord(ch) - 48
            if alt:
                d *= 2
                if d > 9:
                    d -= 9
            total += d
            alt = not alt
        return total % 10 == 0
    except Exception:
        return False


def _mask_cards(text: str) -> str:
    def repl(m):
        raw = m.group(0)
        digits = re.sub(r"\D", "", raw)
        if 13 <= len(digits) <= 19 and _luhn_ok(digits):
            return "***"
        return raw
    return _CARD_RE.sub(repl, text)


def _sanitize_segment(s: str, h: set[str]) -> str:
    """对 token 之外的普通文本段做模式级脱敏。"""
    if not s:
        return s
    if ("url" in h or "secrets" in h) and "://" in s:
        s = _URL_RE.sub(lambda m: _mask_query(m.group(0), h), s)
    if "url" in h:
        # 相对 URL 查询参数也隐藏（形如 /search?q=xxx）
        s = re.sub(r"(?<![A-Za-z0-9])(/[^\s\"'<>?]*\?[^\s\"'<>]+)",
                   lambda m: _mask_query(m.group(1), h), s)
    if "secrets" in h:
        for rx, rep in _SECRET_VALUE_PATTERNS:
            s = rx.sub(rep, s)
    if "cookies" in h:
        s = _COOKIE_HEADER_RE.sub(lambda m: f"{m.group(1)}: ***", s)
    if "personal" in h:
        s = _EMAIL_RE.sub("***", s)
        s = _PHONE_CN_RE.sub("***", s)
        s = _IDCARD_RE.sub("***", s)
    if "payment" in h:
        s = _mask_cards(s)
    return s


def _is_cookie_pair_key(key: str, cookie_names: set[str]) -> bool:
    k = str(key or "")
    kl = k.lower()
    if kl in cookie_names:
        return True
    if journal._is_secret_key(k):
        return True
    return any(hint in kl for hint in ("cookie", "session", "sid", "token", "auth", "login"))


def _sanitize_eval_string(value: str, hide: set[str], ctx: dict | None = None) -> str:
    """v1.25：按 eval 结果内容脱敏，而不是匹配 JS 源码关键字。

    - 结果正好等于当前页面 cookie/localStorage/sessionStorage 真值 → 整体 ***；
    - 结果含较长真值（>=4 字符）或 Cookie 名/值对 → 只替换值，保留结构；
    - 数字/长度/切片等普通结果不会被整段误伤（如 localStorage.length -> 0）。
    """
    if not isinstance(value, str) or not value:
        return value
    hide_names = set(hide)
    cookie_names = {str(x).lower() for x in ((ctx or {}).get("cookie_names") or []) if str(x)}
    secret_values = sorted({str(x) for x in ((ctx or {}).get("secret_values") or [])
                            if isinstance(x, (str, int, float)) and str(x)},
                           key=len, reverse=True)
    if value in secret_values:
        return "***"
    out = value
    for sv in secret_values:
        if len(sv) >= 4 and sv in out:
            out = out.replace(sv, "***")
    if "cookies" in hide_names or "secrets" in hide_names:
        def repl(m):
            k, v = m.group(1), m.group(2)
            if v == "***":
                return m.group(0)
            if _is_cookie_pair_key(k, cookie_names):
                return f"{k}=***"
            return m.group(0)
        out = _COOKIE_PAIR_RE.sub(repl, out)
    return sanitize_text(out, hide_names)


def _sanitize_eval_value(obj, hide: set[str], ctx: dict | None = None, _depth=0):
    if _depth > 12:
        return obj
    if isinstance(obj, str):
        return _sanitize_eval_string(obj, hide, ctx)
    if isinstance(obj, (list, tuple)):
        return [_sanitize_eval_value(x, hide, ctx, _depth + 1) for x in obj]
    if isinstance(obj, dict):
        return {k: _sanitize_eval_value(v, hide, ctx, _depth + 1) for k, v in obj.items()}
    return obj


def sanitize_text(value: str, hide) -> str:
    """对字符串做模式级脱敏；已入库隐私优先替换成 <bk:...> token，且 token 不再被正则破坏。"""
    if not isinstance(value, str) or not value:
        return value
    h = set(hide)
    s = value
    try:
        s = privacy_vault.tokenize_text(s, hide=h)
    except Exception:
        _log_ignore(__name__, "line 412")
    return privacy_vault.map_outside_tokens(s, lambda seg: _sanitize_segment(seg, h))


def _is_form_item(obj: dict) -> bool:
    if not isinstance(obj, dict):
        return False
    return ("ref" in obj and ("role" in obj or "type" in obj)) or ("type" in obj and "name" in obj and "value" in obj)


def _mask_cookie_container(v, hide: set[str]):
    """Cookie/Storage 容器只隐藏值，保留 name/domain/path 等结构。返回 (new, changed)。"""
    if isinstance(v, list):
        out, changed = [], False
        for it in v:
            if isinstance(it, dict) and "name" in it and "value" in it:
                n = dict(it)
                n["value"] = _mask_value_for_hide(it.get("value"), hide)
                out.append(n)
                changed = True
            else:
                nv, ch = _mask_cookie_container(it, hide) if isinstance(it, (dict, list)) else (it, False)
                out.append(nv)
                changed = changed or ch
        return out, changed
    if isinstance(v, dict):
        # 单个 cookie 对象
        if "name" in v and "value" in v and any(k.lower() in _COOKIE_NAME_HINT for k in v) or ("value" in v and len(v) <= 8):
            n = dict(v)
            n["value"] = _mask_value_for_hide(v.get("value"), hide)
            return n, True
        out, changed = {}, False
        for k, val in v.items():
            if isinstance(val, str) and val:
                out[k] = _mask_value_for_hide(val, hide)
                changed = True
            elif isinstance(val, (dict, list)):
                nv, ch = _mask_cookie_container(val, hide)
                out[k] = nv
                changed = changed or ch
            else:
                out[k] = val
        return out, changed
    if isinstance(v, str) and v:
        return _mask_value_for_hide(v, hide), True
    return v, False


def _redact_obj(obj, hide: set[str], action=None, params=None, _depth=0, _changed=None):
    if _changed is None:
        _changed = [False]
    if _depth > 16:
        return "<max_depth>"
    if obj is None or isinstance(obj, (bool, int, float)):
        return obj
    if isinstance(obj, str):
        new = sanitize_text(obj, hide)
        if new != obj:
            _changed[0] = True
        return new
    if isinstance(obj, (list, tuple)):
        return [_redact_obj(x, hide, action, params, _depth + 1, _changed) for x in obj]
    if not isinstance(obj, dict):
        return obj

    # 单个 cookie 对象
    is_cookie_obj = ("name" in obj and "value" in obj and any(str(k).lower() in _COOKIE_NAME_HINT for k in obj))
    if is_cookie_obj and ("cookies" in hide or "secrets" in hide):
        out = {}
        for k, v in obj.items():
            if str(k) == "value":
                out[k] = _mask_value_for_hide(v, hide)
                _changed[0] = True
            else:
                out[k] = _redact_obj(v, hide, action, params, _depth + 1, _changed)
        return out

    out = {}
    for k, v in obj.items():
        ks = str(k)
        kl = ks.lower()
        if kl in _COOKIE_CONTAINER_KEYS and ("cookies" in hide or "secrets" in hide):
            if kl in ("origins",) and not isinstance(v, (list, dict)):
                out[ks] = v
                continue
            nv, ch = _mask_cookie_container(v, hide)
            out[ks] = nv
            if ch:
                _changed[0] = True
            continue
        if "secrets" in hide and journal._is_secret_key(ks) and not isinstance(v, (bool, int, float, type(None))):
            out[ks] = _mask_value_for_hide(v, hide)
            _changed[0] = True
            continue
        if "credentials" in hide and kl in _CRED_KEYS and not isinstance(v, (bool, int, float, type(None))):
            out[ks] = _mask_value_for_hide(v, hide)
            _changed[0] = True
            continue
        if "payment" in hide and kl in _PAYMENT_KEYS and not isinstance(v, (bool, int, float, type(None))):
            out[ks] = _mask_value_for_hide(v, hide)
            _changed[0] = True
            continue
        if "personal" in hide and kl in _PERSONAL_KEYS and not isinstance(v, (bool, int, float, type(None))):
            out[ks] = _mask_value_for_hide(v, hide)
            _changed[0] = True
            continue
        if "form" in hide and kl == "value" and _is_form_item(obj):
            out[ks] = _mask_value_for_hide(v, hide)
            _changed[0] = True
            continue
        if "credentials" in hide and _is_form_item(obj) and kl == "value":
            out[ks] = _mask_value_for_hide(v, hide)
            _changed[0] = True
            continue
        if kl in _URL_KEYS and isinstance(v, str):
            nv = _mask_query(v, hide)
            if nv != v:
                _changed[0] = True
            # 再做文本模式脱敏（例如 URL 文本里混了 token 字段）
            nv = sanitize_text(nv, hide)
            out[ks] = nv
            continue
        out[ks] = _redact_obj(v, hide, action, params, _depth + 1, _changed)
    return out


def blocks_export(policy: dict | None = None) -> bool:
    p = policy or load_policy()
    return bool(set(p["hide"]) & {"cookies", "secrets"})


def trust_required(action: str, profile: str | None = None) -> dict:
    p = load_policy()
    return {
        "ok": False,
        "code": "TRUST_REQUIRED",
        "profile": profile,
        "action": action,
        "error": f"不信任模式（默认）已阻止「{action}」：该操作会导出/暴露 Cookie 或密钥明文。",
        "trust": compact(p),
        "hint": ("调试需要时显式开启：bk trust on（可加 --hide personal,payment 保留部分类别隐藏）后重试；"
                 "调试完建议 bk trust off。"),
        "next_action": {"action": "trust", "params": {"trust_action": "on"}},
    }


def apply_action_result(res, action: str | None = None, params: dict | None = None, profile: str | None = None,
                        eval_context: dict | None = None):
    """对 Agent 可见回执做统一隐私过滤；返回新对象（不修改入参）。"""
    p = load_policy()
    hide = set(p["hide"])
    if not hide or not isinstance(res, dict):
        return res
    # 导出登录态：即使调用方跳过 daemon 预检，也在回执层拦截
    if action in ("export_state", "export_cookies") and blocks_export(p):
        return trust_required(action, profile)
    _changed = [False]
    out = _redact_obj(deepcopy(res), hide, action=action, params=params, _changed=_changed)
    eval_masked = False
    if action == "eval" and isinstance(out, dict) and out.get("ok") and "result" in out:
        before = out.get("result")
        after = _sanitize_eval_value(before, hide, eval_context)
        if after != before:
            out["result"] = after
            _changed[0] = True
            eval_masked = True
    if _changed[0] and isinstance(out, dict):
        meta = out.get("privacy") if isinstance(out.get("privacy"), dict) else {}
        meta.update({
            "trusted": p["enabled"],
            "hidden": [c for c in CATEGORY_ORDER if c in hide],
            "redacted": True,
            "vault": privacy_vault.status().get("count", 0),
            "hint": ("不信任模式：eval 结果中的 Cookie/Storage 等隐私值已按内容脱敏；调试需 bk trust on。"
                     if eval_masked else
                     ("当前为不信任模式（默认），隐私内容已隐藏；已入库项以 <bk:类型:格式头:h=...> 引用显示，"
                      "真值只在 fill/type/fetch/inject 运行时注入。" if not p["enabled"]
                      else "信任模式下仍有自定义隐藏类别生效；bk trust show 查看。")),
        })
        out["privacy"] = meta
    return out
