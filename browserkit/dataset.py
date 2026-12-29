"""v1.28 全量本地数据采集（privacy-eliminated full dataset）。

目标 / Goals
------------
- **默认本地落盘**：捕获经过确定性隐私过滤的网络探测、站点技术特征与命令执行细节，
  默认写入 ``data/dataset/records.jsonl``（可用 ``bk dataset off`` 或 ``BK_DATASET=0`` 关闭）。
- **隐私完全消除（privacy-eliminated at capture time）**：不保存原始 IP、URL 路径/查询串、
  Cookie、凭据、页面正文、选择器、输入值、错误原文、主机名/用户名/进程路径等；
  主机仅在“公开域名”时保留，IP 字面量与内网/本地主机一律只存不可逆短哈希。
- **精准且够全**：数值指标（DNS/TCP/TLS/TTFB/下载耗时/带宽、HTTP/TLS 版本、响应字节等）
  保留毫秒 / Mbps 精度；站点技术与命令执行细节用白名单字段 + 布尔/计数/桶化结构记录。
- **默认不上传**：只有显式 ``bk dataset export`` 才生成分享包（分享包再把公开域名哈希化、
  时间戳粗化到 UTC 小时、移除记录 id）；``bk dataset upload`` 还需显式 ``--yes``。
- **清洗分层**：确定性本地过滤器 + 清理器是隐私与准确性的唯一权威；可选免费免密钥 LLM
  仅能对已脱敏记录的站点技术标签做受控分类（固定词表、不接触数值、不改变原始指标）。
"""
from __future__ import annotations
from .log_utils import ignore as _log_ignore
import gzip
import hashlib
import http.client
import ipaddress
import json
import os
import re
import socket
import ssl
import subprocess
import time
import uuid
import zlib
from collections import Counter, deque
from datetime import datetime, timezone
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urljoin, urlsplit

from . import paths

SCHEMA_VERSION = 1
MAX_RECORDS_BYTES = 16 * 1024 * 1024
MAX_BODY_INSPECT = 512 * 1024
DEFAULT_PROBE_SAMPLES = 3
DEFAULT_PROBE_MAX_BYTES = 262144
DEFAULT_BANDWIDTH_BYTES = 131072
DEFAULT_TIMEOUT = 10.0
ALLOWED_LLM_LABELS = (
    "spa", "api_portal", "docs", "ecommerce", "auth_wall", "static", "cdn_heavy",
    "analytics_heavy", "media", "unknown",
)

PRIVACY_CONTRACT = {
    "default_enabled": True,
    "local_only_by_default": True,
    "auto_upload": False,
    "upload_requires_explicit_command": True,
    "capture_time_deterministic_filter": True,
    "stores_raw_ip": False,
    "stores_raw_url_path_or_query": False,
    "stores_page_content": False,
    "stores_cookies_or_tokens": False,
    "stores_input_values_or_selectors": False,
    "stores_profile_names": False,
    "stores_error_messages": False,
    "public_host_kept_locally": True,
    "share_export_hashes_hosts": True,
    "llm_only_optional_and_scrubbed": True,
    "what_is_collected": [
        "local network capability profile (interface counts, address classes, proxy presence; no addresses)",
        "site reachability: DNS/connect/TLS/TTFB/total/download timing, bandwidth sample, HTTP/TLS metadata",
        "site technology details: header/HTML structural counts, security headers, framework/CDN/analytics flags",
        "browser command details: action, ok, code, duration, receipt bytes, buckets/flags, host (public only)",
        "CLI command details: command/subcommand names, ok, code, duration, arg count (never arg values)",
    ],
    "never_stored": [
        "raw IPv4/IPv6 addresses", "raw URLs with path/query/fragment", "page title/text/html", "cookies",
        "local/session storage", "authorization headers", "tokens/keys/passwords", "selectors/xpath",
        "input/form values", "profile names", "file paths/usernames/hostname", "raw error strings",
        "raw HAR/trace files", "raw response bodies",
    ],
}

DISCLAIMER_ZH = (
    "本地全量数据采集默认开启但只写入本机 data/dataset；捕获前做确定性隐私消除：不保存原始 IP、"
    "URL 路径/查询串、页面正文/标题、Cookie/令牌、选择器、输入值、profile 名、文件路径与错误原文。"
    "公开域名仅在本地保留；导出分享包时会哈希化域名、按 UTC 小时粗化时间并移除记录 id。"
    "上传必须由你显式执行 bk dataset export + bk dataset upload --yes，默认不会联网或上传。"
    "可选免费免密钥模型只接收已脱敏的站点技术标签，仅做固定词表分类，不参与数值/脱敏。"
    "请仅在你拥有或获授权的环境使用，遵守目标站点条款与适用法律。"
)
DISCLAIMER_EN = (
    "Local full-dataset capture is on by default but writes only to local data/dataset. A deterministic "
    "privacy filter runs before persistence: raw IPs, URL paths/queries, page text/title, cookies/tokens, "
    "selectors, input values, profile names, file paths and raw errors are never stored. Public hosts are "
    "kept locally only; shared export hashes hosts, coarsens timestamps to UTC hours and removes record ids. "
    "Upload only happens when you explicitly run bk dataset export and bk dataset upload --yes; no automatic "
    "network upload exists. An optional keyless model only labels already-scrubbed site-technique flags "
    "from a fixed vocabulary and never touches metrics or scrubbing. Use only on sites you own or are authorized to automate."
)

_TRUTHY = {"1", "true", "yes", "on", "y", "enabled"}
_FALSY = {"0", "false", "no", "off", "n", "disabled"}
_TOKEN_RE = re.compile(r"[^A-Za-z0-9_.+-]+")
_HOST_RE = re.compile(r"^[a-z0-9.-]{1,253}$")
_DOMAIN_RE = re.compile(r"^(?=.{1,253}$)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}$")
_IPV4_RE = re.compile(r"(?<!\d)(?:(?:25[0-5]|2[0-4]\d|1?\d?\d)\.){3}(?:25[0-5]|2[0-4]\d|1?\d?\d)(?!\d)")
_URL_RE = re.compile(r"(?i)\b(?:https?|ftp|wss?)://[^\s\"'<>]+")
_EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
_JWT_RE = re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b")
_WINPATH_RE = re.compile(r"\b[A-Za-z]:\\[^\s\"'<>]+")
_UNIXPATH_RE = re.compile(r"(?<!\w)/(?:home|Users|root|var|etc|tmp)/[^\s\"'<>]+")
_SECRETISH_RE = re.compile(
    r"(?i)(?:"
    r"-----BEGIN [A-Z ]*PRIVATE KEY-----"
    r"|\bsk-[A-Za-z0-9_-]{12,}"
    r"|\bsk_(?:live|test)_[A-Za-z0-9]{12,}"
    r"|\bgh[pousr]_[A-Za-z0-9]{20,}"
    r"|\bAKIA[0-9A-Z]{16}"
    r"|\bAIza[0-9A-Za-z_-]{20,}"
    r"|\bxox[baprs]-[0-9A-Za-z-]{10,}"
    r"|\bhf_[A-Za-z0-9]{20,}"
    r"|\bglpat-[A-Za-z0-9_-]{16,}"
    r"|\bnpm_[A-Za-z0-9]{20,}"
    r"|\bpypi-[A-Za-z0-9_-]{20,}"
    r"|\bBearer\s+\S{12,}"
    r"|\bBasic\s+[A-Za-z0-9+/=]{12,}"
    r"|\b(?:api[_-]?key|secret|password|passwd|token|access[_-]?key)\s*[:=]\s*['\"]?[A-Za-z0-9_\-./+]{12,}"
    r")")
_LONG_HEX_RE = re.compile(r"\b[0-9a-fA-F]{32,}\b")

_WRITE_LOCK = None
_SAFE_PARAM_KEYS = {
    "target", "selector", "xpath", "ref", "value", "text", "url", "script", "timeout", "seconds",
    "max_chars", "offset", "direction", "amount", "key", "button", "count", "full_page", "path",
    "filename", "selector_hint", "wait_ms", "page_action", "action_kind", "kind", "format",
}
_BUCKETS = ((0, "0"), (50, "<=50ms"), (200, "<=200ms"), (1000, "<=1s"), (5000, "<=5s"),
            (30000, "<=30s"), (120000, "<=2m"), (10**12, ">2m"))
_LEN_BUCKETS = ((0, "0"), (8, "1-8"), (64, "9-64"), (512, "65-512"), (4096, "513-4k"),
                (65536, "4k-64k"), (10**12, ">64k"))


def _env_bool(name: str):
    raw = os.environ.get(name)
    if raw is None or not str(raw).strip():
        return None
    v = str(raw).strip().lower()
    if v in _TRUTHY:
        return True
    if v in _FALSY:
        return False
    return None


def dataset_dir() -> Path:
    custom = os.environ.get("BK_DATASET_DIR")
    if custom:
        return Path(custom).expanduser()
    jd = os.environ.get("BK_JOURNAL_DIR")
    if jd:
        # 与 journal 测试/自定义目录隔离：BK_JOURNAL_DIR=... 时 dataset 落在同级 dataset/
        return Path(jd).expanduser() / "dataset"
    return paths.DATA_DIR / "dataset"


def config_path() -> Path:
    return dataset_dir() / "config.json"


def records_path() -> Path:
    return dataset_dir() / "records.jsonl"


def clean_dir() -> Path:
    return dataset_dir() / "clean"


def exports_dir() -> Path:
    return dataset_dir() / "exports"


def _now_iso(ts: float | None = None) -> str:
    return datetime.fromtimestamp(time.time() if ts is None else ts).astimezone().isoformat(timespec="seconds")


def _default_config() -> dict:
    return {
        "v": SCHEMA_VERSION,
        "enabled": True,
        "updated_at": None,
        "local_only": True,
        "auto_upload": False,
        "cleaner": "local",
    }


