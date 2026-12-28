"""browserkit 本地策略遥测（Local Policy Telemetry, v1.17）。

设计边界 / Design boundaries
----------------------------
- **默认关闭（opt-in, default off）**：只有显式执行 ``bk telemetry on``（或设置
  ``BK_TELEMETRY=1``）后，守护进程才会追加本地紧凑事件；不打开就不写遥测文件。
- **纯本地（local-only）**：本模块只使用 Python 标准库与本地文件，不导入/不调用任何网络库，
  没有上报端点、没有仓库上传、没有 ``urllib``/``requests``/socket 代码路径。
  用户想分享分析结果时，必须自己手动导出（由用户自行控制）。
- **只用于自我优化（self-tuning only）**：报告用于让用户发现自己的高频失败点、高步数流程、
  站点规则可能失效的域名、以及指纹趋势，从不用于对他人画像、监控或自动化决策。
- **非隐私白名单（minimal non-sensitive whitelist）**：遥测事件只保存动作名、时间、耗时、
  成功/失败、错误码、回执大小（成本代理）、步骤数、引擎/模式、仅主机名、规则 id 与布尔标记；
  **绝不保存** URL 路径/查询串、页面标题、正文、选择器、输入值、Cookie、凭据、备注或错误原文。
- **报告可无采集运行**：未开启遥测时，``report()`` 仍可按需只读汇总已有的本地 journal 与
  指纹历史（不写新文件）；开启后则使用紧凑事件文件，避免重复保存原始回执。
"""
from __future__ import annotations
from .log_utils import ignore as _log_ignore
import hashlib
import json
import os
import re
import time
from collections import defaultdict
from datetime import datetime
from pathlib import Path

from . import engine_health, journal, paths

SCHEMA_VERSION = 1
DEFAULT_DAYS = 14
MAX_DAYS = 3650
MAX_EVENTS = 20000
MAX_BYTES = 8 * 1024 * 1024
TRIM_KEEP = 5000
STALE_MIN_FAILURES = 2
STALE_MIN_ACTIONS = 2
STALE_FAIL_RATE = 30.0
HIGH_STEP_THRESHOLD = 15.0
FINGERPRINT_LOW_SCORE = 60.0

EVENT_FIELDS = (
    "ts", "time", "kind", "action", "ok", "code", "duration_ms", "receipt_bytes",
    "step", "run", "engine", "mode", "host", "rule_id", "rule_applied",
    "blocked", "confirmed_irreversible", "challenge", "has_next_action",
)
NEVER_STORED = [
    "url_path", "url_query", "url_fragment", "page_title", "page_text", "html", "selectors",
    "input_values", "form_values", "cookies", "local_storage", "credentials", "tokens",
    "passwords", "notes", "error_messages", "filenames", "download_paths", "profile_names",
    "run_id_raw", "receipt_body",
]
PRIVACY_CONTRACT = {
    "local_only": True,
    "network": False,
    "upload": False,
    "repo_upload": False,
    "default_enabled": False,
    "opt_in": True,
    "manual_export_only": True,
    "stores_raw_content": False,
    "stores_raw_urls": False,
    "stores_inputs": False,
    "stores_cookies": False,
    "stores_credentials": False,
    "event_fields": list(EVENT_FIELDS),
    "never_stored": list(NEVER_STORED),
}

DISCLAIMER_ZH = (
    "免责声明：策略遥测默认关闭，只有你在本机显式开启后才记录紧凑的非隐私统计；它只在本机运行和保存，"
    "不联网、不上传、不向任何仓库或第三方回传数据，也没有任何自动共享路径。报告仅用于帮助你根据自己的"
    "本地数据优化个人自动化流程、排查站点规则与引擎健康度，不构成对任何第三方的画像、监控、预测或自动化"
    "决策，也不保证规则/指纹/回执建议一定准确或适用于所有站点。遥测事件不保存 URL 路径/查询串、页面标题、"
    "正文、选择器、输入值、Cookie、凭据、备注、文件名或错误原文；你可以随时关闭或清理本地遥测文件。"
    "请遵守目标站点条款与适用法律，仅在你拥有或获授权的环境使用 browserkit；不得用本功能规避登录、验证码、"
    "访问控制、付费墙、风控或限流机制。是否开启、使用、保留或手动导出完全由你自主决定并自行承担相应责任。"
)
DISCLAIMER_EN = (
    "Disclaimer: policy telemetry is OFF by default and only records compact, non-sensitive counters on your "
    "machine after you explicitly enable it. It runs and stays strictly local: no network calls, no upload, no "
    "repository or third-party reporting, and no automatic sharing path. Reports exist only to help you tune your "
    "own automation workflow and diagnose site-rule and engine health from your own local data; they are not "
    "profiling, monitoring, predictive, or automated decisions about others, and suggestions about rules, "
    "fingerprints, or receipts are heuristic and not guaranteed to be accurate or suitable for every site. "
    "Telemetry events never store URL paths/queries, page titles, page text, selectors, input values, cookies, "
    "credentials, notes, filenames, or raw error messages. You may disable or clear local telemetry at any time. "
    "Follow target-site terms and applicable law, and use browserkit only on sites and accounts you own or are "
    "authorized to automate. Do not use this feature to bypass login, CAPTCHA, access controls, paywalls, risk "
    "controls, or rate limits. Enabling, using, retaining, or manually exporting data is entirely your choice "
    "and responsibility."
)

