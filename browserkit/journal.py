"""v1.7.2 全量操作日志（journal）：每条命令/动作的回执本地落盘 JSONL，供 Agent 完成任务后复盘优化。

存储位置（默认在 `data/logs/` 下，可用 `BK_JOURNAL_DIR` 覆盖根目录）：
  journal/YYYY-MM-DD.jsonl   守护进程写入：open / action / v1 / session_end / note / daemon 事件
  cli/YYYY-MM-DD.jsonl       CLI 本地命令写入：profile / proxy / status / stop / doctor / logs note ... 一次调用一行

字段（每行一条 JSON）：
  v/ts/time/source/kind/action/profile/run_id/step/duration_ms/ok/code/error/url/title
  params（脱敏后的入参）、receipt（脱敏 + 截断后的完整回执）、summary（关键字段：changes/paused/applied/adaptive/captcha/next_action/hint）
  truncated（receipt 是否有截断）
脱敏规则（永不落明文）：
  - 键名命中敏感词（password/passwd/pwd/secret/token/authorization/cookie/set-cookie/api_key/private_key/credential/session_id/sid/otp 等）→ "***"
  - cookie 对象（含 name+value+domain/path）的 value → "***"
  - fill/type 的目标/选择器像密码框（pass/pwd/secret/token）→ 输入值 → "***"
  - fetch 的 data（表单）与 json 里敏感字段 → "***"；proxy/URL 里的 user:pass → "***"
  - 环境变量引用 `env:VAR` 原样保留（本身不含明文）
  - 字符串/列表/回执有长度上限（默认单字符串 4000 字符、列表 80 项、单条回执 16000 字符），超出截断并标记 truncated

开关（环境变量）：
  BK_JOURNAL=0 关闭；BK_JOURNAL_RETENTION_DAYS=14 保留天数；BK_JOURNAL_MAX_STR / BK_JOURNAL_MAX_LIST / BK_JOURNAL_MAX_RECEIPT
"""
from __future__ import annotations
from .log_utils import ignore as _log_ignore

import json
import os
import re
import threading
import time
import uuid
from datetime import datetime
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from . import paths

SCHEMA_VERSION = 1
_LOCK = threading.Lock()
_SEQ = 0
_LAST_CLEANUP_DAY = None


def _env_int(name, default):
    try:
        return int(os.environ.get(name, "") or default)
    except (TypeError, ValueError, OverflowError):
        return default


def enabled() -> bool:
    return str(os.environ.get("BK_JOURNAL", "1")).strip().lower() not in ("0", "false", "off", "no")


def retention_days() -> int:
    return max(1, _env_int("BK_JOURNAL_RETENTION_DAYS", 14))


def _mode_limit(key, default):
    """v1.9：按运行模式取日志上限（eco 轻日志 / lite 适中 / heavy 全量）。"""
    try:
        from . import modes
        return int((modes.get_mode().get("journal") or {}).get(key, default))
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        return default


def _max_str() -> int:
    return max(200, _env_int("BK_JOURNAL_MAX_STR", _mode_limit("max_str", 4000)))


def _max_list() -> int:
    return max(10, _env_int("BK_JOURNAL_MAX_LIST", _mode_limit("max_list", 80)))


def _max_receipt() -> int:
    return max(2000, _env_int("BK_JOURNAL_MAX_RECEIPT", _mode_limit("max_receipt", 16000)))


def journal_root() -> Path:
    custom = os.environ.get("BK_JOURNAL_DIR")
    return (Path(custom) / "journal") if custom else (paths.LOGS_DIR / "journal")


def cli_root() -> Path:
    custom = os.environ.get("BK_JOURNAL_DIR")
    if custom:
        return Path(custom) / "cli"
    return paths.LOGS_DIR / "cli"


# ---------- 脱敏 ----------
_SECRET_KEYS = {
    "password", "passwd", "pwd", "pass", "secret", "client_secret", "token", "access_token", "refresh_token",
    "id_token", "authorization", "proxy_authorization", "proxy-authorization", "cookie", "set-cookie",
    "set_cookie", "api_key", "apikey", "api-key", "x-api-key", "private_key", "privatekey", "credential",
    "credentials", "session_id", "sessionid", "sid", "otp", "totp", "auth", "bearer",
}
_SECRET_RE = re.compile(r"(pass(word|wd)?|pwd|secret|token|authorization|cookie|api[_-]?key|private[_-]?key|credential|session[_-]?id|^sid$|^otp$|^totp$)", re.I)
_PWD_TARGET_RE = re.compile(r"(pass(word|wd)?|pwd|secret|token|otp|验证码|密码)", re.I)
_URL_CRED_RE = re.compile(r"(://)([^/@\s]+)@")


def _is_secret_key(key: str) -> bool:
    k = str(key).strip().lower()
    if k in _SECRET_KEYS:
        return True
    return bool(_SECRET_RE.search(k)) and k not in ("cookies_count", "cookie_count", "has_cookie", "cookie_names")


