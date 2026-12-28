"""v1.9 三档运行模式：同一套 browserkit，按机器/交付形态选预设。

  eco    边缘设备 / 节能模式：系统 Chrome 无头 + 禁图/媒体/字体 + 小快照 + 轻日志
  lite   绿色轻量模式：解压即用包默认项，完全复用本机 Chrome/Edge，不下载内核
  heavy  重型武器模式：不优先省资源，放大快照/netlog/媒体嗅探/日志上限，保留 profile 引擎

优先级：显式参数（open --engine/--headless）> BK_MODE 环境变量 > config/runtime.json > 便携包默认 lite > heavy。
模式是「全局预设」：切换后新打开的会话生效；已打开的会话会被 runtime 环境刹车拦下，需 close 后重开。
"""
from __future__ import annotations

import os
import time
from copy import deepcopy

from . import config

MODE_ORDER = ("eco", "lite", "heavy")
DEFAULT_MODE = "heavy"

MODES = {
    "eco": {
        "id": "eco",
        "name": "边缘设备 / 节能模式",
        "summary": "小内存/弱 CPU 优先：Chromium 无头、禁图片/媒体/字体、快照限 40 refs、日志轻量、媒体嗅探降频。",
        "engine": "chromium",
        "headless": True,
        "humanize": False,
        "block_images": True,
        "block_webrtc": True,
        "block_webgl": True,
        "block_media": True,
        "block_fonts": True,
        "net_max": 200,
        "snapshot": {"max_refs": 40, "max_text": 1500, "include_frames": False, "max_frames": 1},
        "media_sniff": {"auto": True, "max_top": 1, "ttl": 8.0, "max_frames": 0},
        "inject": {"blockers": 2, "net_apis": 0, "errors": 0, "max_bytes": 1024,
                   "dataset_bytes": 160, "dataset_errors": 1},
        "journal": {"max_str": 1500, "max_list": 30, "max_receipt": 6000},
        "chromium": {
            "args": [
                "--disable-gpu",
                "--disable-background-networking",
                "--disable-component-update",
                "--disable-default-apps",
                "--disable-sync",
                "--renderer-process-limit=1",
                "--disable-features=Translate,BackForwardCache,MediaRouter,OptimizationHints",
                "--js-flags=--max-old-space-size=384",
            ],
        },
        "features": [
            "system-browser", "headless", "block-images/media/fonts",
            "small-snapshot", "light-journal", "media-sniff(top1,ttl8)", "reduced-netlog",
        ],
        "tradeoffs": [
            "禁图片/媒体/字体后，依赖图片渲染或播放器实测的站点可能显示异常；需要完整页面时临时用 lite/heavy。",
            "媒体嗅探仍会读 DOM 里的 <video>/<audio>/<source> 和 performance，但被拦截的媒体请求不会进 netlog。",
            "humanize 关闭以省 CPU；对强校验站点建议用 heavy。",
        ],
        "recommend": "树莓派/旧笔记本/小内存 VPS/云电脑低配机，7x24 常驻抓取、表单操作、轻量巡检。",
    },
    "lite": {
        "id": "lite",
        "name": "绿色轻量模式（解压即用）",
        "summary": "完全复用本机 Chrome/Edge，不下载浏览器内核；不拦截页面资源，功能保持完整，日志/快照适中。",
        "engine": "chromium",
        "headless": None,
        "humanize": True,
        # lite 不强制覆盖 profile 的拦截开关（默认全 false，保持页面完整）
        "block_images": None,
        "block_webrtc": None,
        "block_webgl": None,
        "block_media": None,
        "block_fonts": None,
        "net_max": 500,
        "snapshot": {"max_refs": 120, "max_text": 3000, "include_frames": True, "max_frames": 6},
        "media_sniff": {"auto": True, "max_top": 3, "ttl": 2.5, "max_frames": 1},
        "inject": {"blockers": 4, "net_apis": 2, "errors": 2, "max_bytes": 2560,
                   "dataset_bytes": 280, "dataset_errors": 2},
        "journal": {"max_str": 3000, "max_list": 80, "max_receipt": 14000},
        "chromium": {"args": []},
        "features": [
            "system-browser", "no-engine-download", "portable-zip",
            "full-sniff", "fingerprint-check", "adaptive", "download",
        ],
        "tradeoffs": [
            "只支持本机已有 Chrome/Edge；没有可用浏览器时需先安装或切 heavy 用 Camoufox。",
            "不内置 Node/浏览器内核：活体会话能力完整，但纯 HTTP fetch 依赖可选依赖（未装时自动提示）。",
        ],
        "recommend": "把 browserkit 当绿色工具带走：U 盘/临时机器/客户现场，解压 zip 直接复用本机 Chrome/Edge。",
    },
    "heavy": {
        "id": "heavy",
        "name": "重型武器模式（满配）",
        "summary": "不优先资源占用：保留 profile 引擎（默认 Camoufox），放大快照/netlog/媒体嗅探/日志上限，全功能开启。",
        "engine": None,            # 保留 profile 的引擎
        "headless": None,          # 保留 profile
        "humanize": None,
        # heavy 不覆盖 profile 的资源拦截开关（默认全 false；profile 里显式开 block_* 仍生效）
        "block_images": None,
        "block_webrtc": None,
        "block_webgl": None,
        "block_media": None,
        "block_fonts": None,
        "net_max": 1500,
        "snapshot": {"max_refs": 400, "max_text": 12000, "include_frames": True, "max_frames": 20},
        "media_sniff": {"auto": True, "max_top": 6, "ttl": 1.2, "max_frames": 3},
        "inject": {"blockers": 6, "net_apis": 5, "errors": 5, "max_bytes": 6144,
                   "dataset_bytes": 420, "dataset_errors": 3},
        "journal": {"max_str": 8000, "max_list": 200, "max_receipt": 32000},
        "chromium": {"args": []},
        "features": [
            "profile-engine", "deep-snapshot", "full-journal", "deep-media-sniff",
            "fingerprint-check", "adaptive", "captcha", "download", "all-extensions",
        ],
        "tradeoffs": [
            "Camoufox/有头模式内存占用明显更高；小内存机器请用 eco 或 lite。",
            "日志/快照更大：复盘信息更全，但单条 JSONL 更大。",
        ],
        "recommend": "大内存/强 CPU 工作站：强校验站点、长链路任务、需要完整日志复盘与完整环境配置。",
    },
}


