"""Geodesic Route Memory：把每一次真实交互炼成最短路径。

核心闭环 / Loop
---------------
1. **上下文**：``intent + URL`` 过滤候选路线；路线按 host / path / regex 匹配。
2. **路径**：路线是一段参数化、可复用的声明式浏览器步骤（复用 ``batch`` 的 script 规格），
   不进入 LLM 上下文，直接存磁盘。
3. **结果**：执行后由独立校验器 ``verify`` 判定成功（不盲信单步 ok）。
4. **成本/奖励**：按耗时与步数归一化成本，成功得 ``1 - COST_WEIGHT * cost_norm``，失败得 0。
5. **在线学习**：每条路线维护成本感知 UCB 统计（平滑平均奖励 + 探索奖励 + 近期 EMA），
   下次同上下文自动选期望收益最高的路线；失败路线自动降权，新路线获得探索机会。

边界 / Boundaries
-----------------
- 纯标准库 + 本地 JSON 文件，原子写入；不保存用户变量值（``--var`` 不落盘），不保存页面正文。
- 路线步骤不允许包含 ``open`` / ``close``（profile 生命周期由调用方管理）与 ``confirm``。
- 路线步骤是用户显式提供的步骤模板；不要在其中写死凭据，运行时变量用 ``${var}`` 传入。
"""
from __future__ import annotations

import copy
import hashlib
import json
import math
import os
import re
import tempfile
from datetime import datetime, timezone
from typing import Any
from urllib.parse import urlsplit

from . import batch, paths

SCHEMA_VERSION = 1
ENV_ROUTES_PATH = "BK_ROUTES_PATH"
STORE_SUBDIR = "routes"
STORE_FILENAME = "routes.json"
MAX_ROUTES = 500
MAX_ID_LEN = 80
MAX_NAME_LEN = 80
MAX_INTENT_LEN = 64
MAX_STEPS_PER_ROUTE = 50
DEFAULT_MAX_SECONDS = 60.0
MAX_SECONDS_LIMIT = 600.0
DEFAULT_MAX_STEPS = 20
MAX_STEP_LIMIT = batch.MAX_STEPS
MAX_TEXT_CHECKS = 20
MAX_TOKEN_CHECKS = 10
MAX_PATTERN_LEN = 300

# 成本与奖励（MVP 在线学习超参数；全部可用 explain 输出审计）
DURATION_REF_MS = 30000.0   # 30s 记满耗时成本
STEPS_REF = 10.0             # 10 步记满步数成本
DURATION_WEIGHT = 0.65
STEPS_WEIGHT = 0.35
COST_WEIGHT = 0.45           # reward = 1 - COST_WEIGHT * cost_norm（成功时）
UCB_C = 0.25                 # 探索系数
PRIOR_REWARD = 0.5           # 新路线的先验平均奖励
PRIOR_WEIGHT = 2.0           # 先验伪样本数
EMA_ALPHA = 0.25             # 近期奖励/耗时指数滑动平均
LIFETIME_WEIGHT = 0.5        # 策略均值 = 0.5 * 长期均值 + 0.5 * EMA（适应站点漂移）
_SAFE_ID_RE = re.compile(r"^[A-Za-z0-9_.:@-]{1,%d}$" % MAX_ID_LEN)
_MATCH_KEYS = ("host", "path_prefix", "url_regex")
_VERIFY_KEYS = (
    "require_ok", "url_contains", "url_regex", "title_contains", "title_regex",
    "text_contains", "text_regex", "min_text_chars",
)


class RouteError(Exception):
    """带稳定错误码的路线错误。"""

    def __init__(self, code: str, message: str, hint: str = ""):
        super().__init__(message)
        self.code = code
        self.message = message
        self.hint = hint


def _now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def _as_int(value: Any, default: int, lo: int, hi: int) -> int:
    if isinstance(value, bool):
        return default
    try:
        n = int(value)
    except Exception:
        return default
    return max(lo, min(hi, n))


def store_path() -> str:
    env = os.environ.get(ENV_ROUTES_PATH)
    if env:
        return env
    return str(paths.DATA_DIR / STORE_SUBDIR / STORE_FILENAME)


def _empty_doc() -> dict:
    return {"version": SCHEMA_VERSION, "routes": {}, "updated_at": _now_iso()}