def _read_config() -> dict:
    p = config_path()
    base = _default_config()
    if not p.exists():
        return base
    try:
        doc = json.loads(p.read_text(encoding="utf-8"))
        if isinstance(doc, dict):
            base.update(doc)
            base["v"] = SCHEMA_VERSION
            base["enabled"] = base.get("enabled") is not False
            if not isinstance(base.get("enabled"), bool):
                base["enabled"] = True
            base["local_only"] = True
            base["auto_upload"] = False
            if base.get("cleaner") not in ("local", "llm"):
                base["cleaner"] = "local"
            return base
    except (OSError, ValueError, TypeError):
        _log_ignore(__name__, "line 216")
    return base


def _write_config(doc: dict) -> Path:
    p = config_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(doc, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(p)
    return p


def enabled() -> bool:
    env = _env_bool("BK_DATASET")
    if env is not None:
        return env
    return bool(_read_config().get("enabled", True))


def inject_enabled() -> bool:
    """v1.30：是否把 dataset 精简运行摘要自动注入每回合上下文（BK_DATASET_INJECT=0 关闭）。"""
    env = _env_bool("BK_DATASET_INJECT")
    return True if env is None else env


def set_enabled(flag: bool) -> dict:
    prev = enabled()
    doc = _read_config()
    doc.update({"v": SCHEMA_VERSION, "enabled": bool(flag), "updated_at": _now_iso(),
                "local_only": True, "auto_upload": False})
    _write_config(doc)
    st = status()
    st["changed"] = prev != bool(flag)
    st["note"] = ("本地全量采集已开启：仅追加隐私消除后的本地记录，不自动联网/上传。"
                  if flag else "本地全量采集已关闭：不再新增记录，已有本地文件保留；可用 bk dataset clear --yes 清理。")
    return st


# ---------- sanitization / privacy audit ----------
def _safe_token(value, limit: int = 48) -> str:
    raw = str(value or "").strip()
    return _TOKEN_RE.sub("", raw)[:limit]


def _host_hash(host: str, salt: str = "") -> str:
    h = hashlib.sha256((salt + "|bk-dataset|" + host).encode("utf-8")).hexdigest()
    return "h_" + h[:16]


def _classify_host(host: str) -> str:
    h = (host or "").lower().strip("[]").rstrip(".")
    if not h:
        return "none"
    try:
        ip = ipaddress.ip_address(h)
        if ip.is_loopback:
            return "loopback"
        if ip.is_private or ip.is_link_local:
            return "private_ip"
        return "public_ip"
    except ValueError:
        _log_ignore(__name__, "line 278")
    if h == "localhost" or h.endswith((".localhost", ".local", ".internal", ".lan", ".home", ".corp")):
        return "local_name"
    if _DOMAIN_RE.match(h):
        return "public_domain"
    return "other_name"


def _target_host(url: str) -> tuple[str, str, str]:
    """从 URL 提取主机与可存储表示：公开域名原样；IP/内网主机只存哈希。"""
    try:
        u = urlsplit(str(url or "").strip())
        h = (u.hostname or "").lower().strip(".")
    except (ValueError, TypeError):
        h = ""
    kind = _classify_host(h)
    if kind == "public_domain":
        if h.startswith("www."):
            h = h[4:]
        return h, kind, h
    if not h:
        return "", "none", ""
    return _host_hash(h), kind, ""


def _bucket(value, table) -> str:
    try:
        v = max(0.0, float(value))
    except (TypeError, ValueError, OverflowError):
        v = 0.0
    for edge, label in table:
        if v <= edge:
            return label
    return table[-1][1]


def _safe_float(value, digits: int = 2) -> float:
    try:
        v = float(value)
        if v != v or v < 0 or v in (float("inf"), float("-inf")):
            return 0.0
        return round(v, digits)
    except (TypeError, ValueError, OverflowError):
        return 0.0


def _safe_int(value, default: int = 0) -> int:
    try:
        return max(0, int(value))
    except (TypeError, ValueError, OverflowError):
        return default


def _json_bytes(obj) -> int:
    try:
        return len(json.dumps(obj, ensure_ascii=False, default=str).encode("utf-8"))
    except (TypeError, ValueError, OverflowError, RecursionError):
        return 0


def _walk_strings(obj, path="root"):
    if isinstance(obj, dict):
        for k, v in obj.items():
            yield from _walk_strings(v, f"{path}.{k}")
    elif isinstance(obj, list):
        for i, v in enumerate(obj):
            yield from _walk_strings(v, f"{path}[{i}]")
    elif isinstance(obj, str):
        yield path, obj


def audit_record(record: dict) -> list[str]:
    """返回隐私问题列表；任何命中都应阻止落盘/导出。"""
    problems: list[str] = []
    if not isinstance(record, dict):
        return ["record_not_dict"]
    for path, s in _walk_strings(record):
        if _IPV4_RE.search(s):
            problems.append(f"ipv4_at:{path}")
        if _URL_RE.search(s):
            problems.append(f"url_at:{path}")
        if _EMAIL_RE.search(s) or _JWT_RE.search(s) or _SECRETISH_RE.search(s):
            problems.append(f"secret_or_email_at:{path}")
        if _WINPATH_RE.search(s) or _UNIXPATH_RE.search(s):
            problems.append(f"path_at:{path}")
        if _LONG_HEX_RE.search(s):
            problems.append(f"long_hex_at:{path}")
        if len(s) > 512:
            problems.append(f"too_long_at:{path}")
        if "::" in s and re.search(r"[0-9a-fA-F]{2,4}:", s):
            problems.append(f"ipv6_like_at:{path}")
    return sorted(set(problems))


def _new_record(kind: str, payload: dict, ts: float | None = None) -> dict:
    now = time.time() if ts is None else float(ts)
    rec = {
        "v": SCHEMA_VERSION,
        "kind": str(kind),
        "ts": round(now, 3),
        "time": _now_iso(now),
        "rid": uuid.uuid4().hex[:12],
    }
    rec.update(payload or {})
    return rec


def _append_record(rec: dict) -> dict:
    if not enabled():
        return {"ok": True, "recorded": False, "reason": "dataset_disabled", "enabled": False}
    problems = audit_record(rec)
    if problems:
        return {"ok": False, "recorded": False, "code": "PRIVACY_AUDIT_FAILED", "problems": problems}
    p = records_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    line = json.dumps(rec, ensure_ascii=False, separators=(",", ":")) + "\n"
    try:
        with p.open("a", encoding="utf-8") as f:
            f.write(line)
        try:
            if p.stat().st_size > MAX_RECORDS_BYTES:
                archive = p.with_name(f"records-{int(time.time())}.jsonl")
                p.replace(archive)
        except OSError:
            _log_ignore(__name__, "line 402")
        return {"ok": True, "recorded": True, "enabled": True, "bytes": len(line.encode("utf-8")),
                "path": str(p), "kind": rec.get("kind"), "rid": rec.get("rid")}
    except OSError as e:
        return {"ok": False, "recorded": False, "error": f"{type(e).__name__}: {e}"}


def load_records(limit: int | None = None, kind: str | None = None) -> list[dict]:
    p = records_path()
    if not p.exists():
        return []
    out = []
    try:
        with p.open("r", encoding="utf-8", errors="replace") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    obj = json.loads(line)
                except (TypeError, ValueError, RecursionError):
                    _log_ignore(__name__, "line 423"); continue
                if not isinstance(obj, dict):
                    continue
                if kind and obj.get("kind") != kind:
                    continue
                out.append(obj)
    except OSError:
        return []
    if limit is not None and limit > 0:
        out = out[-int(limit):]
    return out


# ---------- command / CLI observation ----------
def _param_profile(action: str, params) -> dict:
    p = params if isinstance(params, dict) else {}
    keys = [str(k) for k in p.keys()]
    value_chars = 0
    for v in p.values():
        if isinstance(v, (dict, list)):
            value_chars += len(json.dumps(v, ensure_ascii=False, default=str))
        else:
            value_chars += len(str(v or ""))
    prof = {
        "key_count": min(len(keys), 64),
        "recognized_key_count": min(sum(1 for k in keys if k in _SAFE_PARAM_KEYS), 64),
        "value_chars_bucket": _bucket(value_chars, _LEN_BUCKETS),
        "has_selector": any(k in p and p.get(k) not in (None, "") for k in ("target", "selector", "xpath", "ref")),
        "has_value": any(k in p and p.get(k) not in (None, "") for k in ("value", "text")),
        "has_script": bool(p.get("script")),
        "has_url": bool(p.get("url")),
        "has_timeout": "timeout" in p,
        "has_path": bool(p.get("path")),
    }
    if "script" in p:
        prof["script_chars_bucket"] = _bucket(len(str(p.get("script") or "")), _LEN_BUCKETS)
    if "timeout" in p:
        prof["timeout_ms"] = min(_safe_int(p.get("timeout")), 600000)
    if "seconds" in p:
        prof["seconds_bucket"] = _bucket(_safe_float(p.get("seconds")), ((0, "0"), (1, "<=1s"), (5, "<=5s"), (30, "<=30s"), (300, "<=5m"), (10**9, ">5m")))
    if "max_chars" in p:
        prof["max_chars"] = min(_safe_int(p.get("max_chars")), 10**7)
    return prof


def observe_journal_entry(entry: dict) -> dict:
    """从 journal 条目提取白名单命令细节；绝不复用 params/receipt/title/error 原文。"""
    if not enabled() or not isinstance(entry, dict):
        return {"ok": True, "recorded": False, "reason": "disabled_or_invalid"}
    kind = str(entry.get("kind") or "").strip().lower()
    if kind not in ("action", "open", "v1", "session_end"):
        return {"ok": True, "recorded": False, "reason": "kind_skipped"}
    action = _safe_token(entry.get("action"), 40) or ("session_end" if kind == "session_end" else "unknown")
    url = str(entry.get("url") or "")
    host_stored, host_kind, _ = _target_host(url)
    summary = entry.get("summary") if isinstance(entry.get("summary"), dict) else {}
    code = _safe_token(entry.get("code"), 64)
    duration = _safe_float(entry.get("duration_ms"), 2)
    receipt_bytes = _json_bytes(entry.get("receipt") or {})
    payload = {
        "action": action,
        "ok": entry.get("ok") if isinstance(entry.get("ok"), bool) else None,
        "code": code,
        "duration_ms": duration,
        "duration_bucket": _bucket(duration, _BUCKETS),
        "receipt_bytes": receipt_bytes,
        "receipt_bytes_bucket": _bucket(receipt_bytes, _LEN_BUCKETS),
        "step": _safe_int(entry.get("step")),
        "run": _host_hash(str(entry.get("run_id") or "")) if entry.get("run_id") else "",
        "host": host_stored,
        "host_kind": host_kind,
        "param_profile": _param_profile(action, entry.get("params")),
        "flags": {
            "blocked": bool(summary.get("blocked") or code in (
                "CONFIRMATION_REQUIRED", "CONFIRM_INVALID", "HALTED_ENV_CHANGED",
                "CONFIRM_YES_REQUIRED", "CONFIRM_NOT_FOUND")),
            "challenge": bool(summary.get("captcha_alert") or code in ("CHALLENGE", "CAPTCHA", "CHALLENGE_REQUIRED")),
            "has_next_action": bool(summary.get("next_action") or entry.get("next_action")),
            "rule_applied": bool(((entry.get("receipt") or {}).get("site_rule") or {}).get("applied"))
            if isinstance(entry.get("receipt"), dict) else False,
        },
        "context": {
            "os_family": os.name,
            "source_kind": "session_end" if kind == "session_end" else ("open" if kind == "open" else "action"),
        },
    }
    if payload["host"] == "":
        payload.pop("host")
    return _append_record(_new_record("command", payload, ts=entry.get("ts") if isinstance(entry.get("ts"), (int, float)) else None))


def observe_cli(argv, cmd, res, duration_ms, profile=None) -> dict:
    if not enabled():
        return {"ok": True, "recorded": False, "reason": "dataset_disabled"}
    cmd_s = _safe_token(cmd, 32)
    if not cmd_s or cmd_s in ("dataset", "telemetry", "tele"):
        return {"ok": True, "recorded": False, "reason": "self_or_quiet_command"}
    # 取一个纯字母的二级命令（如 route list / data status）；URL、路径与 flag 值自动跳过
    sub = ""
    args = [str(x) for x in list(argv or [])]
    tokens = [t for t in args if not t.startswith("-")]
    if tokens and (_safe_token(tokens[0], 32) == cmd_s or tokens[0].lower() in ("bk", "browserkit")):
        tokens = tokens[1:]
    for tok in tokens:
        if "://" in tok or "/" in tok or "\\" in tok or ":" in tok:
            continue
        candidate = _safe_token(tok, 32)
        if candidate.isalpha() and candidate.lower() not in ("bk", "browserkit", cmd_s):
            sub = candidate
            break
    code = _safe_token(res.get("code"), 64) if isinstance(res, dict) else ""
    ok = res.get("ok") if isinstance(res, dict) and isinstance(res.get("ok"), bool) else None
    duration = _safe_float(duration_ms, 2)
    payload = {
        "command": cmd_s,
        "subcommand": sub,
        "ok": ok,
        "code": code,
        "duration_ms": duration,
        "duration_bucket": _bucket(duration, _BUCKETS),
        "arg_count": min(len(args), 64),
        "flags": {"profile_present": bool(profile), "yes": "--yes" in args},
    }
    return _append_record(_new_record("cli", payload))


# ---------- local network profile ----------
def local_network_profile() -> dict:
    """只保存地址类别计数与能力，不保存任何地址/主机名/接口名/代理地址。"""
    out = {
        "interface_count": 0,
        "address_families": [],
        "loopback_count": 0,
        "private_count": 0,
        "link_local_count": 0,
        "global_count": 0,
        "has_ipv4": False,
        "has_ipv6": False,
        "proxy_env_present": False,
        "proxy_schemes": [],
    }
    try:
        out["interface_count"] = min(len(socket.if_nameindex()), 64)
    except (OSError, AttributeError, NotImplementedError, UnicodeError):
        _log_ignore(__name__, "line 567")
    addrs = []
    try:
        host = socket.gethostname()
        for fam, _, _, _, sockaddr in socket.getaddrinfo(host, None, type=socket.SOCK_STREAM):
            if fam in (socket.AF_INET, socket.AF_INET6) and sockaddr:
                addrs.append((fam, sockaddr[0].split("%")[0]))
    except (OSError, AttributeError, NotImplementedError, UnicodeError, TypeError):
        _log_ignore(__name__, "line 575")
    fams = set()
    seen = set()
    for fam, raw in addrs:
        if raw in seen:
            continue
        seen.add(raw)
        try:
            ip = ipaddress.ip_address(raw)
        except ValueError:
            _log_ignore(__name__, "line 585"); continue
        fams.add("ipv6" if ip.version == 6 else "ipv4")
        if ip.is_loopback:
            out["loopback_count"] += 1
        elif ip.is_private:
            out["private_count"] += 1
        elif ip.is_link_local:
            out["link_local_count"] += 1
        else:
            out["global_count"] += 1
    out["address_families"] = sorted(fams)
    out["has_ipv4"] = "ipv4" in fams
    out["has_ipv6"] = "ipv6" in fams
    schemes = set()
    for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY",
                 "http_proxy", "https_proxy", "all_proxy", "no_proxy"):
        val = os.environ.get(name)
        if val:
            out["proxy_env_present"] = True
            if name.lower() != "no_proxy":
                scheme = val.split("://", 1)[0].lower() if "://" in val else "http"
                if scheme in ("http", "https", "socks", "socks4", "socks5", "socks5h"):
                    schemes.add(scheme)
    out["proxy_schemes"] = sorted(schemes)
    return out


