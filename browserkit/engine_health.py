"""v1.16 引擎健康度与指纹趋势（本地优先、离线可用）。

目标（对应外部评审的“继承性风险”）：
  1. 把“引擎/依赖/浏览器是否真的可用”变成可查询的健康检查，而不是等 open 失败才发现；
  2. 把每次 `bk fp check` 的结果压缩成不含页面内容的本地 JSONL 历史，计算趋势（improving/stable/declining）；
  3. 给出显式建议（healthy/degraded/unsupported/unknown -> recommendation/suggested_mode/suggested_engine），
     但**绝不在会话中途静默切换引擎**（引擎/运行模式是启动期预设，切换必须先 close 再 open）。

隐私边界：历史只记录时间、profile、引擎/模式、分数、等级、失败/警告检查项的 key，
不记录 URL、页面标题、页面正文、signals、Cookie 或任何凭据。
"""
from __future__ import annotations
from .log_utils import ignore as _log_ignore

import importlib.metadata
import importlib.util
import json
import os
import platform
import time
from pathlib import Path

from . import __version__, config, engines, lightpanda, modes, paths

DEFAULT_WINDOW = 10
TREND_DELTA = 5.0
HEALTHY_MIN_SCORE = 80
MAX_HISTORY_LINES = 5000


def _env_int(name: str, default: int) -> int:
    try:
        v = int(str(os.environ.get(name, "")).strip())
        return v if v > 0 else default
    except Exception:
        return default


def health_dir() -> Path:
    custom = os.environ.get("BK_HEALTH_DIR")
    return Path(custom) if custom else (paths.DATA_DIR / "health")


def history_path(profile: str | None = None) -> Path:
    return health_dir() / "fingerprints.jsonl"


def _pkg_version(name: str):
    try:
        return importlib.metadata.version(name)
    except Exception:
        return None


def _camoufox_browser_present() -> bool:
    """Camoufox 浏览器缓存是否已存在（只做存在性检查，不联网、不下载）。"""
    cands = []
    local = os.environ.get("LOCALAPPDATA")
    if local:
        cands.append(Path(local) / "camoufox" / "camoufox")
        cands.append(Path(local) / "camoucat" / "camoufox")
        cands.append(Path(local) / "camoucat" / "camoucat" / "Cache" / "browsers")
        cands.append(Path(local) / "camoucat" / "camoucat" / "Cache" / "browsers" / "official")
    home = Path.home()
    cands.extend([
        home / ".cache" / "camoufox",
        home / "Library" / "Caches" / "camoufox",
    ])
    for p in cands:
        try:
            if p.exists() and any(p.iterdir()):
                return True
        except Exception:
            _log_ignore(__name__, "line 73")
    # 包能 import 且提供 camoufox 路径时，再尝试官方推荐的路径解析
    try:
        import camoufox  # type: ignore
        pkg = Path(camoufox.__file__).resolve().parent
        assets = pkg / "camoufox"
        if assets.is_dir() and any(assets.iterdir()):
            return True
    except Exception:
        _log_ignore(__name__, "line 82")
    return False


def _fpgen_model_present() -> bool:
    """fpgen 指纹模型是否已落盘（兼容 values.dat 与 fpgen 1.3+ 直接落盘的 .zst）。"""
    names = ("values.dat", "values.dat.zst")
    dirs = []
    try:
        import camoucore.fpgen_model as fm  # type: ignore
        fn = getattr(fm, "fpgen_data_dir", None)
        if callable(fn):
            dirs.append(Path(fn()))
    except Exception:
        _log_ignore(__name__, "line 96")
    for mod in ("fpgen", "camoucore"):
        try:
            spec = importlib.util.find_spec(mod)
            if spec and spec.origin:
                base = Path(spec.origin).parent
                dirs.extend([base / "data", base / "fpgen" / "data"])
        except Exception:
            _log_ignore(__name__, "line 104")
    for d in dirs:
        try:
            if any((d / n).exists() for n in names):
                return True
        except Exception:
            _log_ignore(__name__, "line 110")
    return False