def _normalize_stats(raw: Any) -> dict:
    raw = raw if isinstance(raw, dict) else {}
    trials = _as_int(raw.get("trials"), 0, 0, 10 ** 9)
    successes = _as_int(raw.get("successes"), 0, 0, trials)
    failures = _as_int(raw.get("failures"), 0, 0, trials)
    if successes + failures != trials:
        failures = max(0, trials - successes)
    stats = {
        "trials": trials,
        "successes": successes,
        "failures": failures,
        "sum_reward": float(raw.get("sum_reward") or 0.0),
        "sum_cost_norm": float(raw.get("sum_cost_norm") or 0.0),
        "ema_reward": float(raw.get("ema_reward") if raw.get("ema_reward") is not None else PRIOR_REWARD),
        "ema_cost_ms": float(raw.get("ema_cost_ms") or 0.0),
        "consecutive_failures": _as_int(raw.get("consecutive_failures"), 0, 0, 10 ** 9),
        "last_used_at": raw.get("last_used_at"),
        "last_ok": raw.get("last_ok"),
        "last_reward": raw.get("last_reward"),
        "last_cost_norm": raw.get("last_cost_norm"),
        "last_duration_ms": raw.get("last_duration_ms"),
        "last_steps": raw.get("last_steps"),
        "last_error": raw.get("last_error"),
    }
    return stats


def load_store(path: str | None = None) -> dict:
    """读取本地路线库；不存在返回空库，JSON 损坏则抛错（不静默覆盖）。"""
    p = path or store_path()
    if not os.path.exists(p):
        return _empty_doc()
    try:
        with open(p, "r", encoding="utf-8-sig") as f:
            doc = json.load(f)
    except Exception as e:  # noqa: BLE001
        raise RouteError("ROUTE_STORE_CORRUPT", f"路线库不是合法 JSON: {type(e).__name__}: {str(e)[:160]}",
                         f"检查或备份后删除损坏的路线库文件：{p}") from e
    if not isinstance(doc, dict) or not isinstance(doc.get("routes"), dict):
        raise RouteError("ROUTE_STORE_CORRUPT", "路线库结构无效（缺少 routes 对象）",
                         f"检查或备份后删除损坏的路线库文件：{p}")
    routes: dict[str, dict] = {}
    for rid, r in doc["routes"].items():
        if isinstance(rid, str) and isinstance(r, dict):
            r = dict(r)
            r["id"] = rid
            r["stats"] = _normalize_stats(r.get("stats"))
            routes[rid] = r
    return {"version": int(doc.get("version") or SCHEMA_VERSION), "routes": routes,
            "updated_at": doc.get("updated_at") or _now_iso()}