def mask_url(url: str | None) -> str | None:
    """去掉 userinfo、脱敏敏感 query 参数（token/key/password/code 等）。"""
    if not url or not isinstance(url, str):
        return url
    if len(url) > 2000:
        url = url[:2000] + "…"
    try:
        u = urlsplit(url)
        if not u.scheme or not u.netloc:
            return _URL_CRED_RE.sub(r"\1***@", url)
        netloc = u.netloc
        if "@" in netloc:
            netloc = "***@" + netloc.rsplit("@", 1)[1]
        query = u.query
        if query:
            pairs = parse_qsl(query, keep_blank_values=True)
            if any(_is_secret_key(k) for k, _ in pairs):
                pairs = [(k, "***" if _is_secret_key(k) else v) for k, v in pairs]
                query = urlencode(pairs)
        return urlunsplit((u.scheme, netloc, u.path, query, ""))
    except (AttributeError, TypeError, ValueError):
        return _URL_CRED_RE.sub(r"\1***@", url)


def _mask_form(data: str) -> str:
    try:
        if "=" not in data or "\n" in data:
            return _URL_CRED_RE.sub(r"\1***@", data)
        pairs = parse_qsl(data, keep_blank_values=True)
        if not pairs:
            return data
        out = [(k, "***" if _is_secret_key(k) else v) for k, v in pairs]
        return urlencode(out)
    except (AttributeError, TypeError, ValueError):
        return data


def redact_argv(argv, cmd: str | None = None) -> list[str]:
    """CLI 参数脱敏：`--cookie a=b`、`password=x`、`--proxy user:pass@host`、fill/type 密码框的值等。"""
    raw_list = [str(x) for x in list(argv or [])]
    # 推断子命令：跳过开头的解释器路径 / -m browserkit
    if cmd is None:
        for tok in raw_list:
            if not tok.startswith("-") and tok not in ("browserkit",) and not tok.lower().endswith("python.exe"):
                cmd = tok
                break
    # fill/type 目标像密码框 → 最后一个位置参数（输入值）脱敏
    pwd_fill = False
    if cmd in ("fill", "type"):
        for tok in raw_list:
            if not tok.startswith("-") and tok not in ("fill", "type") and _PWD_TARGET_RE.search(tok):
                pwd_fill = True
                break
    out: list[str] = []
    prev_secret = False
    for i, s in enumerate(raw_list):
        if i == 0 and s in ("-m", "browserkit"):
            out.append(s)
            continue
        if prev_secret:
            if s.lower().startswith("env:"):
                out.append(s)
            else:
                out.append("***")
            prev_secret = False
            continue
        if s.startswith("-"):
            name = s.lstrip("-").split("=", 1)[0]
            flag_secret = bool(_SECRET_RE.search(name)) or name.lower() in ("cookie", "storage")
            if "=" in s:
                k, v = s.split("=", 1)
                if flag_secret and not v.lower().startswith("env:"):
                    out.append(f"{k}=***")
                else:
                    out.append(f"{k}={mask_url(v)}" if "://" in v else f"{k}={v}")
            else:
                out.append(s)
                if flag_secret:
                    prev_secret = True
            continue
        if "=" in s:
            k, v = s.split("=", 1)
            if (_is_secret_key(k) or k.lower() in ("cookie",)) and not v.lower().startswith("env:"):
                out.append(f"{k}=***")
                continue
        m = re.match(r"^([A-Za-z0-9_-]+):\s*(.*)$", s)
        if m and _is_secret_key(m.group(1)):
            out.append(f"{m.group(1)}: ***")
            continue
        out.append(mask_url(s) if "://" in s else s)
    if pwd_fill and out:
        # 从后往前找第一个非选项值（输入值；-p 后的 profile 不会排在最后）
        for j in range(len(out) - 1, -1, -1):
            tok = out[j]
            if tok.startswith("-") or tok in ("fill", "type"):
                continue
            if "=" in tok and tok.split("=", 1)[0].startswith("-"):
                continue
            out[j] = "***"
            break
    return out


def sanitize(obj, _depth=0, _state=None):
    """递归脱敏 + 截断。返回可 JSON 序列化对象。"""
    if _state is None:
        _state = {"truncated": False}
    if _depth > 12:
        _state["truncated"] = True
        return "<max_depth>"
    if obj is None or isinstance(obj, (bool, int, float)):
        return obj
    if isinstance(obj, str):
        s = _URL_CRED_RE.sub(r"\1***@", obj) if "://" in obj else obj
        if len(s) > _max_str():
            _state["truncated"] = True
            return s[:_max_str()] + f"…<truncated {len(s) - _max_str()} chars>"
        return s
    if isinstance(obj, bytes):
        _state["truncated"] = True
        return f"<bytes {len(obj)}>"
    if isinstance(obj, dict):
        # cookie 对象：value → ***
        is_cookie_obj = ("name" in obj and "value" in obj and any(k in obj for k in ("domain", "path", "httpOnly", "sameSite", "expires")))
        out = {}
        for k, v in obj.items():
            ks = str(k)
            if is_cookie_obj and ks == "value":
                out[ks] = "***"
                continue
            if _is_secret_key(ks) and not isinstance(v, (bool, int, float, type(None))):
                out[ks] = "***"
                continue
            if ks in ("data", "body") and isinstance(v, str):
                out[ks] = _mask_form(v)
                continue
            if ks in ("cookies", "cookie", "set-cookie", "set_cookie") and isinstance(v, str):
                out[ks] = "***"
                continue
            if ks in ("proxy", "url", "proxy_url") and isinstance(v, str):
                out[ks] = mask_url(v)
                continue
            out[ks] = sanitize(v, _depth + 1, _state)
        return out
    if isinstance(obj, (list, tuple)):
        limit = _max_list()
        items = list(obj)
        out = [sanitize(x, _depth + 1, _state) for x in items[:limit]]
        if len(items) > limit:
            _state["truncated"] = True
            out.append({"_truncated_items": len(items) - limit})
        return out
    return sanitize(str(obj), _depth, _state)


