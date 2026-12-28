"""拟人度评分（humanity scoring，实验性 v1.31）。

独立模块：只读取本地 journal 动作事件，生成三组结果：
1. strict：集结常用封控规则（Cloudflare/Akamai/DataDome/reCAPTCHA/hCaptcha/通用 WAF）的最严合集分；
2. sources/labels：保留原始来源类别的分源判定，如 cf_low / recaptcha_low（不把来源混成一个黑盒）；
3. daily：基于本地日常操作的拟人度，含跨站通用分 generic 与站点特化分 site。

设计约束：
- 本地优先：不上传、不联网；状态只写 data/humanity（可用 BK_HUMANITY_DIR 覆盖）。
- 隐私最小化：只存动作名、耗时、成功与否、公开站点键（IP/内网哈希）、来源信号标签；
  不存 URL 路径/查询串、页面正文、标题、选择器、输入值、Cookie、错误原文。
- 不假造厂商官方分：strict/sources 是本地可解释代理判定（local surrogate），不是 Cloudflare/Akamai 等官方分数。
- 只在拟人度显著变化或出现新的来源告警时由管家注入一句提示；平时静默，可按需 `bk humanity score` 查询。
- 本功能为实验性启发式评分，不构成对任何第三方的画像或自动化决策。
"""
from __future__ import annotations
from .log_utils import ignore as _log_ignore
import json
import math
import os
import re
import statistics
import threading
import time
from datetime import datetime
from pathlib import Path

from . import dataset, paths

SCHEMA_VERSION = 1
EXPERIMENTAL = True
LOCAL_ONLY = True

WINDOW = 24
LOOKBACK_S = 1800.0
BASELINE_MAX_AGE_S = 30 * 86400.0
MIN_EVENTS = 1
WARMUP_EVENTS = 3
from .humanity_history import (HISTORY_MAX, history as history, append_history as _append_history,
                               labels_compact as _labels_compact, label_sig as _label_sig)
SITE_MIN_EVENTS = 8
SITE_MIN_INTERVALS = 4
DROP_ALERT = 15.0
LOW_SCORE = 60.0
WARN_SCORE = 80.0
COOLDOWN_S = 20.0

_LOCK = threading.Lock()

TRACKED_ACTIONS = {
    "open", "goto", "snap", "snapshot", "click", "fill", "type", "press", "scroll", "hover",
    "drag", "hold", "select", "upload", "wait", "wait_clear", "captcha", "challenge",
    "tabs", "tab", "back", "forward", "reload", "v1_act", "v1_observe", "v1_candidates",
}
_ACTION_ALIASES = {"snapshot": "snap", "tab": "tabs"}
CHALLENGE_CODES = {"CHALLENGE", "CAPTCHA", "CHALLENGE_REQUIRED", "CAPTCHA_REQUIRED", "TWO_FACTOR"}
BLOCK_CODES = {
    "BLOCKED", "ACCESS_DENIED", "RATE_LIMITED", "TOO_MANY_REQUESTS", "HTTP_403", "HTTP_429",
    "FORBIDDEN", "RISK_CONFIRM",
}
_HARD_SIGNALS = {
    "cf_challenge", "cf_turnstile", "cf_waf", "cf_block",
    "akamai_challenge", "akamai_block",
    "datadome_challenge", "datadome_block",
    "recaptcha_challenge", "hcaptcha_challenge",
    "image_captcha", "challenge", "waf_block", "rate_limit",
}
_VENDOR_PATTERNS = (
    ("cloudflare", "cf_waf", re.compile(r"\bcloudflare\b|cf-ray|cf-mitigated", re.I)),
    ("akamai", "akamai_block", re.compile(r"\bakamai\b", re.I)),
    ("datadome", "datadome_block", re.compile(r"\bdatadome\b", re.I)),
    ("recaptcha", "recaptcha_challenge", re.compile(r"\brecaptcha\b", re.I)),
    ("hcaptcha", "hcaptcha_challenge", re.compile(r"\bhcaptcha\b", re.I)),
)