def save_store(doc: dict, path: str | None = None) -> str:
    """原子写入路线库（同目录临时文件 + os.replace）。"""
    p = path or store_path()
    parent = os.path.dirname(os.path.abspath(p))
    os.makedirs(parent, exist_ok=True)
    doc = dict(doc)
    doc["version"] = SCHEMA_VERSION
    doc["updated_at"] = _now_iso()
    fd, tmp = tempfile.mkstemp(prefix=".routes-", suffix=".tmp", dir=parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(doc, f, ensure_ascii=False, indent=2)
            f.write("\n")
        os.replace(tmp, p)
    finally:
        if os.path.exists(tmp):
            try:
                os.remove(tmp)
            except OSError:
                pass
    return p


def _clean_str(value: Any, limit: int) -> str:
    if not isinstance(value, str):
        return ""
    out = "".join(ch for ch in value.strip() if ch >= " " and ch != "\x7f")
    return out[:limit]


def normalize_intent(value: Any) -> str:
    intent = _clean_str(value, MAX_INTENT_LEN)
    if not intent:
        raise RouteError("ROUTE_INVALID", "intent 必须是非空字符串（≤64 字符）",
                         "例：--intent pricecrawl 或 --intent login-check")
    return intent


def normalize_id(value: Any) -> str:
    rid = _clean_str(value, MAX_ID_LEN)
    if not rid or not _SAFE_ID_RE.match(rid):
        raise RouteError("ROUTE_INVALID_ID", "route id 只能含字母/数字/下划线/点/冒号/@/-，且 ≤80 字符",
                         "省略 --route-id 可自动生成；或使用如 pricecrawl@example.com")
    return rid


def make_route_id(intent: Any, host: Any = "", path_prefix: Any = "") -> str:
    """根据 intent + host (+ path) 生成稳定可读 id；非 ASCII 时追加短哈希避免碰撞。"""
    intent_s = normalize_intent(intent)
    host_s = _clean_str(host, 120).lower()
    prefix = _clean_str(path_prefix, 80)
    raw = f"{intent_s}@{host_s or 'any'}"
    if prefix and prefix != "/":
        raw += ":" + prefix.strip("/")
    slug = re.sub(r"[^a-z0-9_.@:-]+", "-", raw.lower()).strip("-")
    if not slug:
        slug = "route"
    if re.search(r"[^a-z0-9_.@:-]", raw.lower()):
        slug = f"{slug[:MAX_ID_LEN - 9]}-{hashlib.sha1(raw.encode('utf-8')).hexdigest()[:8]}"
    return slug[:MAX_ID_LEN]


def normalize_match(raw: Any) -> dict:
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise RouteError("ROUTE_INVALID", "match 必须是对象")
    unknown = sorted(str(k) for k in raw if k not in _MATCH_KEYS)
    if unknown:
        raise RouteError("ROUTE_INVALID", f"match 含未知字段: {', '.join(unknown)}")
    out: dict[str, Any] = {}
    host = raw.get("host")
    if host is not None:
        host = _clean_str(host, 255).lower()
        if not host:
            raise RouteError("ROUTE_INVALID", "match.host 必须是非空字符串")
        out["host"] = host
    prefix = raw.get("path_prefix")
    if prefix is not None:
        prefix = _clean_str(prefix, 300)
        if prefix and not prefix.startswith("/"):
            prefix = "/" + prefix
        out["path_prefix"] = prefix
    pattern = raw.get("url_regex")
    if pattern is not None:
        pattern = _clean_str(pattern, MAX_PATTERN_LEN)
        try:
            re.compile(pattern)
        except re.error as e:
            raise RouteError("ROUTE_INVALID", f"match.url_regex 不是合法正则: {e}") from e
        out["url_regex"] = pattern
    return out


def _str_list(value: Any, field: str, limit: int) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, list) or len(value) > limit:
        raise RouteError("ROUTE_INVALID", f"verify.{field} 必须是不超过 {limit} 项的字符串（或字符串数组）")
    out = []
    for item in value:
        s = _clean_str(item, MAX_PATTERN_LEN)
        if not s:
            raise RouteError("ROUTE_INVALID", f"verify.{field} 不能包含空字符串")
        out.append(s)
    return out


def normalize_verify(raw: Any) -> dict:
    """校验并归一化独立成功校验器。"""
    if raw is None:
        raw = {}
    if not isinstance(raw, dict):
        raise RouteError("ROUTE_INVALID", "verify 必须是对象")
    unknown = sorted(str(k) for k in raw if k not in _VERIFY_KEYS)
    if unknown:
        raise RouteError("ROUTE_INVALID", f"verify 含未知字段: {', '.join(unknown)}")
    require_ok = raw.get("require_ok", True)
    if not isinstance(require_ok, bool):
        raise RouteError("ROUTE_INVALID", "verify.require_ok 必须是布尔值")
    out: dict[str, Any] = {"require_ok": require_ok}
    for key in ("url_contains", "title_contains", "text_contains"):
        vals = _str_list(raw.get(key), key, MAX_TEXT_CHECKS)
        if vals:
            out[key] = vals
    for key in ("url_regex", "title_regex", "text_regex"):
        val = raw.get(key)
        if val is None:
            continue
        val = _clean_str(val, MAX_PATTERN_LEN)
        if not val:
            raise RouteError("ROUTE_INVALID", f"verify.{key} 必须是非空正则")
        try:
            re.compile(val)
        except re.error as e:
            raise RouteError("ROUTE_INVALID", f"verify.{key} 不是合法正则: {e}") from e
        out[key] = val
    if raw.get("min_text_chars") is not None:
        n = _as_int(raw.get("min_text_chars"), -1, -1, 10_000_000)
        if n < 0:
            raise RouteError("ROUTE_INVALID", "verify.min_text_chars 必须是非负整数")
        out["min_text_chars"] = n
    return out


