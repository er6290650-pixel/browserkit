"""Route trace ring buffer helpers extracted from route.py (bounded, in-memory only)."""
from __future__ import annotations
from .log_utils import ignore as _log_ignore

import copy
import json
import secrets
import time

def _r():
    """延迟取 route 模块：避免 route.py 底部导入本模块时形成循环导入。"""
    from . import route
    return route


def _trace_bytes(trace: dict) -> int:
    """估算一条轨迹的 JSON 字节数（命中内部缓存则直接返回）。"""
    try:
        cached = trace.get("_bytes")
        if isinstance(cached, int) and cached >= 0:
            return cached
        return len(json.dumps(trace, ensure_ascii=False, default=str).encode("utf-8"))
    except (TypeError, ValueError, RecursionError):
        return 0


def _trace_ts(trace: dict, fallback: float) -> float:
    ts = trace.get("_ts")
    if isinstance(ts, (int, float)):
        return float(ts)
    raw = trace.get("created_at")
    if isinstance(raw, str) and raw:
        try:
            from datetime import datetime
            return datetime.fromisoformat(raw.replace("Z", "+00:00")).timestamp()
        except (ValueError, TypeError):
            _log_ignore(__name__, "line 36")
    return fallback


def prune_traces(ring, now: float | None = None) -> dict:
    """按 TTL / 单条上限 / 总字节上限清理轨迹缓存（保留最新）。

    同时兼容 deque（daemon ROUTE_TRACES）与普通 list（单测）；只在有变化时重写容器。
    """
    r = _r()
    now = time.time() if now is None else float(now)
    if ring is None:
        return {"dropped": 0, "count": 0, "bytes": 0}
    items = []
    dropped = 0
    try:
        snapshot = list(ring)
    except Exception:  # noqa: BLE001
        return {"dropped": 0, "count": 0, "bytes": 0}
    for t in snapshot:
        if not isinstance(t, dict):
            dropped += 1
            continue
        if now - _trace_ts(t, now) > r.TRACE_TTL_SECONDS:
            dropped += 1
            continue
        size = _trace_bytes(t)
        if size > r.TRACE_MAX_BYTES:
            dropped += 1
            continue
        items.append((t, size))
    total = sum(size for _, size in items)
    cut = 0
    while total > r.TRACE_TOTAL_BYTES and cut < len(items):
        total -= items[cut][1]
        cut += 1
        dropped += 1
    keep = [t for t, _ in items[cut:]]
    if dropped or len(keep) != len(snapshot):
        try:
            ring.clear()
            ring.extend(keep)
        except Exception:  # noqa: BLE001
            _log_ignore(__name__, "line 79")
    return {"dropped": dropped, "count": len(keep), "bytes": total}


def drop_trace(traces, trace_id: str | None) -> bool:
    """从轨迹缓存中移除指定 trace_id（蒸馏消费后 / 手动丢弃）。"""
    tid = str(trace_id or "").strip()
    if not tid or traces is None:
        return False
    try:
        snapshot = list(traces)
    except Exception:  # noqa: BLE001
        return False
    keep = [t for t in snapshot if not (isinstance(t, dict) and t.get("trace_id") == tid)]
    if len(keep) == len(snapshot):
        return False
    try:
        traces.clear()
        traces.extend(keep)
        return True
    except Exception:  # noqa: BLE001
        return False


def trace_stats(traces, now: float | None = None) -> dict:
    """只读统计（不修改容器），供 /health 展示；过期条目单独计数。"""
    r = _r()
    now = time.time() if now is None else float(now)
    count = 0
    expired = 0
    total = 0
    try:
        snapshot = list(traces or [])
    except Exception:  # noqa: BLE001
        snapshot = []
    for t in snapshot:
        if not isinstance(t, dict):
            continue
        if now - _trace_ts(t, now) > r.TRACE_TTL_SECONDS:
            expired += 1
            continue
        count += 1
        total += _trace_bytes(t)
    return {
        "count": count,
        "expired": expired,
        "bytes": total,
        "max_count": r.TRACE_BUFFER_MAX,
        "ttl_seconds": r.TRACE_TTL_SECONDS,
        "max_trace_bytes": r.TRACE_MAX_BYTES,
        "max_total_bytes": r.TRACE_TOTAL_BYTES,
    }


def record_trace(ring, *, profile: str, norm: dict, res: dict) -> str | None:
    """把一次成功的 batch/script 执行记入 daemon 内存环形缓冲（不落盘；不含页面正文）。

    轨迹只用于同一 daemon 生命周期内的蒸馏；受 TTL / 单条字节 / 总字节上限约束，
    daemon 重启、过期或蒸馏消费后消失。
    """
    r = _r()
    if not isinstance(norm, dict) or not isinstance(res, dict) or not res.get("ok"):
        return None
    start_url = ""
    for st in res.get("steps") or []:
        if isinstance(st, dict) and st.get("action") == "goto" and st.get("url"):
            start_url = str(st["url"])
            break
    if not start_url:
        u = (norm.get("vars") or {}).get("u") or (norm.get("vars") or {}).get("url")
        if isinstance(u, str) and u:
            start_url = u
    if not start_url:
        for node in norm.get("steps") or []:
            if isinstance(node, dict) and node.get("action") == "goto" and isinstance(node.get("url"), str):
                if not r._TEMPLATE_RE.search(node["url"]):
                    start_url = node["url"]
                    break
    final_url, title, text = r._result_url_title_text(res)
    if not start_url:
        start_url = final_url
    trace = {
        "trace_id": f"tr_{secrets.token_hex(6)}",
        "created_at": r._now_iso(),
        "profile": str(profile or "default")[:64],
        "name": r._clean_str(norm.get("name"), r.MAX_NAME_LEN) or None,
        "mode": norm.get("mode") or r.batch.MODE_BATCH,
        "ok": True,
        "code": res.get("code"),
        "duration_ms": res.get("duration_ms"),
        "executed": res.get("executed"),
        "start_url": start_url,
        "final_url": final_url,
        "text_chars": len(text),
        "spec": {
            "steps": copy.deepcopy(norm.get("steps") or []),
            "vars": copy.deepcopy(norm.get("vars") or {}),
        },
        "_ts": time.time(),
        "_bytes": 0,
    }
    try:
        size = len(json.dumps(trace, ensure_ascii=False, default=str).encode("utf-8"))
    except (TypeError, ValueError, RecursionError):
        return None
    trace["_bytes"] = size
    if size > r.TRACE_MAX_BYTES:
        return None
    try:
        ring.append(trace)
    except Exception:  # noqa: BLE001
        return None
    prune_traces(ring)
    return trace["trace_id"]


def trace_summary(trace: dict) -> dict:
    """对外只暴露元数据：不返回步骤、变量值、URL 路径或页面正文。"""
    return {
        "trace_id": trace.get("trace_id"),
        "created_at": trace.get("created_at"),
        "profile": trace.get("profile"),
        "name": trace.get("name"),
        "mode": trace.get("mode"),
        "duration_ms": trace.get("duration_ms"),
        "executed": trace.get("executed"),
        "text_chars": trace.get("text_chars"),
    }


def pick_trace(traces, trace_id: str | None = None, profile: str | None = None) -> dict | None:
    items = [t for t in (traces or []) if isinstance(t, dict)]
    tid = str(trace_id).strip() if trace_id else ""
    if tid and tid.lower() not in ("last", "latest"):
        for t in reversed(items):
            if t.get("trace_id") == tid:
                return t
        return None
    for t in reversed(items):
        if profile and t.get("profile") != profile:
            continue
        return t
    return None