# 来源类别：前缀用于 labels（如 cf_low / recaptcha_low），权重是可解释的本地代理规则。
_VENDORS = (
    {"source": "cloudflare", "prefix": "cf", "name": "Cloudflare", "behavior_weight": 0.55,
     "observed": {"cf_challenge": 35.0, "cf_turnstile": 28.0, "cf_waf": 40.0, "cf_block": 45.0},
     "generic": {"challenge": 22.0, "waf_block": 35.0, "rate_limit": 30.0}, "confidence": 0.55},
    {"source": "akamai", "prefix": "akamai", "name": "Akamai", "behavior_weight": 0.60,
     "observed": {"akamai_challenge": 35.0, "akamai_block": 45.0},
     "generic": {"challenge": 16.0, "waf_block": 30.0, "rate_limit": 25.0}, "confidence": 0.50},
    {"source": "datadome", "prefix": "datadome", "name": "DataDome", "behavior_weight": 0.72,
     "observed": {"datadome_challenge": 38.0, "datadome_block": 46.0},
     "generic": {"challenge": 18.0, "waf_block": 30.0, "rate_limit": 28.0}, "confidence": 0.50},
    {"source": "recaptcha", "prefix": "recaptcha", "name": "reCAPTCHA",
     "behavior_weight": 0.50, "observed": {"recaptcha_challenge": 35.0},
     "generic": {"challenge": 16.0, "waf_block": 22.0, "rate_limit": 20.0}, "confidence": 0.55},
    {"source": "hcaptcha", "prefix": "hcaptcha", "name": "hCaptcha",
     "behavior_weight": 0.50, "observed": {"hcaptcha_challenge": 35.0},
     "generic": {"challenge": 16.0, "waf_block": 22.0, "rate_limit": 20.0}, "confidence": 0.50},
    {"source": "waf", "prefix": "waf", "name": "通用 WAF/验证码",
     "behavior_weight": 0.58, "observed": {"waf_block": 35.0, "rate_limit": 32.0},
     "generic": {"challenge": 22.0, "image_captcha": 20.0, "waf_block": 35.0, "rate_limit": 30.0},
     "confidence": 0.45},
)

PRIVACY_CONTRACT = {
    "network": False,
    "telemetry": False,
    "auto_upload": False,
    "reads": ["action", "ts", "duration_ms", "ok", "code", "profile", "url host", "challenge signal tags"],
    "stores": ["action", "ts", "duration_ms", "ok", "profile", "public host or IP hash", "signal tags"],
    "never_stores": ["url path/query", "page text", "title", "selectors", "input values", "cookies", "credentials",
                     "raw error text", "sitekey"],
}
DISCLAIMER = (
    "实验性功能：仅在本机根据真实操作事件给出可解释的启发式评分，不联网、不上传；"
    "strict/sources 是本地代理规则（local surrogate），不是 Cloudflare/Akamai/DataDome 等厂商的官方评分。"
    "输出仅用于观察自身交互节奏与风险变化，不构成对任何第三方的画像或自动化决策；"
    "请只在自有或获授权环境使用。"
)


def enabled() -> bool:
    v = os.environ.get("BK_HUMANITY")
    if v is None:
        return True
    return str(v).strip().lower() not in ("0", "false", "no", "off", "disable", "disabled")


def set_enabled(flag: bool) -> dict:
    os.environ["BK_HUMANITY"] = "1" if flag else "0"
    return {"ok": True, "enabled": bool(flag), "experimental": EXPERIMENTAL, "local_only": True}


def data_dir() -> Path:
    custom = os.environ.get("BK_HUMANITY_DIR")
    if custom:
        return Path(custom).expanduser()
    jd = os.environ.get("BK_JOURNAL_DIR")
    if jd:
        return Path(jd).expanduser() / "humanity"
    return paths.DATA_DIR / "humanity"


def events_path() -> Path:
    return data_dir() / "events.jsonl"


def state_path() -> Path:
    return data_dir() / "last_seen.json"


def _now_iso(ts: float | None = None) -> str:
    return datetime.fromtimestamp(time.time() if ts is None else ts).astimezone().isoformat(timespec="seconds")


def _safe_float(v, default=0.0):
    try:
        out = float(v)
        return out if math.isfinite(out) else default
    except (TypeError, ValueError, OverflowError):
        return default


def _clamp(v, lo=0.0, hi=100.0):
    return max(lo, min(hi, v))


def _round(v, digits=1):
    if v is None:
        return None
    try:
        return round(float(v), digits)
    except (TypeError, ValueError, OverflowError):
        return None


def _norm_host(url: str | None = None, host: str | None = None) -> str:
    """把 URL/主机变成可本地保存的站点键：公开域名原样，IP/内网只留哈希。"""
    try:
        if host:
            raw = str(host).strip().lower()
            if "://" not in raw:
                raw = "https://" + raw
            stored, _, _ = dataset._target_host(raw)
            return stored or ""
        if url:
            stored, _, _ = dataset._target_host(str(url))
            return stored or ""
    except Exception:
        _log_ignore(__name__, "line 184")
    return ""