_HEAVY_KEYS = ("refs", "elements", "nodes", "text", "ax", "items", "extracts", "html", "result", "rows",
               "links", "frames", "cookies", "localStorage", "content", "trace")


def compact_receipt(res: dict):
    """脱敏 + 体积控制后的回执。返回 (receipt, truncated)。"""
    if not isinstance(res, dict):
        s = sanitize(res)
        return s, False
    state = {"truncated": False}
    rec = sanitize(res, 0, state)
    truncated = bool(state["truncated"])
    limit = _max_receipt()
    try:
        size = len(json.dumps(rec, ensure_ascii=False, default=str))
    except (TypeError, ValueError, OverflowError, RecursionError):
        size = 0
    if size > limit:
        truncated = True
        rec = dict(rec)
        for k in _HEAVY_KEYS:
            if k in rec and rec[k] not in (None, "", [], {}):
                v = rec[k]
                if isinstance(v, (list, dict)):
                    rec[k] = {"_omitted": f"{type(v).__name__} len={len(v)}"}
                else:
                    rec[k] = str(v)[:200] + "…<omitted>"
        # 若仍超限，再掐非核心字段
        try:
            size2 = len(json.dumps(rec, ensure_ascii=False, default=str))
        except (TypeError, ValueError, OverflowError, RecursionError):
            size2 = 0
        if size2 > limit:
            keep = {"ok", "code", "error", "profile", "action", "hint", "next_action", "session_clock", "changes",
                    "paused", "blocked", "applied", "adaptive", "captcha_alert", "url", "title", "score", "margin",
                    "confidence", "candidates", "thresholds"}
            slim = {k: v for k, v in rec.items() if k in keep}
            slim["_receipt_omitted_keys"] = [k for k in rec.keys() if k not in keep][:40]
            rec = slim
    return rec, truncated


def _iso(ts: float) -> str:
    return datetime.fromtimestamp(ts).astimezone().isoformat(timespec="milliseconds")


def _safe_json(obj) -> str:
    return json.dumps(obj, ensure_ascii=False, default=str, separators=(",", ":"))


def _extract_error(res) -> str | None:
    if not isinstance(res, dict):
        return None
    err = res.get("error")
    if isinstance(err, dict):
        return err.get("message") or err.get("code") or _safe_json(err)[:500]
    if err:
        return str(err)[:1000]
    return None


def _extract_code(res) -> str | None:
    if not isinstance(res, dict):
        return None
    c = res.get("code")
    if c:
        return str(c)
    err = res.get("error")
    if isinstance(err, dict) and err.get("code"):
        return str(err.get("code"))
    return None


def _summary_of(res) -> dict:
    """回执里的关键复盘字段（完整内容在 receipt 里）。"""
    if not isinstance(res, dict):
        return {}
    s = {}
    for k in ("changes", "paused", "blocked", "applied", "adaptive", "captcha_alert", "next_action", "hint",
              "score", "margin", "top_scores", "confidence", "candidates", "candidate_list", "thresholds",
              "staged", "applied", "engine", "status", "already_open", "closed", "acknowledged", "was_paused",
              "saved", "deleted", "total", "hits", "out", "extracts"):
        if k in res and res[k] not in (None, "", [], {}):
            s[k] = res[k]
    if "adaptive" not in s and res.get("code") == "ADAPTIVE_LOW_CONFIDENCE":
        # 低置信被拦截时关键字段在顶层
        for k in ("from", "kind", "css", "xpath", "tag", "text", "score", "margin", "top_scores", "confidence",
                  "candidates", "candidate_list", "thresholds"):
            if k in res:
                s[k] = res[k]
    return sanitize(s)


# ---------- 写入 ----------
def _cleanup_old(root: Path):
    global _LAST_CLEANUP_DAY
    today = time.strftime("%Y-%m-%d")
    if _LAST_CLEANUP_DAY == today:
        return
    _LAST_CLEANUP_DAY = today
    try:
        cutoff = time.time() - retention_days() * 86400
        if root.exists():
            for f in root.glob("????-??-??.jsonl"):
                try:
                    if f.stat().st_mtime < cutoff:
                        f.unlink()
                except OSError:
                    _log_ignore(__name__, "line 373")
    except OSError:
        _log_ignore(__name__, "line 375")


def _append(root: Path, entry: dict):
    if not enabled():
        return
    global _SEQ
    try:
        root.mkdir(parents=True, exist_ok=True)
        _cleanup_old(root)
        ts = float(entry.get("ts") or time.time())
        day = time.strftime("%Y-%m-%d", time.localtime(ts))
        line = _safe_json(entry) + "\n"
        with _LOCK:
            _SEQ += 1
            with open(root / f"{day}.jsonl", "a", encoding="utf-8", newline="\n") as f:
                f.write(line)
    except (OSError, UnicodeError, TypeError, ValueError):
        # 日志失败绝不影响主流程
        _log_ignore(__name__, "line 394")