_TRUTHY = {"1", "true", "yes", "on", "y", "enabled"}
_FALSY = {"0", "false", "no", "off", "n", "disabled"}
_TOKEN_RE = re.compile(r"[^A-Za-z0-9_.+-]+")
_HOST_RE = re.compile(r"^[a-z0-9.-]{1,253}$")
_RULE_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{1,63}$")
_RUN_RE = re.compile(r"^[0-9a-f]{12}$")


def telemetry_dir() -> Path:
    custom = os.environ.get("BK_TELEMETRY_DIR")
    return Path(custom).expanduser() if custom else (paths.DATA_DIR / "telemetry")


def config_path() -> Path:
    return telemetry_dir() / "config.json"


def events_path() -> Path:
    return telemetry_dir() / "events.jsonl"


def _now_iso(ts: float | None = None) -> str:
    return datetime.fromtimestamp(time.time() if ts is None else ts).astimezone().isoformat(timespec="seconds")


def _default_config() -> dict:
    return {
        "v": SCHEMA_VERSION,
        "enabled": False,
        "updated_at": None,
        "local_only": True,
        "network": False,
        "upload": False,
        "repo_upload": False,
    }


def _read_config_raw() -> dict:
    p = config_path()
    if not p.exists():
        return _default_config()
    try:
        doc = json.loads(p.read_text(encoding="utf-8"))
        if isinstance(doc, dict):
            base = _default_config()
            base.update(doc)
            base["v"] = SCHEMA_VERSION
            raw_enabled = base.get("enabled")
            base["enabled"] = (raw_enabled is True or raw_enabled == 1
                               or str(raw_enabled).strip().lower() in _TRUTHY)
            base["local_only"] = True
            base["network"] = False
            base["upload"] = False
            base["repo_upload"] = False
            return base
    except Exception:
        _log_ignore(__name__, "line 151")
    return _default_config()