def normalize_mode(name, default=DEFAULT_MODE):
    n = str(name or "").strip().lower()
    return n if n in MODES else default


def get_mode(name=None):
    """返回模式预设副本（含 id/source）。name=None 时按 环境变量 > runtime.json > heavy 解析。"""
    source = "explicit"
    if name is None:
        env_name = normalize_mode(os.environ.get("BK_MODE"), default="")
        if env_name:
            name, source = env_name, "env:BK_MODE"
        else:
            rt = config.load_runtime()
            file_name = normalize_mode(rt.get("mode"), default="")
            if file_name:
                name, source = file_name, "config/runtime.json"
            elif str(os.environ.get("BK_PORTABLE", "")).strip().lower() in ("1", "true", "yes"):
                name, source = "lite", "portable-default"
            else:
                name, source = DEFAULT_MODE, "default"
    spec = deepcopy(MODES[normalize_mode(name)])
    spec["source"] = source
    return spec


def active_mode_name():
    return get_mode()["id"]


def set_active_mode(name):
    """写 config/runtime.json；BK_MODE 仍优先（返回里会标明实际生效项）。"""
    n = str(name or "").strip().lower()
    if n not in MODES:
        raise ValueError(f"未知运行模式 '{name}'，可选: {', '.join(MODE_ORDER)}")
    rt = config.load_runtime()
    rt["mode"] = n
    rt["updated_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
    config.save_runtime(rt)
    active = get_mode()
    env_name = normalize_mode(os.environ.get("BK_MODE"), default="")
    return {
        "ok": True,
        "saved": n,
        "active": active["id"],
        "source": active["source"],
        "env_override": bool(env_name and env_name != n),
        "mode": describe_mode(active),
        "note": ("已写入 config/runtime.json；新 open 的会话按新模式运行。"
                 "已打开的会话因运行环境变更会被自动刹车，请 bk close 后重新 open。"),
    }


def apply_to_profile(cfg, spec=None):
    """把模式预设合并到 profile 配置副本；不修改传入 dict。"""
    m = spec or get_mode()
    out = dict(cfg)
    out["runtime_mode"] = m["id"]
    if m.get("engine"):
        out["engine"] = m["engine"]
    for k in ("headless", "humanize", "block_images", "block_webrtc", "block_webgl",
              "block_media", "block_fonts"):
        if k in m and m[k] is not None:
            out[k] = m[k]
    out["mode_chromium_args"] = list((m.get("chromium") or {}).get("args") or [])
    out["mode_features"] = list(m.get("features") or [])
    return out


def effective_profile(profile_name, mode_name=None):
    """profile + 当前（或指定）运行模式，返回实际用于 open/环境指纹的配置。"""
    from .config import get_profile
    return apply_to_profile(get_profile(profile_name), get_mode(mode_name))


def mode_caps(mode_or_name=None):
    """Session 侧读取的紧凑上限表。"""
    m = mode_or_name if isinstance(mode_or_name, dict) else get_mode(mode_or_name)
    return {
        "id": m["id"],
        "name": m["name"],
        "snapshot": dict(m.get("snapshot") or {}),
        "media_sniff": dict(m.get("media_sniff") or {}),
        "inject": dict(m.get("inject") or {}),
        "journal": dict(m.get("journal") or {}),
        "net_max": int(m.get("net_max") or 1000),
    }


def describe_mode(spec=None):
    m = spec or get_mode()
    return {
        "ok": True,
        "mode": {
            "id": m["id"],
            "name": m["name"],
            "summary": m["summary"],
            "source": m.get("source"),
            "engine": m.get("engine") or "profile",
            "headless": m.get("headless"),
            "humanize": m.get("humanize"),
            "blocking": {
                "images": bool(m.get("block_images")),
                "media": bool(m.get("block_media")),
                "fonts": bool(m.get("block_fonts")),
                "webrtc": bool(m.get("block_webrtc")),
                "webgl": bool(m.get("block_webgl")),
            },
            "net_max": m.get("net_max"),
            "snapshot": m.get("snapshot"),
            "media_sniff": m.get("media_sniff"),
            "inject": m.get("inject"),
            "journal": m.get("journal"),
            "features": m.get("features"),
            "tradeoffs": m.get("tradeoffs"),
            "recommend": m.get("recommend"),
        },
        "persona": {
            "name": "standard_chrome",
            "note": ("默认不随机 UA：Chromium 复用本机 Chrome/Edge 的真实身份，locale/timezone/platform/Client Hints "
                     "保持一致；需要自检时运行 bk fp check -p <profile>（MCP: browser_fingerprint）。"),
        },
        "switch_with": "bk mode set eco|lite|heavy",
    }


def describe():
    m = get_mode()
    return describe_mode(m)


def list_modes():
    active = active_mode_name()
    return {
        "ok": True,
        "active": active,
        "source": get_mode()["source"],
        "priority": "显式参数 > BK_MODE > config/runtime.json > heavy",
        "modes": [
            {
                "id": mid,
                "name": MODES[mid]["name"],
                "summary": MODES[mid]["summary"],
                "engine": MODES[mid].get("engine") or "profile",
                "headless": MODES[mid].get("headless"),
                "inject": MODES[mid].get("inject"),
                "features": MODES[mid].get("features"),
                "active": mid == active,
            }
            for mid in MODE_ORDER
        ],
        "switch_with": "bk mode set eco|lite|heavy",
    }