def _signals_from_entry(entry: dict) -> list[str]:
    """从 journal 条目中提取来源信号标签；只产出固定词表，不保留原文。"""
    out: list[str] = []

    def add(sig: str):
        if sig and sig not in out:
            out.append(sig)

    summ = entry.get("summary") if isinstance(entry.get("summary"), dict) else {}
    alert = summ.get("captcha_alert") if isinstance(summ.get("captcha_alert"), dict) else None
    if alert and alert.get("detected", True) is not False:
        typ = str(alert.get("type") or "").lower()
        kind = str(alert.get("kind") or "").lower()
        if "turnstile" in typ or "turnstile" in kind:
            add("cf_turnstile")
        elif "cloudflare" in typ or "cloudflare" in kind or kind == "cloudflare":
            add("cf_challenge")
        if "recaptcha" in typ:
            add("recaptcha_challenge")
        if "hcaptcha" in typ:
            add("hcaptcha_challenge")
        if kind == "image" or typ == "image":
            add("image_captcha")
        if kind == "token_widget" and not any(s in out for s in ("cf_turnstile", "recaptcha_challenge", "hcaptcha_challenge")):
            add("challenge")
        if kind == "cloudflare" and "cf_challenge" not in out:
            add("cf_challenge")
    code = str(entry.get("code") or "").upper()
    if code in CHALLENGE_CODES:
        add("challenge")
    if code in BLOCK_CODES or summ.get("blocked") is True:
        if code in ("RATE_LIMITED", "TOO_MANY_REQUESTS"):
            add("rate_limit")
        else:
            add("waf_block")
    if code in ("CHALLENGE_REQUIRED", "CAPTCHA_REQUIRED") or summ.get("challenge"):
        add("challenge")
    # 只在短错误文本里匹配厂商名，提取标签后不把原文写入事件。
    err = str(entry.get("error") or "")[:600]
    if err:
        err_l = err.lower()
        is_challenge = any(k in err_l for k in ("challenge", "captcha", "verify", "verification", "人机", "验证"))
        for src, label, pat in _VENDOR_PATTERNS:
            if pat.search(err):
                if is_challenge and src in ("akamai", "datadome"):
                    add(src + "_challenge")
                elif is_challenge and src == "cloudflare":
                    add("cf_challenge")
                else:
                    add(label)
    return out


def _append_event(ev: dict) -> bool:
    try:
        p = events_path()
        p.parent.mkdir(parents=True, exist_ok=True)
        with _LOCK:
            with p.open("a", encoding="utf-8", newline="\n") as fh:
                fh.write(json.dumps(ev, ensure_ascii=False, separators=(",", ":")) + "\n")
        return True
    except (OSError, TypeError, ValueError):
        return False


def observe_journal_entry(entry: dict) -> dict:
    """把一条 journal 动作条目转成隐私最小化的本地拟人度事件（由 journal.record_action 调用）。"""
    if not enabled():
        return {"recorded": False, "reason": "disabled"}
    if not isinstance(entry, dict):
        return {"recorded": False, "reason": "invalid_entry"}
    kind = str(entry.get("kind") or "")
    if kind not in ("action", "v1"):
        return {"recorded": False, "reason": "not_action"}
    action = str(entry.get("action") or "").strip().lower()
    if kind == "v1" and not action.startswith("v1_"):
        action = "v1_" + action
    action = _ACTION_ALIASES.get(action, action)
    if action not in TRACKED_ACTIONS:
        return {"recorded": False, "reason": "untracked_action"}
    ts = _safe_float(entry.get("ts"), 0.0)
    if ts <= 0:
        ts = time.time()
    dur = _clamp(_safe_float(entry.get("duration_ms"), 0.0), 0.0, 600000.0)
    signals = _signals_from_entry(entry)
    ev = {
        "v": SCHEMA_VERSION,
        "ts": round(ts, 3),
        "action": action,
        "ok": bool(entry.get("ok") is not False),
        "duration_ms": round(dur, 1),
        "profile": str(entry.get("profile") or "default")[:48],
        "host": _norm_host(entry.get("url")),
        "signals": signals,
    }
    if not _append_event(ev):
        return {"recorded": False, "reason": "write_failed"}
    return {"recorded": True, "signals": signals}


def _load_events() -> list[dict]:
    p = events_path()
    if not p.exists():
        return []
    out: list[dict] = []
    try:
        with p.open("r", encoding="utf-8", errors="replace") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    d = json.loads(line)
                except (ValueError, TypeError):
                    _log_ignore(__name__, "line 302"); continue
                if not isinstance(d, dict):
                    continue
                ts = _safe_float(d.get("ts"), 0.0)
                act = str(d.get("action") or "")
                if ts <= 0 or act not in TRACKED_ACTIONS:
                    continue
                sig = [str(x) for x in (d.get("signals") or []) if isinstance(x, str) and x in _HARD_SIGNALS]
                out.append({
                    "ts": ts, "action": act, "ok": bool(d.get("ok") is not False),
                    "duration_ms": _clamp(_safe_float(d.get("duration_ms"), 0.0), 0.0, 600000.0),
                    "profile": str(d.get("profile") or "default"),
                    "host": str(d.get("host") or ""), "signals": sig,
                })
    except (OSError, UnicodeError):
        return []
    out.sort(key=lambda e: e["ts"])
    return out