def new_run_id(profile: str) -> str:
    return f"r-{time.strftime('%Y%m%d-%H%M%S')}-{profile}-{uuid.uuid4().hex[:4]}"


def _base_entry(kind: str, action: str | None, profile: str | None, source: str) -> dict:
    now = time.time()
    return {"v": SCHEMA_VERSION, "ts": round(now, 3), "time": _iso(now), "source": source,
            "kind": kind, "action": action, "profile": profile}


# ---------- 会话运行（run）状态 ----------
def session_start(session, profile: str):
    """open 成功后调用：给会话挂 run 记录（id/步数/统计），用于时间线与 session_end 汇总。"""
    run_id = new_run_id(profile)
    session._bk_run = {
        "id": run_id, "profile": profile, "started_at": time.time(),
        "steps": 0, "ok": 0, "fail": 0, "actions": {}, "codes": {},
        "adaptive_high": 0, "adaptive_low": 0, "captchas": 0, "blocked": 0,
    }
    return session._bk_run


def get_run(session) -> dict | None:
    return getattr(session, "_bk_run", None) if session is not None else None


def _redact_action_params(action: str, params: dict) -> dict:
    """动作级脱敏：密码框/敏感目标的 fill/type 输入值 → ***。"""
    if not isinstance(params, dict):
        return {}
    p = dict(params)
    tgt = " ".join(str(p.get(k) or "") for k in ("target", "selector", "xpath"))
    if str(action) in ("fill", "type") and _PWD_TARGET_RE.search(tgt):
        for k in ("value", "text"):
            if k in p and not str(p[k]).lower().startswith("env:"):
                p[k] = "***"
    return p


def record_action(kind: str, action: str, profile: str | None, params: dict | None, res, duration_ms: float,
                  session=None, extra: dict | None = None) -> dict | None:
    """记录一次守护进程动作/接口调用（含失败与被刹车拦截的回执）。"""
    if not enabled():
        return None
    params = _redact_action_params(str(action or ""), params or {})
    run = get_run(session)
    step = None
    if run is not None:
        run["steps"] += 1
        step = run["steps"]
    entry = _base_entry(kind, action, profile, "daemon")
    if run is not None:
        entry["run_id"] = run["id"]
        entry["step"] = step
    entry["duration_ms"] = round(float(duration_ms), 1)
    entry["ok"] = bool(res.get("ok")) if isinstance(res, dict) and "ok" in res else (True if res is None else None)
    code = _extract_code(res)
    err = _extract_error(res)
    if code:
        entry["code"] = code
    if err:
        entry["error"] = err[:1000]
    receipt, truncated = compact_receipt(res)
    entry["truncated"] = truncated
    if isinstance(res, dict):
        url = res.get("url") or res.get("last_nav") or (params or {}).get("url")
        if url:
            entry["url"] = mask_url(str(url))
        if res.get("title"):
            entry["title"] = sanitize(str(res.get("title")))[:300] if isinstance(str(res.get("title")), str) else None
        if res.get("session_clock"):
            entry["turn"] = res["session_clock"].get("turn") if isinstance(res["session_clock"], dict) else None
    entry["params"] = sanitize(params or {})
    entry["summary"] = _summary_of(res)
    entry["receipt"] = receipt
    if extra:
        entry.update(sanitize(extra))
    # 更新 run 统计
    if run is not None:
        act = str(action or "unknown")
        slot = run["actions"].setdefault(act, {"count": 0, "ok": 0, "fail": 0})
        slot["count"] += 1
        if entry.get("ok"):
            run["ok"] += 1
            slot["ok"] += 1
        else:
            run["fail"] += 1
            slot["fail"] += 1
        if code:
            run["codes"][code] = run["codes"].get(code, 0) + 1
        summ = entry.get("summary") or {}
        ad = summ.get("adaptive")
        if isinstance(ad, dict) and ad.get("relocated"):
            run["adaptive_high"] += 1
        if code == "ADAPTIVE_LOW_CONFIDENCE":
            run["adaptive_low"] += 1
        if summ.get("captcha_alert"):
            run["captchas"] += 1
        if code == "HALTED_ENV_CHANGED":
            run["blocked"] += 1
    _append(journal_root(), entry)
    # v1.28：全量本地数据集仅在本地追加隐私消除后的命令细节（不读 params/receipt 原文）
    try:
        from . import dataset
        dataset.observe_journal_entry(entry)
    except (ImportError, OSError, ValueError, TypeError, KeyError, AttributeError):
        _log_ignore(__name__, "line 503")
    # v1.31：拟人度评分的本地事件源（只写隐私最小化的动作节奏/来源信号标签）
    try:
        from . import humanity
        humanity.observe_journal_entry(entry)
    except (ImportError, OSError, ValueError, TypeError, KeyError, AttributeError):
        _log_ignore(__name__, "line 509")
    return entry