def inventory() -> dict:
    """本机引擎/依赖/浏览器可用性清单（不启动浏览器、不联网）。"""
    chrome = engines._browser_major_version("chrome")
    edge = engines._browser_major_version("msedge")
    chromium_ok = bool(chrome or edge)
    camoufox_pkg = _pkg_version("camoufox")
    patchright_pkg = _pkg_version("patchright")
    camoufox_browser = _camoufox_browser_present() if camoufox_pkg else False
    camoufox_ok = bool(camoufox_pkg and camoufox_browser)
    lp_bin = lightpanda.binary()
    return {
        "ok": True,
        "browserkit": __version__,
        "python": platform.python_version(),
        "platform": f"{platform.system()} {platform.release()} ({platform.machine()})",
        "packages": {
            "camoufox": camoufox_pkg,
            "patchright": patchright_pkg,
            "playwright": _pkg_version("playwright"),
        },
        "browsers": {
            "chrome_major": chrome,
            "edge_major": edge,
        },
        "engines": {
            "chromium": {
                "available": bool(chromium_ok and patchright_pkg),
                "requires": ["patchright", "Chrome 或 Edge"],
                "patchright": patchright_pkg,
                "chrome_major": chrome,
                "edge_major": edge,
                "reason": None if (chromium_ok and patchright_pkg) else (
                    "未检测到 Chrome/Edge" if not chromium_ok else "patchright 未安装"),
            },
            "camoufox": {
                "available": camoufox_ok,
                "requires": ["camoufox 包", "camoufox 浏览器缓存"],
                "package": camoufox_pkg,
                "browser_present": camoufox_browser,
                "reason": None if camoufox_ok else (
                    "camoufox 未安装" if not camoufox_pkg else "camoufox 浏览器缓存未安装（不自动下载）"),
            },
        },
        # v1.19：外部可选只读抓取后端（不参与 open 会话引擎选择；不随包分发、不自动下载）
        "external_engines": {
            "lightpanda": {
                "available": bool(lp_bin),
                "binary": str(lp_bin) if lp_bin else None,
                "requires": ["自行安装的 Lightpanda 二进制（AGPL-3.0）", "BK_LIGHTPANDA_BIN 或 PATH"],
                "capabilities": dict(lightpanda.CAPABILITIES),
                "reason": None if lp_bin else "未检测到 Lightpanda 二进制（不自动下载）",
            },
        },
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
    }


def matrix() -> dict:
    """模式 × 引擎可用性矩阵；不伪造上游版本范围，以本机实测健康度为准。"""
    inv = inventory()
    ch_ok = inv["engines"]["chromium"]["available"]
    cf_ok = inv["engines"]["camoufox"]["available"]
    rows = []
    for mid in modes.MODE_ORDER:
        m = modes.get_mode(mid)
        eng = m.get("engine") or "profile"
        if eng == "chromium":
            avail, eff = ch_ok, "chromium"
        elif eng == "camoufox":
            avail, eff = cf_ok, "camoufox"
        else:
            avail, eff = (ch_ok or cf_ok), "profile(默认 camoufox，可配置 chromium)"
        rows.append({
            "mode": mid,
            "name": m.get("name"),
            "engine": eng,
            "effective_engine": eff,
            "available": bool(avail),
            "note": m.get("recommend") or m.get("summary"),
        })
    return {
        "ok": True,
        "inventory": inv,
        "modes": rows,
        "external_engines": inv.get("external_engines") or {},
        "compatibility": {
            "policy": "no-hard-pin",
            "note": ("不对 Camoufox/Patchright 写死版本区间：两者都依赖上游浏览器发布节奏。"
                     "以 `bk fp check` 历史趋势和 `bk engine health` 的实测结果为准；"
                     "引擎不可用或健康度下降时给出降级模式建议。"
                     "Lightpanda 仅作为外部可选只读抓取后端（AGPL-3.0、不随包分发、不参与 open 引擎选择），"
                     "能力见 external_engines.lightpanda.capabilities。"),
        },
        "switch_rule": "引擎/运行模式只在启动期生效：先 `bk close -p P`，再 `bk mode set ...` 或重新 open；不会静默切换。",
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
    }