def validate_steps(steps: Any, *, max_seconds: float, max_steps: int) -> dict:
    """用 batch/script 同一套白名单校验步骤；不允许 open/close。"""
    spec = {
        "version": 1,
        "mode": batch.MODE_SCRIPT,
        "name": "route-validate",
        "profile": "route-validate",
        "on_error": "stop",
        "compact": True,
        "max_seconds": max_seconds,
        "max_steps": max_steps,
        "vars": {"u": "https://example.com/", "url": "https://example.com/", "id": "route-validate", "index": 0},
        "steps": steps,
    }
    v = batch.validate_spec(spec, profile="route-validate", mode=batch.MODE_SCRIPT,
                            compact=True, on_error="stop", max_seconds=max_seconds, max_steps=max_steps)
    if not v.get("ok"):
        return {"ok": False, "errors": list(v.get("errors") or ["步骤无效"])[:20], "plan": None}
    plan = v.get("plan") or {}
    actions = [str(a) for a in (plan.get("actions") or []) if isinstance(a, str)]
    bad = sorted({a for a in actions if a in ("open", "close")})
    if bad:
        return {"ok": False, "errors": [f"路线步骤不允许包含 {', '.join(bad)}（profile 生命周期由调用方管理）"],
                "plan": None}
    return {"ok": True, "errors": [], "plan": plan}


def normalize_route(raw: Any, *, existing: dict | None = None) -> dict:
    """校验并归一化单条路线（保留已有 stats / created_at / revision）。"""
    if not isinstance(raw, dict):
        raise RouteError("ROUTE_INVALID", "路线必须是 JSON 对象")
    rid = normalize_id(raw.get("id"))
    intent = normalize_intent(raw.get("intent"))
    name = _clean_str(raw.get("name"), MAX_NAME_LEN) or f"{intent}"
    description = _clean_str(raw.get("description"), 400)
    match = normalize_match(raw.get("match"))
    verify = normalize_verify(raw.get("verify"))
    max_seconds_raw = raw.get("max_seconds", DEFAULT_MAX_SECONDS)
    try:
        max_seconds = float(max_seconds_raw)
    except Exception:
        max_seconds = -1.0
    if not math.isfinite(max_seconds) or max_seconds <= 0 or max_seconds > MAX_SECONDS_LIMIT:
        raise RouteError("ROUTE_INVALID", f"max_seconds 必须是 (0, {int(MAX_SECONDS_LIMIT)}] 的数字")
    max_steps = _as_int(raw.get("max_steps", DEFAULT_MAX_STEPS), -1, -1, MAX_STEP_LIMIT)
    if max_steps < 1:
        raise RouteError("ROUTE_INVALID", f"max_steps 必须是 1–{MAX_STEP_LIMIT} 的整数")
    steps = raw.get("steps")
    if not isinstance(steps, list) or not steps:
        raise RouteError("ROUTE_INVALID", "路线 steps 必须是非空数组")
    if len(steps) > MAX_STEPS_PER_ROUTE:
        raise RouteError("ROUTE_INVALID", f"路线 steps 节点数不能超过 {MAX_STEPS_PER_ROUTE}")
    sv = validate_steps(steps, max_seconds=max_seconds, max_steps=max_steps)
    if not sv["ok"]:
        raise RouteError("ROUTE_STEPS_INVALID", "路线步骤校验失败: " + "; ".join(sv["errors"][:3]),
                         "路线步骤复用 bk batch/script 的 JSON 步骤格式；不可包含 open/close/confirm。")
    now = _now_iso()
    prev_source = existing.get("source") if isinstance(existing, dict) else None
    prev_rev = _as_int(existing.get("revision"), 0, 0, 10 ** 9) if isinstance(existing, dict) else 0
    same_steps = bool(existing and existing.get("steps") == steps and existing.get("verify") == verify
                      and existing.get("match") == match)
    route = {
        "id": rid,
        "intent": intent,
        "name": name,
        "description": description,
        "match": match,
        "steps": copy.deepcopy(steps),
        "verify": verify,
        "max_seconds": float(max_seconds),
        "max_steps": int(max_steps),
        "source": _clean_str(raw.get("source"), 20) or prev_source or "learned",
        "created_at": (existing or {}).get("created_at") or now,
        "updated_at": now,
        "revision": prev_rev if same_steps else prev_rev + 1,
        "stats": _normalize_stats((existing or {}).get("stats")),
    }
    return route