def record_session_end(session, reason: str = "close", res=None, duration_ms: float | None = None) -> dict | None:
    """关闭会话时写一条 kind=session_end，包含本次 run 的完整汇总（步数/成功率/错误码/自适应/验证码）。"""
    if not enabled() or session is None:
        return None
    if getattr(session, "_bk_end_logged", False):
        return None
    run = get_run(session)
    now = time.time()
    entry = _base_entry("session_end", "close", getattr(session, "profile", None), "daemon")
    entry["reason"] = reason
    entry["ok"] = bool(res.get("ok")) if isinstance(res, dict) and "ok" in res else True
    if res is not None:
        entry["receipt"], entry["truncated"] = compact_receipt(res) if isinstance(res, dict) else (sanitize(res), False)
    if run:
        entry["run_id"] = run["id"]
        entry["started_at"] = round(run["started_at"], 3)
        entry["duration_s"] = round(now - run["started_at"], 2)
        entry["steps"] = run["steps"]
        entry["ok_count"] = run["ok"]
        entry["fail_count"] = run["fail"]
        entry["actions"] = run["actions"]
        entry["codes"] = run["codes"]
        entry["adaptive"] = {"high": run["adaptive_high"], "low": run["adaptive_low"]}
        entry["captchas"] = run["captchas"]
        entry["blocked"] = run["blocked"]
    else:
        entry["duration_s"] = None
        entry["steps"] = 0
    if duration_ms is not None:
        entry["duration_ms"] = round(float(duration_ms), 1)
    session._bk_end_logged = True
    _append(journal_root(), entry)
    return entry


def record_event(kind: str, action: str | None = None, profile: str | None = None, **fields) -> dict | None:
    """记录非动作事件：daemon_start / daemon_stop / note / error / shutdown 等。"""
    if not enabled():
        return None
    entry = _base_entry(kind, action, profile, "daemon")
    entry.update(sanitize(fields))
    _append(journal_root(), entry)
    return entry


def record_note(text: str, profile: str | None = None, session=None) -> dict | None:
    run = get_run(session)
    entry = _base_entry("note", "note", profile, "daemon")
    if run is not None:
        entry["run_id"] = run["id"]
        entry["step"] = run["steps"]
    entry["text"] = str(text)[:4000]
    if session is not None and session.page is not None:
        try:
            entry["url"] = mask_url(session.page.url)
        except Exception:
            _log_ignore(__name__, "line 569")
    _append(journal_root(), entry)
    return entry


def record_cli(argv, profile: str | None, res, duration_ms: float, cmd: str | None = None):
    """记录一次 CLI 本地调用（profile/proxy/status/stop/...；logs 查询本身不记）。"""
    if not enabled():
        return
    entry = _base_entry("cli", cmd or (argv[0] if argv else None), profile, "cli")
    entry["argv"] = redact_argv(argv or [], cmd=cmd)
    entry["duration_ms"] = round(float(duration_ms), 1)
    if isinstance(res, dict):
        ok = res.get("ok")
        entry["ok"] = bool(ok) if ok is not None else None
        c = _extract_code(res)
        if c:
            entry["code"] = c
        e = _extract_error(res)
        if e:
            entry["error"] = e[:1000]
        # 只保留轻量结果摘要
        entry["result"] = {k: res[k] for k in ("ok", "error", "deleted", "created", "count", "total", "version",
                                               "closed", "stopping", "running", "purged", "name", "capability",
                                               "engine", "backend", "run_id", "out_dir", "files", "total_bytes",
                                               "artifacts", "attempts", "proxy_mode", "dry_run", "login_mode",
                                               "returned", "counts", "media_origin")
                           if k in res and res[k] is not None}
        arts = entry["result"].get("artifacts")
        if isinstance(arts, list) and len(arts) > 20:
            entry["result"]["artifacts"] = arts[:20] + [{"_truncated_items": len(arts) - 20}]
        if isinstance(res.get("picked"), dict):
            pk = res["picked"]
            entry["result"]["picked"] = {"id": pk.get("id"), "rank": pk.get("rank"), "kind": pk.get("kind"),
                                          "mode": pk.get("mode"), "format": pk.get("format"),
                                          "label": pk.get("label"), "source": pk.get("source_label"),
                                          "origin": pk.get("origin"),
                                          "url": mask_url(str(pk.get("url") or ""))}
        entry["result"] = sanitize(entry["result"])
        if res.get("url"):
            entry["url"] = mask_url(str(res["url"]))
        if res.get("capability"):
            entry["capability"] = res["capability"]
    else:
        entry["ok"] = None
    _append(cli_root(), entry)
    try:
        from . import dataset
        dataset.observe_cli(argv or [], cmd, res if isinstance(res, dict) else {}, duration_ms, profile=profile)
    except (ImportError, OSError, ValueError, TypeError, KeyError, AttributeError):
        _log_ignore(__name__, "line 619")


# ---------- 查询 ----------
_UNIT = {"s": 1, "m": 60, "h": 3600, "d": 86400, "w": 604800}