def _append_entry(entry: dict) -> dict:
    d = health_dir()
    d.mkdir(parents=True, exist_ok=True)
    p = history_path()
    # 控制文件体积：超阈值时原子重写保留最近 MAX_HISTORY_LINES 行
    try:
        if p.exists() and p.stat().st_size > 8 * 1024 * 1024:
            lines = [ln for ln in p.read_text(encoding="utf-8", errors="ignore").splitlines() if ln.strip()]
            keep = lines[-MAX_HISTORY_LINES:]
            tmp = p.with_suffix(".jsonl.tmp")
            tmp.write_text("\n".join(keep) + "\n", encoding="utf-8")
            os.replace(tmp, p)
    except Exception:
        _log_ignore(__name__, "line 225")
    with p.open("a", encoding="utf-8") as f:
        f.write(json.dumps(entry, ensure_ascii=False) + "\n")
    return {"ok": True, "path": str(p), "entry": entry}


def record_report(profile: str, report: dict, engine: str | None = None, mode: str | None = None) -> dict:
    """记录一次指纹自检结果（只存摘要与检查项 key，绝不存 signals/URL/标题）。"""
    if not isinstance(report, dict):
        return {"ok": False, "error": "report 不是 dict"}
    checks = report.get("checks") or []
    failed_keys = [str(c.get("key")) for c in checks if isinstance(c, dict) and c.get("level") == "fail"]
    warned_keys = [str(c.get("key")) for c in checks if isinstance(c, dict) and c.get("level") == "warn"]
    entry = {
        "ts": time.time(),
        "time": time.strftime("%Y-%m-%d %H:%M:%S"),
        "profile": profile or "default",
        "engine": engine or report.get("engine") or "unknown",
        "mode": mode or report.get("mode"),
        "score": report.get("score"),
        "grade": report.get("grade"),
        "ok": bool(report.get("ok")),
        "failed": report.get("failed", len(failed_keys)),
        "warned": report.get("warned", len(warned_keys)),
        "failed_keys": failed_keys,
        "warned_keys": warned_keys,
        "browserkit": __version__,
    }
    return _append_entry(entry)


def load_history(profile: str | None = None, limit: int | None = None) -> list[dict]:
    p = history_path()
    if not p.exists():
        return []
    out = []
    try:
        for ln in p.read_text(encoding="utf-8", errors="ignore").splitlines():
            ln = ln.strip()
            if not ln:
                continue
            try:
                e = json.loads(ln)
            except Exception:
                _log_ignore(__name__, "line 269"); continue
            if not isinstance(e, dict):
                continue
            if profile and e.get("profile") != profile:
                continue
            out.append(e)
    except Exception:
        return []
    if limit is not None and limit > 0:
        out = out[-limit:]
    return out


def summarize(profile: str | None = None, window: int = DEFAULT_WINDOW) -> dict:
    """基于最近 window 次自检计算趋势；数据不足时返回 unknown，不伪造趋势。"""
    hist = load_history(profile=profile, limit=max(window, 1))
    base = {"profile": profile or "all", "samples": len(hist), "latest": None, "previous": None,
            "avg": None, "delta": None, "trend": "unknown", "window": window}
    if not hist:
        return base
    scores = [float(e["score"]) for e in hist if isinstance(e.get("score"), (int, float))]
    latest = hist[-1]
    base["latest"] = latest
    base["previous"] = hist[-2] if len(hist) >= 2 else None
    if scores:
        base["avg"] = round(sum(scores) / len(scores), 1)
    if len(scores) >= 2:
        delta = round(scores[-1] - scores[0], 1)
        base["delta"] = delta
        if delta >= TREND_DELTA:
            base["trend"] = "improving"
        elif delta <= -TREND_DELTA:
            base["trend"] = "declining"
        else:
            base["trend"] = "stable"
    return base