def match_url(route: dict, url: str) -> bool:
    """检查一条路线是否匹配该 URL（host / path_prefix / url_regex）。"""
    m = route.get("match") or {}
    parts = urlsplit(str(url or ""))
    host = (parts.hostname or "").lower()
    want_host = str(m.get("host") or "").lower()
    if want_host:
        if want_host.startswith("*."):
            suffix = want_host[1:]
            if not host.endswith(suffix):
                return False
        elif host != want_host:
            return False
    prefix = str(m.get("path_prefix") or "")
    if prefix:
        path = parts.path or "/"
        if not path.startswith(prefix):
            return False
    pattern = m.get("url_regex")
    if pattern:
        try:
            if not re.search(pattern, str(url)):
                return False
        except re.error:
            return False
    return True


def match_specificity(route: dict) -> int:
    m = route.get("match") or {}
    score = 0
    if m.get("host"):
        score += 2
    if m.get("path_prefix"):
        score += 1
    if m.get("url_regex"):
        score += 2
    return score


def matching_routes(doc: dict, intent: str, url: str) -> list[dict]:
    want = str(intent or "").strip().casefold()
    out = []
    for route in (doc.get("routes") or {}).values():
        if str(route.get("intent") or "").strip().casefold() != want:
            continue
        if match_url(route, url):
            out.append(route)
    return out


def policy_explain(route: dict, total_trials: int) -> dict:
    """计算一条路线的成本感知 UCB 分数与可审计分解。"""
    s = _normalize_stats(route.get("stats"))
    n = s["trials"]
    lifetime = (s["sum_reward"] + PRIOR_REWARD * PRIOR_WEIGHT) / (n + PRIOR_WEIGHT)
    recent = s["ema_reward"] if n > 0 else PRIOR_REWARD
    mean_reward = LIFETIME_WEIGHT * lifetime + (1.0 - LIFETIME_WEIGHT) * recent
    mean_cost_norm = (s["sum_cost_norm"] + 0.5 * PRIOR_WEIGHT) / (n + PRIOR_WEIGHT)
    explore = UCB_C * math.sqrt(math.log(max(2, total_trials) + 2.0) / (n + 1.0))
    score = mean_reward + explore
    success_rate = (s["successes"] + 1.0) / (n + 2.0)
    return {
        "score": round(score, 6),
        "mean_reward": round(mean_reward, 6),
        "lifetime_mean_reward": round(lifetime, 6),
        "recent_ema_reward": round(recent, 6),
        "explore_bonus": round(explore, 6),
        "mean_cost_norm": round(mean_cost_norm, 6),
        "smoothed_success_rate": round(success_rate, 6),
        "total_trials_for_explore": int(total_trials),
    }


def _domain_trials(doc: dict, intent: str) -> int:
    want = str(intent or "").strip().casefold()
    total = 0
    for route in (doc.get("routes") or {}).values():
        if str(route.get("intent") or "").strip().casefold() == want:
            total += _normalize_stats(route.get("stats"))["trials"]
    return total


def route_summary(route: dict, total_trials: int | None = None, *, include_steps: bool = False) -> dict:
    intent = route.get("intent") or ""
    total = int(total_trials if total_trials is not None else 0)
    policy = policy_explain(route, total)
    stats = _normalize_stats(route.get("stats"))
    out: dict[str, Any] = {
        "id": route.get("id"),
        "intent": intent,
        "name": route.get("name"),
        "match": copy.deepcopy(route.get("match") or {}),
        "verify": copy.deepcopy(route.get("verify") or {}),
        "max_seconds": route.get("max_seconds"),
        "max_steps": route.get("max_steps"),
        "source": route.get("source"),
        "revision": route.get("revision", 1),
        "updated_at": route.get("updated_at"),
        "stats": stats,
        "policy": policy,
    }
    if include_steps:
        out["steps"] = copy.deepcopy(route.get("steps") or [])
        out["created_at"] = route.get("created_at")
        out["description"] = route.get("description", "")
    return out