def parse_time(value, now: float | None = None) -> float | None:
    """解析时间参数：30m / 2h / 7d / 1w / today / yesterday / YYYY-MM-DD[ HH:MM[:SS]] / ISO。"""
    if value is None or value == "":
        return None
    if isinstance(value, (int, float)):
        return float(value)
    s = str(value).strip()
    now = time.time() if now is None else now
    m = re.fullmatch(r"(\d+(?:\.\d+)?)\s*([smhdw])", s, re.I)
    if m:
        return now - float(m.group(1)) * _UNIT[m.group(2).lower()]
    if s.lower() == "today":
        lt = time.localtime(now)
        return time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday, 0, 0, 0, 0, 0, -1))
    if s.lower() == "yesterday":
        lt = time.localtime(now - 86400)
        return time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday, 0, 0, 0, 0, 0, -1))
    if re.fullmatch(r"\d{9,13}(\.\d+)?", s):
        v = float(s)
        return v / 1000 if v > 1e11 else v
    t = s.replace("T", " ").replace("/", "-")
    if t.endswith("Z"):
        t = t[:-1]
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
        try:
            return time.mktime(time.strptime(t[:len(time.strftime(fmt))] if fmt != "%Y-%m-%d %H:%M:%S" else t, fmt))
        except (TypeError, ValueError, OverflowError, OSError):
            _log_ignore(__name__, "line 653"); continue
    try:
        dt = datetime.fromisoformat(s)
        if dt.tzinfo is None:
            return dt.timestamp()
        return dt.timestamp()
    except (TypeError, ValueError, OverflowError, OSError):
        return None


def _day_files(root: Path, since_ts: float | None = None) -> list[Path]:
    if not root.exists():
        return []
    files = sorted(root.glob("????-??-??.jsonl"))
    if since_ts is None:
        return files
    cutoff_day = time.strftime("%Y-%m-%d", time.localtime(since_ts - 86400))
    return [f for f in files if f.stem >= cutoff_day]


def _iter_file(f: Path):
    try:
        with open(f, "r", encoding="utf-8", errors="replace") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    obj = json.loads(line)
                    if isinstance(obj, dict):
                        yield obj
                except (TypeError, ValueError):
                    _log_ignore(__name__, "line 685"); continue
    except (OSError, UnicodeError):
        return


def load_entries(since: float | None = None, until: float | None = None, include_cli: bool = True,
                 sources: list[str] | None = None) -> list[dict]:
    """按时间升序加载日志条目（默认同时包含 daemon journal 与 cli）。"""
    entries: list[dict] = []
    roots = []
    if sources:
        if "daemon" in sources:
            roots.append(journal_root())
        if "cli" in sources:
            roots.append(cli_root())
    else:
        roots.append(journal_root())
        if include_cli:
            roots.append(cli_root())
    for root in roots:
        for f in _day_files(root, since):
            for obj in _iter_file(f):
                ts = float(obj.get("ts") or 0)
                if since is not None and ts < since:
                    continue
                if until is not None and ts > until:
                    continue
                entries.append(obj)
    entries.sort(key=lambda e: (float(e.get("ts") or 0), str(e.get("run_id") or ""), int(e.get("step") or 0)))
    return entries


def filter_entries(entries: list[dict], profile=None, run_id=None, action=None, kind=None, errors=False,
                   ok=None) -> list[dict]:
    out = []
    for e in entries:
        if profile and e.get("profile") != profile:
            continue
        if run_id and e.get("run_id") != run_id:
            continue
        if action and e.get("action") != action and e.get("kind") != action:
            continue
        if kind and e.get("kind") != kind:
            continue
        if errors and e.get("ok") is not False:
            continue
        if ok is not None and bool(e.get("ok")) != bool(ok):
            continue
        out.append(e)
    return out


