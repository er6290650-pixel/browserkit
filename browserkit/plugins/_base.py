from __future__ import annotations
from ..log_utils import ignore as _log_ignore

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.parse
import urllib.request
import zipfile
from datetime import datetime
from pathlib import Path
from .. import __version__, paths

SCHEMA = 1
ID_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{1,63}$")
HOOK_EVENTS = ("before_action", "after_action", "on_open", "on_close", "on_download", "on_error")
PERMISSIONS = ("network", "local_files", "browser", "credentials", "clipboard")
ENTRY_TYPES = ("python", "exec", "module")
PLUGIN_TYPES = ("script", "hook", "adapter", "bundle", "module", "extension", "userscript")
MAX_DOWNLOAD_BYTES = 50 * 1024 * 1024
MAX_EXTENSION_BYTES = 100 * 1024 * 1024
MAX_EXTENSION_FILES = 6000
MAX_USERSCRIPT_BYTES = 2 * 1024 * 1024
MAX_FILES = 2000
MAX_OUTPUT = 200_000

# 敏感措辞的合规展示替换（仅展示层；不改已有生态 id/路径）
_TERM_MAP = (
    ("指纹浏览器", "受管浏览器"), ("指纹隔离", "环境隔离"), ("指纹伪装", "环境参数兼容"),
    ("反检测", "环境一致性"), ("打码池", "验证码辅助服务"), ("反爬挑战页", "访问挑战页"),
    ("拟人化", "自然节奏"), ("拟人", "自然节奏"), ("高风控", "强校验"), ("风控", "安全校验"),
    ("反渗透", "高级泄露防护"),
)


def _clean_text(s, n=260):
    s = str(s or "")
    for a, b in _TERM_MAP:
        s = s.replace(a, b)
    s = " ".join(s.split())
    return s[:n]


def plugin_home():
    """用户安装/本地脚手架插件目录（默认 data/plugins，可用 BK_PLUGIN_DIR 覆盖）。"""
    env = os.environ.get("BK_PLUGIN_DIR")
    return Path(env).expanduser() if env else (paths.DATA_DIR / "plugins")


def builtin_plugins_dir():
    return paths.ROOT / "plugins"


def config_path():
    env = os.environ.get("BK_PLUGIN_CONFIG")
    return Path(env).expanduser() if env else (paths.CONFIG_DIR / "plugins.json")


def marketplace_path():
    env = os.environ.get("BK_MARKETPLACE_INDEX")
    return Path(env).expanduser() if env else (paths.ROOT / "marketplace" / "index.json")


def cache_path():
    return plugin_home() / "_cache" / "registries.json"


def registry_state_path():
    return plugin_home() / "_cache" / "registry_net.json"


# ---------------------------------------------------------------- config

_DEFAULT_CONFIG = {"schema": 1, "disabled": [], "registries": [], "hooks_auto": False,
                   "installed": {}, "updated_at": None}
_CFG_CACHE = {"path": None, "mtime": None, "data": None}


def load_config(force=False):
    p = config_path()
    try:
        mt = p.stat().st_mtime if p.exists() else 0
    except OSError:
        mt = 0
    if not force and _CFG_CACHE["path"] == str(p) and _CFG_CACHE["mtime"] == mt and _CFG_CACHE["data"] is not None:
        return json.loads(json.dumps(_CFG_CACHE["data"]))
    data = json.loads(json.dumps(_DEFAULT_CONFIG))
    if p.exists():
        try:
            raw = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                data.update({k: raw[k] for k in raw if k in data})
        except Exception:
            _log_ignore(__name__, "line 100")
    data["disabled"] = sorted({str(x) for x in (data.get("disabled") or []) if x})
    data["registries"] = [str(x) for x in (data.get("registries") or []) if x]
    _CFG_CACHE.update({"path": str(p), "mtime": mt, "data": data})
    return json.loads(json.dumps(data))