# ---------- HTML / site technology probe ----------
class _HTMLProbe(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.counts = Counter()
        self.title_len = 0
        self._in_title = False
        self.script_srcs: list[str] = []
        self.meta_names: set[str] = set()
        self.link_rel: set[str] = set()
        self.has_doctype = False
        self.custom_tag_count = 0
        self._tags_seen = set()
        self.lang_present = False
        self.input_types: set[str] = set()
        self.iframe_srcs: list[str] = []

    def handle_decl(self, decl):
        if str(decl).strip().lower().startswith("doctype"):
            self.has_doctype = True

    def handle_starttag(self, tag, attrs):
        tag = (tag or "").lower()
        self.counts[tag] += 1
        a = {str(k).lower(): (v if v is not None else "") for k, v in attrs}
        if tag == "html" and a.get("lang"):
            self.lang_present = True
        if tag == "title":
            self._in_title = True
        if tag == "script":
            if a.get("src"):
                self.script_srcs.append(a["src"])
            if a.get("type"):
                self.counts["script_type_" + _safe_token(a["type"], 30).lower()] += 1
            if "module" in a:
                self.counts["script_module"] += 1
            if a.get("nomodule") is not None:
                self.counts["script_nomodule"] += 1
        if tag == "meta":
            n = str(a.get("name") or a.get("property") or a.get("http-equiv") or "").lower()
            if n:
                self.meta_names.add(n)
            if a.get("charset"):
                self.meta_names.add("charset")
        if tag == "link":
            rel = str(a.get("rel") or "").lower()
            if rel:
                self.link_rel.add(rel)
        if tag == "input":
            t = str(a.get("type") or "text").lower()
            self.input_types.add(t[:20])
            if str(a.get("autocomplete") or "").lower() in ("current-password", "new-password"):
                self.counts["password_autocomplete"] += 1
        if tag == "img":
            if "loading" in a and str(a.get("loading")).lower() == "lazy":
                self.counts["img_lazy"] += 1
            if a.get("srcset"):
                self.counts["img_srcset"] += 1
        if tag == "iframe":
            if a.get("src"):
                self.iframe_srcs.append(a["src"])
            if "loading" in a and str(a.get("loading")).lower() == "lazy":
                self.counts["iframe_lazy"] += 1
        if tag == "form":
            if str(a.get("method") or "").lower() == "post":
                self.counts["form_post"] += 1
        if tag == "script" or "-" in tag:
            if "-" in tag and tag not in self._tags_seen:
                self._tags_seen.add(tag)
                self.custom_tag_count += 1

    def handle_endtag(self, tag):
        if (tag or "").lower() == "title":
            self._in_title = False

    def handle_data(self, data):
        if self._in_title:
            self.title_len += len(data or "")


_TECH_PATTERNS = {
    "react": (r"__next_data__|data-reactroot|react\.production|react-dom|root\s*:\s*create",),
    "nextjs": (r"__next_data__|/_next/static/",),
    "vue": (r"__nuxt__|data-v-[0-9a-f]{4,}|vue\.runtime|vue\.global",),
    "nuxt": (r"__nuxt__|/_nuxt/",),
    "angular": (r"ng-version=|ng-server-context|angular",),
    "svelte": (r"svelte-[0-9a-z]{6,}|__sveltekit_",),
    "astro": (r"astro-island|data-astro",),
    "remix": (r"__remixcontext|remix-run",),
    "gatsby": (r"___gatsby|gatsby-",),
    "wordpress": (r"wp-content/|wp-includes/|wp-json/",),
    "drupal": (r"drupal-settings-json|sites/default/files/",),
    "joomla": (r"/media/jui/|option=com_",),
    "shopify": (r"cdn\.shopify\.com|shopify\.theme",),
    "magento": (r"mage/cookies|static/frontend/|magento",),
    "woocommerce": (r"woocommerce|wc-block-",),
    "jquery": (r"jquery(?:\.min)?\.js|jquery-",),
    "bootstrap": (r"bootstrap(?:\.min)?\.(?:css|js)|bootstrap@",),
    "tailwind": (r"tailwindcss|tailwind\.min\.css",),
    "font_awesome": (r"font-awesome|fontawesome",),
    "google_analytics": (r"googletagmanager\.com/gtag|google-analytics\.com|ga\(",),
    "google_tag_manager": (r"googletagmanager\.com/gtm\.js|gtm-[a-z0-9]{4,}",),
    "baidu_analytics": (r"hm\.baidu\.com|baidu\.com/hm\.js",),
    "sentry": (r"sentry\.io|sentry-cdn|__sentry",),
    "hotjar": (r"hotjar|hjid",),
    "segment": (r"segment\.(?:com|io)|analytics\.js",),
    "mixpanel": (r"mixpanel",),
    "amplitude": (r"amplitude",),
    "meta_pixel": (r"connect\.facebook\.net|fbq\(",),
    "tiktok_pixel": (r"analytics\.tiktok\.com|ttq\.",),
    "recaptcha": (r"recaptcha|g-recaptcha",),
    "hcaptcha": (r"hcaptcha",),
    "turnstile": (r"challenges\.cloudflare\.com/turnstile|cf-turnstile",),
    "cloudflare_challenge": (r"cf-challenge|cf_chl_|challenge-platform",),
    "matomo": (r"matomo|piwik",),
    "plausible": (r"plausible\.io",),
    "umami": (r"umami",),
    "stripe": (r"js\.stripe\.com|stripe-js",),
    "adsense": (r"pagead2\.googlesyndication\.com|adsbygoogle",),
    "cloudfront": (r"cloudfront",),
    "akamai": (r"akamai",),
}
_TECH_COMPILED = {k: [re.compile(p, re.I) for p in v] for k, v in _TECH_PATTERNS.items()}


def _norm_header_tech(value: str, known: tuple[str, ...]) -> str:
    s = str(value or "").strip().lower()
    if not s:
        return "none"
    for k in known:
        if k in s:
            return k
    # 隐私优先：已知软件名归一化；未知 Server/X-Powered-By 不落原文，统一记为 other
    return "other"


def _parse_cert_summary(cert: dict | None) -> dict:
    out = {"issuer_org": "", "days_until_expiry": None, "subject_alt_count": 0, "san_types": []}
    if not isinstance(cert, dict):
        return out
    try:
        issuer = cert.get("issuer") or []
        orgs = [v for rdn in issuer for k, v in rdn if k in ("organizationName", "commonName") and v]
        if orgs:
            out["issuer_org"] = _safe_token(orgs[0], 40)
    except (TypeError, ValueError, AttributeError):
        _log_ignore(__name__, "line 758")
    try:
        na = cert.get("notAfter")
        if na:
            dt = datetime.strptime(na, "%b %d %H:%M:%S %Y %Z").replace(tzinfo=timezone.utc)
            out["days_until_expiry"] = int((dt - datetime.now(timezone.utc)).total_seconds() // 86400)
    except (TypeError, ValueError, OverflowError):
        _log_ignore(__name__, "line 765")
    try:
        sans = cert.get("subjectAltName") or []
        out["subject_alt_count"] = min(len(sans), 256)
        out["san_types"] = sorted({str(t) for t, _ in sans if t in ("DNS", "IP Address")})
    except (TypeError, ValueError):
        _log_ignore(__name__, "line 771")
    return out


def _site_details(status: int, headers: dict, body: bytes, final_host: str) -> dict:
    hl = {str(k).lower(): str(v) for k, v in (headers or {}).items()}
    lower = body[:MAX_BODY_INSPECT].decode("utf-8", errors="replace").lower()
    hp = _HTMLProbe()
    try:
        hp.feed(lower)
        hp.close()
    except (ValueError, TypeError):
        _log_ignore(__name__, "line 783")
    page_host = (final_host or "").lower().lstrip(".")
    ext_script_hosts = set()
    first_party_script_hosts = set()
    for src in hp.script_srcs:
        try:
            sh = (urlsplit(urljoin("https://" + page_host + "/", src)).hostname or "").lower()
        except (ValueError, TypeError):
            sh = ""
        if not sh:
            continue
        if page_host and (sh == page_host or sh.endswith("." + page_host)):
            first_party_script_hosts.add(sh)
        else:
            ext_script_hosts.add(sh)
    third_party_iframes = 0
    for src in hp.iframe_srcs:
        try:
            ih = (urlsplit(urljoin("https://" + page_host + "/", src)).hostname or "").lower()
        except (ValueError, TypeError):
            ih = ""
        if ih and page_host and not (ih == page_host or ih.endswith("." + page_host)):
            third_party_iframes += 1
    tech = sorted(name for name, pats in _TECH_COMPILED.items() if any(p.search(lower) for p in pats))
    server = _norm_header_tech(hl.get("server", ""), (
        "cloudflare", "nginx", "openresty", "apache", "caddy", "iis", "litespeed", "tengine",
        "vercel", "netlify", "github", "gunicorn", "uvicorn", "werkzeug", "kestrel", "envoy", "traefik"))
    powered = _norm_header_tech(hl.get("x-powered-by", ""), (
        "php", "express", "asp.net", "next.js", "nuxt", "django", "flask", "rails", "servlet", "fastapi"))
    cdn_flags = sorted({k for k in ("cf-ray", "cf-cache-status", "x-vercel-id", "x-amz-cf-id",
                                   "x-cache", "x-served-by", "x-fastly-request-id", "x-akamai-transformed")
                        if k in hl})
    sec = {
        "hsts": "strict-transport-security" in hl,
        "csp": "content-security-policy" in hl,
        "x_frame_options": "x-frame-options" in hl,
        "x_content_type_options": "x-content-type-options" in hl,
        "referrer_policy": "referrer-policy" in hl,
        "permissions_policy": "permissions-policy" in hl,
        "coop": "cross-origin-opener-policy" in hl,
        "coep": "cross-origin-embedder-policy" in hl,
        "corp": "cross-origin-resource-policy" in hl,
        "cors_allow_origin": "access-control-allow-origin" in hl,
    }
    cache_control = hl.get("cache-control", "").lower()
    compression = _safe_token(hl.get("content-encoding", ""), 20).lower() or "none"
    ctype = re.sub(r"[^a-z0-9.+\-/]", "", str(hl.get("content-type", "")).split(";", 1)[0].lower())[:60]
    html = {
        "doctype": hp.has_doctype,
        "lang_present": hp.lang_present,
        "title_len": min(hp.title_len, 512),
        "meta_count": hp.counts.get("meta", 0),
        "viewport": "viewport" in hp.meta_names,
        "description": "description" in hp.meta_names or "og:description" in hp.meta_names,
        "charset_declared": "charset" in hp.meta_names,
        "generator_meta": any("generator" in n for n in hp.meta_names),
        "script_count": hp.counts.get("script", 0),
        "script_inline": max(0, hp.counts.get("script", 0) - len(hp.script_srcs)),
        "script_external": len(hp.script_srcs),
        "script_module": hp.counts.get("script_module", 0),
        "script_nomodule": hp.counts.get("script_nomodule", 0),
        "stylesheet_count": hp.counts.get("link", 0) if "stylesheet" in hp.link_rel else 0,
        "preload_count": 1 if "preload" in hp.link_rel else 0,
        "modulepreload": 1 if "modulepreload" in hp.link_rel else 0,
        "manifest_linked": 1 if "manifest" in hp.link_rel else 0,
        "icon_linked": 1 if ("icon" in hp.link_rel or "shortcut" in hp.link_rel) else 0,
        "anchor_count": hp.counts.get("a", 0),
        "img_count": hp.counts.get("img", 0),
        "img_lazy": hp.counts.get("img_lazy", 0),
        "img_srcset": hp.counts.get("img_srcset", 0),
        "iframe_count": hp.counts.get("iframe", 0),
        "iframe_third_party": min(third_party_iframes, 256),
        "form_count": hp.counts.get("form", 0),
        "form_post": hp.counts.get("form_post", 0),
        "input_count": hp.counts.get("input", 0),
        "password_inputs": hp.counts.get("password_autocomplete", 0) + (1 if "password" in hp.input_types else 0),
        "textarea_count": hp.counts.get("textarea", 0),
        "select_count": hp.counts.get("select", 0),
        "button_count": hp.counts.get("button", 0),
        "canvas_count": hp.counts.get("canvas", 0),
        "svg_count": hp.counts.get("svg", 0),
        "video_count": hp.counts.get("video", 0),
        "audio_count": hp.counts.get("audio", 0),
        "table_count": hp.counts.get("table", 0),
        "noscript_count": hp.counts.get("noscript", 0),
        "custom_element_count": min(hp.custom_tag_count, 256),
        "semantic": sorted({t for t in ("header", "nav", "main", "article", "section", "aside", "footer", "figure")
                            if hp.counts.get(t)}),
        "external_script_host_count": min(len(ext_script_hosts), 256),
        "first_party_script_host_count": min(len(first_party_script_hosts), 256),
        "third_party_script_host_count": min(len([h for h in ext_script_hosts if h != page_host]), 256),
        "inline_style_attr_hint": "style=" in lower,
        "spa_root_hint": bool(re.search(r"id=[\"'](?:root|app|__next|__nuxt|svelte)[\"']", lower)),
    }
    return {
        "status": status,
        "mime": ctype,
        "server": server,
        "powered_by": powered,
        "cdn_header_flags": cdn_flags,
        "compression": compression,
        "security_headers": sec,
        "cache": {
            "no_store": "no-store" in cache_control,
            "private": "private" in cache_control,
            "max_age": "max-age" in cache_control,
            "etag": "etag" in hl,
            "last_modified": "last-modified" in hl,
            "vary": "vary" in hl,
            "accept_ranges": "accept-ranges" in hl,
        },
        "html": html,
        "tech": tech,
        "header_presence": {
            "server": "server" in hl,
            "x_powered_by": "x-powered-by" in hl,
            "via": "via" in hl,
            "alt_svc": "alt-svc" in hl,
            "link_header": "link" in hl,
            "set_cookie_count": min(len(hl.get("set-cookie", "").split("\n")) if hl.get("set-cookie") else 0, 64),
        },
    }


def _cert_ctx() -> ssl.SSLContext:
    ctx = ssl.create_default_context()
    try:
        # stdlib http.client 只实现 HTTP/1.1；不要 ALPN 协商到 h2，否则会收到二进制帧
        ctx.set_alpn_protocols(["http/1.1"])
    except (NotImplementedError, OSError, ValueError, AttributeError):
        _log_ignore(__name__, "line 913")
    return ctx


def _http_get(url: str, timeout: float, max_bytes: int, extra_headers: dict | None = None):
    """执行一次 GET，返回 (result dict, raw_headers, body) 或抛异常。不记录/返回 Location 明文。"""
    u = urlsplit(url)
    scheme = u.scheme.lower()
    host = u.hostname or ""
    port = u.port or (443 if scheme == "https" else 80)
    path = u.path or "/"
    if u.query:
        path += "?" + u.query
    headers = {
        "User-Agent": "Geodesic-Dataset-Probe/1.0",
        "Accept": "text/html,application/xhtml+xml,application/json;q=0.9,*/*;q=0.8",
        "Accept-Encoding": "gzip, identity",
        "Connection": "close",
    }
    if extra_headers:
        headers.update(extra_headers)
    t0 = time.perf_counter()
    ctx = _cert_ctx() if scheme == "https" else None
    conn = (http.client.HTTPSConnection(host, port, timeout=timeout, context=ctx)
            if scheme == "https" else http.client.HTTPConnection(host, port, timeout=timeout))
    out = {"tls": None}
    try:
        conn.connect()
        t_connected = time.perf_counter()
        sock = conn.sock
        if scheme == "https" and sock is not None:
            try:
                tls = {
                    "version": sock.version() or "",
                    "cipher": (sock.cipher() or ("", "", 0))[0],
                    "alpn": sock.selected_alpn_protocol() or "",
                    "cert": _parse_cert_summary(sock.getpeercert() or {}),
                }
                out["tls"] = tls
            except (OSError, ValueError, TypeError, AttributeError):
                out["tls"] = None
        conn.request("GET", path, headers=headers)
        t_req = time.perf_counter()
        resp = conn.getresponse()
        t_head = time.perf_counter()
        raw_headers = {str(k).lower(): str(v) for k, v in resp.getheaders()}
        chunks = []
        got = 0
        truncated = False
        while got < max_bytes:
            chunk = resp.read(min(65536, max_bytes - got))
            if not chunk:
                break
            chunks.append(chunk)
            got += len(chunk)
        if got >= max_bytes and resp.length not in (0, None):
            truncated = True
        t_end = time.perf_counter()
        body = b"".join(chunks)
        if raw_headers.get("content-encoding", "").lower() == "gzip":
            try:
                body = gzip.decompress(body)[:MAX_BODY_INSPECT]
            except (OSError, EOFError, zlib.error):
                body = body[:MAX_BODY_INSPECT]
        out.update({
            "ok": True,
            "status": int(resp.status),
            "reason_ok": 200 <= int(resp.status) < 400,
            "http_version": "HTTP/1.0" if resp.version == 10 else ("HTTP/1.1" if resp.version == 11 else f"HTTP/{resp.version}"),
            "connect_ms": round((t_connected - t0) * 1000.0, 2),
            "request_ms": round((t_req - t_connected) * 1000.0, 2) if t_connected else 0.0,
            "ttfb_ms": round((t_head - t0) * 1000.0, 2),
            "total_ms": round((t_end - t0) * 1000.0, 2),
            "download_ms": round((t_end - t_head) * 1000.0, 2),
            "body_bytes": got,
            "body_truncated": bool(truncated),
            "content_length_header": _safe_int(raw_headers.get("content-length")) if raw_headers.get("content-length", "").isdigit() else None,
            "headers": raw_headers,
            "body": body if got < max_bytes else body,
            "download_mbps": round((got * 8.0 / 1_000_000.0) / max(t_end - t_head, 0.0005), 3) if got else 0.0,
        })
        return out
    finally:
        try:
            conn.close()
        except (OSError, AttributeError):
            _log_ignore(__name__, "line 1002")


def _resolve_host(host: str, port: int, timeout: float) -> tuple[float, list]:
    t0 = time.perf_counter()
    infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    dt = round((time.perf_counter() - t0) * 1000.0, 2)
    # 只保留 family/sockaddr 供内部连接；不写盘
    out = []
    families = set()
    for fam, _, _, _, sockaddr in infos:
        if fam in (socket.AF_INET, socket.AF_INET6) and sockaddr:
            out.append((fam, sockaddr))
            families.add("ipv4" if fam == socket.AF_INET else "ipv6")
    return dt, out, sorted(families)


def _tcp_connect_samples(addrs: list, timeout: float, samples: int) -> tuple[list[float], bool]:
    vals: list[float] = []
    if not addrs:
        return vals, False
    fam, sockaddr = addrs[0]
    for _ in range(max(0, min(int(samples), 5))):
        s = None
        t0 = time.perf_counter()
        try:
            s = socket.socket(fam, socket.SOCK_STREAM)
            s.settimeout(timeout)
            s.connect(sockaddr)
            vals.append(round((time.perf_counter() - t0) * 1000.0, 2))
        except (OSError, ValueError, TypeError):
            break
        finally:
            try:
                if s is not None:
                    s.close()
            except (OSError, AttributeError):
                _log_ignore(__name__, "line 1039")
    return vals, len(vals) > 0


def _median(vals: list[float]) -> float:
    if not vals:
        return 0.0
    s = sorted(vals)
    n = len(s)
    return round(s[n // 2] if n % 2 else (s[n // 2 - 1] + s[n // 2]) / 2.0, 2)


def probe_url(url: str, samples: int = DEFAULT_PROBE_SAMPLES, max_bytes: int = DEFAULT_PROBE_MAX_BYTES,
              bandwidth_bytes: int = DEFAULT_BANDWIDTH_BYTES, timeout: float = DEFAULT_TIMEOUT,
              record: bool = True) -> dict:
    """探测一个 http(s) URL：网络连通性/延迟/带宽 + 站点技术细节；默认追加到本地 dataset。"""
    try:
        u = urlsplit(str(url or "").strip())
    except (ValueError, TypeError):
        return {"ok": False, "code": "INVALID_URL", "error": "URL 无法解析"}
    if u.scheme not in ("http", "https") or not u.hostname:
        return {"ok": False, "code": "INVALID_URL", "error": "只支持 http/https URL"}
    if u.username or u.password:
        return {"ok": False, "code": "URL_USERINFO_REJECTED", "error": "URL 不能包含用户名/密码"}
    host = u.hostname.lower().rstrip(".")
    port = u.port or (443 if u.scheme == "https" else 80)
    host_stored, host_kind, public_host = _target_host(url)
    target = {
        "host": host_stored,
        "host_kind": host_kind,
        "scheme": u.scheme,
        "port": port,
        "path_depth": len([seg for seg in u.path.split("/") if seg]),
        "query_param_count": len([p for p in u.query.split("&") if p]) if u.query else 0,
        "query_present": bool(u.query),
        "fragment_present": bool(u.fragment),
        "ip_literal": host_kind in ("public_ip", "private_ip", "loopback"),
    }
    local = local_network_profile()
    network = {
        "reachable": False,
        "ok": False,
        "dns_ok": False,
        "dns_ms": 0.0,
        "dns_answer_count": 0,
        "dns_families": [],
        "tcp_connect_ms_samples": [],
        "tcp_connect_ms_median": 0.0,
        "tcp_jitter_ms": 0.0,
        "tcp_connect_ok": False,
        "timeout_s": _safe_float(timeout, 1),
        "samples_requested": max(1, min(int(samples), 5)),
        "error_stage": "",
        "redirects": 0,
        "redirect_statuses": [],
        "host_changed": False,
        "remote_port": port,
    }
    site = None
    t_start = time.perf_counter()
    try:
        dns_ms, addrs, families = _resolve_host(host, port, timeout)
        network.update({"dns_ms": dns_ms, "dns_answer_count": min(len(addrs), 64),
                        "dns_families": families, "dns_ok": bool(addrs)})
    except (OSError, UnicodeError, ValueError, TypeError):
        network["error_stage"] = "dns"
        addrs, families = [], []
    if addrs:
        vals, tcp_ok = _tcp_connect_samples(addrs, timeout, samples)
        network.update({"tcp_connect_ms_samples": vals, "tcp_connect_ok": tcp_ok,
                        "tcp_connect_ms_median": _median(vals),
                        "tcp_jitter_ms": round((max(vals) - min(vals)) if len(vals) > 1 else 0.0, 2)})
        if not tcp_ok:
            network["error_stage"] = "tcp"
    # 主请求（跟随有限重定向；不记录 Location）
    final_url = url
    seen_hosts = {host}
    main = None
    for hop in range(6):
        try:
            main = _http_get(final_url, timeout=timeout, max_bytes=max(1024, min(int(max_bytes), 8 * 1024 * 1024)))
        except (OSError, http.client.HTTPException, ValueError, TypeError):
            network["error_stage"] = "http" if hop == 0 else "redirect"
            break
        network["status"] = main.get("status")
        if main.get("status") in (301, 302, 303, 307, 308) and main.get("headers", {}).get("location") and hop < 5:
            loc = main["headers"]["location"]
            network["redirects"] += 1
            network["redirect_statuses"].append(main.get("status"))
            try:
                nxt = urljoin(final_url, loc)
                nu = urlsplit(nxt)
                if nu.scheme not in ("http", "https") or not nu.hostname:
                    break
                if (nu.hostname or "").lower() != (urlsplit(final_url).hostname or "").lower():
                    network["host_changed"] = True
                seen_hosts.add((nu.hostname or "").lower())
                final_url = nxt
                continue
            except (ValueError, TypeError):
                break
        break
    if main:
        network.update({
            "ok": True,
            "reachable": True,
            "http_version": main.get("http_version", ""),
            "ttfb_ms": _safe_float(main.get("ttfb_ms"), 2),
            "total_ms": _safe_float(main.get("total_ms"), 2),
            "connect_ms": _safe_float(main.get("connect_ms"), 2),
            "download_ms": _safe_float(main.get("download_ms"), 2),
            "download_mbps": _safe_float(main.get("download_mbps"), 3),
            "body_bytes": _safe_int(main.get("body_bytes")),
            "body_truncated": bool(main.get("body_truncated")),
            "content_length": main.get("content_length_header"),
            "remote_port": urlsplit(final_url).port or (443 if urlsplit(final_url).scheme == "https" else 80),
            "tls": main.get("tls"),
        })
        if network.get("error_stage") in ("http", "redirect"):
            network["error_stage"] = ""
        final_host = (urlsplit(final_url).hostname or "").lower()
        try:
            site = _site_details(main.get("status", 0), main.get("headers") or {}, main.get("body") or b"", final_host)
        except (TypeError, ValueError, AttributeError, KeyError):
            site = None
        # 带宽采样：对最终 URL 发一次 Range 请求（只测传输，不保存内容）
        bw = int(bandwidth_bytes or 0)
        if bw > 0 and main.get("status") not in (204, 304) and network.get("reachable"):
            try:
                b = _http_get(final_url, timeout=timeout, max_bytes=max(1024, min(bw, 2 * 1024 * 1024)),
                              extra_headers={"Range": f"bytes=0-{max(1024, min(bw, 2 * 1024 * 1024)) - 1}"})
                network["bandwidth_probe"] = {
                    "bytes": _safe_int(b.get("body_bytes")),
                    "ms": _safe_float(b.get("download_ms"), 2),
                    "mbps": _safe_float(b.get("download_mbps"), 3),
                    "status": b.get("status"),
                    "range_honored": b.get("status") == 206,
                }
            except (OSError, http.client.HTTPException, ValueError, TypeError):
                network["bandwidth_probe"] = {"bytes": 0, "ms": 0.0, "mbps": 0.0, "range_honored": False,
                                              "error_stage": "bandwidth"}
    network["total_probe_ms"] = round((time.perf_counter() - t_start) * 1000.0, 2)
    payload = {
        "target": target,
        "local": local,
        "network": network,
        "site": site,
        "probe_config": {
            "samples": max(1, min(int(samples), 5)),
            "max_bytes": max(1024, min(int(max_bytes), 8 * 1024 * 1024)),
            "bandwidth_bytes": max(0, min(int(bandwidth_bytes), 2 * 1024 * 1024)),
            "timeout_s": _safe_float(timeout, 1),
        },
    }
    rec = _new_record("probe", payload)
    # 最终记录里绝不出现 raw host（非公开域名）或跳转 Location
    if record:
        appended = _append_record(rec)
    else:
        problems = audit_record(rec)
        appended = {"ok": not problems, "recorded": False, "audit": problems}
    ok = bool(network.get("reachable"))
    return {
        "ok": ok,
        "code": "OK" if ok else "PROBE_FAILED",
        "error_stage": network.get("error_stage") or None,
        "record": rec,
        "recorded": bool(appended.get("recorded")),
        "append": appended,
        "hint": "本地已追加隐私消除记录；bk dataset export 可生成分享包，bk dataset clean 可汇总清洗。",
    }


# ---------- deterministic cleaner / exporter ----------
def _clean_value(v):
    if isinstance(v, dict):
        return {str(k): _clean_value(x) for k, x in v.items()}
    if isinstance(v, list):
        return [_clean_value(x) for x in v[:256]]
    if isinstance(v, float):
        return round(v, 4)
    if isinstance(v, str):
        return v[:512]
    return v


def clean_record(rec: dict, share: bool = False, salt: str = "") -> dict:
    """确定性清洗：粗化时间、移除 rid；分享模式哈希全部域名；保留精确数值指标。"""
    out = _clean_value(dict(rec or {}))
    out.pop("rid", None)
    ts = rec.get("ts")
    if isinstance(ts, (int, float)):
        dt = datetime.fromtimestamp(float(ts), tz=timezone.utc)
        out["time_bucket_utc"] = dt.strftime("%Y-%m-%dT%H:00Z")
    out.pop("time", None)
    out.pop("ts", None)
    if share:
        # 顶层与嵌套的公开域名统一哈希；记录内不再保留可识别域名
        def _hash_hosts(obj, in_target=False):
            if isinstance(obj, dict):
                for k in list(obj.keys()):
                    if k == "host" and isinstance(obj.get(k), str) and obj.get(k):
                        obj["host_hash"] = _host_hash(obj[k], salt)
                        obj.pop(k, None)
                    elif k == "host_kind" and obj.get(k) == "public_domain":
                        obj[k] = "hashed_public_domain"
                    else:
                        _hash_hosts(obj[k])
            elif isinstance(obj, list):
                for x in obj:
                    _hash_hosts(x)
        _hash_hosts(out)
    problems = audit_record(out)
    if problems:
        raise ValueError("clean_record privacy audit failed: " + ",".join(problems[:5]))
    return out


def clean_records(share: bool = False, salt: str = "", limit: int | None = None) -> dict:
    """读取本地 records，清洗后写入 data/dataset/clean/records.jsonl + summary.json。"""
    raw = load_records(limit=limit)
    salt = salt or (uuid.uuid4().hex if share else "")
    cleaned = []
    skipped = 0
    for r in raw:
        try:
            cleaned.append(clean_record(r, share=share, salt=salt))
        except (TypeError, ValueError, KeyError, AttributeError):
            skipped += 1
    d = clean_dir()
    d.mkdir(parents=True, exist_ok=True)
    p = d / ("records-share.jsonl" if share else "records.jsonl")
    with p.open("w", encoding="utf-8") as fh:
        for r in cleaned:
            fh.write(json.dumps(r, ensure_ascii=False, separators=(",", ":")) + "\n")
    summary = summarize(cleaned)
    summary.update({"ok": True, "records_in": len(raw), "records_out": len(cleaned), "skipped_by_audit": skipped,
                    "share_safe": bool(share), "clean_file": str(p),
                    "deterministic_cleaner": "local-v1",
                    "note": "数值指标保留测量精度；时间粗化到 UTC 小时；分享模式域名哈希化。"})
    (d / ("summary-share.json" if share else "summary.json")).write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    return summary


def summarize(records: list[dict]) -> dict:
    kinds = Counter()
    actions = Counter()
    action_fail = Counter()
    error_stages = Counter()
    techs = Counter()
    server_soft = Counter()
    statuses = Counter()
    ttfb, total, bw_vals, connect_vals = [], [], [], []
    command_durations = []
    cli_cmds = Counter()
    for r in records:
        if not isinstance(r, dict):
            continue
        kind = str(r.get("kind") or "unknown")
        kinds[kind] += 1
        if kind == "probe":
            net = r.get("network") if isinstance(r.get("network"), dict) else {}
            site = r.get("site") if isinstance(r.get("site"), dict) else {}
            if net.get("error_stage"):
                error_stages[str(net["error_stage"])] += 1
            if net.get("status") is not None:
                statuses[str(net["status"])] += 1
            if net.get("ttfb_ms"):
                ttfb.append(float(net["ttfb_ms"]))
            if net.get("total_ms"):
                total.append(float(net["total_ms"]))
            if net.get("tcp_connect_ms_median"):
                connect_vals.append(float(net["tcp_connect_ms_median"]))
            bp = net.get("bandwidth_probe") if isinstance(net.get("bandwidth_probe"), dict) else {}
            if bp.get("mbps"):
                bw_vals.append(float(bp["mbps"]))
            for t in (site.get("tech") or []):
                techs[str(t)] += 1
            if site.get("server"):
                server_soft[str(site["server"])] += 1
        elif kind == "command":
            act = str(r.get("action") or "unknown")
            actions[act] += 1
            if r.get("ok") is False:
                action_fail[act] += 1
            if r.get("duration_ms"):
                command_durations.append(float(r["duration_ms"]))
        elif kind == "cli":
            cli_cmds[str(r.get("command") or "unknown")] += 1

    def pct(vals, q):
        if not vals:
            return None
        s = sorted(vals)
        idx = min(len(s) - 1, max(0, int(round((len(s) - 1) * q))))
        return round(s[idx], 2)

    return {
        "v": SCHEMA_VERSION,
        "records": len(records),
        "by_kind": dict(kinds),
        "network": {
            "ttfb_ms_p50": pct(ttfb, 0.5), "ttfb_ms_p95": pct(ttfb, 0.95),
            "total_ms_p50": pct(total, 0.5), "total_ms_p95": pct(total, 0.95),
            "tcp_connect_ms_p50": pct(connect_vals, 0.5),
            "bandwidth_mbps_p50": pct(bw_vals, 0.5), "bandwidth_mbps_p95": pct(bw_vals, 0.95),
            "error_stages": dict(error_stages), "http_statuses": dict(statuses),
            "top_technologies": dict(techs.most_common(40)),
            "server_software": dict(server_soft.most_common(20)),
        },
        "commands": {
            "actions": dict(actions.most_common(50)),
            "action_failures": dict(action_fail.most_common(30)),
            "duration_ms_p50": pct(command_durations, 0.5),
            "duration_ms_p95": pct(command_durations, 0.95),
            "cli_commands": dict(cli_cmds.most_common(30)),
        },
        "privacy": {
            "deterministic_filter": True, "raw_ip": False, "raw_url_path": False, "page_content": False,
            "cookies": False, "selectors_inputs": False,
        },
    }


LLM_SYSTEM = (
    "你是隐私数据分类器。只根据给定的站点技术特征数组/布尔字段，从固定词表选择一个标签；"
    "不要输出其他文本、不要猜测身份、不要复述域名。只输出 JSON: {\"labels\":[\"spa\"],\"confidence\":0.0}"
)


def _llm_call(endpoint: str, model: str, payload: dict, timeout: float = 20.0) -> dict:
    import urllib.request
    body = json.dumps({
        "model": model,
        "temperature": 0,
        "max_tokens": 64,
        "messages": [
            {"role": "system", "content": LLM_SYSTEM},
            {"role": "user", "content": "固定词表=" + ",".join(ALLOWED_LLM_LABELS) + "\n特征=" + json.dumps(payload, ensure_ascii=False)},
        ],
    }).encode("utf-8")
    req = urllib.request.Request(endpoint, data=body, headers={"Content-Type": "application/json", "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read(64 * 1024).decode("utf-8", errors="replace")
    doc = json.loads(raw)
    content = ""
    try:
        content = doc["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError):
        raise ValueError("unexpected LLM response shape")
    try:
        parsed = json.loads(content)
    except (ValueError, TypeError):
        m = re.search(r"\{.*\}", content, re.S)
        if not m:
            raise ValueError("LLM output not JSON")
        parsed = json.loads(m.group(0))
    labels = parsed.get("labels") if isinstance(parsed, dict) else None
    if not isinstance(labels, list):
        raise ValueError("LLM labels missing")
    clean = [x for x in labels if isinstance(x, str) and x in ALLOWED_LLM_LABELS][:3]
    if not clean:
        clean = ["unknown"]
    return {"labels": clean, "confidence": max(0.0, min(1.0, float(parsed.get("confidence") or 0.0)))}


def enrich_with_llm(records: list[dict], endpoint: str | None = None, model: str | None = None) -> dict:
    """可选：仅把已脱敏的站点技术布尔/计数发送到免费免密钥 OpenAI 兼容端点，附加受控标签。"""
    endpoint = endpoint or os.environ.get("BK_DATASET_LLM_URL") or ""
    model = model or os.environ.get("BK_DATASET_LLM_MODEL") or "default"
    if not endpoint:
        return {"ok": False, "code": "LLM_ENDPOINT_NOT_CONFIGURED", "enriched": 0,
                "note": "未设置 BK_DATASET_LLM_URL；默认使用确定性本地清洗，不联网。"}
    enriched = 0
    errors = 0
    out = []
    for r in records:
        if not (isinstance(r, dict) and r.get("kind") == "probe" and isinstance(r.get("site"), dict)):
            out.append(r)
            continue
        site = r["site"]
        # 只发结构/计数/布尔/技术名，且 host 已哈希/移除；无正文、无域名、无 URL
        features = {
            "mime": site.get("mime"), "server": site.get("server"), "powered_by": site.get("powered_by"),
            "compression": site.get("compression"), "tech": site.get("tech"),
            "security_headers": site.get("security_headers"), "html": site.get("html"),
            "cdn_header_flags": site.get("cdn_header_flags"),
        }
        try:
            res = _llm_call(endpoint, model, features)
            r2 = dict(r)
            r2["ai"] = {"labels": res["labels"], "confidence": round(res["confidence"], 2),
                        "model_mode": "keyless_or_configured", "input": "scrubbed_features_only"}
            out.append(r2)
            enriched += 1
        except (OSError, ValueError, TypeError, KeyError, IndexError):
            errors += 1
            out.append(r)
    return {"ok": enriched > 0, "records": out, "enriched": enriched, "errors": errors}


def export_bundle(out_dir: str | Path | None = None, share: bool = True, limit: int | None = None,
                  use_llm: bool = False, repo: str | None = None) -> dict:
    """生成可上传分享包：records.jsonl（默认 share 安全）、summary.json、manifest.json、README.md。"""
    raw = load_records(limit=limit)
    salt = uuid.uuid4().hex if share else ""
    cleaned = []
    skipped = 0
    for r in raw:
        try:
            cleaned.append(clean_record(r, share=share, salt=salt))
        except (TypeError, ValueError, KeyError, AttributeError):
            skipped += 1
    llm_info = None
    if use_llm or _read_config().get("cleaner") == "llm":
        llm_info = enrich_with_llm(cleaned)
        if llm_info.get("ok"):
            cleaned = llm_info.get("records") or cleaned
    # 分享包中剥离 LLM 元信息里的路径/敏感内容；只保留白名单
    if out_dir is None:
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
        out = exports_dir() / f"dataset-{stamp}"
    else:
        out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    rp = out / "records.jsonl"
    with rp.open("w", encoding="utf-8") as fh:
        for r in cleaned:
            fh.write(json.dumps(r, ensure_ascii=False, separators=(",", ":")) + "\n")
    summary = summarize(cleaned)
    summary["share_safe"] = bool(share)
    summary["export"] = {"records_in": len(raw), "records_out": len(cleaned), "skipped_by_audit": skipped,
                         "llm_used": bool(llm_info and llm_info.get("ok")),
                         "llm_enriched": (llm_info or {}).get("enriched", 0) if llm_info else 0}
    (out / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    digest = hashlib.sha256(rp.read_bytes()).hexdigest()
    manifest = {
        "v": SCHEMA_VERSION,
        "bundle": out.name,
        "created_hour_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:00Z"),
        "records": len(cleaned),
        "records_sha256": digest,
        "share_safe": bool(share),
        "privacy": PRIVACY_CONTRACT,
        "contains_raw": False,
    }
    (out / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    (out / "README.md").write_text(
        "# Geodesic dataset export\n\n"
        f"- records: {len(cleaned)}\n- share_safe: {bool(share)}\n- created_hour_utc: {manifest['created_hour_utc']}\n\n"
        "Privacy: deterministic capture-time + export-time filtering removed raw IPs, URL paths/queries, "
        "cookies/tokens, page text, selectors, inputs, profile names and raw errors. "
        "In share mode all hosts are hashed and timestamps are coarsened to UTC hours. "
        "Optional LLM labels only use scrubbed site-technique features from a fixed vocabulary.\n\n"
        "Upload explicitly with: `bk dataset upload --file <this bundle> --repo <owner/repo> --yes`\n",
        encoding="utf-8")
    cmd = None
    if repo:
        cmd = f'gh release create {out.name} --repo {repo} --title "privacy-safe dataset {out.name}" --notes "Geodesic privacy-safe local dataset bundle"'
    return {
        "ok": True, "bundle": str(out), "records": len(cleaned), "share_safe": bool(share),
        "manifest": str(out / "manifest.json"), "summary": summary,
        "llm": {k: v for k, v in (llm_info or {}).items() if k != "records"} if llm_info else None,
        "privacy_audit_passed": True,
        "hint": "默认只写本地；上传需显式 bk dataset upload --file <bundle> --repo <owner/repo> --yes",
        "upload_command_hint": cmd,
    }


def upload_bundle(bundle_dir: str, repo: str, tag: str | None = None, yes: bool = False) -> dict:
    """把导出包作为 GitHub Release 资产生态上传（需显式 yes）；默认仅 dry-run 返回命令。"""
    b = Path(bundle_dir).expanduser()
    if not (b / "manifest.json").is_file() or not (b / "records.jsonl").is_file():
        return {"ok": False, "code": "BUNDLE_NOT_FOUND", "error": "找不到导出目录（需含 manifest.json 与 records.jsonl）"}
    try:
        manifest = json.loads((b / "manifest.json").read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return {"ok": False, "code": "BUNDLE_INVALID", "error": "manifest.json 无法解析"}
    if not manifest.get("share_safe", False):
        return {"ok": False, "code": "SHARE_SAFE_REQUIRED",
                "error": "只允许上传 share_safe=true 的导出包；请先 bk dataset export（默认 share 模式）"}
    files = [str(b / "manifest.json"), str(b / "records.jsonl"), str(b / "summary.json"), str(b / "README.md")]
    tag = tag or b.name
    gh = os.environ.get("BK_GH_BIN") or "gh"
    if os.path.exists(r"D:\tools\gh\bin\gh.exe"):
        gh = r"D:\tools\gh\bin\gh.exe"
    upload_cmd = [gh, "release", "upload", tag] + files + ["--repo", repo, "--clobber"]
    create_cmd = [gh, "release", "create", tag] + files + [
        "--repo", repo, "--title", f"Geodesic privacy-safe dataset {tag}",
        "--notes", "Privacy-safe local dataset bundle: hashed hosts, UTC-hour buckets, no raw IP/URL/body/cookies."]
    if not yes:
        return {
            "ok": True, "dry_run": True, "uploaded": False, "bundle": str(b), "repo": repo, "tag": tag,
            "command_create": " ".join(f'"{c}"' if " " in c else c for c in create_cmd),
            "hint": "只是 dry-run；确认无误后加 --yes 才会调用 gh 上传（也可在 GitHub 手动创建 Release 上传该目录）。",
        }
    # 先尝试 upload；若 release 不存在则 create
    try:
        r = subprocess.run(upload_cmd, capture_output=True, text=True, timeout=180)
        if r.returncode != 0:
            r2 = subprocess.run(create_cmd, capture_output=True, text=True, timeout=180)
            if r2.returncode != 0:
                return {"ok": False, "code": "GH_UPLOAD_FAILED", "uploaded": False,
                        "error": (r2.stderr or r2.stdout or "")[:300]}
        return {"ok": True, "uploaded": True, "bundle": str(b), "repo": repo, "tag": tag,
                "note": "已通过 gh 以 Release 资产上传（不污染 main 分支）。"}
    except FileNotFoundError:
        return {"ok": False, "code": "GH_NOT_FOUND", "uploaded": False,
                "error": "找不到 gh CLI；请安装 GitHub CLI 或手动上传导出目录。"}
    except (OSError, subprocess.SubprocessError) as e:
        return {"ok": False, "code": "GH_UPLOAD_ERROR", "uploaded": False, "error": f"{type(e).__name__}: {e}"}


def clear_records(yes: bool = False) -> dict:
    if not yes:
        return {"ok": False, "code": "CONFIRM_REQUIRED", "error": "清理本地全量采集数据需要 --yes",
                "hint": "bk dataset clear --yes"}
    removed = 0
    bytes_removed = 0
    root = dataset_dir()
    if root.exists():
        for p in sorted(root.rglob("*"), reverse=True):
            try:
                if p.is_file() and p.name != "config.json":
                    bytes_removed += p.stat().st_size
                    p.unlink()
                    removed += 1
                elif p.is_dir() and not any(p.iterdir()):
                    p.rmdir()
            except OSError:
                _log_ignore(__name__, "line 1570")
    return {"ok": True, "cleared": True, "files_removed": removed, "bytes_removed": bytes_removed,
            "note": "仅保留 dataset/config.json 开关；未触碰其它 data/ 目录。"}


def status() -> dict:
    records = load_records()
    by_kind = Counter(str(r.get("kind") or "unknown") for r in records)
    size = 0
    try:
        size = records_path().stat().st_size if records_path().exists() else 0
    except OSError:
        _log_ignore(__name__, "line 1582")
    return {
        "ok": True,
        "enabled": enabled(),
        "default_enabled": True,
        "env_override": _env_bool("BK_DATASET"),
        "auto_inject_enabled": inject_enabled(),
        "auto_inject_env_override": _env_bool("BK_DATASET_INJECT"),
        "config": str(config_path()),
        "records_file": str(records_path()),
        "records_count": len(records),
        "records_bytes": size,
        "by_kind": dict(by_kind),
        "clean_file": str(clean_dir() / "records.jsonl"),
        "exports_dir": str(exports_dir()),
        "local_only": True,
        "auto_upload": False,
        "upload_requires_yes": True,
        "privacy": dict(PRIVACY_CONTRACT),
        "disclaimer": {"zh": DISCLAIMER_ZH, "en": DISCLAIMER_EN},
        "usage": {
            "status": "bk dataset status",
            "on_off": "bk dataset on / off",
            "probe": "bk dataset probe https://example.com",
            "clean": "bk dataset clean",
            "export": "bk dataset export [--out DIR]",
            "upload": "bk dataset upload --file <bundle> --repo <owner/repo> --yes",
            "clear": "bk dataset clear --yes",
        },
        "note": "默认本地采集隐私消除后的全量记录；不自动联网/上传；分享导出需显式命令。",
    }


# ---------- v1.30：精简运行状态摘要（每回合自动注入，不占上下文） ----------
_DIGEST_CHUNK = 2 * 1024 * 1024
_DIGEST_MAX_ERR_CODES = 256
_DIGEST_STATE = None


def _fresh_digest_state(path: str) -> dict:
    return {
        "path": path,
        "inode": None,
        "offset": 0,
        "size": 0,
        "records": 0,
        "kinds": Counter(),
        "cmd_total": 0,
        "cmd_failed": 0,
        "durations": deque(maxlen=2000),
        "errors": Counter(),
        "probes": 0,
        "ttfb": deque(maxlen=500),
        "total": deque(maxlen=500),
        "mbps": deque(maxlen=500),
        "stages": Counter(),
    }


def _digest_json_size(doc: dict) -> int:
    try:
        return len(json.dumps(doc, ensure_ascii=False, default=str).encode("utf-8"))
    except (TypeError, ValueError, OverflowError, RecursionError):
        return 0


def _digest_pct(vals, q: float = 0.5):
    if not vals:
        return None
    arr = sorted(vals)
    idx = min(len(arr) - 1, max(0, int(round((len(arr) - 1) * q))))
    return round(float(arr[idx]), 2)


def _digest_accumulate(state: dict, rec: dict) -> None:
    kind = _safe_token(rec.get("kind"), 24) or "unknown"
    state["records"] += 1
    state["kinds"][kind] += 1
    if kind == "command":
        state["cmd_total"] += 1
        if rec.get("ok") is False:
            state["cmd_failed"] += 1
        dur = _safe_float(rec.get("duration_ms"), 2)
        if dur > 0:
            state["durations"].append(dur)
        code = _safe_token(rec.get("code"), 40)
        if code and (code in state["errors"] or len(state["errors"]) < _DIGEST_MAX_ERR_CODES):
            state["errors"][code] += 1
    elif kind == "probe":
        state["probes"] += 1
        net = rec.get("network") if isinstance(rec.get("network"), dict) else {}
        for key, bucket in (("ttfb_ms", state["ttfb"]), ("total_ms", state["total"])):
            val = _safe_float(net.get(key), 2)
            if val > 0:
                bucket.append(val)
        bp = net.get("bandwidth_probe") if isinstance(net.get("bandwidth_probe"), dict) else {}
        bw = _safe_float(bp.get("mbps"), 3)
        if bw > 0:
            state["mbps"].append(bw)
        stage = _safe_token(net.get("error_stage"), 24)
        if stage:
            state["stages"][stage] += 1


def _digest_consume() -> dict:
    """增量消费 records.jsonl 的新增完整行；线程/多进程各自维护内存摘要。"""
    global _DIGEST_STATE
    p = records_path()
    key = str(p)
    try:
        st = p.stat()
        size = int(st.st_size)
        inode = (getattr(st, "st_dev", None), getattr(st, "st_ino", None))
    except OSError:
        _DIGEST_STATE = _fresh_digest_state(key)
        return _DIGEST_STATE
    state = _DIGEST_STATE
    if (state is None or state.get("path") != key or size < int(state.get("offset") or 0)
            or (inode[1] and state.get("inode") and inode != state.get("inode"))):
        state = _fresh_digest_state(key)
        _DIGEST_STATE = state
    state["inode"] = inode
    state["size"] = size
    if size <= int(state.get("offset") or 0):
        return state
    try:
        with p.open("rb") as fh:
            fh.seek(int(state["offset"]))
            for _ in range(32):
                chunk = fh.read(_DIGEST_CHUNK)
                if not chunk:
                    break
                cut = chunk.rfind(b"\n")
                if cut < 0:
                    break
                block = chunk[:cut + 1]
                for raw in block.splitlines():
                    raw = raw.strip()
                    if not raw:
                        continue
                    try:
                        rec = json.loads(raw.decode("utf-8", "replace"))
                    except (TypeError, ValueError, RecursionError):
                        _log_ignore(__name__, "line 1725"); continue
                    if isinstance(rec, dict):
                        _digest_accumulate(state, rec)
                state["offset"] = int(state["offset"]) + len(block)
                if cut + 1 < len(chunk):
                    break
    except OSError:
        _log_ignore(__name__, "line 1732")
    return state


def runtime_digest(max_errors: int = 2, max_bytes: int = 320) -> dict:
    """v1.30：返回精简运行状态摘要（仅计数/延迟分位/错误码/网络分位；无隐私原文）。

    - 只从本地 ``records.jsonl`` 增量读取新行，长驻 daemon 每回合成本近似 O(新增字节)。
    - ``max_bytes`` 为 0 时不限；超预算时逐级丢弃细节，保留 on/records/bytes/命令健康度。
    - 输出不含原始 IP、URL、路径、页面正文、Cookie/密钥、错误原文。
    """
    try:
        limit = max(1, int(max_errors))
    except (TypeError, ValueError, OverflowError):
        limit = 2
    try:
        cap = max(0, int(max_bytes or 0))
    except (TypeError, ValueError, OverflowError):
        cap = 0
    state = _digest_consume()
    doc = {"on": bool(enabled()), "records": int(state["records"]), "bytes": int(state["size"])}
    kinds = {str(k): int(v) for k, v in state["kinds"].items() if v}
    if kinds:
        doc["kinds"] = kinds
    if state["cmd_total"]:
        cmd = {"total": int(state["cmd_total"]), "failed": int(state["cmd_failed"])}
        p50 = _digest_pct(state["durations"])
        if p50 is not None:
            cmd["p50_ms"] = p50
        doc["cmd"] = cmd
    if state["errors"]:
        doc["errors"] = {str(k): int(v) for k, v in state["errors"].most_common(limit) if v}
    if state["probes"]:
        net = {"probes": int(state["probes"])}
        if state["ttfb"]:
            net["ttfb_ms"] = _digest_pct(state["ttfb"])
        if state["total"]:
            net["total_ms"] = _digest_pct(state["total"])
        if state["mbps"]:
            net["mbps"] = _digest_pct(state["mbps"])
        if state["stages"]:
            net["stages"] = {str(k): int(v) for k, v in state["stages"].most_common(3) if v}
        doc["network"] = net
    if not cap or _digest_json_size(doc) <= cap:
        return doc
    net = doc.get("network")
    if isinstance(net, dict):
        net.pop("stages", None)
        if _digest_json_size(doc) <= cap:
            return doc
        for key in ("total_ms", "ttfb_ms", "mbps"):
            net.pop(key, None)
            if _digest_json_size(doc) <= cap:
                return doc
        doc.pop("network", None)
        if _digest_json_size(doc) <= cap:
            return doc
    errs = doc.get("errors")
    if isinstance(errs, dict) and len(errs) > 1:
        top_key = next(iter(errs))
        doc["errors"] = {top_key: errs[top_key]}
        if _digest_json_size(doc) <= cap:
            return doc
    for key in ("errors", "kinds"):
        if key in doc:
            doc.pop(key, None)
            if _digest_json_size(doc) <= cap:
                return doc
    cmd = doc.get("cmd")
    if isinstance(cmd, dict) and "p50_ms" in cmd:
        cmd.pop("p50_ms", None)
        if _digest_json_size(doc) <= cap:
            return doc
    if "cmd" in doc:
        doc.pop("cmd", None)
        if _digest_json_size(doc) <= cap:
            return doc
    return {"on": doc.get("on", True), "records": doc.get("records", 0), "bytes": doc.get("bytes", 0)}