# ---------- 统计 / 导出 ----------
def stats(entries: list[dict], profile=None, run_id=None) -> dict:
    es = filter_entries(entries, profile=profile, run_id=run_id)
    daemon = [e for e in es if e.get("source") != "cli"]
    cli = [e for e in es if e.get("source") == "cli"]
    acts = [e for e in daemon if e.get("kind") == "action"]
    total = len(acts)
    ok = sum(1 for e in acts if e.get("ok"))
    fail = total - ok
    by_action: dict[str, dict] = {}
    codes: dict[str, int] = {}
    slow = []
    for e in acts:
        a = str(e.get("action") or "unknown")
        slot = by_action.setdefault(a, {"count": 0, "ok": 0, "fail": 0, "total_ms": 0.0, "max_ms": 0.0})
        slot["count"] += 1
        if e.get("ok"):
            slot["ok"] += 1
        else:
            slot["fail"] += 1
        ms = float(e.get("duration_ms") or 0)
        slot["total_ms"] += ms
        slot["max_ms"] = max(slot["max_ms"], ms)
        if not e.get("ok") and e.get("code"):
            codes[str(e["code"])] = codes.get(str(e["code"]), 0) + 1
        slow.append((ms, a, e.get("time"), e.get("ok")))
    for slot in by_action.values():
        c = max(1, slot["count"])
        slot["avg_ms"] = round(slot["total_ms"] / c, 1)
        slot["max_ms"] = round(slot["max_ms"], 1)
        slot.pop("total_ms", None)
    slow.sort(reverse=True)

    def _relocated(e):
        ad = (e.get("summary") or {}).get("adaptive")
        return bool(isinstance(ad, dict) and ad.get("relocated"))

    adaptive_high = sum(1 for e in acts if _relocated(e))
    adaptive_low = sum(1 for e in acts if e.get("code") == "ADAPTIVE_LOW_CONFIDENCE")
    captcha = sum(1 for e in acts if (e.get("summary") or {}).get("captcha_alert"))
    blocked = sum(1 for e in acts if e.get("code") == "HALTED_ENV_CHANGED")
    sessions = [e for e in daemon if e.get("kind") == "session_end"]
    notes = [e for e in daemon if e.get("kind") == "note"]
    cli_fail = sum(1 for e in cli if e.get("ok") is False)
    insights = []
    if total:
        rate = ok / total * 100
        if fail:
            insights.append(f"动作失败 {fail}/{total}（成功率 {rate:.1f}%）；失败码分布：{codes or '无 code'}")
        else:
            insights.append(f"全部 {total} 个动作成功（100%）")
    if adaptive_low:
        insights.append(f"自适应重定位低置信被拦 {adaptive_low} 次：检查对应选择器，或用 bk adapt save 补特征、必要时调 adaptive_min_score")
    if adaptive_high:
        insights.append(f"自适应高置信重定位成功 {adaptive_high} 次：旧选择器已失效，建议把目标选择器改为回执里的 css/id")
    if blocked:
        insights.append(f"环境刹车拦截 {blocked} 次：检查 profile 是否中途被改（proxy/locale/engine 等）")
    if captcha:
        insights.append(f"遇到验证码 {captcha} 次：可查看对应回执的 captcha_alert 优化等待/验证码辅助策略")
    if slow and slow[0][0] > 5000:
        insights.append(f"最慢动作 {slow[0][1]} {slow[0][0]:.0f}ms（{slow[0][2]}）：可考虑缩短 timeout 或换更快路径")
    if cli_fail:
        insights.append(f"CLI 本地命令失败 {cli_fail} 次：查看 cli 日志里的 error")
    return {
        "ok": True,
        "entries": len(es),
        "daemon_entries": len(daemon),
        "cli_entries": len(cli),
        "actions": total, "ok_count": ok, "fail_count": fail,
        "ok_rate": round(ok / total * 100, 1) if total else None,
        "by_action": dict(sorted(by_action.items(), key=lambda kv: -kv[1]["count"])),
        "codes": dict(sorted(codes.items(), key=lambda kv: -kv[1])),
        "adaptive": {"high": adaptive_high, "low_blocked": adaptive_low},
        "captchas": captcha,
        "blocked": blocked,
        "sessions": len(sessions),
        "notes": len(notes),
        "slowest": [{"action": a, "duration_ms": round(ms, 1), "time": t, "ok": o} for ms, a, t, o in slow[:5]],
        "insights": insights,
    }


def _fmt_ms(ms) -> str:
    try:
        ms = float(ms or 0)
        return f"{ms:.0f}ms" if ms < 1000 else f"{ms / 1000:.2f}s"
    except (TypeError, ValueError, OverflowError):
        return "-"