def _effective_for_mode(profile_name: str, mode_name: str | None = None) -> dict:
    """读取 profile + 模式后的有效配置；profile 不存在时退回模式默认值，不抛异常。"""
    try:
        cfg = modes.effective_profile(profile_name, mode_name)
    except Exception:
        m = modes.get_mode(mode_name)
        cfg = modes.apply_to_profile(config.DEFAULT_PROFILE if hasattr(config, "DEFAULT_PROFILE") else {}, m)
        cfg["profile_missing"] = True
    return cfg


def _mode_for_engine(engine_name: str, inv: dict) -> str | None:
    if engine_name == "chromium" and inv["engines"]["chromium"]["available"]:
        return "lite"
    if engine_name == "camoufox" and inv["engines"]["camoufox"]["available"]:
        return "heavy"
    return None


def health(profile: str = "default", mode: str | None = None, session=None, report: dict | None = None) -> dict:
    """引擎健康度评估（可选传入已完成的指纹自检 report，避免重复检查）。"""
    inv = inventory()
    mode_spec = modes.get_mode(mode)
    cfg = _effective_for_mode(profile, mode)
    engine_name = "chromium" if cfg.get("engine") in ("chromium", "chrome", "msedge") else (cfg.get("engine") or "camoufox")
    if engine_name not in ("chromium", "camoufox"):
        engine_name = "camoufox"
    if session is not None:
        try:
            engine_name = getattr(session, "engine_kind", None) or engine_name
        except Exception:
            _log_ignore(__name__, "line 338")
    engine_info = inv["engines"].get(engine_name, {})
    engine_available = bool(engine_info.get("available"))
    summ = summarize(profile)
    if report is not None:
        checks = report.get("checks") or []
        latest = {
            "ts": time.time(), "time": time.strftime("%Y-%m-%d %H:%M:%S"), "profile": profile,
            "engine": report.get("engine") or engine_name, "mode": report.get("mode") or mode_spec.get("id"),
            "score": report.get("score"), "grade": report.get("grade"), "ok": bool(report.get("ok")),
            "failed": report.get("failed"),
            "failed_keys": [str(c.get("key")) for c in checks if isinstance(c, dict) and c.get("level") == "fail"],
            "warned_keys": [str(c.get("key")) for c in checks if isinstance(c, dict) and c.get("level") == "warn"],
        }
        summ = dict(summ)
        summ["latest"] = latest
        if latest.get("score") is not None:
            scores = [float(e["score"]) for e in load_history(profile, limit=DEFAULT_WINDOW) if isinstance(e.get("score"), (int, float))]
            summ["samples"] = len(scores)
            if scores:
                summ["avg"] = round(sum(scores) / len(scores), 1)
    latest = summ.get("latest") or {}
    latest_score = latest.get("score")
    history_n = summ.get("samples", 0)

    reasons: list[str] = []
    status = "unknown"
    health_score = None
    if not engine_available:
        status = "unsupported"
        health_score = 0
        reasons.append(f"引擎 {engine_name} 不可用：{engine_info.get('reason') or '缺少依赖或浏览器'}")
    elif history_n == 0 and report is None:
        status = "unknown"
        reasons.append("尚无指纹自检历史；运行 `bk fp check -p %s --record` 建立基线" % profile)
    else:
        ok = latest.get("ok")
        score = float(latest_score) if isinstance(latest_score, (int, float)) else None
        if ok is False or (score is not None and score < HEALTHY_MIN_SCORE):
            status = "degraded"
            reasons.append(f"最近一次指纹自检不健康：score={score}, failed={latest.get('failed')}")
        elif summ.get("trend") == "declining" and score is not None and score < 90:
            status = "degraded"
            reasons.append(f"指纹分数呈下降趋势（delta={summ.get('delta')}，最近 score={score}）")
        else:
            status = "healthy"
        if score is not None:
            health_score = score if status == "healthy" else min(score, 59)
        if latest.get("failed_keys"):
            reasons.append("失败检查项：" + ", ".join(latest["failed_keys"][:8]))

    # 不建议的话给出同引擎/备选引擎建议；不静默切换
    suggested_engine = None
    suggested_mode = None
    if status == "unsupported":
        alt = "chromium" if engine_name != "chromium" and inv["engines"]["chromium"]["available"] else (
            "camoufox" if engine_name != "camoufox" and inv["engines"]["camoufox"]["available"] else None)
        if alt:
            suggested_engine = alt
            suggested_mode = _mode_for_engine(alt, inv)
    elif status == "degraded":
        alt = "chromium" if engine_name == "camoufox" and inv["engines"]["chromium"]["available"] else (
            "camoufox" if engine_name == "chromium" and inv["engines"]["camoufox"]["available"] else None)
        if alt:
            suggested_engine = alt
            suggested_mode = _mode_for_engine(alt, inv)

    if status == "healthy":
        rec = {"action": "continue", "message": "引擎与指纹状态正常；继续当前模式，定期运行 fp check 观察漂移。"}
        hint = "健康：无需切换引擎；若页面行为异常可再运行 bk fp check。"
    elif status == "degraded":
        rec = {"action": "inspect_fp_and_consider_switch",
               "message": "先运行 bk fp check 查看失败项；若连续失败或分数下降，先 bk close，再切换模式/引擎后重开。"}
        hint = "降级：不会在会话中途静默换引擎；请 bk close 后按建议重新 open。"
    elif status == "unsupported":
        rec = {"action": "switch_mode_or_install", "message": "当前引擎不可用；切到可用模式的引擎，或按官方文档安装缺失依赖/浏览器（本工具不自动下载）。"}
        hint = "不可用：不会自动联网下载；可用模式矩阵见 bk engine matrix。"
    else:
        rec = {"action": "run_fp_check", "message": f"运行 `bk fp check -p {profile} --record` 建立指纹基线。"}
        hint = "未知：尚无自检历史（历史仅存本地摘要，不含页面内容）。"

    return {
        "ok": True,
        "profile": profile,
        "mode": mode_spec.get("id"),
        "engine": engine_name,
        "engine_available": engine_available,
        "status": status,
        "health_score": health_score,
        "score": latest_score,
        "grade": latest.get("grade"),
        "failed": latest.get("failed"),
        "failed_keys": latest.get("failed_keys") or [],
        "warned_keys": latest.get("warned_keys") or [],
        "history": summ,
        "trend": summ.get("trend", "unknown"),
        "reasons": reasons,
        "recommendation": rec,
        "suggested_engine": suggested_engine,
        "suggested_mode": suggested_mode,
        "switch_with": (f"bk close -p {profile}; bk mode set {suggested_mode}" if suggested_mode else None),
        "hint": hint,
        "privacy": "仅本地聚合；历史不含 URL/标题/页面正文/signals",
        "inventory": inv,
        "checked_at": time.strftime("%Y-%m-%d %H:%M:%S"),
    }


def brief(profile: str = "default", session=None, report: dict | None = None) -> dict:
    """紧凑版，用于 fp check / open 的回执提示；避免把完整 inventory 重复塞进上下文。"""
    h = health(profile, session=session, report=report)
    return {
        "status": h["status"], "health_score": h["health_score"], "score": h["score"],
        "grade": h["grade"], "trend": h["trend"], "failed_keys": h["failed_keys"],
        "reasons": h["reasons"], "suggested_engine": h["suggested_engine"],
        "suggested_mode": h["suggested_mode"], "switch_with": h["switch_with"],
        "recommendation": h["recommendation"], "hint": h["hint"],
    }