def _cv(values: list[float]) -> float | None:
    vals = [float(v) for v in values if v is not None and float(v) > 0]
    if len(vals) < 2:
        return None
    mean = sum(vals) / len(vals)
    if mean <= 0:
        return None
    try:
        sd = statistics.pstdev(vals)
    except statistics.StatisticsError:
        return None
    return sd / mean


def _metrics(events: list[dict]) -> dict:
    n = len(events)
    ts = sorted(e["ts"] for e in events)
    intervals: list[float] = []
    for a, b in zip(ts, ts[1:]):
        dt = b - a
        if 0 < dt <= 300.0:  # 超过 5 分钟视为新一段操作，不把长时间停顿算成节奏
            intervals.append(dt)
    if n >= 2:
        tail = max(ts)
        burst = sum(1 for x in ts if tail - x <= 60.0)
    else:
        burst = n
    durs = [e["duration_ms"] for e in events if e["duration_ms"] > 0]
    actions = [e["action"] for e in events]
    signals = [s for e in events for s in e.get("signals", [])]
    fail = sum(1 for e in events if not e.get("ok"))
    return {
        "n": n,
        "span_s": round((ts[-1] - ts[0]), 2) if n >= 2 else 0.0,
        "intervals": intervals,
        "median_interval": round(statistics.median(intervals), 3) if intervals else None,
        "interval_cv": _cv(intervals),
        "burst_60s": burst,
        "median_duration_ms": round(statistics.median(durs), 1) if durs else None,
        "duration_cv": _cv(durs),
        "unique_actions": len(set(actions)),
        "action_counts": {a: actions.count(a) for a in set(actions)},
        "fail_rate": round(fail / n, 3) if n else 0.0,
        "signals": sorted(set(signals)),
        "challenge_events": sum(1 for e in events if any(s in _HARD_SIGNALS for s in e.get("signals", []))),
        "block_rate": round(sum(1 for s in signals if s in ("waf_block", "cf_block", "akamai_block", "datadome_block", "rate_limit")) / max(1, n), 3),
    }


def _band(score: float | None, status: str = "ok") -> str:
    if score is None or status == "insufficient":
        return "insufficient"
    if score >= 80:
        return "good"
    if score >= 60:
        return "caution"
    if score >= 40:
        return "risky"
    return "bad"


def _generic_daily(m: dict) -> dict:
    """常驻日常分：从第一条真实动作起就给 provisional 分，样本 >=3 后去掉预热罚分。"""
    if m["n"] < MIN_EVENTS:
        return {"score": None, "band": "insufficient", "status": "insufficient",
                "confidence": 0.0, "drivers": []}
    drivers: list[str] = []
    penalty = 0.0
    # 预热期：不是“等风控再开”，而是从第一条动作就常驻评分；样本少时明确标记 provisional 并降置信
    if m["n"] < WARMUP_EVENTS:
        penalty += 25.0 if m["n"] == 1 else 12.0
        drivers.append("warmup_samples")
    # 节奏过快 / 单分钟突发太多
    if m["burst_60s"] >= 25:
        penalty += 25.0
        drivers.append("burst_high")
    elif m["burst_60s"] >= 15:
        penalty += 12.0
        drivers.append("burst")
    if m["median_interval"] is not None and m["n"] >= 5:
        if m["median_interval"] < 0.5:
            penalty += 15.0
            drivers.append("pace_fast")
        elif m["median_interval"] < 1.0:
            penalty += 6.0
            drivers.append("pace_fast")
    # 过度规律：固定间隔/固定耗时是自动化常见特征
    if len(m["intervals"]) >= 4 and m["interval_cv"] is not None:
        if m["interval_cv"] < 0.18:
            penalty += 18.0
            drivers.append("intervals_regular")
        elif m["interval_cv"] < 0.30:
            penalty += 10.0
            drivers.append("intervals_regular")
    if m["duration_cv"] is not None and m["n"] >= 8:
        if m["duration_cv"] < 0.05:
            penalty += 10.0
            drivers.append("duration_regular")
        elif m["duration_cv"] < 0.12:
            penalty += 5.0
            drivers.append("duration_regular")
    # 动作单一
    if m["n"] >= 10 and m["unique_actions"] == 1:
        penalty += 10.0
        drivers.append("action_monotony")
    elif m["n"] >= 18 and m["unique_actions"] <= 2:
        penalty += 5.0
        drivers.append("action_monotony")
    # 站点侧挑战/封禁/失败是直接负证据
    if m["challenge_events"] > 0:
        p = min(30.0, 10.0 + 8.0 * m["challenge_events"])
        if any(s in m["signals"] for s in ("waf_block", "cf_block", "akamai_block", "datadome_block", "rate_limit")):
            p = max(p, 30.0)
        penalty += p
        drivers.append("challenge_seen")
    if m["fail_rate"] >= 0.6:
        penalty += 8.0
        drivers.append("failure_high")
    elif m["fail_rate"] >= 0.4:
        penalty += 4.0
        drivers.append("failure")
    score = _round(_clamp(100.0 - penalty), 1)
    conf = _round(min(0.95, 0.12 + 0.10 * m["n"]), 2)
    return {"score": score, "band": _band(score), "status": "ok", "confidence": conf,
            "provisional": m["n"] < WARMUP_EVENTS, "drivers": drivers}


