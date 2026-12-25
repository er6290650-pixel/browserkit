"""browserkit 本地偏好画像（Local Preference Learner, v1.12）。

设计目标 / Design goals
----------------------
- **本地运行（local-only）**：不发起任何网络请求，不接入任何遥测/上报端点。
- **非隐私（non-sensitive）**：只从本地操作日志中读取白名单字段——动作名、时间、耗时、成功/失败、
  运行模式、引擎、下载 mode/format。**绝不读取或保存** URL、页面标题/正文、选择器、输入内容、
  Cookie、表单值、文件名/路径、备注、错误原文或任何凭据。
- **用户自主（user-controlled）**：只在显式执行 `bk pref learn/show --refresh` 时扫描本地日志；
  不后台采集、不自动修改配置；`apply --yes` 才会写入运行模式，其余只给建议。
- **可解释（explainable）**：采用 frecency（frequency × recency）加权：越近、越常用/越成功的
  行为权重越高，并在回执中展示权重与占比。

算法说明：frecency 概念与指数衰减公式参考 Mozilla Places ranking 公开文档
（https://github.com/mozilla-firefox/firefox/blob/main/browser/components/urlbar/docs/ranking.md）；
本模块为标准库独立实现，未复制 Mozilla 代码，也不依赖任何第三方包。
"""
from __future__ import annotations

import json
import math
import os
import re
import time
from collections import defaultdict
from datetime import datetime
from pathlib import Path

from . import journal, modes, paths

SCHEMA_VERSION = 1
DEFAULT_HALF_LIFE_DAYS = 14.0
DEFAULT_WINDOW_DAYS = 30.0
DEFAULT_MAX_ENTRIES = 20000

ENGINES = ("camoufox", "chromium")
DOWNLOAD_MODES = ("auto", "video", "info", "gallery", "xhs", "stream", "record", "watch", "file", "sniff", "probe")
IGNORED_ACTIONS = {
    "", "mode", "pref", "prefs", "privacy", "trust", "logs", "stop", "shutdown", "daemon_start", "daemon_stop",
    "status", "doctor", "serve", "mcp", "sessions", "profile", "proxy",
}
ACTION_ALIASES = {
    "snapshot": "snap", "fp": "fingerprint", "dl": "download", "download_sniff": "download",
    "download_video": "download", "download_audio": "download", "download_file": "download",
    "download_gallery": "download", "download_xhs": "download", "download_stream": "download",
    "download_record": "download", "download_watch": "download", "download_info": "download",
}
_SAFE_TOKEN = re.compile(r"^[A-Za-z0-9_.+-]{1,24}$")

DISCLAIMER_ZH = (
    "免责声明：本功能仅在本机运行，用于让你根据自己产生的本地使用数据了解并调整个人操作偏好。"
    "它不联网、不提供任何遥测或数据上传，不读取/保存页面内容、URL、输入值、Cookie、凭据、文件名等隐私信息，"
    "只统计动作类型、引擎/模式、下载类型/格式、活跃时段与成功/失败等非隐私计数。"
    "所有结果仅为启发式建议，不构成对任何第三方的画像、监控、预测或自动化决策；是否启用、导出或清理完全由你控制。"
    "请遵守目标站点条款与适用法律，仅在你拥有或获授权的环境使用 browserkit。"
)
DISCLAIMER_EN = (
    "Disclaimer: this feature runs strictly on your machine and helps you understand and tune your own workflow "
    "preferences from locally generated usage data. It makes no network calls, has no telemetry, and never reads or "
    "stores page content, URLs, input values, cookies, credentials, or filenames. It only aggregates non-sensitive "
    "counts such as action type, engine/mode, download type/format, active hours, and success/failure. Outputs are "
    "heuristic suggestions for your own use only — not profiling, monitoring, or automated decisions about others. "
    "You control whether to run, export, or clear it. Use browserkit only on sites and accounts you own or are "
    "authorized to automate, and follow applicable terms and law."
)
PRIVACY_CONTRACT = {
    "network": False,
    "telemetry": False,
    "reads_raw_content": False,
    "stores_raw_values": False,
    "reads": ["action", "ts", "duration_ms", "ok", "engine", "runtime_mode", "download_mode", "format", "hour"],
    "never_reads": ["url", "title", "page_text", "params", "selectors", "input_values", "cookies", "credentials",
                    "filenames", "notes", "error_messages"],
}