def select_route(doc: dict, intent: str, url: str, *, route_id: str | None = None) -> dict:
    """按上下文选择最佳路线；返回选中路线与完整候选排序（可审计 UCB 分数）。"""
    all_routes = doc.get("routes") or {}
    if route_id:
        rid = normalize_id(route_id)
        route = all_routes.get(rid)
        if not route:
            raise RouteError("ROUTE_NOT_FOUND", f"找不到路线: {rid}",
                             "bk route list 查看已有路线；或省略 --route-id 让策略自动选择。")
        if str(route.get("intent") or "").casefold() != str(intent or "").strip().casefold():
            raise RouteError("ROUTE_INTENT_MISMATCH",
                             f"路线 {rid} 的 intent 是 {route.get('intent')!r}，与请求的 {intent!r} 不一致",
                             "检查 --intent；或省略 --route-id。")
        total = _domain_trials(doc, intent)
        ranked = [{"route": route, "policy": policy_explain(route, total)}]
    else:
        candidates = matching_routes(doc, intent, url)
        total = _domain_trials(doc, intent)
        ranked = [{"route": r, "policy": policy_explain(r, total)} for r in candidates]
        ranked.sort(key=lambda x: (-x["policy"]["score"], -match_specificity(x["route"]),
                                   str(x["route"].get("id") or "")))
    if not ranked:
        return {"selected": None, "route": None, "policy": None, "candidates": [], "url": url, "intent": intent}
    top = ranked[0]
    cand_out = []
    for item in ranked[:10]:
        r = item["route"]
        cand_out.append({
            "id": r.get("id"), "name": r.get("name"), "source": r.get("source"),
            "specificity": match_specificity(r), "policy": item["policy"],
        })
    return {
        "selected": top["route"].get("id"),
        "route": top["route"],
        "policy": top["policy"],
        "candidates": cand_out,
        "intent": intent,
        "url": url,
    }


def _result_url_title_text(res: dict) -> tuple[str, str, str]:
    steps = res.get("steps") if isinstance(res.get("steps"), list) else []
    texts: list[str] = []
    url = ""
    title = ""
    for st in steps:
        if not isinstance(st, dict):
            continue
        t = st.get("text")
        if isinstance(t, str) and t:
            texts.append(t)
        for key, target in (("url", "url"), ("title", "title")):
            val = st.get(key)
            if isinstance(val, str) and val.strip():
                if target == "url":
                    url = val
                else:
                    title = val
    if isinstance(res.get("url"), str) and res["url"].strip():
        url = res["url"]
    if isinstance(res.get("title"), str) and res["title"].strip():
        title = res["title"]
    return url, title, "\n".join(texts)


def verify_result(verify: Any, res: Any) -> dict:
    """独立校验器：不盲信总 ok，按配置检查 URL/标题/正文/最小长度。"""
    v = normalize_verify(verify or {})
    if not isinstance(res, dict):
        return {"ok": False, "batch_ok": False, "checks": [{"name": "batch_result", "ok": False}],
                "reason": "batch_result_not_object"}
    checks: list[dict] = []
    batch_ok = bool(res.get("ok"))
    if v.get("require_ok", True):
        checks.append({"name": "batch_ok", "ok": batch_ok})
    url, title, text = _result_url_title_text(res)
    for key, haystack, label in (("url_contains", url, "url_contains"),
                                 ("title_contains", title, "title_contains"),
                                 ("text_contains", text, "text_contains")):
        for needle in v.get(key) or []:
            checks.append({"name": label, "ok": needle in haystack, "value_chars": len(needle)})
    for key, haystack, label in (("url_regex", url, "url_regex"),
                                 ("title_regex", title, "title_regex"),
                                 ("text_regex", text, "text_regex")):
        pat = v.get(key)
        if pat:
            try:
                ok = re.search(pat, haystack) is not None
            except re.error:
                ok = False
            checks.append({"name": label, "ok": ok})
    if v.get("min_text_chars") is not None:
        checks.append({"name": "min_text_chars", "ok": len(text) >= int(v["min_text_chars"]),
                       "actual": len(text)})
    if not checks:
        checks.append({"name": "batch_ok", "ok": batch_ok})
    failed = [c["name"] for c in checks if not c.get("ok")]
    return {
        "ok": len(failed) == 0,
        "batch_ok": batch_ok,
        "batch_code": res.get("code"),
        "checks": checks,
        "reason": "all_checks_passed" if not failed else "failed: " + ", ".join(failed),
    }