def _site_daily(events: list[dict], host: str, now_events: list[dict], cur_m: dict) -> dict:
    base_empty = {"status": "insufficient", "score": None, "band": "insufficient",
                  "samples": 0, "confidence": 0.0, "drivers": []}
    if not host:
        return {**base_empty, "reason": "no_site"}
    if not now_events:
        return base_empty
    try:
        cutoff = min(e["ts"] for e in now_events)
        tail = max(e["ts"] for e in now_events)
        base = [e for e in events if e.get("host") == host and e["ts"] < cutoff
                and (tail - e["ts"]) <= BASELINE_MAX_AGE_S and e["ts"] >= (tail - BASELINE_MAX_AGE_S)]
    except (KeyError, TypeError):
        base = []
    if len(base) < SITE_MIN_EVENTS:
        return {**base_empty, "samples": len(base)}
    bm = _metrics(base)
    if len(bm["intervals"]) < SITE_MIN_INTERVALS or bm["median_interval"] is None or cur_m["median_interval"] is None:
        return {**base_empty, "samples": len(base)}
    drivers: list[str] = []
    penalty = 0.0
    # 相对自身日常基线：突然变快
    ratio = cur_m["median_interval"] / bm["median_interval"] if bm["median_interval"] > 0 else None
    if ratio is not None and ratio < 0.5:
        penalty += 25.0 * min(1.0, (0.5 - ratio) / 0.5)
        drivers.append("pace_vs_site")
    elif ratio is not None and ratio > 4.0:
        penalty += 8.0
        drivers.append("pace_vs_site")
    if cur_m["interval_cv"] is not None and bm["interval_cv"] is not None and bm["interval_cv"] >= 0.35:
        if cur_m["interval_cv"] < max(0.18, bm["interval_cv"] * 0.45):
            penalty += 15.0
            drivers.append("regular_vs_site")
    if cur_m["duration_cv"] is not None and bm["duration_cv"] is not None and bm["duration_cv"] >= 0.18:
        if cur_m["duration_cv"] < max(0.05, bm["duration_cv"] * 0.4):
            penalty += 10.0
            drivers.append("duration_regular_vs_site")
    if bm["unique_actions"] >= 3 and cur_m["unique_actions"] < max(2, bm["unique_actions"] * 0.5):
        penalty += 10.0
        drivers.append("monotony_vs_site")
    if cur_m["challenge_events"] > 0 and bm["challenge_events"] == 0:
        penalty += 20.0
        drivers.append("challenge_vs_site")
    score = _round(_clamp(100.0 - penalty), 1)
    conf = _round(min(0.95, 0.35 + len(base) / 40.0), 2)
    return {"status": "ok", "score": score, "band": _band(score), "samples": len(base),
            "confidence": conf, "drivers": drivers}