def pref_path() -> Path:
    override = os.environ.get("BK_PREF_PATH")
    return Path(override).expanduser() if override else (paths.DATA_DIR / "preferences.json")


def _now_iso(ts: float | None = None) -> str:
    return datetime.fromtimestamp(time.time() if ts is None else ts).astimezone().isoformat(timespec="seconds")


def _empty_doc() -> dict:
    return {
        "v": SCHEMA_VERSION,
        "updated_at": None,
        "half_life_days": DEFAULT_HALF_LIFE_DAYS,
        "window_days": DEFAULT_WINDOW_DAYS,
        "samples": {"entries": 0, "used": 0, "success": 0, "failed": 0},
        "preferences": {},
        "signals": {},
        "suggestions": [],
        "privacy": dict(PRIVACY_CONTRACT),
        "disclaimer": {"zh": DISCLAIMER_ZH, "en": DISCLAIMER_EN},
    }


def _load_doc() -> dict | None:
    p = pref_path()
    if not p.exists():
        return None
    try:
        doc = json.loads(p.read_text(encoding="utf-8"))
        if isinstance(doc, dict) and doc.get("v") == SCHEMA_VERSION:
            return doc
    except Exception:
        return None
    return None


def _atomic_write(doc: dict) -> Path:
    p = pref_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(p.suffix + ".tmp")
    tmp.write_text(json.dumps(doc, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(p)
    return p


def _decay_weight(entry: dict, now: float, half_life_days: float, window_days: float) -> float:
    try:
        ts = float(entry.get("ts") or 0)
    except Exception:
        return 0.0
    if ts <= 0:
        ts = now
    age_days = max(0.0, (now - ts) / 86400.0)
    if age_days > window_days:
        return 0.0
    decay = 0.5 ** (age_days / max(0.5, half_life_days))
    return decay * (1.0 if entry.get("ok") is not False else 0.25)


def _arg_after(argv: list, flag: str) -> str | None:
    try:
        i = argv.index(flag)
    except ValueError:
        return None
    if i + 1 < len(argv) and _SAFE_TOKEN.match(str(argv[i + 1])):
        return str(argv[i + 1]).lower()
    return None


def _first_token(argv: list, allowed: tuple[str, ...]) -> str | None:
    for tok in argv[1:]:
        s = str(tok).lower()
        if s in allowed:
            return s
        if not s.startswith("-"):
            break
    return None


def _canonical_action(raw: str) -> str:
    a = str(raw or "").strip().lower()
    return ACTION_ALIASES.get(a, a)


def _extract_signals(entry: dict, weight: float, signals: dict) -> None:
    """Extract only allowlisted non-sensitive signals from one journal entry."""
    if not isinstance(entry, dict) or weight <= 0:
        return
    action_raw = str(entry.get("action") or "").strip().lower()
    kind = str(entry.get("kind") or "").strip().lower()
    argv = entry.get("argv") if isinstance(entry.get("argv"), list) else []

    # Time-of-day bucket (local time only; no date/location stored).
    try:
        ts = float(entry.get("ts") or 0)
    except Exception:
        ts = 0.0
    if ts > 0:
        signals["hours"][str(datetime.fromtimestamp(ts).hour)] += weight
    else:
        signals["hours"]["unknown"] += weight

    # Explicit runtime-mode switch is the strongest preference signal.
    if action_raw == "mode" and isinstance(argv, list):
        for i, tok in enumerate(argv):
            if str(tok).lower() == "set" and i + 1 < len(argv) and str(argv[i + 1]).lower() in modes.MODE_ORDER:
                signals["runtime_modes"][str(argv[i + 1]).lower()] += weight * 2.0
                break

    # Runtime mode / engine from whitelisted receipt fields only.
    receipt = entry.get("receipt") if isinstance(entry.get("receipt"), dict) else {}
    for src in (receipt, entry.get("summary") if isinstance(entry.get("summary"), dict) else {}):
        eng = str(src.get("engine") or "").lower()
        if eng in ENGINES:
            signals["engines"][eng] += weight * 1.2
        rm = str(src.get("runtime_mode") or "").lower()
        if rm in modes.MODE_ORDER:
            signals["runtime_modes"][rm] += weight * 0.6

    # CLI explicit flags (only allowlisted values; never read URLs/other args).
    if argv:
        eng = _arg_after(argv, "--engine")
        if eng in ENGINES and action_raw in ("open", "profile", "create", "set"):
            signals["engines"][eng] += weight
        dl_mode = None
        if action_raw in ("download", "dl") and len(argv) > 1:
            dl_mode = _first_token(argv, DOWNLOAD_MODES)
        elif action_raw.startswith("download_"):
            suffix = action_raw[len("download_"):]
            if suffix in DOWNLOAD_MODES:
                dl_mode = suffix
        if dl_mode in DOWNLOAD_MODES:
            signals["download_modes"][dl_mode] += weight
            fmt = _arg_after(argv, "--format")
            if fmt and fmt in ("mp4", "mp3", "m4a", "webm", "mkv", "m3u8", "jpg", "png", "pdf", "zip", "gif", "wav", "flac"):
                signals["formats"][fmt] += weight
        if action_raw in ("download", "download_sniff"):
            fmt = _arg_after(argv, "--format")
            if fmt and fmt in ("mp4", "mp3", "m4a", "webm", "mkv", "m3u8", "jpg", "png", "pdf", "zip", "gif", "wav", "flac"):
                signals["formats"][fmt] += weight

    # Action mix (generic command names only; meta commands excluded).
    action = _canonical_action(action_raw or kind)
    if action and action not in IGNORED_ACTIONS and not action.startswith("daemon"):
        signals["actions"][action] += weight


def _rank_signal(mapping: dict[str, float], min_share: float = 0.0) -> list[dict]:
    clean = {k: float(v) for k, v in mapping.items() if v > 0 and k}
    total = sum(clean.values())
    if total <= 0:
        return []
    ranked = sorted(clean.items(), key=lambda kv: (-kv[1], kv[0]))
    out = []
    for i, (k, v) in enumerate(ranked[:10]):
        share = v / total
        out.append({"value": k, "score": round(v, 3), "share": round(share, 3), "rank": i + 1})
    return [x for x in out if x["share"] >= min_share]


def _summarize(signals: dict) -> dict:
    prefs = {}
    actions = _rank_signal(signals["actions"])
    if actions:
        prefs["top_actions"] = actions[:5]

    for key, src in (("engine", "engines"), ("runtime_mode", "runtime_modes"),
                     ("download_mode", "download_modes"), ("format", "formats")):
        ranked = _rank_signal(signals[src])
        if ranked:
            top = dict(ranked[0])
            top["confidence"] = top["share"]
            prefs[key] = top

    hours = _rank_signal(signals["hours"])
    prefs["active_hours"] = [{"hour": int(h["value"]) if str(h["value"]).isdigit() else h["value"],
                               "share": h["share"], "score": h["score"]} for h in hours[:3]]
    return prefs


def _build_suggestions(prefs: dict, samples: dict, total_used: int) -> list[dict]:
    out: list[dict] = []
    current_mode = None
    try:
        current_mode = modes.active_mode_name()
    except Exception:
        current_mode = None

    rm = prefs.get("runtime_mode")
    if rm and rm["confidence"] >= 0.55 and total_used >= 3 and rm["value"] != current_mode:
        out.append({
            "id": "mode", "kind": "applyable", "confidence": rm["confidence"],
            "title": f"运行模式可设为 {rm['value']}",
            "reason": f"近期加权记录中 {rm['value']} 占 {round(rm['confidence'] * 100)}%（当前：{current_mode or '未知'}）。",
            "command": f"bk mode set {rm['value']}",
        })

    eng = prefs.get("engine")
    if eng and eng["confidence"] >= 0.6 and total_used >= 3:
        out.append({
            "id": "engine", "kind": "suggestion", "confidence": eng["confidence"],
            "title": f"新建 profile 可优先选择 {eng['value']}",
            "reason": f"近期成功会话中 {eng['value']} 占比 {round(eng['confidence'] * 100)}%。",
            "command": f"bk profile create <name> --engine {eng['value']}",
        })

    dm = prefs.get("download_mode")
    fmt = prefs.get("format")
    if dm and dm["confidence"] >= 0.55 and total_used >= 3:
        cmd = f"bk download {dm['value']} <url>"
        if fmt:
            cmd += f" --format {fmt['value']}"
        out.append({
            "id": "download", "kind": "suggestion", "confidence": dm["confidence"],
            "title": f"下载可默认先用 {dm['value']} 路由" + (f"，格式优先 {fmt['value']}" if fmt else ""),
            "reason": "根据你本地历史上成功的下载类型与格式统计。",
            "command": cmd,
        })

    hours = prefs.get("active_hours") or []
    if hours:
        vals = [h["hour"] for h in hours if isinstance(h["hour"], int)]
        if vals:
            out.append({
                "id": "hours", "kind": "informational", "confidence": sum(h["share"] for h in hours),
                "title": "常用时段：" + "、".join(f"{h:02d}:00–{(h + 1) % 24:02d}:00" for h in vals),
                "reason": "仅用于安排你自己的批处理/复盘时间，不用于规避任何站点规则。",
            })

    used = max(1, int(samples.get("used") or 0))
    fail_rate = float(samples.get("failed") or 0) / used
    if used >= 10 and fail_rate >= 0.25:
        out.append({
            "id": "failures", "kind": "informational", "confidence": round(fail_rate, 3),
            "title": f"失败率偏高（{round(fail_rate * 100)}%）",
            "reason": "建议用本地日志复盘失败步骤，而不是重复盲试。",
            "command": "bk logs stats --since 7d",
        })
    return out


def learn(half_life_days: float = DEFAULT_HALF_LIFE_DAYS, window_days: float = DEFAULT_WINDOW_DAYS,
          max_entries: int = DEFAULT_MAX_ENTRIES, entries: list[dict] | None = None,
          now: float | None = None, persist: bool = True) -> dict:
    """Scan local logs (allowlisted fields only) and compute local preference snapshot."""
    now = time.time() if now is None else float(now)
    half_life_days = max(0.5, float(half_life_days or DEFAULT_HALF_LIFE_DAYS))
    window_days = max(1.0, float(window_days or DEFAULT_WINDOW_DAYS))
    max_entries = max(10, int(max_entries or DEFAULT_MAX_ENTRIES))

    raw_entries = entries
    scanned = len(raw_entries or [])
    if raw_entries is None:
        since = now - window_days * 86400.0
        raw_entries = journal.load_entries(since=since, include_cli=True)
        scanned = len(raw_entries)
        raw_entries = raw_entries[-max_entries:]
    else:
        # filter by window even for injected entries (tests/embedding)
        raw_entries = [e for e in raw_entries if isinstance(e, dict)]
        raw_entries = raw_entries[-max_entries:]

    signals = {
        "actions": defaultdict(float),
        "engines": defaultdict(float),
        "runtime_modes": defaultdict(float),
        "download_modes": defaultdict(float),
        "formats": defaultdict(float),
        "hours": defaultdict(float),
    }
    used = success = failed = 0
    for e in raw_entries:
        if not isinstance(e, dict):
            continue
        w = _decay_weight(e, now, half_life_days, window_days)
        if w <= 0:
            continue
        used += 1
        if e.get("ok") is False:
            failed += 1
        elif e.get("ok") is True:
            success += 1
        _extract_signals(e, w, signals)

    norm = {k: {kk: round(float(vv), 6) for kk, vv in d.items()} for k, d in signals.items()}
    samples = {"entries": int(scanned), "used": int(used), "success": int(success), "failed": int(failed)}
    prefs = _summarize(norm)
    suggestions = _build_suggestions(prefs, samples, used)

    doc = _empty_doc()
    doc.update({
        "updated_at": _now_iso(now),
        "half_life_days": half_life_days,
        "window_days": window_days,
        "samples": samples,
        "signals": norm,
        "preferences": prefs,
        "suggestions": suggestions,
    })
    if persist:
        _atomic_write(doc)
    return doc


def _public_result(doc: dict, include_signals: bool = True) -> dict:
    res = {
        "ok": True,
        "local_only": True,
        "path": str(pref_path()),
        "updated_at": doc.get("updated_at"),
        "half_life_days": doc.get("half_life_days"),
        "window_days": doc.get("window_days"),
        "samples": doc.get("samples"),
        "preferences": doc.get("preferences"),
        "suggestions": doc.get("suggestions") or [],
        "privacy": doc.get("privacy") or PRIVACY_CONTRACT,
        "disclaimer": doc.get("disclaimer") or {"zh": DISCLAIMER_ZH, "en": DISCLAIMER_EN},
    }
    if include_signals:
        res["signals"] = doc.get("signals") or {}
    res["hint"] = ("本地偏好画像，不联网、不含 URL/页面内容/凭据；仅为启发式建议。"
                   "重新学习：bk pref learn --refresh；导出：bk pref export；清除：bk pref reset --yes")
    return res


def status() -> dict:
    doc = _load_doc()
    return {
        "ok": True,
        "local_only": True,
        "exists": doc is not None,
        "path": str(pref_path()),
        "updated_at": doc.get("updated_at") if doc else None,
        "samples": doc.get("samples") if doc else None,
        "suggestion_count": len(doc.get("suggestions") or []) if doc else 0,
        "privacy": dict(PRIVACY_CONTRACT),
        "disclaimer": {"zh": DISCLAIMER_ZH, "en": DISCLAIMER_EN},
        "hint": "尚未学习过本地日志；运行 bk pref learn（只扫描本地非隐私白名单字段）。",
    }


def show(refresh: bool = False, include_signals: bool = True) -> dict:
    doc = _load_doc()
    if refresh or doc is None:
        doc = learn()
    return _public_result(doc, include_signals=include_signals)


def apply(mode: str | None = None, yes: bool = False) -> dict:
    doc = _load_doc()
    if doc is None:
        return {"ok": False, "code": "NO_PREFERENCE_PROFILE", "error": "尚未生成本地偏好画像",
                "hint": "先运行 bk pref learn 或 bk pref show --refresh"}
    target = mode
    source = "explicit"
    if not target:
        rm = (doc.get("preferences") or {}).get("runtime_mode") or {}
        if rm.get("confidence", 0) >= 0.55 and rm.get("value") in modes.MODE_ORDER:
            target = rm["value"]
            source = "learned"
    if target not in modes.MODE_ORDER:
        return {"ok": False, "code": "NO_CONFIDENT_MODE", "error": "没有足够置信度的运行模式建议",
                "hint": "可显式指定：bk pref apply --mode eco|lite|heavy --yes"}
    if not yes:
        return {"ok": True, "dry_run": True, "would_set_mode": target, "source": source,
                "command": f"bk mode set {target}",
                "hint": "未修改配置；确认执行请加 --yes（仅修改运行模式，不改引擎/代理/隐私设置）。"}
    try:
        res = modes.set_active_mode(target)
        res["applied_preference"] = {"mode": target, "source": source}
        return res
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": str(e), "hint": "bk mode list 查看可选模式"}


def export(out: str | None = None) -> dict:
    doc = _load_doc()
    if doc is None:
        doc = learn()
    paths.ensure_dirs()
    if out:
        p = Path(out)
    else:
        p = paths.EXPORTS_DIR / f"preferences-{time.strftime('%Y%m%d-%H%M%S')}.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(doc, ensure_ascii=False, indent=2), encoding="utf-8")
    return {"ok": True, "path": str(p), "bytes": p.stat().st_size, "local_only": True,
            "hint": "导出文件只含聚合后的非隐私偏好计数；请妥善保管，不要上传到公共位置。"}


def reset(yes: bool = False) -> dict:
    if not yes:
        return {"ok": False, "code": "CONFIRM_REQUIRED",
                "error": "pref reset 会删除本地偏好画像文件；确认请加 --yes",
                "hint": "bk pref show 可先查看内容；删除不会影响操作日志（bk logs clear --all 另行确认）。"}
    p = pref_path()
    existed = p.exists()
    if existed:
        try:
            p.unlink()
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "error": str(e)}
    return {"ok": True, "deleted": existed, "path": str(p),
            "hint": "本地偏好画像已清除；操作日志不受影响。"}