def export_markdown(entries: list[dict], meta: dict | None = None) -> str:
    meta = meta or {}
    stat = stats(entries, profile=meta.get("profile"), run_id=meta.get("run_id"))
    lines = ["# browserkit 操作日志复盘", ""]
    lines.append(f"- 导出时间：{_iso(time.time())}")
    if meta.get("since") or meta.get("until"):
        lines.append(f"- 时间范围：{meta.get('since') or '最早'} ~ {meta.get('until') or '最新'}")
    if meta.get("profile"):
        lines.append(f"- profile：`{meta['profile']}`")
    if meta.get("run_id"):
        lines.append(f"- run：`{meta['run_id']}`")
    lines += ["", "## 汇总", "", "| 指标 | 值 |", "|---|---|"]
    lines.append(f"| 条目 | {stat['entries']}（daemon {stat['daemon_entries']} / cli {stat['cli_entries']}） |")
    lines.append(f"| 动作 | {stat['actions']}（成功 {stat['ok_count']} / 失败 {stat['fail_count']}，成功率 {stat['ok_rate']}%） |")
    lines.append(f"| 会话 run | {stat['sessions']} |")
    lines.append(f"| 自适应重定位 | 高置信 {stat['adaptive']['high']} / 低置信被拦 {stat['adaptive']['low_blocked']} |")
    lines.append(f"| 验证码 | {stat['captchas']} |")
    lines.append(f"| 环境刹车 | {stat['blocked']} |")
    if stat["insights"]:
        lines += ["", "### 自动洞察", ""] + [f"- {x}" for x in stat["insights"]]
    if stat["by_action"]:
        lines += ["", "### 动作分布", "", "| action | 次数 | 成功 | 失败 | 平均耗时 | 最慢 |", "|---|---|---|---|---|---|"]
        for a, s in stat["by_action"].items():
            lines.append(f"| {a} | {s['count']} | {s['ok']} | {s['fail']} | {_fmt_ms(s['avg_ms'])} | {_fmt_ms(s['max_ms'])} |")
    if stat["codes"]:
        lines += ["", "### 失败码分布", "", "| code | 次数 |", "|---|---|"]
        for c, n in stat["codes"].items():
            lines.append(f"| {c} | {n} |")
    if stat["slowest"]:
        lines += ["", "### 最慢动作", "", "| action | 耗时 | 时间 | ok |", "|---|---|---|---|"]
        for x in stat["slowest"]:
            lines.append(f"| {x['action']} | {_fmt_ms(x['duration_ms'])} | {x['time']} | {x['ok']} |")

    daemon = [e for e in entries if e.get("source") != "cli"]
    groups: dict[str, list[dict]] = {}
    for e in daemon:
        key = e.get("run_id") or "__none__"
        groups.setdefault(key, []).append(e)
    lines += ["", "## 会话时间线", ""]
    if not groups:
        lines.append("（无 daemon 记录）")
    for key, items in groups.items():
        if key == "__none__":
            title = "无会话记录（fetch / note / 事件）"
        else:
            prof = items[0].get("profile") or "?"
            end = next((e for e in items if e.get("kind") == "session_end"), None)
            title = f"run `{key}`（profile={prof}）"
            if end:
                title += f" — steps={end.get('steps')} 成功={end.get('ok_count')} 失败={end.get('fail_count')} 时长={end.get('duration_s')}s"
        lines += [f"### {title}", ""]
        lines += ["| step | 时间 | kind/action | ok | code | 耗时 | 目标 / URL | 备注 |", "|---|---|---|---|---|---|---|---|"]
        for e in items:
            if e.get("kind") == "session_end":
                continue
            t = (e.get("time") or "")[11:23]
            kind = e.get("kind")
            act = e.get("action") or ""
            ka = f"{kind}/{act}" if kind != "action" else str(act)
            p = e.get("params") or {}
            tgt = p.get("target") or p.get("url") or p.get("selector") or e.get("url") or ""
            if not tgt and p.get("text"):
                tgt = str(p.get("text"))
            note = ""
            summ = e.get("summary") or {}
            if e.get("kind") == "note":
                note = str(e.get("text") or (e.get("params") or {}).get("text") or "")[:120]
            elif summ.get("adaptive") and isinstance(summ["adaptive"], dict) and summ["adaptive"].get("relocated"):
                ad = summ["adaptive"]
                note = f"adaptive→{ad.get('css')} score={ad.get('score')}"
            elif e.get("code") == "ADAPTIVE_LOW_CONFIDENCE":
                note = f"低置信拦截 score={(e.get('summary') or {}).get('score')}"
            elif e.get("code") == "HALTED_ENV_CHANGED":
                note = "环境变更刹车（未执行）"
            elif summ.get("captcha_alert"):
                note = "captcha"
            elif e.get("error"):
                note = str(e.get("error"))[:100]
            lines.append(f"| {e.get('step') if e.get('step') is not None else ''} | {t} | {ka} | {e.get('ok')} | "
                         f"{e.get('code') or ''} | {_fmt_ms(e.get('duration_ms'))} | {str(tgt)[:80].replace('|', '/')} | {note.replace('|', '/')} |")
        # 失败/拦截/笔记 的关键回执
        interesting = [e for e in items if e.get("kind") == "note" or e.get("ok") is False or e.get("code")]
        if interesting:
            lines += ["", "<details><summary>关键回执（失败 / 拦截 / note）</summary>", ""]
            for e in interesting[:20]:
                if e.get("kind") == "note":
                    lines.append(f"- **note** {e.get('text')}")
                    continue
                rec = e.get("receipt") or {}
                hint = rec.get("hint") if isinstance(rec, dict) else None
                err = e.get("error") or (rec.get("error") if isinstance(rec, dict) else None)
                lines.append(f"- **{e.get('action')}** ok={e.get('ok')} code={e.get('code')} error={str(err or '')[:200]}")
                if hint:
                    lines.append(f"  - hint: {str(hint)[:300]}")
                if isinstance(rec, dict) and rec.get("next_action"):
                    lines.append(f"  - next_action: `{json.dumps(rec['next_action'], ensure_ascii=False)[:200]}`")
            lines += ["", "</details>"]
        lines.append("")

    cli = [e for e in entries if e.get("source") == "cli"]
    if cli:
        lines += ["## CLI 本地命令", "", "| 时间 | 命令 | ok | 耗时 | 错误 |", "|---|---|---|---|---|"]
        for e in cli:
            argv = " ".join(str(x) for x in (e.get("argv") or []))
            lines.append(f"| {(e.get('time') or '')[11:23]} | {argv[:160].replace('|', '/')} | {e.get('ok')} | "
                         f"{_fmt_ms(e.get('duration_ms'))} | {str(e.get('error') or '')[:80].replace('|', '/')} |")
        lines.append("")
    return "\n".join(lines)


def export_jsonl(entries: list[dict]) -> str:
    return "\n".join(_safe_json(e) for e in entries) + ("\n" if entries else "")


def clear(older_than_days: int | None = None, all_: bool = False) -> dict:
    """清理日志文件。all_=True 清空全部；older_than_days=N 只删 N 天前的文件。"""
    removed = []
    cutoff_ts = time.time() - older_than_days * 86400 if older_than_days is not None else None
    for root in (journal_root(), cli_root()):
        if not root.exists():
            continue
        for f in sorted(root.glob("????-??-??.jsonl")):
            try:
                if all_ or (cutoff_ts is not None and f.stat().st_mtime < cutoff_ts):
                    f.unlink()
                    removed.append(str(f))
            except OSError:
                _log_ignore(__name__, "line 954")
    return {"ok": True, "removed": len(removed), "files": removed[:50],
            "journal_dir": str(journal_root()), "cli_dir": str(cli_root())}