def _vendor_sources(m: dict, daily: dict) -> tuple[list[dict], dict]:
    daily_score = daily.get("score")
    base_behavior = None
    if daily_score is not None:
        base_behavior = 100.0 - float(daily_score)
    signals = set(m.get("signals") or [])
    sources: list[dict] = []
    for spec in _VENDORS:
        observed_evidence = [sig for sig in sorted(signals) if sig in spec["observed"]]
        generic_evidence = [sig for sig in sorted(signals) if sig in spec["generic"]]
        evidence = observed_evidence + [g for g in generic_evidence if g not in observed_evidence]
        if base_behavior is None and not evidence:
            sources.append({
                "source": spec["source"], "name": spec["name"], "score": None, "label": spec["prefix"] + "_unknown",
                "band": "insufficient", "confidence": 0.0, "observed": False, "evidence": [],
            })
            continue
        risk = 0.0
        if base_behavior is not None:
            risk += base_behavior * float(spec["behavior_weight"])
        evidence_pen = 0.0
        for sig in observed_evidence:
            evidence_pen += float(spec["observed"][sig])
        for sig in generic_evidence:
            evidence_pen += float(spec["generic"][sig])
        risk += min(55.0, evidence_pen)
        score = _round(_clamp(100.0 - min(90.0, risk)), 1)
        prefix = spec["prefix"]
        if score < LOW_SCORE:
            label = prefix + "_low"
        elif score < WARN_SCORE:
            label = prefix + "_mid"
        else:
            label = prefix + "_ok"
        conf = float(spec.get("confidence") or 0.5)
        if evidence:
            conf = min(0.95, conf + 0.25)
        if daily.get("confidence"):
            conf = min(0.95, conf + 0.1 * float(daily["confidence"]))
        sources.append({
            "source": spec["source"], "name": spec["name"], "score": score, "label": label,
            "band": _band(score), "confidence": _round(conf, 2),
            "observed": bool(observed_evidence), "evidence": evidence,
        })
    # strict = 所有来源的最严合集（包括 daily）；任何来源低分都会拉低 strict
    candidates = [(s["source"], s["score"]) for s in sources if s.get("score") is not None]
    if daily_score is not None:
        candidates.append(("daily", float(daily_score)))
    if not candidates:
        strict = {"score": None, "band": "insufficient", "worst_source": None, "observed": [],
                  "method": "local_surrogate"}
    else:
        worst_src, worst_val = min(candidates, key=lambda x: x[1])
        strict = {"score": _round(worst_val, 1), "band": _band(worst_val), "worst_source": worst_src,
                  "observed": sorted({s["source"] for s in sources if s.get("observed")}),
                  "method": "local_surrogate"}
    return sources, strict


def _labels(sources: list[dict]) -> list[dict]:
    """只输出需要模型注意的来源标注（低分或实际观测到信号），保留原始来源类别。"""
    out = []
    for s in sources:
        if s.get("label") in ("cf_low", "akamai_low", "datadome_low", "recaptcha_low", "hcaptcha_low", "waf_low") \
                or s.get("observed"):
            out.append({"source": s["source"], "label": s["label"], "score": s.get("score"),
                        "evidence": s.get("evidence") or []})
    return out


def snapshot(profile: str | None = None, url: str | None = None, host: str | None = None,
             now: float | None = None) -> dict:
    """计算当前拟人度三组分数；纯读取，不修改 last_seen。"""
    now = time.time() if now is None else float(now)
    all_events = _load_events()
    if profile:
        events = [e for e in all_events if e.get("profile") == profile]
    else:
        events = list(all_events)
    site_key = _norm_host(url=url, host=host)
    if not site_key and events:
        for e in reversed(events):
            if e.get("host"):
                site_key = e["host"]
                break
    recent = [e for e in events if now - LOOKBACK_S <= e["ts"] <= now + 60.0]
    if len(recent) > WINDOW:
        recent = recent[-WINDOW:]
    m = _metrics(recent)
    daily_generic = _generic_daily(m)
    site = _site_daily(events, site_key, recent, m)
    if site.get("status") == "ok" and site.get("score") is not None:
        g = daily_generic.get("score")
        if g is not None:
            # 站点特化有足够样本时，取通用与站点二者的保守加权
            daily_score = _round(0.6 * g + 0.4 * float(site["score"]), 1)
        else:
            daily_score = site["score"]
    else:
        daily_score = daily_generic.get("score")
    daily = {
        "score": daily_score,
        "band": _band(daily_score),
        "generic": daily_generic.get("score"),
        "generic_band": daily_generic.get("band"),
        "site": site.get("score"),
        "site_status": site.get("status"),
        "site_band": site.get("band"),
        "site_samples": site.get("samples", 0),
        "site_confidence": site.get("confidence", 0.0),
        "confidence": daily_generic.get("confidence", 0.0),
        "provisional": bool(daily_generic.get("provisional")),
        "drivers": sorted(set((daily_generic.get("drivers") or []) + (site.get("drivers") or []))),
    }
    # 三组分数常驻：分源分始终吃当前完整 daily（含站点特化），不再只在出现挑战信号后才计算
    sources, strict = _vendor_sources(m, daily)
    # 站点分也参与 strict 的最严合集（不改变 sources 的来源语义）
    if site.get("status") == "ok" and site.get("score") is not None:
        if strict.get("score") is None or float(site["score"]) < float(strict["score"]):
            strict["score"] = _round(float(site["score"]), 1)
            strict["band"] = _band(strict["score"])
            strict["worst_source"] = "daily.site"
    return {
        "ok": True,
        "experimental": EXPERIMENTAL,
        "local_only": LOCAL_ONLY,
        "always_on": True,
        "evaluated_at": _now_iso(now),
        "profile": profile,
        "site": site_key or None,
        "window_s": LOOKBACK_S,
        "samples": {"events": len(events), "window_events": len(recent), "site_baseline": site.get("samples", 0)},
        "scores": {
            "strict": strict,
            "daily": daily,
            "sources": sources,
            "labels": _labels(sources),
        },
        "privacy": {"local_only": True, "network": False, "telemetry": False, "experimental": True},
        "disclaimer": {"zh": DISCLAIMER},
    }


