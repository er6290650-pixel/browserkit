"""拟人度分数历史记录与趋势摘要（从 humanity.py 拆出，仅本地、只存分数/标签/站点键）。"""
from __future__ import annotations

from datetime import datetime, timezone

HISTORY_MAX = 300
TREND_DELTA = 2.0


def _round(v: float, nd: int = 1):
    return round(float(v), nd)


def _now_iso(ts: float) -> str:
    return datetime.fromtimestamp(float(ts), timezone.utc).replace(microsecond=0).isoformat()


def _labels_compact(snap: dict, limit: int = 4) -> list[dict]:
    out = []
    for x in (snap.get("scores", {}).get("labels") or [])[:limit]:
        out.append({"source": x.get("source"), "label": x.get("label"), "evidence": (x.get("evidence") or [])[:3]})
    return out


def _label_sig(labels: list[dict]) -> list[str]:
    return sorted({str(x.get("label")) for x in labels if x.get("label")})


def _history_point(profile_key: str, snap: dict, now: float) -> dict:
    sc = snap.get("scores") or {}
    strict, daily = sc.get("strict") or {}, sc.get("daily") or {}
    labels = _labels_compact(snap, limit=4)
    return {
        "ts": round(now, 3),
        "at": _now_iso(now),
        "profile": profile_key,
        "site": snap.get("site"),
        "strict": strict.get("score"),
        "daily": daily.get("score"),
        "generic": daily.get("generic"),
        "site_score": daily.get("site"),
        "labels": sorted({str(x.get("label")) for x in labels if x.get("label")})[:8],
    }


def _append_history(doc: dict, profile_key: str, snap: dict, now: float) -> None:
    if snap.get("scores", {}).get("strict", {}).get("score") is None and \
            snap.get("scores", {}).get("daily", {}).get("score") is None:
        return
    hist = doc.get("history")
    if not isinstance(hist, list):
        hist = []
    hist.append(_history_point(profile_key, snap, now))
    doc["history"] = hist[-HISTORY_MAX:]


def _series_summary(values: list[float], name: str) -> dict:
    if not values:
        return {"name": name, "count": 0, "latest": None, "min": None, "max": None,
                "avg": None, "delta": None}
    delta = round(values[-1] - values[0], 1)
    return {
        "name": name, "count": len(values), "latest": _round(values[-1], 1),
        "min": _round(min(values), 1), "max": _round(max(values), 1),
        "avg": _round(sum(values) / len(values), 1), "delta": delta,
    }


def history(profile: str | None = None, limit: int = 20) -> dict:
    """读取本地拟人度分数历史并生成趋势摘要（不包含 URL/正文等隐私字段）。"""
    try:
        lim = max(1, min(HISTORY_MAX, int(limit or 20)))
    except (TypeError, ValueError):
        lim = 20
    from . import humanity as h
    doc = h._load_state()
    raw = doc.get("history") if isinstance(doc.get("history"), list) else []
    items = [x for x in raw if isinstance(x, dict)]
    if profile:
        items = [x for x in items if x.get("profile") in (profile, "*")]
    total = len(items)
    tail = items[-lim:]
    series = {}
    trend_basis = "insufficient"
    for key in ("strict", "daily", "generic", "site_score"):
        vals = [float(x[key]) for x in tail if x.get(key) is not None]
        series[key] = _series_summary(vals, key)
    strict_vals = [float(x["strict"]) for x in tail if x.get("strict") is not None]
    daily_vals = [float(x["daily"]) for x in tail if x.get("daily") is not None]
    deltas = [s["delta"] for s in (series["strict"], series["daily"]) if s.get("delta") is not None]
    if deltas:
        d = min(deltas)
        if d >= TREND_DELTA:
            trend = "improving"
        elif d <= -TREND_DELTA:
            trend = "declining"
        else:
            trend = "stable"
        trend_basis = "delta>=%.1f" % TREND_DELTA
    else:
        trend = "no_data"
    return {
        "ok": True,
        "experimental": h.EXPERIMENTAL,
        "local_only": h.LOCAL_ONLY,
        "profile": profile,
        "path": str(h.state_path()),
        "total": total,
        "returned": len(tail),
        "limit": lim,
        "history_max": HISTORY_MAX,
        "summary": {
            "trend": trend,
            "trend_basis": trend_basis,
            "strict": series["strict"],
            "daily": series["daily"],
            "generic": series["generic"],
            "site": series["site_score"],
            "points": len(tail),
            "strict_points": len(strict_vals),
            "daily_points": len(daily_vals),
        },
        "items": tail,
        "privacy": dict(h.PRIVACY_CONTRACT),
        "disclaimer": {"zh": h.DISCLAIMER},
        "hint": ("历史分数由运行时每回合 check_alert 自动记录（只存分数/标签/站点键，不存 URL 路径与正文）；"
                 "bk humanity history [-p PROFILE] [--limit N] 查看最近记录与趋势。"),
    }

labels_compact = _labels_compact
label_sig = _label_sig
append_history = _append_history

