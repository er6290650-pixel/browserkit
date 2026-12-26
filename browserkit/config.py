"""配置读写：profiles.json / runtime.json。"""
import json
import os
import re
import shutil
import tempfile
import time
from copy import deepcopy

from . import paths

DEFAULT_PROFILE = {
    # 引擎：camoufox（Firefox 内核，引擎级环境参数）| chromium（Patchright + 系统 Chrome）
    "engine": "camoufox",
    "os": "windows",          # 指纹声明的操作系统：windows / macos / linux
    "locale": "zh-CN",
    "timezone": None,         # chromium 引擎：null=跟随代理出口时区（proxyd 记录的 timezone）；也可填 IANA 时区名覆盖
    "headless": False,        # 默认有头，更接近真人；无人值守可改 true
    "prompt_guard": None,     # 可选 off/warn/strict；null=跟随 runtime.prompt_guard / 默认 warn（按 profile 覆盖）
    "humanize": True,         # Camoufox 驱动层交互节拍（humanize）
    "geoip": None,            # null=按代理自动匹配时区/语言；true=查公网IP；false=关闭
    "block_webrtc": False,
    "block_images": False,
    "block_webgl": False,
    "proxy": None,            # v1.25 语义：null/空/direct=直连；auto/pool=按代理池轮换；id/URL=固定出口
    "fallback": "off",        # 网络回退：已全局自动关闭（防止同一账号出口 IP 跨国跳变）
    "channel": None,          # chromium 引擎的 channel（默认自动寻找 Chrome/Edge）
    "user_agent": None,       # chromium 引擎可选手动 UA
    # v1.14：第三方生态适配（Chromium 扩展 / 用户脚本），由 bk plugin extension/userscript 管理
    "extensions": [],         # 已 attach 的 Chrome/Edge 扩展插件 id（仅 chromium 引擎生效）
    "userscripts": [],        # 已 attach 的 Tampermonkey/Greasemonkey 用户脚本插件 id
    # v1.7：把会话时钟冻结写进页面 window.__bkClock（不篡改 Date.now；false=不注入）
    "clock_inject": True,
    # v1.7.1：Scrapling 自适应定位
    "adaptive_autosave": False,   # true=易碎选择器(#id/[data-testid]/[name=])首次命中自动存特征
    "adaptive_min_score": 45,     # 自动重定位最低相似度百分比（低于则只给候选，不自动操作）
    "adaptive_min_margin": 10,    # 领先第二名的最小分差（避免多个相似按钮误点）
    "notes": "",
}

# 全局策略：自动关闭 IP 回退。旧配置/调用方即使传 dallas，也会被规范化成 off，
# 避免直连失败时自动切换到达拉斯节点，导致同一账号的出口 IP/国家前后不一致。
DISABLE_IP_FALLBACK = True


def normalize_fallback(value=None):
    """返回实际生效的 fallback 策略；当前全局强制关闭。"""
    if DISABLE_IP_FALLBACK:
        return "off"
    return value if value in ("off", "dallas") else "off"

NAME_RE = re.compile(r"^[A-Za-z0-9_-]{1,40}$")
_WIN_RESERVED = {"CON", "PRN", "AUX", "NUL",
                 *(f"COM{i}" for i in range(1, 10)),
                 *(f"LPT{i}" for i in range(1, 10))}
PROXY_SEMANTICS_VERSION = 2


def validate_profile_name(name):
    raw = "" if name is None else str(name)
    if not NAME_RE.fullmatch(raw):
        raise ValueError("profile 名称只能包含字母、数字、-、_，长度 1~40")
    if raw.upper() in _WIN_RESERVED:
        raise ValueError(f"profile 名称不能使用 Windows 保留设备名: {raw}")
    return raw


def _atomic_write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), suffix=".tmp")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)


def load_json(path, default):
    if not path.exists():
        return deepcopy(default)
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return deepcopy(default)


def _default_profiles_doc():
    return {
        "proxy_semantics": PROXY_SEMANTICS_VERSION,
        "default_profile": "default",
        "profiles": {
            "default": {**deepcopy(DEFAULT_PROFILE), "notes": "Camoufox(Camoucat) Firefox 内核：引擎级环境参数 + 交互节拍（humanize）"},
            "chrome": {**deepcopy(DEFAULT_PROFILE), "engine": "chromium",
                       "notes": "Patchright 驱动系统 Chrome：Chromium 路线 + 平滑鼠标/键盘"},
        },
    }