def compute_cost(res: Any) -> dict:
    """按耗时与步数计算归一化成本 [0,1]；缺失值按 0 处理并由 duration/executed 兜底。"""
    res = res if isinstance(res, dict) else {}
    try:
        dur_ms = max(0.0, float(res.get("duration_ms") or 0.0))
    except Exception:
        dur_ms = 0.0
    steps = 0
    if isinstance(res.get("steps"), list):
        steps = sum(1 for st in res["steps"] if isinstance(st, dict) and not st.get("skipped"))
    if steps == 0:
        steps = _as_int(res.get("executed"), 0, 0, 10 ** 9)
    dur_norm = min(1.0, dur_ms / DURATION_REF_MS)
    steps_norm = min(1.0, float(steps) / STEPS_REF)
    cost_norm = max(0.0, min(1.0, DURATION_WEIGHT * dur_norm + STEPS_WEIGHT * steps_norm))
    reward = max(0.0, 1.0 - COST_WEIGHT * cost_norm)
    return {
        "duration_ms": round(dur_ms, 1),
        "steps": int(steps),
        "duration_norm": round(dur_norm, 6),
        "steps_norm": round(steps_norm, 6),
        "cost_norm": round(cost_norm, 6),
        "success_reward": round(reward, 6),
    }


def update_stats(route: dict, *, verified: bool, cost: dict, error: str | None = None) -> dict:
    """把一次真实结果写入路线统计（原地修改并返回新 stats）。"""
    s = _normalize_stats(route.get("stats"))
    n = s["trials"]
    reward = float(cost.get("success_reward") or 0.0) if verified else 0.0
    cost_norm = float(cost.get("cost_norm") or 0.0)
    dur_ms = float(cost.get("duration_ms") or 0.0)
    steps = int(cost.get("steps") or 0)
    s["trials"] = n + 1
    s["successes"] += 1 if verified else 0
    s["failures"] += 0 if verified else 1
    s["sum_reward"] = round(float(s["sum_reward"]) + reward, 6)
    s["sum_cost_norm"] = round(float(s["sum_cost_norm"]) + cost_norm, 6)
    if n == 0:
        s["ema_reward"] = reward
        s["ema_cost_ms"] = dur_ms
    else:
        s["ema_reward"] = round(EMA_ALPHA * reward + (1.0 - EMA_ALPHA) * float(s["ema_reward"]), 6)
        s["ema_cost_ms"] = round(EMA_ALPHA * dur_ms + (1.0 - EMA_ALPHA) * float(s["ema_cost_ms"]), 2)
    s["consecutive_failures"] = 0 if verified else int(s["consecutive_failures"]) + 1
    s["last_used_at"] = _now_iso()
    s["last_ok"] = bool(verified)
    s["last_reward"] = round(reward, 6)
    s["last_cost_norm"] = round(cost_norm, 6)
    s["last_duration_ms"] = round(dur_ms, 1)
    s["last_steps"] = steps
    s["last_error"] = None if verified else _clean_str(error, 160) or "verification_failed"
    route["stats"] = s
    return s


def execute_vars(url: str, route_id: str, extra: dict | None = None) -> dict:
    """构造一次执行的变量作用域：保留变量不可被覆盖。"""
    out = copy.deepcopy(extra or {})
    out["u"] = url
    out["url"] = url
    out["id"] = route_id
    out["index"] = 0
    return out


def batch_spec_for_route(route: dict, *, profile: str, url: str, extra_vars: dict | None = None,
                         compact: bool = True) -> dict:
    rid = str(route.get("id") or "route")
    return {
        "version": 1,
        "mode": batch.MODE_SCRIPT,
        "name": f"route:{rid}"[:batch.MAX_NAME_LEN],
        "profile": profile,
        "on_error": "stop",
        "compact": bool(compact),
        "max_seconds": float(route.get("max_seconds") or DEFAULT_MAX_SECONDS),
        "max_steps": int(route.get("max_steps") or DEFAULT_MAX_STEPS),
        "vars": execute_vars(url, rid, extra_vars),
        "steps": copy.deepcopy(route.get("steps") or []),
    }


def validate_batch_spec(spec: dict) -> dict:
    return batch.validate_spec(spec, profile=spec.get("profile") or "default", mode=batch.MODE_SCRIPT,
                               compact=bool(spec.get("compact", True)), on_error="stop",
                               max_seconds=spec.get("max_seconds"), max_steps=spec.get("max_steps"))


def remove_route(doc: dict, route_id: str) -> dict:
    rid = normalize_id(route_id)
    if rid not in (doc.get("routes") or {}):
        raise RouteError("ROUTE_NOT_FOUND", f"找不到路线: {rid}")
    removed = doc["routes"].pop(rid)
    return removed


def reset_stats(route: dict) -> dict:
    route["stats"] = _normalize_stats({})
    route["updated_at"] = _now_iso()
    return route["stats"]