# ---------- 变化告警（只给管家注入，不每回合输出） ----------

def _load_state() -> dict:
    p = state_path()
    if not p.exists():
        return {"v": SCHEMA_VERSION, "profiles": {}}
    try:
        d = json.loads(p.read_text(encoding="utf-8"))
        if isinstance(d, dict) and isinstance(d.get("profiles"), dict):
            return d
    except (OSError, ValueError, TypeError):
        _log_ignore(__name__, "line 652")
    return {"v": SCHEMA_VERSION, "profiles": {}}


def _save_state(doc: dict):
    try:
        p = state_path()
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps(doc, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(p)
    except (OSError, TypeError, ValueError):
        _log_ignore(__name__, "line 664")


def _build_alert(snap: dict, prev: dict | None, triggers: list[str]) -> dict:
    sc = snap.get("scores") or {}
    strict = sc.get("strict") or {}
    daily = sc.get("daily") or {}
    labels = _labels_compact(snap)
    prev_scores = (prev or {}).get("scores") or {}
    delta = {}
    for k in ("strict", "daily", "generic", "site"):
        cur = strict.get("score") if k == "strict" else (daily.get(k) if k != "daily" else daily.get("score"))
        old = prev_scores.get(k)
        if cur is not None and old is not None:
            delta[k] = _round(float(cur) - float(old), 1)
    lowest = strict.get("score")
    level = "critical" if (lowest is not None and lowest < 40) else "warn"
    src_txt = "、".join([f"{x.get('label')}" + (f"({','.join(x.get('evidence') or [])})" if x.get("evidence") else "") for x in labels[:2]])
    ver = []
    for k in ("daily", "strict"):
        if k in delta:
            ver.append(f"{k} {delta[k]:+g}")
    msg = "拟人度变化"
    if ver:
        msg += "：" + "，".join(ver)
    elif triggers:
        msg += "：" + ",".join(triggers[:2])
    if src_txt:
        msg += f"；来源 {src_txt}"
    if strict.get("score") is not None:
        msg += f"；最严 {strict['score']}/{strict.get('worst_source') or '-'}"
    if daily.get("score") is not None:
        site_txt = daily.get("site") if daily.get("site") is not None else f"不足({daily.get('site_status')})"
        msg += f"，日常 {daily['score']}（通用 {daily.get('generic')}，站点 {site_txt}）"
    suggest = "降低操作频率、增加自然停顿与滚动；先处理来源挑战/限流"
    if "challenge_seen" not in (daily.get("drivers") or []) and "cf_challenge" not in str(labels):
        suggest = "降低操作频率并增加自然停顿/滚动，关注来源标注变化"
    return {
        "level": level,
        "experimental": True,
        "strict": {k: strict.get(k) for k in ("score", "band", "worst_source") if strict.get(k) is not None},
        "daily": {k: daily.get(k) for k in ("score", "band", "generic", "site", "site_status") if daily.get(k) is not None},
        "labels": labels,
        "delta": delta,
        "why": triggers[:6],
        "msg": msg,
        "suggest": suggest,
    }


def check_alert(profile: str | None = None, url: str | None = None, host: str | None = None,
                now: float | None = None) -> dict | None:
    """检测显著变化；有变化返回管家提示并更新 last_seen，无变化/冷启动返回 None。"""
    if not enabled():
        return None
    now = time.time() if now is None else float(now)
    snap = snapshot(profile=profile, url=url, host=host, now=now)
    sc = snap.get("scores") or {}
    strict, daily = sc.get("strict") or {}, sc.get("daily") or {}
    labels = _labels_compact(snap)
    cur = {
        "ts": round(now, 3),
        "strict": strict.get("score"), "daily": daily.get("score"),
        "generic": daily.get("generic"), "site": daily.get("site"),
        "labels": _label_sig(labels),
        "observed": sorted({x.get("source") for x in (sc.get("labels") or []) if x.get("evidence")}),
    }
    key = profile or "*"
    with _LOCK:
        doc = _load_state()
        prev = (doc.get("profiles") or {}).get(key)
        if cur["strict"] is None and cur["daily"] is None:
            return None
        triggers: list[str] = []
        prev_scores = (prev or {}).get("scores") or {}
        hard_observed = bool(cur["observed"] or any(
            (x.get("evidence") or []) for x in (sc.get("labels") or [])))
        if prev:
            for k in ("strict", "daily", "generic", "site"):
                a, b = prev_scores.get(k), cur.get(k)
                if a is not None and b is not None and float(b) <= float(a) - DROP_ALERT:
                    triggers.append(f"drop_{k}")
            for k in ("strict", "daily"):
                a, b = prev_scores.get(k), cur.get(k)
                if a is not None and b is not None and float(a) >= LOW_SCORE > float(b):
                    triggers.append(f"cross_low_{k}")
            old_labels = set(prev.get("labels") or [])
            new_low = [x.get("label") for x in (sc.get("labels") or [])
                       if x.get("label") and x.get("label") not in old_labels
                       and (x.get("evidence") or str(x.get("label", "")).endswith("_low"))]
            if new_low:
                triggers.append("new_" + new_low[0])
            if hard_observed and not (prev.get("observed") or []):
                triggers.append("new_observed")
        else:
            # 冷启动：正常操作不提示；只有首次就出现实际挑战/封禁信号才提示
            if hard_observed:
                triggers.append("observed_on_start")
        if triggers:
            # 冷却期内同一 profile 不重复通知（仍更新 last_seen）
            last_alert = _safe_float(prev.get("alerted_at") if prev else 0, 0.0)
            alert = None
            if now - last_alert >= COOLDOWN_S:
                alert = _build_alert(snap, prev, triggers)
        else:
            alert = None
        prev_for_state = prev or {}
        prev_for_state.update({
            "ts": cur["ts"], "scores": {k: cur.get(k) for k in ("strict", "daily", "generic", "site")},
            "labels": cur["labels"], "observed": cur["observed"],
        })
        if alert is not None:
            prev_for_state["alerted_at"] = cur["ts"]
        doc.setdefault("v", SCHEMA_VERSION)
        doc.setdefault("profiles", {})[key] = prev_for_state
        _append_history(doc, key, snap, now)
        _save_state(doc)
    return alert


def status() -> dict:
    evs = _load_events()
    return {
        "ok": True,
        "experimental": EXPERIMENTAL,
        "enabled": enabled(),
        "local_only": LOCAL_ONLY,
        "explicit_env": "BK_HUMANITY" if os.environ.get("BK_HUMANITY") is not None else None,
        "dir": str(data_dir()),
        "events_file": str(events_path()),
        "events": len(evs),
        "state_file": str(state_path()),
        "history_count": len(_load_state().get("history") or []),
        "history_max": HISTORY_MAX,
        "thresholds": {"drop_alert": DROP_ALERT, "low_score": LOW_SCORE, "warn_score": WARN_SCORE,
                       "window": WINDOW, "lookback_s": LOOKBACK_S, "site_min_events": SITE_MIN_EVENTS,
                       "min_events": MIN_EVENTS, "warmup_events": WARMUP_EVENTS},
        "scoring": {
            "strict": "所有来源（Cloudflare/Akamai/DataDome/reCAPTCHA/hCaptcha/通用 WAF）与日常分的最严合集，本地代理规则；随每次动作常驻计算",
            "sources": "保留来源类别的分源分与标签（如 cf_low / recaptcha_low）；始终由当前完整 daily 计算，不等待风控信号才开启",
            "daily": "基于本地真实操作节奏/动作多样性/挑战与失败信号的日常拟人度，含 generic 与 site 两个子分；首条动作起给出 provisional 分，3 条起稳定",
            "note": "strict/sources 不是厂商官方评分；站点特化样本不足返回 insufficient，不用假数据补分；通用分样本 <3 时明确标 provisional 并降置信。",
        },
        "privacy": dict(PRIVACY_CONTRACT),
        "disclaimer": {"zh": DISCLAIMER},
        "hint": ("三组分数随每次动作常驻计算（第一条动作起 provisional，3 条起稳定），不是遇到风控才开；"
                 "bk humanity score [-p profile] [--url URL] 查看当前分数，bk humanity history [-p profile] 查看本地历史趋势；"
                 "只有显著变化或来源告警才由管家提示。"),
    }


def clear(yes: bool = False) -> dict:
    if not yes:
        return {"ok": False, "code": "CONFIRM_REQUIRED",
                "error": "清理拟人度本地事件与状态需要显式 --yes"}
    removed = []
    for p in (events_path(), state_path()):
        try:
            if p.exists():
                p.unlink()
                removed.append(str(p))
        except OSError:
            _log_ignore(__name__, "line 826")
    return {"ok": True, "experimental": EXPERIMENTAL, "removed": removed, "local_only": True}