def load_profiles_doc():
    paths.ensure_dirs()
    if not paths.CONFIG_FILE.exists():
        doc = _default_profiles_doc()
        _atomic_write(paths.CONFIG_FILE, doc)
        return doc
    doc = load_json(paths.CONFIG_FILE, {"default_profile": "default", "profiles": {}})
    doc.setdefault("profiles", {})
    doc.setdefault("default_profile", next(iter(doc["profiles"]), "default"))
    changed = False
    # v1.25 语义迁移：旧版 proxy:null 实际会自动走代理池；迁移为显式 auto 保留既有出口行为，
    # 新创建的 profile 默认 null=直连。只迁移一次（proxy_semantics=2 后不再改）。
    try:
        sem = int(doc.get("proxy_semantics") or 1)
    except Exception:
        sem = 1
    if sem < PROXY_SEMANTICS_VERSION:
        for prof in doc["profiles"].values():
            if isinstance(prof, dict):
                if "proxy" not in prof or prof.get("proxy") is None:
                    prof["proxy"] = "auto"
        doc["proxy_semantics"] = PROXY_SEMANTICS_VERSION
        changed = True
    # 自动修复历史配置：把残留的 fallback=dallas 一律落盘为 off
    if DISABLE_IP_FALLBACK:
        for prof in doc["profiles"].values():
            if isinstance(prof, dict) and prof.get("fallback") != "off":
                prof["fallback"] = "off"
                changed = True
    if changed:
        _atomic_write(paths.CONFIG_FILE, doc)
    return doc


def save_profiles_doc(doc):
    _atomic_write(paths.CONFIG_FILE, doc)


# ---------- v1.9：全局运行设置（运行模式 eco/lite/heavy 等） ----------
def load_runtime():
    paths.ensure_dirs()
    doc = load_json(paths.RUNTIME_FILE, {})
    return doc if isinstance(doc, dict) else {}


def save_runtime(doc):
    paths.ensure_dirs()
    _atomic_write(paths.RUNTIME_FILE, doc if isinstance(doc, dict) else {})
    return doc


def profile_names():
    return list(load_profiles_doc()["profiles"].keys())


def get_profile(name):
    doc = load_profiles_doc()
    if name not in doc["profiles"]:
        raise KeyError(f"profile '{name}' 不存在。可用: {', '.join(doc['profiles']) or '(无)'}；可用 `bk profile create {name}` 创建")
    prof = {**deepcopy(DEFAULT_PROFILE), **deepcopy(doc["profiles"][name])}
    prof["fallback"] = normalize_fallback(prof.get("fallback"))
    return prof


def create_profile(name, **overrides):
    name = validate_profile_name(name)
    doc = load_profiles_doc()
    if name in doc["profiles"]:
        raise ValueError(f"profile '{name}' 已存在")
    prof = {**deepcopy(DEFAULT_PROFILE), **deepcopy({k: v for k, v in overrides.items() if v is not None and k in DEFAULT_PROFILE})}
    prof["fallback"] = normalize_fallback(prof.get("fallback"))
    prof["created_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
    doc["profiles"][name] = prof
    save_profiles_doc(doc)
    return deepcopy(prof)


def update_profile(name, **changes):
    doc = load_profiles_doc()
    if name not in doc["profiles"]:
        raise KeyError(f"profile '{name}' 不存在")
    doc["profiles"][name].update({k: deepcopy(v) for k, v in changes.items() if k in DEFAULT_PROFILE})
    if DISABLE_IP_FALLBACK:
        doc["profiles"][name]["fallback"] = "off"
    save_profiles_doc(doc)
    out = {**deepcopy(DEFAULT_PROFILE), **deepcopy(doc["profiles"][name])}
    out["fallback"] = normalize_fallback(out.get("fallback"))
    return out


def delete_profile(name, purge=False):
    doc = load_profiles_doc()
    if name not in doc["profiles"]:
        raise KeyError(f"profile '{name}' 不存在")
    if len(doc["profiles"]) <= 1:
        raise ValueError("至少保留一个 profile")
    doc["profiles"].pop(name)
    save_profiles_doc(doc)
    if purge:
        shutil.rmtree(paths.PROFILES_DIR / name, ignore_errors=True)
    return {"ok": True, "deleted": name, "purged": bool(purge)}