def _atomic_write(doc: dict) -> Path:
    p = config_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(p.suffix + ".tmp")
    tmp.write_text(json.dumps(doc, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(p)
    return p


def _env_override() -> bool | None:
    raw = os.environ.get("BK_TELEMETRY")
    if raw is None or not str(raw).strip():
        return None
    val = str(raw).strip().lower()
    if val in _TRUTHY:
        return True
    if val in _FALSY:
        return False
    return None


def enabled() -> bool:
    """遥测开关：环境变量 BK_TELEMETRY 优先，否则读本地 config；默认 False。"""
    env = _env_override()
    if env is not None:
        return env
    return bool(_read_config_raw().get("enabled")) is True


def set_enabled(flag: bool) -> dict:
    """显式打开/关闭本地遥测。只写本地 config，不发起任何网络请求。"""
    prev = bool(_read_config_raw().get("enabled")) is True
    doc = _read_config_raw()
    doc.update({
        "v": SCHEMA_VERSION,
        "enabled": bool(flag),
        "updated_at": _now_iso(),
        "local_only": True,
        "network": False,
        "upload": False,
        "repo_upload": False,
    })
    _atomic_write(doc)
    st = status()
    st["changed"] = prev != bool(flag)
    st["note"] = (
        "遥测已在本机开启：仅追加紧凑非隐私事件，不联网、不上传；可用 bk telemetry off 关闭。"
        if flag else
        "遥测已关闭：不再记录新事件；已有本地遥测文件保留，可用 bk telemetry clear --yes 清理。"
    )
    return st


def _safe_token(value, limit: int = 48) -> str:
    raw = str(value or "").strip()
    if not raw:
        return ""
    cleaned = _TOKEN_RE.sub("", raw)[:limit]
    return cleaned


def _safe_host(value) -> str:
    """从 URL 或裸主机名中只提取主机名（小写、去掉 www. 与端口/路径/查询串）。"""
    raw = str(value or "").strip()
    if not raw:
        return ""
    s = raw
    if "://" in s:
        s = s.split("://", 1)[1]
    elif s.startswith("//"):
        s = s[2:]
    s = s.split("/", 1)[0].split("?", 1)[0].split("#", 1)[0]
    if "@" in s:
        s = s.rsplit("@", 1)[1]
    if s.startswith("["):
        s = s.split("]", 1)[0].lstrip("[")
    else:
        s = s.split(":", 1)[0]
    host = s.lower().strip(".")
    if host.startswith("www."):
        host = host[4:]
    if not host or len(host) > 253 or not _HOST_RE.match(host):
        return ""
    return host


def _safe_host_from_url(url) -> str:
    return _safe_host(url)


def _safe_engine(value) -> str:
    v = str(value or "").strip().lower()
    return v if v in ("camoufox", "chromium") else ""


def _safe_mode(value) -> str:
    v = str(value or "").strip().lower()
    return v if v in ("eco", "lite", "heavy") else ""


def _run_hash(run_id) -> str:
    raw = str(run_id or "").strip()
    if not raw:
        return ""
    return hashlib.sha256(("bk-telemetry:" + raw).encode("utf-8")).hexdigest()[:12]


def _safe_bool(value) -> bool:
    if isinstance(value, bool):
        return value
    if value is None:
        return False
    return str(value).strip().lower() in _TRUTHY


def _safe_float(value, digits: int = 1) -> float:
    try:
        v = float(value)
        if v != v or v < 0 or v in (float("inf"), float("-inf")):
            return 0.0
        return round(v, digits)
    except Exception:
        return 0.0


def _safe_int(value, default: int = 0) -> int:
    try:
        return max(0, int(value))
    except Exception:
        return default


def _json_bytes(obj) -> int:
    try:
        return len(json.dumps(obj, ensure_ascii=False, default=str).encode("utf-8"))
    except Exception:
        try:
            return len(str(obj).encode("utf-8"))
        except Exception:
            return 0


def _sanitize_event(event: dict) -> dict:
    """只保留白名单字段并做类型归一化；任何未知/敏感字段直接丢弃。"""
    if not isinstance(event, dict):
        return {}
    now = time.time()
    ts = _safe_float(event.get("ts"), 3) or round(now, 3)
    kind = str(event.get("kind") or "action").strip().lower()
    if kind not in ("action", "open", "close"):
        kind = "action"
    out = {
        "ts": ts,
        "time": str(event.get("time") or _now_iso(ts))[:40],
        "kind": kind,
        "action": _safe_token(event.get("action"), 40) or "unknown",
        "ok": bool(event.get("ok")) if isinstance(event.get("ok"), bool) else (
            None if event.get("ok") is None else _safe_bool(event.get("ok"))
        ),
        "duration_ms": _safe_float(event.get("duration_ms")),
        "receipt_bytes": _safe_int(event.get("receipt_bytes")),
        "step": _safe_int(event.get("step")),
        "engine": _safe_engine(event.get("engine")),
        "mode": _safe_mode(event.get("mode")),
        "host": _safe_host_from_url(event.get("host")),
        "rule_id": _safe_token(event.get("rule_id"), 64) if _RULE_RE.match(_safe_token(event.get("rule_id"), 64)) else "",
        "rule_applied": _safe_bool(event.get("rule_applied")),
        "blocked": _safe_bool(event.get("blocked")),
        "confirmed_irreversible": _safe_bool(event.get("confirmed_irreversible")),
        "challenge": _safe_bool(event.get("challenge")),
        "has_next_action": _safe_bool(event.get("has_next_action")),
    }
    code = _safe_token(event.get("code"), 64)
    if code:
        out["code"] = code
    run = str(event.get("run") or "").strip().lower()
    if run and _RUN_RE.match(run):
        out["run"] = run
    return {k: v for k, v in out.items() if k in EVENT_FIELDS and v not in (None, "")}


def _append_event(event: dict) -> dict:
    if not enabled():
        return {"ok": True, "recorded": False, "reason": "telemetry_disabled", "enabled": False}
    clean = _sanitize_event(event)
    if not clean:
        return {"ok": False, "recorded": False, "reason": "empty_event"}
    p = events_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    line = json.dumps(clean, ensure_ascii=False, separators=(",", ":")) + "\n"
    try:
        with p.open("a", encoding="utf-8") as f:
            f.write(line)
        try:
            if p.stat().st_size > MAX_BYTES:
                lines = p.read_text(encoding="utf-8", errors="ignore").splitlines()
                keep = lines[-TRIM_KEEP:]
                tmp = p.with_suffix(p.suffix + ".tmp")
                tmp.write_text("\n".join(keep) + ("\n" if keep else ""), encoding="utf-8")
                tmp.replace(p)
        except Exception:
            _log_ignore(__name__, "line 356")
        return {"ok": True, "recorded": True, "enabled": True, "bytes": len(line.encode("utf-8"))}
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "recorded": False, "error": f"{type(e).__name__}: {e}"}


def record_event(event: dict) -> dict:
    """追加一条已脱敏的白名单事件（遥测关闭时不写盘）。"""
    return _append_event(event)


def observe_action(profile: str, action: str, params: dict | None, res, duration_ms: float,
                   session=None, kind: str = "action", run_id: str | None = None) -> dict:
    """从一次动作/打开的回执派生紧凑遥测事件；关闭时立即返回，不写盘。"""
    if not enabled():
        return {"ok": True, "recorded": False, "reason": "telemetry_disabled", "enabled": False}
    ss = res if isinstance(res, dict) else {}
    params = params if isinstance(params, dict) else {}
    url = ss.get("url") or ss.get("last_nav") or params.get("url")
    if not url and session is not None:
        try:
            url = getattr(getattr(session, "page", None), "url", None)
        except Exception:
            url = None
    host = _safe_host_from_url(url)
    rule = ss.get("site_rule") if isinstance(ss.get("site_rule"), dict) else None
    if not rule and session is not None and host:
        try:
            prev = getattr(session, "last_site_rule", None)
            prev_url = getattr(session, "_site_rule_url", "")
            if isinstance(prev, dict) and prev_url and _safe_host_from_url(prev_url) == host:
                rule = prev
        except Exception:
            rule = None
    rule_id = str((rule or {}).get("id") or "")
    rule_applied = bool((rule or {}).get("applied")) if rule else False
    code = _safe_token(ss.get("code"), 64)
    if not code and ss.get("ok") is False:
        code = "ERROR"
    if not run_id:
        run_id = ss.get("run_id")
        if not run_id and session is not None:
            try:
                run_id = (journal.get_run(session) or {}).get("id")
            except Exception:
                run_id = None
    step = 0
    if session is not None:
        try:
            step = _safe_int((journal.get_run(session) or {}).get("steps"))
        except Exception:
            step = 0
    if not step and ss.get("step") is not None:
        step = _safe_int(ss.get("step"))
    engine = _safe_engine(ss.get("engine")) or _safe_engine(getattr(session, "engine_kind", None))
    mode = _safe_mode(ss.get("runtime_mode") or ss.get("mode")) or _safe_mode(getattr(session, "runtime_mode", None))
    summary = ss.get("summary") if isinstance(ss.get("summary"), dict) else {}
    challenge = bool(ss.get("challenge") or ss.get("captcha_alert") or summary.get("captcha_alert")
                     or code in ("CHALLENGE", "CAPTCHA", "CHALLENGE_REQUIRED"))
    blocked = bool(ss.get("blocked") or summary.get("blocked")
                   or code in ("CONFIRMATION_REQUIRED", "CONFIRM_INVALID", "HALTED_ENV_CHANGED",
                               "CONFIRM_YES_REQUIRED", "CONFIRM_NOT_FOUND"))
    event = {
        "ts": round(time.time(), 3),
        "time": _now_iso(),
        "kind": kind,
        "action": action,
        "ok": ss.get("ok") if isinstance(ss.get("ok"), bool) else (False if ss.get("ok") is False else True),
        "code": code,
        "duration_ms": duration_ms,
        "receipt_bytes": _json_bytes(ss),
        "step": step,
        "run": _run_hash(run_id),
        "engine": engine,
        "mode": mode,
        "host": host,
        "rule_id": rule_id,
        "rule_applied": rule_applied,
        "blocked": blocked,
        "confirmed_irreversible": bool(ss.get("confirmed_irreversible")),
        "challenge": challenge,
        "has_next_action": bool(ss.get("next_action") or summary.get("next_action")),
    }
    return _append_event(event)


def _line_count_and_bytes() -> tuple[int, int]:
    p = events_path()
    if not p.exists():
        return 0, 0
    try:
        size = p.stat().st_size
    except Exception:
        size = 0
    count = 0
    try:
        for ln in p.read_text(encoding="utf-8", errors="ignore").splitlines():
            ln = ln.strip()
            if not ln:
                continue
            try:
                if isinstance(json.loads(ln), dict):
                    count += 1
            except Exception:
                _log_ignore(__name__, "line 460"); continue
    except Exception:
        _log_ignore(__name__, "line 462")
    return count, size


def load_events(days: int | None = None, now: float | None = None) -> list[dict]:
    """读取本地遥测事件（新→旧？返回按时间升序），跳过损坏行。"""
    p = events_path()
    if not p.exists():
        return []
    until = time.time() if now is None else float(now)
    since = None
    if days is not None:
        d = max(1, min(int(days), MAX_DAYS))
        since = until - d * 86400.0
    out = []
    try:
        for ln in p.read_text(encoding="utf-8", errors="ignore").splitlines():
            ln = ln.strip()
            if not ln:
                continue
            try:
                e = json.loads(ln)
            except Exception:
                _log_ignore(__name__, "line 485"); continue
            if not isinstance(e, dict):
                continue
            ts = _safe_float(e.get("ts"), 3)
            if not ts:
                continue
            if since is not None and ts < since:
                continue
            if ts > until + 1.0:
                continue
            out.append(_sanitize_event(e))
    except Exception:
        return []
    out.sort(key=lambda e: float(e.get("ts") or 0))
    return out


def clear_events(yes: bool = False) -> dict:
    """清理本地遥测事件；必须显式 yes，避免误删。"""
    p = events_path()
    if not yes:
        return {
            "ok": False, "code": "CONFIRM_REQUIRED", "enabled": enabled(),
            "error": "清理本地遥测事件需要显式确认 --yes",
            "hint": "bk telemetry clear --yes",
            "local_only": True, "network": False, "upload": False,
        }
    count, size = _line_count_and_bytes()
    try:
        if p.exists():
            p.unlink()
        return {"ok": True, "cleared": True, "events_removed": count, "bytes_removed": size,
                "path": str(p), "local_only": True, "network": False, "upload": False}
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": f"{type(e).__name__}: {e}", "path": str(p)}


def status() -> dict:
    count, size = _line_count_and_bytes()
    return {
        "ok": True,
        "enabled": enabled(),
        "default_enabled": False,
        "env_override": _env_override(),
        "config": str(config_path()),
        "events_file": str(events_path()),
        "events_count": count,
        "events_bytes": size,
        "storage_dir": str(telemetry_dir()),
        "local_only": True,
        "network": False,
        "upload": False,
        "repo_upload": False,
        "privacy": dict(PRIVACY_CONTRACT),
        "note": "默认关闭；仅本地保存；不联网、不上传、不回传任何仓库；由你自行决定是否开启或清理。",
        "disclaimer": {"zh": DISCLAIMER_ZH, "en": DISCLAIMER_EN},
    }


# ---------------------------------------------------------------------------
# Report / local policy insights
# ---------------------------------------------------------------------------
def _journal_to_event(entry: dict) -> dict | None:
    """把 journal 条目降维为遥测事件形状；只读取白名单非隐私字段。"""
    if not isinstance(entry, dict) or entry.get("source") == "cli":
        return None
    kind = str(entry.get("kind") or "").strip().lower()
    if kind not in ("action", "open", "close", "v1"):
        return None
    if kind == "v1":
        kind = "action"
    receipt = entry.get("receipt") if isinstance(entry.get("receipt"), dict) else {}
    summary = entry.get("summary") if isinstance(entry.get("summary"), dict) else {}
    code = _safe_token(entry.get("code"), 64)
    if not code and entry.get("ok") is False:
        code = "ERROR"
    site_rule = receipt.get("site_rule") if isinstance(receipt.get("site_rule"), dict) else {}
    url = entry.get("url") or entry.get("last_nav") or ""
    return _sanitize_event({
        "ts": entry.get("ts") or time.time(),
        "time": entry.get("time") or "",
        "kind": kind,
        "action": entry.get("action") or kind,
        "ok": entry.get("ok"),
        "code": code,
        "duration_ms": entry.get("duration_ms"),
        "receipt_bytes": _json_bytes(receipt),
        "step": entry.get("step") or 0,
        "run": _run_hash(entry.get("run_id")),
        "engine": receipt.get("engine") or summary.get("engine") or "",
        "mode": receipt.get("runtime_mode") or receipt.get("mode")
                or summary.get("runtime_mode") or summary.get("mode") or "",
        "host": _safe_host_from_url(url),
        "rule_id": site_rule.get("id") or "",
        "rule_applied": bool(site_rule.get("applied")),
        "blocked": bool(summary.get("blocked")) or code in (
            "CONFIRMATION_REQUIRED", "CONFIRM_INVALID", "HALTED_ENV_CHANGED",
            "CONFIRM_YES_REQUIRED", "CONFIRM_NOT_FOUND"),
        "confirmed_irreversible": bool(receipt.get("confirmed_irreversible") or summary.get("confirmed_irreversible")),
        "challenge": bool(summary.get("captcha_alert")) or code in ("CHALLENGE", "CAPTCHA", "CHALLENGE_REQUIRED"),
        "has_next_action": bool(summary.get("next_action") or receipt.get("next_action")),
    })


def _rate(part: int, total: int) -> float | None:
    return round(part / total * 100.0, 1) if total else None


def _p95(values: list[float]) -> float:
    if not values:
        return 0.0
    vals = sorted(values)
    idx = max(0, min(len(vals) - 1, int(0.95 * len(vals) + 0.999999) - 1))
    return round(vals[idx], 1)


def _fingerprint_brief() -> dict:
    try:
        s = engine_health.summarize(None)
    except Exception:
        return {"samples": 0, "trend": "unknown", "latest": None, "avg": None, "delta": None}
    latest = s.get("latest") if isinstance(s.get("latest"), dict) else None
    slim_latest = None
    if latest:
        slim_latest = {k: latest.get(k) for k in ("time", "engine", "mode", "score", "grade", "ok", "failed")
                       if latest.get(k) not in (None, "")}
    return {
        "samples": s.get("samples", 0),
        "trend": s.get("trend", "unknown"),
        "avg": s.get("avg"),
        "delta": s.get("delta"),
        "latest": slim_latest,
    }


def _build_report(events: list[dict], days: int, source: str, file_total: int, now: float) -> dict:
    actions = [e for e in events if e.get("kind") == "action"]
    opens = [e for e in events if e.get("kind") == "open"]
    total = len(actions)
    ok = sum(1 for e in actions if e.get("ok") is True)
    fail = sum(1 for e in actions if e.get("ok") is False)
    unknown_ok = total - ok - fail

    runs: dict[str, list[dict]] = defaultdict(list)
    for e in actions:
        if e.get("run"):
            runs[e["run"]].append(e)
    run_steps = [len(v) for v in runs.values()]
    avg_steps = round(sum(run_steps) / len(run_steps), 1) if run_steps else 0.0

    durations = [float(e.get("duration_ms") or 0) for e in actions]
    receipt_sizes = [int(e.get("receipt_bytes") or 0) for e in actions]
    by_action: dict[str, dict] = {}
    by_engine: dict[str, dict] = {}
    codes: dict[str, int] = {}
    hosts: dict[str, dict] = {}
    rules: dict[tuple[str, str], dict] = {}
    for e in actions:
        a = str(e.get("action") or "unknown")
        slot = by_action.setdefault(a, {"count": 0, "ok": 0, "fail": 0, "total_ms": 0.0,
                                        "total_receipt_bytes": 0})
        slot["count"] += 1
        if e.get("ok") is True:
            slot["ok"] += 1
        elif e.get("ok") is False:
            slot["fail"] += 1
        slot["total_ms"] += float(e.get("duration_ms") or 0)
        slot["total_receipt_bytes"] += int(e.get("receipt_bytes") or 0)
        eng = str(e.get("engine") or "unknown")
        es = by_engine.setdefault(eng, {"count": 0, "ok": 0, "fail": 0, "total_ms": 0.0})
        es["count"] += 1
        if e.get("ok") is True:
            es["ok"] += 1
        elif e.get("ok") is False:
            es["fail"] += 1
        es["total_ms"] += float(e.get("duration_ms") or 0)
        if e.get("ok") is False and e.get("code"):
            codes[str(e["code"])] = codes.get(str(e["code"]), 0) + 1
        host = str(e.get("host") or "")
        if host:
            hs = hosts.setdefault(host, {"count": 0, "ok": 0, "fail": 0, "total_ms": 0.0,
                                         "rules": set(), "codes": {}})
            hs["count"] += 1
            if e.get("ok") is True:
                hs["ok"] += 1
            elif e.get("ok") is False:
                hs["fail"] += 1
            hs["total_ms"] += float(e.get("duration_ms") or 0)
            if e.get("rule_id"):
                hs["rules"].add(str(e["rule_id"]))
            if e.get("ok") is False and e.get("code"):
                c = str(e["code"])
                hs["codes"][c] = hs["codes"].get(c, 0) + 1
            rid = str(e.get("rule_id") or "")
            if rid:
                rs = rules.setdefault((host, rid), {"host": host, "rule_id": rid, "count": 0, "ok": 0,
                                                    "fail": 0, "total_ms": 0.0, "codes": {}})
                rs["count"] += 1
                if e.get("ok") is True:
                    rs["ok"] += 1
                elif e.get("ok") is False:
                    rs["fail"] += 1
                rs["total_ms"] += float(e.get("duration_ms") or 0)
                if e.get("ok") is False and e.get("code"):
                    c = str(e["code"])
                    rs["codes"][c] = rs["codes"].get(c, 0) + 1

    for slot in by_action.values():
        c = max(1, slot["count"])
        slot["avg_ms"] = round(slot["total_ms"] / c, 1)
        slot["avg_receipt_bytes"] = round(slot["total_receipt_bytes"] / c)
        slot.pop("total_ms", None)
        slot.pop("total_receipt_bytes", None)
    for slot in by_engine.values():
        c = max(1, slot["count"])
        slot["avg_ms"] = round(slot["total_ms"] / c, 1)
        slot["ok_rate"] = _rate(slot["ok"], slot["count"])
        slot.pop("total_ms", None)

    host_rows = []
    for host, hs in hosts.items():
        c = max(1, hs["count"])
        host_rows.append({
            "host": host,
            "count": hs["count"],
            "fail": hs["fail"],
            "fail_rate": _rate(hs["fail"], hs["count"]),
            "avg_ms": round(hs["total_ms"] / c, 1),
            "rules": sorted(hs["rules"]),
            "failure_codes": dict(sorted(hs["codes"].items(), key=lambda kv: (-kv[1], kv[0]))[:8]),
        })
    host_rows.sort(key=lambda x: (-x["fail_rate"] if x["fail_rate"] is not None else 0, -x["count"], x["host"]))

    rule_rows = []
    stale = []
    for rs in rules.values():
        c = max(1, rs["count"])
        row = {
            "host": rs["host"], "rule_id": rs["rule_id"], "count": rs["count"], "fail": rs["fail"],
            "fail_rate": _rate(rs["fail"], rs["count"]),
            "avg_ms": round(rs["total_ms"] / c, 1),
            "failure_codes": dict(sorted(rs["codes"].items(), key=lambda kv: (-kv[1], kv[0]))[:8]),
        }
        rule_rows.append(row)
        if rs["count"] >= STALE_MIN_ACTIONS and rs["fail"] >= STALE_MIN_FAILURES and (
                (row["fail_rate"] or 0) >= STALE_FAIL_RATE):
            row2 = dict(row)
            row2["reason"] = f"失败 {rs['fail']}/{rs['count']}（{row['fail_rate']}%），达到规则失效候选阈值"
            row2["commands"] = [f"bk site show {rs['rule_id']}", f"bk site validate {rs['rule_id']}",
                                f"bk eco propose --site {rs['host']}"]
            stale.append(row2)
    stale.sort(key=lambda x: (-x["fail"], -(x["fail_rate"] or 0), x["host"], x["rule_id"]))
    rule_rows.sort(key=lambda x: (-x["fail"], x["count"], x["host"], x["rule_id"]))

    fp = _fingerprint_brief()
    recommendations = []
    if stale:
        for s in stale[:5]:
            recommendations.append({
                "id": "site_rule_stale_candidate", "severity": "warn",
                "message": f"站点规则 {s['rule_id']} 在 {s['host']} 上失败率 {s['fail_rate']}%（{s['fail']}/{s['count']}），可能已失效",
                "evidence": {"host": s["host"], "rule_id": s["rule_id"], "actions": s["count"],
                             "failures": s["fail"], "fail_rate": s["fail_rate"],
                             "failure_codes": s["failure_codes"]},
                "commands": s["commands"],
            })
    if total and fail:
        recommendations.append({
            "id": "failure_review", "severity": "warn" if (fail / total) >= 0.2 else "info",
            "message": f"动作失败 {fail}/{total}（成功率 {round(ok / total * 100, 1) if total else 0}%），建议复盘高频失败码",
            "evidence": {"actions": total, "failed": fail, "failure_codes": dict(sorted(codes.items(), key=lambda kv: (-kv[1], kv[0]))[:8])},
            "commands": ["bk logs stats"],
        })
    if avg_steps >= HIGH_STEP_THRESHOLD and len(run_steps) >= 2:
        recommendations.append({
            "id": "high_step_runs", "severity": "info",
            "message": f"平均每个 run 需要 {avg_steps} 步（阈值 {HIGH_STEP_THRESHOLD}），可考虑减少快照/文本开销或拆分流程",
            "evidence": {"runs": len(run_steps), "avg_steps_per_run": avg_steps, "max_steps_per_run": max(run_steps)},
            "commands": ["bk logs stats", "bk snap --no-text"],
        })
    latest = fp.get("latest") if isinstance(fp.get("latest"), dict) else None
    latest_score = latest.get("score") if latest else None
    if fp.get("samples") and (fp.get("trend") == "declining" or (
            latest_score is not None and float(latest_score) < FINGERPRINT_LOW_SCORE)):
        recommendations.append({
            "id": "fingerprint_degraded", "severity": "warn",
            "message": f"指纹自检趋势 {fp.get('trend')}，最新分数 {latest_score}；建议运行引擎健康度检查",
            "evidence": fp,
            "commands": ["bk engine health --check", "bk engine matrix"],
        })

    insights = []
    if not total:
        insights.append("窗口内没有动作遥测样本：可继续保持关闭（按需只读 journal 复盘），或 bk telemetry on 后积累本地事件")
    else:
        insights.append(
            f"动作 {total} 次，成功 {ok}、失败 {fail}，成功率 {round(ok / total * 100, 1)}%；"
            f"平均每 run {avg_steps} 步，平均耗时 {round(sum(durations) / total, 1)}ms（P95 {_p95(durations)}ms）"
        )
        insights.append(
            f"回执大小（成本代理，非 token 计数）平均 {round(sum(receipt_sizes) / total)} 字节，"
            f"最大 {max(receipt_sizes) if receipt_sizes else 0} 字节"
        )
        if codes:
            top_code, top_n = sorted(codes.items(), key=lambda kv: (-kv[1], kv[0]))[0]
            insights.append(f"最常见失败码 {top_code}（{top_n} 次）")
        if stale:
            insights.append(f"发现 {len(stale)} 个可能的站点规则失效候选：{', '.join(s['rule_id'] for s in stale[:5])}")
    if fp.get("samples"):
        insights.append(f"指纹历史 {fp['samples']} 次，趋势 {fp['trend']}，最新分数 {(fp.get('latest') or {}).get('score')}")
    else:
        insights.append("暂无本地指纹自检历史；打开会话后可运行 bk fp check 建立基线")

    return {
        "ok": True,
        "generated_at": _now_iso(now),
        "window": {"days": days, "since_ts": round(now - days * 86400.0, 3), "until_ts": round(now, 3)},
        "source": source,
        "telemetry_enabled": enabled(),
        "events_file_total": file_total,
        "sample_counts": {"events": len(events), "actions": total, "opens": len(opens),
                          "runs": len(run_steps), "unknown_ok": unknown_ok},
        "totals": {
            "actions": total, "ok": ok, "fail": fail, "unknown_ok": unknown_ok,
            "ok_rate": _rate(ok, total),
            "blocked": sum(1 for e in actions if e.get("blocked")),
            "challenges": sum(1 for e in actions if e.get("challenge")),
            "confirmed_irreversible": sum(1 for e in actions if e.get("confirmed_irreversible")),
            "opens": len(opens),
        },
        "efficiency": {
            "runs": len(run_steps),
            "avg_steps_per_run": avg_steps,
            "max_steps_per_run": max(run_steps) if run_steps else 0,
            "avg_duration_ms": round(sum(durations) / total, 1) if total else 0.0,
            "p95_duration_ms": _p95(durations),
            "avg_receipt_bytes": round(sum(receipt_sizes) / total) if total else 0,
            "max_receipt_bytes": max(receipt_sizes) if receipt_sizes else 0,
            "total_receipt_bytes": sum(receipt_sizes),
            "cost_proxy_note": "receipt_bytes 仅作为上下文体积/成本代理，不等同于 token 计数",
        },
        "by_action": dict(sorted(by_action.items(), key=lambda kv: (-kv[1]["count"], kv[0]))),
        "by_engine": dict(sorted(by_engine.items(), key=lambda kv: (-kv[1]["count"], kv[0]))),
        "failure_codes": dict(sorted(codes.items(), key=lambda kv: (-kv[1], kv[0]))),
        "by_host": host_rows[:20],
        "by_rule": rule_rows[:20],
        "stale_candidates": stale[:10],
        "fingerprint_health": fp,
        "recommendations": recommendations,
        "insights": insights,
        "privacy": dict(PRIVACY_CONTRACT),
        "local_only": True,
        "network": False,
        "upload": False,
        "repo_upload": False,
        "disclaimer": {"zh": DISCLAIMER_ZH, "en": DISCLAIMER_EN},
    }


def report(days: int = DEFAULT_DAYS, now: float | None = None) -> dict:
    """生成本地策略遥测报告。

    - 若已存在本地遥测事件文件（有有效事件）→ 使用紧凑事件作为数据源；
    - 否则只读降维已有的本地 journal（不写遥测文件）；
    - 指纹历史来自本地 engine_health；全程无网络、无上传。
    """
    d = max(1, min(int(days or DEFAULT_DAYS), MAX_DAYS))
    now = time.time() if now is None else float(now)
    file_total, _ = _line_count_and_bytes()
    if file_total > 0:
        events = load_events(days=d, now=now)
        return _build_report(events, d, "telemetry_events", file_total, now)
    since = now - d * 86400.0
    try:
        entries = journal.load_entries(since=since, until=now, include_cli=False)
    except Exception:
        entries = []
    events = [ev for ev in (_journal_to_event(e) for e in entries) if ev]
    events = [ev for ev in events if float(ev.get("ts") or 0) >= since]
    events.sort(key=lambda e: float(e.get("ts") or 0))
    return _build_report(events, d, "journal_fallback", 0, now)