def save_config(cfg):
    p = config_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    cfg = dict(cfg)
    cfg["schema"] = SCHEMA
    cfg["updated_at"] = datetime.now().isoformat(timespec="seconds")
    cfg["disabled"] = sorted({str(x) for x in (cfg.get("disabled") or []) if x})
    cfg["registries"] = [str(x) for x in (cfg.get("registries") or []) if x]
    tmp = p.with_suffix(p.suffix + ".tmp")
    tmp.write_text(json.dumps(cfg, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(p)
    _CFG_CACHE.update({"path": str(p), "mtime": None, "data": None})
    return cfg


# ---------------------------------------------------------------- ecosystem discovery

def toolkit_root():
    """发现 agent gjb 工具包根目录（含 registry.json）。"""
    env = os.environ.get("BK_TOOLKIT_ROOT")
    cands = []
    if env:
        cands.append(Path(env).expanduser())
    r = paths.ROOT.resolve()
    cands += [r.parent.parent, r.parent, Path.home() / "Desktop" / "agent gjb"]
    seen = set()
    for c in cands:
        try:
            cs = str(c.resolve())
        except OSError:
            _log_ignore(__name__, "line 137"); continue
        if cs in seen:
            continue
        seen.add(cs)
        if (c / "registry.json").is_file():
            return c
    return None


def _category_from_tags(tags, desc=""):
    t = set(str(x).lower() for x in (tags or []))
    blob = " ".join(t) + " " + str(desc or "").lower()
    for cat, keys in (
        ("captcha", ("captcha", "验证码", "打码")),
        ("download", ("download", "stream", "live", "record", "gallery", "torrent", "m3u8", "下载")),
        ("extract", ("crawler", "extract", "markdown", "article", "spider", "readability", "正文")),
        ("media", ("audio", "video", "asr", "tts", "speech", "ffmpeg", "ocr", "vision", "媒体", "音视频")),
        ("capture", ("sniff", "mitm", "archive", "snapshot", "proxy", "抓包", "归档")),
        ("automation", ("browser", "automation", "playwright", "chrome", "selenium", "浏览器")),
        ("storage", ("mail", "email", "pool", "proxy", "rpc", "邮箱", "代理")),
        ("utility", ("cli", "json", "dev", "tool", "文件", "计算")),
    ):
        if any(k in blob for k in keys):
            return cat
    return "utility"


def ecosystem_plugins():
    """把 agent gjb registry.json 里 status=active 且有 CLI 入口的工具适配为插件。"""
    root = toolkit_root()
    if not root:
        return []
    try:
        reg = json.loads((root / "registry.json").read_text(encoding="utf-8"))
    except Exception:
        return []
    out = []
    for t in reg.get("tools") or []:
        if not isinstance(t, dict):
            continue
        tid = str(t.get("id") or "").strip()
        if not tid or tid == "browserkit" or not ID_RE.match(tid):
            continue
        status = str(t.get("status") or "active")
        if status != "active":
            continue
        cli_rel = str(((t.get("entry") or {}).get("cli")) or "").replace("\\", "/")
        if not cli_rel:
            continue
        cli_path = (root / cli_rel)
        if not cli_path.exists():
            continue
        tags = [str(x) for x in (t.get("tags") or [])]
        desc = _clean_text(t.get("description") or t.get("name") or tid)
        rec = {
            "schema": SCHEMA, "id": tid, "name": _clean_text(t.get("name") or tid, 80),
            "version": str(t.get("version") or "0.0.0"), "description": desc,
            "category": _category_from_tags(tags, desc), "author": "agent gjb ecosystem",
            "license": str(t.get("license") or "see upstream"), "homepage": str(t.get("homepage") or ""),
            "tags": tags[:8], "permissions": ["local_files"] + (["network"] if any(
                k in " ".join(tags).lower() for k in ("download", "cloud", "crawler", "sniff", "mail", "captcha", "proxy", "api", "llm")) else []),
            "type": "adapter",
            "entry": {"type": "exec", "command": [str(cli_path)]},
            "hooks": [], "source": "ecosystem", "installed": True, "trusted": True,
            "compat": {"toolkit_root": str(root), "toolkit_id": tid, "cli": cli_rel},
            "path": str(root / str(t.get("path") or f"tools/{tid}")),
        }
        out.append(rec)
    # 入口网关 tbx（在工具包根目录，不在 tools/ 下）
    tbx = root / "tbx.cmd"
    if tbx.exists() and not any(x["id"] == "tbx" for x in out):
        out.append({
            "schema": SCHEMA, "id": "tbx", "name": "tbx 下载·嗅探·抓取统一入口", "version": "1.0.0",
            "description": "agent gjb 下载/嗅探/抓取统一网关：yt-dlp、BBDown、lux、gallery-dl、N_m3u8DL-RE、streamlink、DouyinLiveRecorder、SingleFile、markitdown 等；按序降级并输出 JSON。",
            "category": "download", "author": "agent gjb ecosystem", "license": "see upstream",
            "homepage": "", "tags": ["tbx", "download", "sniff", "gateway"],
            "permissions": ["local_files", "network"], "type": "adapter",
            "entry": {"type": "exec", "command": [str(tbx)]}, "hooks": [], "source": "ecosystem",
            "installed": True, "trusted": True,
            "compat": {"toolkit_root": str(root), "toolkit_id": "tbx", "cli": "tbx.cmd"},
            "path": str(root),
        })
    return out


# ---------------------------------------------------------------- manifests & discovery

def validate_manifest(m, base_dir=None, strict=False):
    """校验 plugin.json；返回 {ok, errors[], warnings[]}。"""
    errors, warnings = [], []
    if not isinstance(m, dict):
        return {"ok": False, "errors": ["manifest 不是 JSON object"], "warnings": []}
    if m.get("schema") not in (None, SCHEMA):
        errors.append(f"schema 必须为 {SCHEMA}")
    pid = m.get("id")
    if not isinstance(pid, str) or not ID_RE.match(pid):
        errors.append("id 必须为 2-64 位小写字母/数字/._-")
    for k in ("name", "version", "description"):
        if not isinstance(m.get(k), str) or not m.get(k).strip():
            errors.append(f"缺少必填字段 {k}")
    ptype = m.get("type") or ("hook" if m.get("hooks") and not m.get("entry") else "script")
    if ptype not in PLUGIN_TYPES:
        errors.append(f"type 非法: {ptype}")
    perms = m.get("permissions") or []
    if not isinstance(perms, list) or any(p not in PERMISSIONS for p in perms):
        errors.append(f"permissions 只能取 {list(PERMISSIONS)}")
    hooks = m.get("hooks") or []
    if not isinstance(hooks, list) or any(h not in HOOK_EVENTS for h in hooks):
        errors.append(f"hooks 只能取 {list(HOOK_EVENTS)}")
    entry = m.get("entry")
    if entry is not None:
        if not isinstance(entry, dict):
            errors.append("entry 必须为 object")
        else:
            et = entry.get("type")
            if et not in ENTRY_TYPES:
                errors.append(f"entry.type 必须为 {list(ENTRY_TYPES)}")
            elif et in ("python", "module"):
                if et == "python" and not entry.get("file"):
                    errors.append("entry.type=python 需要 file")
                if et == "module" and not entry.get("module"):
                    errors.append("entry.type=module 需要 module")
                if et == "python" and base_dir and entry.get("file"):
                    fp = (Path(base_dir) / str(entry["file"])).resolve()
                    try:
                        fp.relative_to(Path(base_dir).resolve())
                    except ValueError:
                        errors.append("entry.file 不能跳出插件目录")
                    if not fp.is_file():
                        warnings.append(f"entry.file 不存在: {entry.get('file')}")
            elif et == "exec":
                cmd = entry.get("command")
                if isinstance(cmd, str):
                    cmd = [cmd]
                if not isinstance(cmd, list) or not cmd:
                    errors.append("entry.type=exec 需要非空 command 数组")
    # v1.14：第三方浏览器扩展（Chromium manifest.json）/ 用户脚本（Tampermonkey 元数据）
    ext = m.get("extension")
    us = m.get("userscript")
    if ptype == "extension":
        if not isinstance(ext, dict) or not ext.get("path"):
            errors.append("type=extension 需要 extension.path（相对插件目录的扩展目录）")
        else:
            if base_dir:
                ep = (Path(base_dir) / str(ext["path"])).resolve()
                try:
                    ep.relative_to(Path(base_dir).resolve())
                except ValueError:
                    errors.append("extension.path 不能跳出插件目录")
                else:
                    mf = ep / "manifest.json"
                    if not mf.is_file():
                        errors.append(f"扩展目录缺少 manifest.json: {ext.get('path')}")
                    else:
                        try:
                            cm = json.loads(mf.read_text(encoding="utf-8"))
                            mv = cm.get("manifest_version")
                            if mv not in (2, 3):
                                errors.append("Chromium manifest_version 必须为 2 或 3")
                            elif mv == 2:
                                warnings.append("Manifest V2 扩展在新版 Chrome/Edge 可能被停用，建议优先 V3")
                        except Exception as e:  # noqa: BLE001
                            errors.append(f"扩展 manifest.json 解析失败: {e}")
    if ptype == "userscript":
        if not isinstance(us, dict) or not us.get("file"):
            errors.append("type=userscript 需要 userscript.file（相对插件目录的 .user.js）")
        else:
            if base_dir:
                up = (Path(base_dir) / str(us["file"])).resolve()
                try:
                    up.relative_to(Path(base_dir).resolve())
                except ValueError:
                    errors.append("userscript.file 不能跳出插件目录")
                else:
                    if not up.is_file():
                        errors.append(f"用户脚本不存在: {us.get('file')}")
        matches = list((us or {}).get("matches") or []) + list((us or {}).get("includes") or [])
        if not matches:
            errors.append("userscript 至少需要一个 @match 或 @include")
        grants = [str(g) for g in ((us or {}).get("grants") or [])]
        if any(g.startswith("GM_") or g == "GM" for g in grants):
            warnings.append("用户脚本声明了 GM_* 权限；browserkit 仅内置最小兼容层（GM_addStyle/GM_log），其余 GM_* API 不可用")
        if (us or {}).get("requires"):
            warnings.append("用户脚本包含 @require 远程依赖：出于安全考虑不会自动联网加载，需自行改写成内置代码")
    if not entry and not hooks and ptype not in ("extension", "userscript"):
        errors.append("至少需要 entry 或 hooks 之一（extension/userscript 类型除外）")
    if not m.get("license"):
        warnings.append("未声明 license（社区市场建议填写）")
    if not m.get("homepage"):
        warnings.append("未声明 homepage（社区市场建议填写）")
    if not m.get("author"):
        warnings.append("未声明 author")
    if strict and warnings:
        errors.extend(warnings)
    return {"ok": not errors, "errors": errors, "warnings": warnings}


def _read_manifest(d):
    p = Path(d) / "plugin.json"
    if not p.is_file():
        return None, "缺少 plugin.json"
    try:
        m = json.loads(p.read_text(encoding="utf-8"))
    except Exception as e:  # noqa: BLE001
        return None, f"plugin.json 解析失败: {type(e).__name__}: {e}"
    return m, None


def _normalize(m, path, source, installed=True, trusted=False, enabled=True):
    ptype = m.get("type") or ("hook" if m.get("hooks") and not m.get("entry") else "script")
    return {
        "schema": SCHEMA, "id": m.get("id"), "name": m.get("name") or m.get("id"),
        "version": str(m.get("version") or "0.0.0"), "description": _clean_text(m.get("description") or ""),
        "category": m.get("category") or "utility", "author": m.get("author") or "",
        "license": m.get("license") or "", "homepage": m.get("homepage") or "",
        "tags": [str(x) for x in (m.get("tags") or [])], "permissions": list(m.get("permissions") or []),
        "type": ptype, "entry": m.get("entry"), "hooks": list(m.get("hooks") or []),
        "extension": m.get("extension"), "userscript": m.get("userscript"),
        "hooks_enabled": bool(m.get("hooks_enabled", True)),
        "bk_min_version": m.get("bk_min_version") or "", "source": source,
        "installed": installed, "trusted": trusted, "enabled": enabled,
        "compat": m.get("compat") or {}, "path": str(path) if path else "",
        "manifest_path": str(Path(path) / "plugin.json") if path else "",
    }


def _scan_dir(base, source, trusted, cfg):
    out = []
    base = Path(base)
    if not base.is_dir():
        return out
    for d in sorted(base.iterdir()):
        if not d.is_dir() or d.name.startswith(("_", ".")):
            continue
        m, err = _read_manifest(d)
        if not m:
            continue
        v = validate_manifest(m, d)
        if not v["ok"]:
            continue
        pid = m.get("id")
        rec = _normalize(m, d, source, installed=True, trusted=trusted, enabled=pid not in cfg["disabled"])
        out.append(rec)
    return out


def installed_plugins(include_builtin=True, include_ecosystem=False):
    cfg = load_config()
    out = []
    if include_builtin:
        out += _scan_dir(builtin_plugins_dir(), "builtin", True, cfg)
    out += _scan_dir(plugin_home(), "local", False, cfg)
    if include_ecosystem:
        for rec in ecosystem_plugins():
            rec["enabled"] = rec["id"] not in cfg["disabled"]
            out.append(rec)
    # dedupe by id: local install overrides builtin
    by = {}
    for r in out:
        by[r["id"]] = r
    return list(by.values())


# ---------------------------------------------------------------- catalog / marketplace

def _load_json_file(p):
    try:
        return json.loads(Path(p).read_text(encoding="utf-8"))
    except Exception:
        return None


def _catalog_records():
    cfg = load_config()
    records = []
    idx = _load_json_file(marketplace_path())
    if isinstance(idx, dict):
        for e in idx.get("plugins") or []:
            if isinstance(e, dict) and e.get("id"):
                e = dict(e)
                e.setdefault("source", "marketplace")
                e.setdefault("installed", False)
                e.setdefault("enabled", False)
                e.setdefault("permissions", [])
                items = e.pop("scripts", None)
                if items is not None and "entry" not in e and "compat" in e:
                    pass
                records.append(e)
    # remote registry cache
    c = _load_json_file(cache_path()) or {}
    for url, ent in (c.get("registries") or {}).items():
        for e in (ent or {}).get("plugins") or []:
            if isinstance(e, dict) and e.get("id"):
                e = dict(e)
                e.setdefault("source", "registry")
                e["registry_url"] = url
                e.setdefault("installed", False)
                e.setdefault("enabled", False)
                e.setdefault("permissions", [])
                records.append(e)
    return records


def all_records(include_ecosystem=True):
    """合并所有来源：ecosystem > local/builtin > curated > remote registry。"""
    by = {}
    for e in _catalog_records():
        by[e["id"]] = e
    for r in installed_plugins(include_builtin=True, include_ecosystem=False):
        by[r["id"]] = r
    if include_ecosystem:
        for r in ecosystem_plugins():
            by[r["id"]] = r
    return by


def _compact(r):
    keys = ("id", "name", "version", "description", "category", "tags", "type", "source",
            "installed", "enabled", "trusted", "permissions", "license", "homepage", "registry_url")
    out = {k: r.get(k) for k in keys if r.get(k) not in (None, "", [], {})}
    if r.get("compat", {}).get("toolkit_id"):
        out["adapts"] = r["compat"]["toolkit_id"]
    if r.get("hooks"):
        out["hooks"] = r["hooks"]
    if r.get("type") == "extension" and isinstance(r.get("extension"), dict):
        ex = r["extension"]
        out["extension"] = {k: ex.get(k) for k in ("manifest_version", "chrome_id", "path", "permissions", "host_permissions") if ex.get(k) not in (None, "", [])}
    if r.get("type") == "userscript" and isinstance(r.get("userscript"), dict):
        us = r["userscript"]
        out["userscript"] = {k: us.get(k) for k in ("name", "version", "run_at", "matches", "includes", "file") if us.get(k) not in (None, "", [])}
    return out


def status():
    cfg = load_config()
    eco = ecosystem_plugins()
    local = installed_plugins(include_builtin=True, include_ecosystem=False)
    cur = _load_json_file(marketplace_path())
    recs = all_records(include_ecosystem=True)
    return {
        "ok": True, "version": __version__, "schema": SCHEMA,
        "plugin_home": str(plugin_home()), "builtin_dir": str(builtin_plugins_dir()),
        "marketplace_index": str(marketplace_path()),
        "ecosystem_toolkit": str(toolkit_root()) if toolkit_root() else None,
        "counts": {
            "installed": sum(1 for x in local if x.get("source") != "builtin"),
            "builtin": sum(1 for x in local if x.get("source") == "builtin"),
            "ecosystem_adapters": len(eco),
            "extensions": sum(1 for x in local if x.get("type") == "extension"),
            "userscripts": sum(1 for x in local if x.get("type") == "userscript"),
            "curated_marketplace": len((cur or {}).get("plugins") or []) if isinstance(cur, dict) else 0,
            "remote_registries": len(cfg.get("registries") or []),
            "total_known": len(recs),
        },
        "hooks_auto": bool(cfg.get("hooks_auto")),
        "registries": list(cfg.get("registries") or []),
        "disabled": list(cfg.get("disabled") or []),
        "policy": {
            "local_first": True, "auto_download": False, "auto_execute_installed": False,
            "install_requires_yes_for_remote": True, "installed_disabled_by_default": True,
            "ecosystem_adapters_are_wrappers": True,
        },
        "hint": "bk plugin search <关键词> 找社区/现有生态工具；bk plugin install <id> 适配/安装；bk plugin run <id> -- ... 调用。",
    }


def list_plugins(include_all=False, enabled_only=False, category=None):
    cfg = load_config()
    recs = installed_plugins(include_builtin=True, include_ecosystem=include_all)
    if include_all:
        # also include curated/remote not installed
        by = all_records(include_ecosystem=True)
        for r in _catalog_records():
            by.setdefault(r["id"], r)
        recs = list(by.values())
    if isinstance(recs, dict):
        recs = list(recs.values())
    if category:
        recs = [r for r in recs if r.get("category") == category]
    if enabled_only:
        recs = [r for r in recs if r.get("enabled")]
    # dedupe & sort: installed/local before ecosystem
    order = {"local": 0, "builtin": 1, "ecosystem": 2, "marketplace": 3, "registry": 4}
    recs = sorted(recs, key=lambda r: (order.get(r.get("source"), 9), str(r.get("id"))))
    return {"ok": True, "count": len(recs), "plugins": [_compact(r) for r in recs],
            "hooks_auto": bool(cfg.get("hooks_auto")),
            "hint": "默认只列已安装/内置插件；加 --all 看生态适配器与市场条目。"}


def search(query, category=None, tag=None, limit=15, include_ecosystem=True):
    q = str(query or "").strip().lower()
    by = all_records(include_ecosystem=include_ecosystem)
    scored = []
    for r in by.values():
        blob = " ".join([str(r.get("id") or ""), str(r.get("name") or ""),
                         " ".join(str(x) for x in (r.get("tags") or [])), str(r.get("description") or "")]).lower()
        ql = q
        score = 0
        if not ql:
            score = 1
        else:
            if r.get("id", "").lower() == ql:
                score += 100
            elif ql in (r.get("id") or "").lower():
                score += 60
            if ql in (r.get("name") or "").lower():
                score += 40
            tags = [str(x).lower() for x in (r.get("tags") or [])]
            if ql in tags:
                score += 30
            if any(ql in t for t in tags):
                score += 20
            if ql in (r.get("description") or "").lower():
                score += 10
            if ql in (r.get("category") or "").lower():
                score += 15
        if not score:
            continue
        if category and r.get("category") != category:
            continue
        if tag and str(tag).lower() not in [str(x).lower() for x in (r.get("tags") or [])]:
            continue
        if r.get("installed"):
            score += 5
        if r.get("source") == "ecosystem":
            score += 3
        scored.append((score, r))
    scored.sort(key=lambda x: (-x[0], str(x[1].get("id"))))
    items = [_compact(r) for _, r in scored[:max(1, int(limit))]]
    return {"ok": True, "query": query, "count": len(items), "total_matches": len(scored),
            "plugins": items, "prioritized": "existing ecosystem adapters when available",
            "hint": "安装/启用：bk plugin install <id>；直接运行已适配生态工具：bk plugin run <id> -- ..."}


def _installed_for(pid):
    for r in installed_plugins(include_builtin=True, include_ecosystem=False):
        if r["id"] == pid:
            return r
    for r in ecosystem_plugins():
        if r["id"] == pid:
            r["enabled"] = r["id"] not in load_config()["disabled"]
            return r
    return None


def info(pid):
    rec = _installed_for(pid)
    cat = None
    for r in _catalog_records():
        if r["id"] == pid:
            cat = r
            break
    if not rec and not cat:
        return {"ok": False, "code": "PLUGIN_NOT_FOUND", "error": f"未找到插件/适配器: {pid}",
                "hint": "bk plugin search <关键词> 或 bk plugin index 查看市场。"}
    out = {"ok": True, "id": pid}
    if cat:
        out["catalog"] = _compact(cat)
        out.update({k: cat.get(k) for k in ("homepage", "license", "author", "compat", "entry", "download_url", "sha256") if cat.get(k)})
    if rec:
        out["installed"] = True
        out.update(_compact(rec))
        out.update({"path": rec.get("path"), "manifest_path": rec.get("manifest_path"),
                    "entry": rec.get("entry"), "hooks": rec.get("hooks"), "permissions": rec.get("permissions"),
                    "trusted": rec.get("trusted"), "source": rec.get("source")})
    else:
        out["installed"] = False
    out["run_hint"] = f"bk plugin run {pid} -- --help" if out.get("installed") else f"bk plugin install {pid}"
    return out


def marketplace_index(category=None, out_path=None):
    idx = _load_json_file(marketplace_path())
    if not isinstance(idx, dict):
        return {"ok": False, "code": "MARKETPLACE_MISSING", "error": f"找不到市场索引: {marketplace_path()}"}
    recs = []
    by = all_records(include_ecosystem=True)
    for e in idx.get("plugins") or []:
        if not isinstance(e, dict):
            continue
        if category and e.get("category") != category:
            continue
        item = dict(e)
        local = by.get(e.get("id"))
        item["available"] = bool(local and local.get("installed"))
        item["enabled"] = bool(local and local.get("enabled")) if local else False
        item["source"] = "marketplace"
        recs.append(_compact(item) | {"available": item["available"], "enabled": item["enabled"]})
    res = {"ok": True, "name": idx.get("name"), "version": idx.get("version"),
           "updated_at": idx.get("updated_at"), "count": len(recs), "plugins": recs,
           "hint": "marketplace 条目优先适配本机已有的社区工具/脚本；未装的可用 bk plugin install <id> 查看适配方式。"}
    if out_path:
        p = Path(out_path)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(idx, ensure_ascii=False, indent=1), encoding="utf-8")
        res["exported"] = str(p)
    return res


# ---------------------------------------------------------------- install / remove / enable

def _tree_stats(src):
    n, size = 0, 0
    for root, dirs, files in os.walk(src):
        dirs[:] = [d for d in dirs if d not in ("__pycache__", ".git")]
        for f in files:
            n += 1
            try:
                size += (Path(root) / f).stat().st_size
            except OSError:
                _log_ignore(__name__, "line 647")
    return n, size


def _extract_zip(zip_path, dest):
    dest = Path(dest)
    dest.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(zip_path) as zf:
        infos = zf.infolist()
        if len(infos) > MAX_FILES * 2:
            raise ValueError("zip 内文件数过多")
        total = sum(i.file_size for i in infos)
        if total > MAX_DOWNLOAD_BYTES * 4:
            raise ValueError("zip 解压后体积过大")
        root = dest.resolve()
        for i in infos:
            name = i.filename.replace("\\", "/")
            if name.startswith("/") or ".." in Path(name).parts:
                raise ValueError(f"zip 含不安全路径: {name}")
            target = (dest / name).resolve()
            try:
                target.relative_to(root)
            except ValueError:
                raise ValueError(f"zip 路径越界: {name}")
            if i.is_dir():
                target.mkdir(parents=True, exist_ok=True)
            else:
                target.parent.mkdir(parents=True, exist_ok=True)
                with zf.open(i) as src, open(target, "wb") as dst:
                    shutil.copyfileobj(src, dst)


def _download_bytes(url, dest):
    # Windows 盘符路径（C:\...）在 urlparse 里会被当成 scheme，先按本地路径判断
    try:
        if Path(url).expanduser().is_file():
            b = Path(url).expanduser().read_bytes()
            if len(b) > MAX_DOWNLOAD_BYTES:
                raise ValueError("文件超过 50MB 限制")
            Path(dest).write_bytes(b)
            return
    except OSError:
        _log_ignore(__name__, "line 689")
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme in ("", "file"):
        p = Path(urllib.parse.unquote(parsed.path) if parsed.scheme == "file" else url)
        if not p.is_file():
            raise FileNotFoundError(str(p))
        b = p.read_bytes()
        if len(b) > MAX_DOWNLOAD_BYTES:
            raise ValueError("文件超过 50MB 限制")
        Path(dest).write_bytes(b)
        return
    if parsed.scheme not in ("http", "https"):
        raise ValueError(f"不支持的 URL 协议: {parsed.scheme}")
    req = urllib.request.Request(url, headers={"User-Agent": f"browserkit/{__version__}",
                                               "Accept": "application/octet-stream, application/zip, application/json"})
    with urllib.request.urlopen(req, timeout=20) as resp:  # noqa: S310
        length = resp.headers.get("Content-Length")
        if length and int(length) > MAX_DOWNLOAD_BYTES:
            raise ValueError("下载超过 50MB 限制")
        with open(dest, "wb") as f:
            read = 0
            while True:
                chunk = resp.read(65536)
                if not chunk:
                    break
                read += len(chunk)
                if read > MAX_DOWNLOAD_BYTES:
                    raise ValueError("下载超过 50MB 限制")
                f.write(chunk)


def _find_manifest_dir(root):
    root = Path(root)
    if (root / "plugin.json").is_file():
        return root
    for sub in sorted(p for p in root.iterdir() if p.is_dir()):
        if (sub / "plugin.json").is_file():
            return sub
    return None


def _install_from_dir(src, pid_override=None, yes=False, enable=False, force=False, source="local"):
    src = Path(src).resolve()
    mdir = _find_manifest_dir(src)
    if not mdir:
        return {"ok": False, "code": "PLUGIN_MANIFEST_MISSING",
                "error": "目录/压缩包内缺少 plugin.json（可用 bk plugin new <id> 生成脚手架）"}
    m, err = _read_manifest(mdir)
    if err:
        return {"ok": False, "code": "PLUGIN_MANIFEST_INVALID", "error": err}
    v = validate_manifest(m, mdir)
    if not v["ok"]:
        return {"ok": False, "code": "PLUGIN_MANIFEST_INVALID", "error": "; ".join(v["errors"]), "details": v}
    pid = pid_override or m["id"]
    if not ID_RE.match(str(pid)):
        return {"ok": False, "code": "PLUGIN_BAD_ID", "error": f"非法插件 id: {pid}"}
    n, size = _tree_stats(mdir)
    if n > MAX_FILES or size > MAX_DOWNLOAD_BYTES:
        return {"ok": False, "code": "PLUGIN_TOO_LARGE", "error": f"插件过大: {n} 文件 / {size} 字节"}
    target = plugin_home() / pid
    if target.exists() and not force:
        return {"ok": False, "code": "PLUGIN_EXISTS", "error": f"插件 {pid} 已存在；更新/覆盖请加 --force",
                "hint": f"bk plugin remove {pid} --yes 或 bk plugin install <src> --force"}
    if target.exists():
        shutil.rmtree(target)
    plugin_home().mkdir(parents=True, exist_ok=True)
    tmp = plugin_home() / (".installing-" + pid)
    if tmp.exists():
        shutil.rmtree(tmp)
    shutil.copytree(mdir, tmp, ignore=shutil.ignore_patterns("__pycache__", "*.pyc", ".git", ".pytest_cache"))
    if pid != m["id"]:
        m = dict(m)
        m["id"] = pid
        (tmp / "plugin.json").write_text(json.dumps(m, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(target)
    cfg = load_config()
    disabled = set(cfg["disabled"])
    if enable:
        disabled.discard(pid)
    else:
        disabled.add(pid)
    cfg["disabled"] = sorted(disabled)
    cfg.setdefault("installed", {})[pid] = {"source": source, "installed_at": datetime.now().isoformat(timespec="seconds"),
                                            "version": m.get("version"), "permissions": m.get("permissions") or []}
    save_config(cfg)
    return {"ok": True, "plugin": pid, "name": m.get("name"), "version": m.get("version"),
            "installed": True, "enabled": bool(enable), "path": str(target),
            "permissions": m.get("permissions") or [], "warnings": v.get("warnings") or [],
            "hint": (f"bk plugin run {pid} -- ..." if enable else
                     f"已安装但默认禁用；检查权限后 bk plugin enable {pid} 再 bk plugin run {pid}")}


def _write_adapter_manifest(cat_rec):
    """把 marketplace 的 existing-tool 条目写成 adapter 插件（指向已有生态工具，不复制代码）。"""
    kid = (cat_rec.get("compat") or {}).get("toolkit_id") or cat_rec["id"]
    eco = next((r for r in ecosystem_plugins() if r["id"] == kid), None)
    if not eco:
        return None, f"本机未找到生态工具 '{kid}'（需要先在 agent gjb 安装/注册该工具）"
    m = {
        "schema": SCHEMA, "id": cat_rec["id"], "name": cat_rec.get("name") or eco["name"],
        "version": cat_rec.get("version") or eco.get("version") or "0.0.0",
        "description": cat_rec.get("description") or eco.get("description") or "",
        "category": cat_rec.get("category") or eco.get("category") or "utility",
        "author": cat_rec.get("author") or "community adapter",
        "license": cat_rec.get("license") or eco.get("license") or "",
        "homepage": cat_rec.get("homepage") or "", "tags": cat_rec.get("tags") or [],
        "permissions": cat_rec.get("permissions") or ["local_files"],
        "type": "adapter", "entry": eco.get("entry"), "hooks": [],
        "compat": eco.get("compat") or {"toolkit_id": kid},
        "source": "marketplace-adapter",
    }
    return m, None

def remove_plugin(pid, yes=False):
    if not yes:
        return {"ok": False, "code": "CONFIRM_REQUIRED", "error": f"移除插件 {pid} 需要 --yes"}
    for r in installed_plugins(include_builtin=True, include_ecosystem=False):
        if r["id"] == pid and r.get("source") in ("local", "builtin"):
            p = Path(r.get("path") or "")
            if r.get("source") == "builtin":
                # 只是禁用内置示例，不删除仓库文件
                return disable_plugin(pid)
            if p.exists() and plugin_home().resolve() in p.resolve().parents:
                shutil.rmtree(p)
            cfg = load_config()
            cfg["disabled"] = [x for x in cfg["disabled"] if x != pid]
            (cfg.get("installed") or {}).pop(pid, None)
            save_config(cfg)
            return {"ok": True, "plugin": pid, "removed": True, "path": str(p)}
    if any(r["id"] == pid for r in ecosystem_plugins()):
        return {"ok": False, "code": "PLUGIN_ECOSYSTEM", "error": "生态适配器属于现有工具，不由此删除；可用 bk plugin disable <id> 临时停用"}
    return {"ok": False, "code": "PLUGIN_NOT_FOUND", "error": f"未找到已安装插件: {pid}"}


def enable_plugin(pid):
    rec = _installed_for(pid)
    if not rec:
        if any(r["id"] == pid for r in _catalog_records()):
            return {"ok": False, "code": "PLUGIN_NOT_INSTALLED", "error": f"{pid} 尚未安装",
                    "hint": f"bk plugin install {pid}"}
        return {"ok": False, "code": "PLUGIN_NOT_FOUND", "error": f"未找到插件: {pid}"}
    if rec.get("source") in ("local", "builtin") and rec.get("path"):
        m, err = _read_manifest(Path(rec["path"]))
        v = validate_manifest(m or {}, Path(rec["path"]))
        if err or not v.get("ok"):
            return {"ok": False, "code": "PLUGIN_MANIFEST_INVALID",
                    "error": err or "; ".join(v.get("errors") or [])}
    cfg = load_config()
    cfg["disabled"] = [x for x in cfg["disabled"] if x != pid]
    save_config(cfg)
    HOOK_CACHE["ts"] = 0.0
    return {"ok": True, "plugin": pid, "enabled": True, "permissions": rec.get("permissions") or [],
            "trusted": bool(rec.get("trusted")), "source": rec.get("source"),
            "note": "启用后可用 bk plugin run 调用；hooks 仍需 bk plugin hooks on 才会随动作自动触发。"}


def disable_plugin(pid):
    rec = _installed_for(pid)
    if not rec and pid not in load_config().get("disabled", []):
        return {"ok": False, "code": "PLUGIN_NOT_FOUND", "error": f"未找到插件: {pid}"}
    cfg = load_config()
    if pid not in cfg["disabled"]:
        cfg["disabled"].append(pid)
    save_config(cfg)
    HOOK_CACHE["ts"] = 0.0
    return {"ok": True, "plugin": pid, "enabled": False, "source": rec.get("source") if rec else None}


# ---------------------------------------------------------------- execution

def _expand_cmd(cmd, rec):
    root = toolkit_root()
    tr = str((rec.get("compat") or {}).get("toolkit_root") or root or "")
    out = []
    for c in cmd:
        s = str(c).replace("{plugin_dir}", str(rec.get("path") or "")).replace("{root}", str(paths.ROOT)).replace(
            "{toolkit_root}", tr)
        out.append(s)
    return out


def _build_command(rec, args, context):
    entry = rec.get("entry") or {}
    et = entry.get("type")
    pdir = Path(rec.get("path") or "")
    if et == "python":
        fp = (pdir / str(entry.get("file"))).resolve()
        if pdir.resolve() not in fp.parents and fp != pdir.resolve():
            return None, "entry.file 跳出插件目录"
        if not fp.is_file():
            return None, f"入口脚本不存在: {entry.get('file')}"
        return [sys.executable, str(fp)] + list(args), None
    if et == "exec":
        cmd = entry.get("command")
        cmd = [cmd] if isinstance(cmd, str) else list(cmd or [])
        if not cmd:
            return None, "entry.command 为空"
        cmd = _expand_cmd(cmd, rec)
        exe = cmd[0]
        low = exe.lower()
        if low.endswith(".cmd") or low.endswith(".bat"):
            if not Path(exe).exists():
                return None, f"可执行入口不存在: {exe}"
            return ["cmd", "/c", exe] + cmd[1:] + list(args), None
        if low.endswith(".ps1"):
            if not Path(exe).exists():
                return None, f"可执行入口不存在: {exe}"
            return ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", exe] + cmd[1:] + list(args), None
        if os.sep in exe or "/" in exe:
            if not Path(exe).exists():
                return None, f"可执行入口不存在: {exe}"
        return cmd + list(args), None
    if et == "module":
        mod = entry.get("module")
        fn = entry.get("callable") or "main"
        pdir_s = str(pdir.resolve())
        code = (
            "import sys,json,importlib\n"
            f"sys.path.insert(0, {pdir_s!r})\n"
            "ctx=json.loads(sys.argv[2]) if len(sys.argv)>2 else {}\n"
            f"m=importlib.import_module({mod!r})\n"
            f"r=getattr(m,{fn!r})(ctx)\n"
            "print(json.dumps(r,ensure_ascii=False) if not isinstance(r,str) else r)\n"
            "sys.exit(0)\n"
        )
        return [sys.executable, "-c", code, mod, json.dumps(context, ensure_ascii=False)] + list(args), None
    return None, "插件未声明可执行 entry（hook-only 插件由 hook 事件触发）"


def _log_event(name, obj):
    try:
        d = plugin_home()
        d.mkdir(parents=True, exist_ok=True)
        with open(d / name, "a", encoding="utf-8") as f:
            f.write(json.dumps(obj, ensure_ascii=False) + "\n")
    except Exception:
        _log_ignore(__name__, "line 925")


def run_plugin(pid, args=None, stdin=None, timeout=60, profile=None, hook_event=None, extra_context=None):
    args = [str(a) for a in (args or [])]
    rec = _installed_for(pid)
    if not rec:
        if any(r["id"] == pid for r in _catalog_records()):
            return {"ok": False, "code": "PLUGIN_NOT_INSTALLED", "error": f"插件 {pid} 尚未安装",
                    "hint": f"bk plugin install {pid}"}
        return {"ok": False, "code": "PLUGIN_NOT_FOUND", "error": f"未找到插件: {pid}",
                "hint": "bk plugin search <关键词> / bk plugin list --all"}
    if not rec.get("enabled"):
        return {"ok": False, "code": "PLUGIN_DISABLED", "error": f"插件 {pid} 已禁用",
                "hint": f"bk plugin enable {pid} 后再试"}
    if rec.get("type") in ("extension", "userscript"):
        kind = rec.get("type")
        return {"ok": False, "code": "PLUGIN_NOT_EXECUTABLE", "plugin": pid, "type": kind,
                "error": f"{kind} 插件不是 CLI 程序，需 attach 到 profile 后由浏览器会话加载/注入",
                "hint": (f"bk plugin extension attach {pid} -p <profile>（profile.engine 需为 chromium，然后 bk open -p <profile>）"
                         if kind == "extension" else f"bk plugin userscript attach {pid} -p <profile>（然后 bk open -p <profile>）")}
    context = {
        "event": hook_event, "plugin_id": pid, "plugin_version": rec.get("version"),
        "browserkit_version": __version__, "root": str(paths.ROOT),
        "plugin_dir": str(rec.get("path") or ""), "data_dir": str(paths.DATA_DIR),
        "config_dir": str(paths.CONFIG_DIR), "daemon_url": "http://127.0.0.1:8765",
        "profile": profile or "default", "args": args,
    }
    if extra_context:
        context.update(extra_context)
    cmd, err = _build_command(rec, args, context)
    if err:
        return {"ok": False, "code": "PLUGIN_BAD_ENTRY", "error": err, "plugin": pid}
    env = os.environ.copy()
    env.update({
        "BK_PLUGIN_CONTEXT": json.dumps(context, ensure_ascii=False),
        "BK_PLUGIN_ID": pid, "BK_PLUGIN_DIR": str(rec.get("path") or ""),
        "BK_ROOT": str(paths.ROOT), "BK_DATA_DIR": str(paths.DATA_DIR),
        "PYTHONIOENCODING": "utf-8",
    })
    inp = None
    if stdin is not None:
        inp = stdin if isinstance(stdin, str) else json.dumps(stdin, ensure_ascii=False)
    t0 = time.time()
    timed_out = False
    try:
        cp = subprocess.run(cmd, input=inp, capture_output=True, text=True, encoding="utf-8", errors="replace",
                            timeout=float(timeout or 60), cwd=str(rec.get("path") or paths.ROOT), env=env)
        code = cp.returncode
        so, se = cp.stdout or "", cp.stderr or ""
    except subprocess.TimeoutExpired as e:
        timed_out, code = True, 124
        so = (e.stdout or b"").decode("utf-8", "replace") if isinstance(e.stdout, bytes) else (e.stdout or "")
        se = (e.stderr or b"").decode("utf-8", "replace") if isinstance(e.stderr, bytes) else (e.stderr or "")
    except Exception as e:  # noqa: BLE001
        code, so, se = 127, "", f"{type(e).__name__}: {e}"
    dur = round((time.time() - t0) * 1000, 1)
    parsed = None
    if so.strip():
        try:
            parsed = json.loads(so.strip())
        except Exception:
            parsed = None
    out = {
        "ok": (code == 0 and not timed_out), "plugin": pid, "source": rec.get("source"),
        "type": rec.get("type"), "exit_code": code, "timed_out": timed_out,
        "duration_ms": dur, "stdout": so[:MAX_OUTPUT], "stderr": se[:MAX_OUTPUT],
        "truncated": len(so) > MAX_OUTPUT or len(se) > MAX_OUTPUT,
        "parsed": parsed, "permissions": rec.get("permissions") or [],
    }
    if timed_out:
        out["code"] = "PLUGIN_TIMEOUT"
        out["hint"] = f"插件运行超过 {timeout}s 已终止；可加 --timeout 放宽或检查插件实现。"
    elif code != 0:
        out["code"] = "PLUGIN_FAILED"
        out["hint"] = "查看 stderr / exit_code；确认依赖与参数（bk plugin info <id>）。"
    if not hook_event:
        _log_event("runs.jsonl", {"ts": datetime.now().isoformat(timespec="seconds"), "id": pid, "ok": out["ok"],
                                  "code": out.get("code"), "exit_code": code, "duration_ms": dur,
                                  "args_count": len(args), "source": rec.get("source")})
    return out


# ---------------------------------------------------------------- hooks

HOOK_CACHE = {"ts": 0.0, "by_event": {}, "auto": False}


def set_hooks(enabled):
    cfg = load_config()
    cfg["hooks_auto"] = bool(enabled)
    save_config(cfg)
    HOOK_CACHE["ts"] = 0.0
    return {"ok": True, "hooks_auto": bool(enabled),
            "hint": ("已开启：每次浏览器动作后按已启用插件的 hooks 自动触发（单插件超时 3s，失败不影响动作）。"
                     if enabled else "已关闭：hooks 不会被自动触发，可手动 bk plugin hook <event> --payload '{...}'。")}


def _hook_plugins(event=None):
    cfg = load_config()
    if not cfg.get("hooks_auto"):
        return []
    recs = []
    for r in installed_plugins(include_builtin=True, include_ecosystem=False):
        if not r.get("enabled") or not r.get("hooks") or not r.get("hooks_enabled", True):
            continue
        if event and event not in r["hooks"]:
            continue
        recs.append(r)
    return recs


def has_auto_hooks(event="after_action"):
    """轻量检查（5s 缓存），供 daemon 每次动作调用；无启用 hook 插件时零额外开销。"""
    now = time.time()
    if now - HOOK_CACHE["ts"] < 5:
        return bool(HOOK_CACHE["by_event"].get(event))
    try:
        by = {}
        for r in _hook_plugins():
            for h in r["hooks"]:
                by.setdefault(h, []).append(r["id"])
        HOOK_CACHE.update({"ts": now, "by_event": by, "auto": bool(load_config().get("hooks_auto"))})
        return bool(by.get(event))
    except Exception:
        HOOK_CACHE.update({"ts": now, "by_event": {}, "auto": False})
        return False


def dispatch(event, payload=None, timeout=3, force=False):
    """向已启用且声明该 hook 的插件分发事件。默认受 hooks_auto 控制；force=True 可手动触发。"""
    event = str(event or "")
    if event not in HOOK_EVENTS:
        return {"ok": False, "code": "PLUGIN_BAD_HOOK", "error": f"event 必须为 {list(HOOK_EVENTS)}"}
    recs = _hook_plugins(event) if not force else [
        r for r in installed_plugins(include_builtin=True, include_ecosystem=False)
        if r.get("enabled") and event in (r.get("hooks") or []) and r.get("hooks_enabled", True)]
    if not recs:
        return {"ok": True, "event": event, "count": 0, "results": [],
                "skipped": not force and not load_config().get("hooks_auto"),
                "reason": None if force else ("hooks_auto=false（bk plugin hooks on 开启）" if not load_config().get("hooks_auto") else "no enabled hook plugins")}
    body = dict(payload or {})
    body.setdefault("event", event)
    body.setdefault("at", datetime.now().isoformat(timespec="seconds"))
    results = []
    for r in recs:
        res = run_plugin(r["id"], args=[], stdin=json.dumps(body, ensure_ascii=False), timeout=timeout,
                         hook_event=event, extra_context={"hook_payload": body})
        item = {"id": r["id"], "ok": res.get("ok"), "exit_code": res.get("exit_code"),
                "duration_ms": res.get("duration_ms"), **({"code": res.get("code")} if res.get("code") else {}),
                **({"error": res.get("stderr", "")[:300]} if not res.get("ok") and res.get("stderr") else {})}
        results.append(item)
        _log_event("hooks.jsonl", {"ts": datetime.now().isoformat(timespec="seconds"), "event": event, **item})
    return {"ok": all(x.get("ok") for x in results), "event": event, "count": len(results), "results": results}


# ---------------------------------------------------------------- scaffold / validate / doctor

_SCRIPT_MAIN = '''"""browserkit plugin entry. Reads JSON context from BK_PLUGIN_CONTEXT and args."""
import json
import os
import sys


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    try:
        ctx = json.loads(os.environ.get("BK_PLUGIN_CONTEXT") or "{}")
    except Exception:
        ctx = {}
    result = {"ok": True, "plugin": ctx.get("plugin_id"), "echo_args": argv,
              "browserkit_version": ctx.get("browserkit_version"), "message": "hello from plugin"}
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
'''

_HOOK_MAIN = '''"""browserkit hook plugin entry. Hook payload is passed as JSON on stdin (also in BK_PLUGIN_CONTEXT)."""
import json
import os
import sys


def main():
    raw = sys.stdin.read() if not sys.stdin.isatty() else ""
    try:
        payload = json.loads(raw) if raw.strip() else json.loads(os.environ.get("BK_PLUGIN_CONTEXT") or "{}").get("hook_payload", {})
    except Exception:
        payload = {}
    # Safe example: only echo the event metadata. Never send data to the network here.
    print(json.dumps({"ok": True, "handled": payload.get("event"), "action": payload.get("action")}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
'''


def scaffold(pid, kind="script", category="utility", out=None, description="", force=False):
    if not ID_RE.match(str(pid or "")):
        return {"ok": False, "code": "PLUGIN_BAD_ID", "error": "id 必须为 2-64 位小写字母/数字/._-"}
    if kind not in ("script", "hook"):
        return {"ok": False, "code": "PLUGIN_BAD_KIND", "error": "kind 必须为 script 或 hook"}
    target = Path(out).expanduser() if out else (plugin_home() / pid)
    if target.exists() and not force:
        return {"ok": False, "code": "PLUGIN_EXISTS", "error": f"目标已存在: {target}", "hint": "加 --force 覆盖"}
    target.mkdir(parents=True, exist_ok=True)
    manifest = {
        "schema": SCHEMA, "id": pid, "name": pid, "version": "0.1.0",
        "description": description or ("Local script plugin / 本地脚本插件" if kind == "script" else "Local hook plugin / 本地钩子插件"),
        "category": category, "author": "", "license": "MIT", "homepage": "",
        "tags": ["local", kind], "permissions": ["local_files"], "type": kind,
        "entry": {"type": "python", "file": "main.py"},
        "hooks": ["after_action"] if kind == "hook" else [],
        "bk_min_version": __version__, "source": "local",
    }
    (target / "plugin.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=1), encoding="utf-8")
    (target / "main.py").write_text(_HOOK_MAIN if kind == "hook" else _SCRIPT_MAIN, encoding="utf-8", newline="\n")
    (target / "README.md").write_text(
        f"# {pid}\n\nbrowserkit {kind} plugin scaffold / 脚手架。\n\n"
        "- 入口：`main.py`（读取 `BK_PLUGIN_CONTEXT` JSON 环境变量，stdout 输出 JSON）\n"
        "- 权限：在 `plugin.json` 的 `permissions` 中如实声明（network/local_files/browser/credentials/clipboard）\n"
        "- 本地运行：`bk plugin run " + pid + " -- --help`\n"
        "- 钩子（hook）：`bk plugin hooks on` 后随 `after_action` 等事件触发；调用 `bk plugin hook after_action --payload '{...}'` 可手动测试\n"
        "- 提交社区市场：见仓库 `marketplace/CONTRIBUTING.md`\n", encoding="utf-8", newline="\n")
    v = validate_manifest(manifest, target)
    return {"ok": True, "plugin": pid, "path": str(target), "kind": kind,
            "files": ["plugin.json", "main.py", "README.md"], "validation": v,
            "hint": f"编辑 {target / 'main.py'} 后：bk plugin run {pid} -- ...；bk plugin validate {target}"}


def validate(path):
    p = Path(path).expanduser()
    if p.is_file():
        p = p.parent
    m, err = _read_manifest(p)
    if err:
        return {"ok": False, "code": "PLUGIN_MANIFEST_INVALID", "error": err, "path": str(p)}
    v = validate_manifest(m, p)
    res = {"ok": v["ok"], "path": str(p), "id": m.get("id"), "errors": v["errors"], "warnings": v["warnings"]}
    if not v["ok"]:
        res["code"] = "PLUGIN_MANIFEST_INVALID"
    return res


def doctor():
    issues, plugins = [], []
    seen = set()
    for r in installed_plugins(include_builtin=True, include_ecosystem=True):
        if r["id"] in seen:
            continue
        seen.add(r["id"])
        item = {"id": r["id"], "source": r.get("source"), "enabled": r.get("enabled"),
                "trusted": bool(r.get("trusted")), "permissions": r.get("permissions") or [], "ok": True}
        if r.get("path") and (Path(r["path"]) / "plugin.json").exists():
            v = validate_manifest(_read_manifest(Path(r["path"]))[0] or {}, Path(r["path"]))
            if not v["ok"]:
                item["ok"] = False
                item["errors"] = v["errors"]
                issues.append({"id": r["id"], "errors": v["errors"]})
            item["warnings"] = v.get("warnings") or []
        elif r.get("source") == "ecosystem":
            try:
                cmd = ((r.get("entry") or {}).get("command") or [""])[0]
                if not Path(str(cmd)).exists():
                    item["ok"] = False
                    item["errors"] = [f"CLI 不存在: {cmd}"]
                    issues.append({"id": r["id"], "errors": item["errors"]})
            except Exception:
                _log_ignore(__name__, "line 1198")
        plugins.append(item)
    cfg = load_config()
    return {"ok": not issues, "version": __version__, "checked": len(plugins),
            "issues": issues, "hooks_auto": bool(cfg.get("hooks_auto")),
            "registries": list(cfg.get("registries") or []),
            "plugin_home": str(plugin_home()),
            "hint": "ok=false 时按 issues 修 plugin.json 或重新 bk plugin install；--all 的生态适配器随 agent gjb 工具健康状态变化。"}


# ---------------------------------------------------------------- registries (community marketplace)
