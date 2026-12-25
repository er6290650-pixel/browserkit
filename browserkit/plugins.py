"""browserkit 插件生态与本地优先插件市场（Plugin Ecosystem & Local-first Marketplace）。

设计原则：
- 本地优先：插件安装在本机 data/plugins/，注册表/市场索引只读 JSON，不会自动下载或执行任何代码。
- 优先适配已有生态：自动发现 agent gjb registry.json 里的 tools（tbx 下载引擎、cat-catch、trafilatura、
  chaojiying/yescaptcha 等），直接包装为 adapter 插件；无需复制代码。
- 显式授权：install 的远程 zip / 社区注册表条目必须加 --yes；安装后默认禁用，enable 后才可 run；
  hooks 默认全局关闭（config/plugins.json hooks_auto=false），显式 `bk plugin hooks on` 才随动作触发。
- 可审计：plugin run / hook 结果写 data/plugins/runs.jsonl 与 hooks.jsonl（不落参数明文）。
"""
from __future__ import annotations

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

from . import __version__, paths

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
            pass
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
    cands += [r.parent.parent, r.parent, Path.home() / "Desktop" / "agent gjb",
              Path("C:/Users/Administrator/Desktop/agent gjb")]
    seen = set()
    for c in cands:
        try:
            cs = str(c.resolve())
        except OSError:
            continue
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
                pass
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
        pass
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


def install(source, pid=None, yes=False, enable=False, force=False):
    """安装插件或适配已有生态工具。source 可为本地目录/zip、http(s) zip、或市场/注册表 id。"""
    src = str(source or "").strip()
    if not src:
        return {"ok": False, "code": "MISSING_SOURCE", "error": "需要插件 id、本地目录/zip 或 URL"}
    p = Path(src).expanduser()
    if p.exists():
        if p.is_dir():
            return _install_from_dir(p, pid, yes, enable, force, source="local")
        if p.suffix.lower() == ".zip":
            with tempfile.TemporaryDirectory(prefix="bk_plugin_") as td:
                try:
                    _extract_zip(p, td)
                except Exception as e:  # noqa: BLE001
                    return {"ok": False, "code": "PLUGIN_BAD_ZIP", "error": str(e)}
                return _install_from_dir(td, pid, yes, enable, force, source="zip")
        return {"ok": False, "code": "PLUGIN_BAD_SOURCE", "error": "本地来源需为含 plugin.json 的目录或 .zip"}
    # remote URL
    if src.startswith(("http://", "https://")):
        if not yes:
            return {"ok": False, "code": "CONFIRM_REQUIRED",
                    "error": "从远程 URL 安装插件需要显式确认（会下载并解压第三方代码）",
                    "hint": "核对来源后加 --yes；安装后默认禁用，需 bk plugin enable <id>"}
        with tempfile.TemporaryDirectory(prefix="bk_plugin_") as td:
            zp = Path(td) / "plugin.zip"
            try:
                _download_bytes(src, zp)
                ex = Path(td) / "x"
                _extract_zip(zp, ex)
            except Exception as e:  # noqa: BLE001
                return {"ok": False, "code": "PLUGIN_DOWNLOAD_FAILED", "error": f"{type(e).__name__}: {e}"}
            return _install_from_dir(ex, pid, yes, enable, force, source="url")
    # marketplace / registry id
    recs = all_records(include_ecosystem=True)
    cat = recs.get(src)
    if not cat:
        for r in _catalog_records():
            if r["id"] == src:
                cat = r
                break
    if not cat:
        return {"ok": False, "code": "PLUGIN_NOT_FOUND", "error": f"未找到插件/市场条目: {src}",
                "hint": "bk plugin search <关键词>；本地目录可直接 bk plugin install <path>"}
    # installed ecosystem adapter: just enable wrapper
    if cat.get("source") == "ecosystem":
        return enable_plugin(src)
    # v1.14：市场里的浏览器扩展 / 用户脚本条目，直接走对应安装器
    ctype = cat.get("type") or (cat.get("compat") or {}).get("kind")
    if ctype in ("extension", "browser-extension"):
        src2 = cat.get("download_url") or (cat.get("compat") or {}).get("toolkit_id") or cat.get("id")
        res = extension_install(src2, pid=pid or cat.get("id"), enable=enable, force=force, yes=yes)
        if not res.get("ok") and res.get("code") == "EXTENSION_NOT_FOUND":
            res["hint"] = cat.get("install_hint") or res.get("hint")
        return res
    if ctype == "userscript":
        src2 = cat.get("download_url") or cat.get("homepage")
        if not src2 or src2.endswith("/"):
            return {"ok": False, "code": "PLUGIN_NOT_DISTRIBUTABLE",
                    "error": "该用户脚本条目未声明可下载的 .user.js 地址",
                    "hint": cat.get("install_hint") or "用 bk plugin userscript install <file.user.js> 本地安装"}
        return userscript_install(src2, pid=pid or cat.get("id"), enable=enable, force=force, yes=yes)
    if cat.get("compat", {}).get("toolkit_id") or cat.get("type") == "adapter":
        m, err = _write_adapter_manifest(cat)
        if err:
            return {"ok": False, "code": "ADAPTER_TOOL_MISSING", "error": err,
                    "hint": f"先在 agent gjb 工具包安装/启用 {cat.get('id')}，或用 bk plugin install <本地插件目录>。"}
        target = plugin_home() / m["id"]
        if target.exists() and not force:
            return {"ok": False, "code": "PLUGIN_EXISTS", "error": f"适配器 {m['id']} 已存在", "hint": "加 --force 覆盖"}
        if target.exists():
            shutil.rmtree(target)
        target.mkdir(parents=True, exist_ok=True)
        (target / "plugin.json").write_text(json.dumps(m, ensure_ascii=False, indent=1), encoding="utf-8")
        cfg = load_config()
        cfg["disabled"] = [x for x in cfg["disabled"] if x != m["id"]]
        cfg.setdefault("installed", {})[m["id"]] = {"source": "adapter", "installed_at": datetime.now().isoformat(timespec="seconds"),
                                                    "compat": m.get("compat")}
        save_config(cfg)
        return {"ok": True, "plugin": m["id"], "type": "adapter", "installed": True, "enabled": True,
                "path": str(target), "adapts": (m.get("compat") or {}).get("toolkit_id"),
                "permissions": m.get("permissions") or [], "trusted": True,
                "hint": f"已把现有生态工具适配为插件；bk plugin run {m['id']} -- --help"}
    dl = cat.get("download_url") or (cat.get("entry") or {}).get("download_url")
    sha = cat.get("sha256")
    if not dl:
        return {"ok": False, "code": "PLUGIN_NOT_DISTRIBUTABLE",
                "error": "该市场条目没有声明 download_url（仅展示/文档型条目）",
                "hint": "可复制条目到自己的插件目录，用 bk plugin install <path> 本地安装。"}
    if not yes:
        return {"ok": False, "code": "CONFIRM_REQUIRED",
                "error": "从市场/注册表下载并安装第三方插件需要 --yes 确认",
                "hint": f"该条目 downloads: {dl}"}
    with tempfile.TemporaryDirectory(prefix="bk_plugin_") as td:
        zp = Path(td) / "plugin.zip"
        try:
            _download_bytes(dl, zp)
            if sha:
                got = hashlib.sha256(zp.read_bytes()).hexdigest()
                if got.lower() != str(sha).lower():
                    return {"ok": False, "code": "PLUGIN_CHECKSUM_MISMATCH",
                            "error": "sha256 校验失败，已中止安装", "expected": sha, "actual": got}
            ex = Path(td) / "x"
            if str(dl).lower().endswith(".zip") or zipfile.is_zipfile(zp):
                _extract_zip(zp, ex)
            else:
                return {"ok": False, "code": "PLUGIN_BAD_ARCHIVE", "error": "download_url 必须是 zip 包"}
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "code": "PLUGIN_DOWNLOAD_FAILED", "error": f"{type(e).__name__}: {e}"}
        return _install_from_dir(ex, pid, yes, enable, force, source="marketplace-download")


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
        pass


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
                pass
        plugins.append(item)
    cfg = load_config()
    return {"ok": not issues, "version": __version__, "checked": len(plugins),
            "issues": issues, "hooks_auto": bool(cfg.get("hooks_auto")),
            "registries": list(cfg.get("registries") or []),
            "plugin_home": str(plugin_home()),
            "hint": "ok=false 时按 issues 修 plugin.json 或重新 bk plugin install；--all 的生态适配器随 agent gjb 工具健康状态变化。"}


# ---------------------------------------------------------------- registries (community marketplace)

def _fetch_registry(url):
    try:
        if Path(url).expanduser().is_file():
            raw = Path(url).expanduser().read_bytes()
            if len(raw) > 4 * 1024 * 1024:
                raise ValueError("registry 索引超过 4MB 限制")
            parsed = None
        else:
            parsed = urllib.parse.urlparse(url)
    except OSError:
        parsed = urllib.parse.urlparse(url)
    if parsed is None:
        pass
    elif parsed.scheme in ("", "file"):
        p = Path(urllib.parse.unquote(parsed.path) if parsed.scheme == "file" else url)
        raw = p.read_bytes()
    elif parsed.scheme in ("http", "https"):
        req = urllib.request.Request(url, headers={"User-Agent": f"browserkit/{__version__}",
                                                   "Accept": "application/json"})
        with urllib.request.urlopen(req, timeout=20) as resp:  # noqa: S310
            raw = resp.read(4 * 1024 * 1024 + 1)
    else:
        raise ValueError(f"不支持的协议: {parsed.scheme}")
    if len(raw) > 4 * 1024 * 1024:
        raise ValueError("registry 索引超过 4MB 限制")
    doc = json.loads(raw.decode("utf-8"))
    if not isinstance(doc, dict) or not isinstance(doc.get("plugins"), list):
        raise ValueError("registry 需要 JSON object 且含 plugins 数组")
    out = []
    for e in doc["plugins"]:
        if not isinstance(e, dict) or not ID_RE.match(str(e.get("id") or "")):
            continue
        if not all(e.get(k) for k in ("name", "version", "description")):
            continue
        item = dict(e)
        item["source"] = "registry"
        item["permissions"] = [p for p in (item.get("permissions") or []) if p in PERMISSIONS]
        out.append(item)
    return {"name": doc.get("name") or url, "version": doc.get("version"), "updated_at": doc.get("updated_at"),
            "homepage": doc.get("homepage") or "", "plugins": out}


def registry_list(update=False):
    cfg = load_config()
    cache = _load_json_file(cache_path()) or {"schema": 1, "registries": {}}
    cur = (cache.get("registries") or {})
    out = []
    for url in cfg.get("registries") or []:
        ent = cur.get(url) or {}
        out.append({"url": url, "name": ent.get("name"), "fetched_at": ent.get("fetched_at"),
                    "count": len(ent.get("plugins") or []), "error": ent.get("error")})
    res = {"ok": True, "count": len(out), "registries": out,
           "hint": "bk plugin registry add <url> 添加社区索引；bk plugin registry update 刷新缓存（只拉 JSON，不安装代码）。"}
    if update:
        res["update"] = registry_update()
    return res


def registry_add(url):
    url = str(url or "").strip()
    if not url:
        return {"ok": False, "code": "MISSING_URL", "error": "需要 registry JSON 的 URL 或本地路径"}
    cfg = load_config()
    if url not in cfg["registries"]:
        cfg["registries"].append(url)
        save_config(cfg)
    return {"ok": True, "url": url, "registries": cfg["registries"],
            "hint": "已添加；bk plugin registry update 拉取索引后再 bk plugin search <关键词>。"}


def registry_remove(ref):
    ref = str(ref or "").strip()
    cfg = load_config()
    if ref.isdigit():
        i = int(ref)
        if 0 <= i < len(cfg["registries"]):
            ref = cfg["registries"][i]
        else:
            return {"ok": False, "code": "REGISTRY_NOT_FOUND", "error": f"索引不存在: {ref}"}
    if ref not in cfg["registries"]:
        return {"ok": False, "code": "REGISTRY_NOT_FOUND", "error": f"未登记: {ref}"}
    cfg["registries"] = [u for u in cfg["registries"] if u != ref]
    save_config(cfg)
    cache = _load_json_file(cache_path()) or {"schema": 1, "registries": {}}
    (cache.get("registries") or {}).pop(ref, None)
    _save_cache(cache)
    return {"ok": True, "removed": ref, "registries": cfg["registries"]}


def _save_cache(cache):
    p = cache_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(cache, ensure_ascii=False, indent=1), encoding="utf-8")


def registry_update():
    cfg = load_config()
    cache = _load_json_file(cache_path()) or {"schema": 1, "registries": {}}
    regs = cache.setdefault("registries", {})
    results, ok_all = [], True
    for url in cfg.get("registries") or []:
        try:
            doc = _fetch_registry(url)
            doc["fetched_at"] = datetime.now().isoformat(timespec="seconds")
            regs[url] = doc
            results.append({"url": url, "ok": True, "count": len(doc["plugins"])})
        except Exception as e:  # noqa: BLE001
            ok_all = False
            old = regs.get(url) or {}
            old["error"] = f"{type(e).__name__}: {e}"
            old.setdefault("plugins", [])
            regs[url] = old
            results.append({"url": url, "ok": False, "error": old["error"]})
    cache["updated_at"] = datetime.now().isoformat(timespec="seconds")
    _save_cache(cache)
    return {"ok": ok_all, "results": results, "cache": str(cache_path()),
            "hint": "索引只缓存 JSON 元数据；安装仍须 bk plugin install <id> --yes 并校验来源/sha256。"}

# ---------------------------------------------------------------- v1.14 third-party browser ecosystem
# 适配正常浏览器插件生态：Chromium extensions（Chrome/Edge 解包目录、zip、crx）
# + Userscripts（Tampermonkey/Greasemonkey/Violentmonkey 的 .user.js）
# 仍然坚持本地优先 / 显式授权：安装默认禁用；attach 到 profile 后才随会话加载。

def _slugify(value, maxlen=40):
    s = re.sub(r"[^a-zA-Z0-9]+", "-", str(value or "").strip().lower()).strip("-")
    return s[:maxlen].strip("-")


def _locale_message(value, ext_dir, default_locale=""):
    """解析 Chrome manifest 的 __MSG_key__（读取 _locales/*/messages.json，无网络）。"""
    raw = str(value or "")
    m = re.match(r"^__MSG_([A-Za-z0-9_@]+)__$", raw)
    if not m:
        return raw
    key = m.group(1).lower()
    codes = []
    if default_locale:
        codes.append(str(default_locale))
    codes += ["en", "en_US", "zh_CN", "zh"]
    seen = set()
    for code in codes:
        if code in seen:
            continue
        seen.add(code)
        doc = _load_json_file(Path(ext_dir) / "_locales" / code / "messages.json")
        if isinstance(doc, dict):
            for k, v in doc.items():
                if k.lower() == key and isinstance(v, dict) and v.get("message"):
                    return str(v["message"])
    return raw


def _find_extension_dir(root):
    """在解包目录/压缩包根里找到含 manifest.json 的扩展目录。"""
    root = Path(root)
    for cand in (root, root / "extension", root / "src", root / "dist"):
        if (cand / "manifest.json").is_file():
            return cand
    for pattern in ("*/manifest.json", "*/*/manifest.json"):
        for mf in sorted(root.glob(pattern)):
            if any(part in ("node_modules", ".git", "__MACOSX") for part in mf.parts):
                continue
            return mf.parent
    return None


def _extract_extension_archive(src, dest):
    """解包 .zip / .crx（CRX 从 PK 头截取 zip 内容；不校验发布者签名）。返回 (path, format, signature_verified)。"""
    src = Path(src)
    data = src.read_bytes()
    if data[:4] == b"Cr24" or src.suffix.lower() == ".crx":
        if data[:4] != b"Cr24":
            raise ValueError("不是合法的 CRX 文件（缺少 Cr24 头）")
        idx = data.find(b"PK\x03\x04")
        if idx < 0:
            raise ValueError("CRX 内未找到 zip 数据")
        dest = Path(dest)
        dest.mkdir(parents=True, exist_ok=True)
        tmpz = dest.parent / (dest.name + ".zip")
        tmpz.write_bytes(data[idx:])
        try:
            _extract_zip(tmpz, dest)
        finally:
            try:
                tmpz.unlink()
            except OSError:
                pass
        return dest, "crx", False
    if src.suffix.lower() == ".zip" or zipfile.is_zipfile(src):
        _extract_zip(src, dest)
        return Path(dest), "zip", None
    raise ValueError("仅支持 Chromium 解包目录、.zip 或 .crx")


def inspect_extension(path):
    """读取 Chromium 扩展 manifest，返回权限/内容脚本/版本等安全摘要。只读，不执行代码。"""
    p = Path(path).expanduser()
    tmp = None
    fmt = "dir"
    sig = None
    try:
        if not p.exists():
            return {"ok": False, "code": "EXTENSION_NOT_FOUND", "error": f"路径不存在: {p}"}
        if p.is_file():
            if p.name.lower() == "manifest.json":
                ext_dir = p.parent
            elif p.suffix.lower() in (".zip", ".crx"):
                tmp = tempfile.TemporaryDirectory(prefix="bk_ext_inspect_")
                try:
                    ex, fmt, sig = _extract_extension_archive(p, Path(tmp.name) / "x")
                except Exception as e:  # noqa: BLE001
                    return {"ok": False, "code": "EXTENSION_BAD_ARCHIVE", "error": f"{type(e).__name__}: {e}"}
                ext_dir = _find_extension_dir(ex)
                if not ext_dir:
                    return {"ok": False, "code": "EXTENSION_MANIFEST_MISSING", "error": "包内缺少 manifest.json"}
            else:
                return {"ok": False, "code": "EXTENSION_BAD_SOURCE", "error": "仅支持扩展目录、.zip 或 .crx"}
        else:
            ext_dir = _find_extension_dir(p)
            if not ext_dir:
                return {"ok": False, "code": "EXTENSION_MANIFEST_MISSING", "error": "目录内缺少 manifest.json"}
        try:
            m = json.loads((ext_dir / "manifest.json").read_text(encoding="utf-8-sig"))
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "code": "EXTENSION_MANIFEST_INVALID", "error": f"manifest.json 解析失败: {e}"}
        if not isinstance(m, dict):
            return {"ok": False, "code": "EXTENSION_MANIFEST_INVALID", "error": "manifest.json 不是 JSON object"}
        mv = m.get("manifest_version")
        if mv not in (2, 3):
            return {"ok": False, "code": "EXTENSION_MANIFEST_INVALID",
                    "error": f"manifest_version 必须为 2 或 3（实际 {mv!r}），这不是 Chromium 扩展"}
        def_locale = str(m.get("default_locale") or "")
        name = _locale_message(m.get("name") or "", ext_dir, def_locale)
        desc = _locale_message(m.get("description") or "", ext_dir, def_locale)
        perms_all = [str(x) for x in (m.get("permissions") or [])]
        declared = [x for x in perms_all if "://" not in x and x != "<all_urls>" and not x.startswith("*")]
        hosts = [str(x) for x in (m.get("host_permissions") or [])]
        hosts += [x for x in perms_all if "://" in x or x == "<all_urls>" or x.startswith("*")]
        hosts = list(dict.fromkeys(hosts))
        cs = m.get("content_scripts") or []
        content_matches = []
        for c in cs:
            if isinstance(c, dict):
                content_matches += [str(x) for x in (c.get("matches") or [])]
        content_matches = list(dict.fromkeys(content_matches))
        bg = m.get("background") or {}
        bg_kind = "service_worker" if isinstance(bg, dict) and bg.get("service_worker") else (
            "scripts" if isinstance(bg, dict) and bg.get("scripts") else "")
        action = m.get("action") or m.get("browser_action") or m.get("page_action") or {}
        warnings = []
        if mv == 2:
            warnings.append("Manifest V2 扩展在新版 Chrome/Edge 上可能被停用；优先使用 V3 版本")
        if "<all_urls>" in hosts or "*://*/*" in hosts:
            warnings.append("扩展声明了全站访问权限（<all_urls> / *://*/*），启用前请确认来源可信")
        if sig is False:
            warnings.append("CRX 仅解包内容，未校验发布者签名")
        try:
            nfiles, nbytes = _tree_stats(ext_dir)
        except Exception:
            nfiles, nbytes = 0, 0
        author = m.get("author")
        if isinstance(author, dict):
            author = author.get("email") or author.get("name") or ""
        options_page = m.get("options_page")
        if isinstance(m.get("options_ui"), dict):
            options_page = options_page or m["options_ui"].get("page")
        out = {
            "ok": True, "path": str(ext_dir.resolve()), "format": fmt,
            "manifest_version": mv, "name": _clean_text(name, 120) or "unnamed-extension",
            "raw_name": str(name), "version": str(m.get("version") or "0.0.0"),
            "description": _clean_text(desc, 260), "author": str(author or ""),
            "homepage_url": str(m.get("homepage_url") or ""),
            "license": str(m.get("license") or ""),
            "permissions": declared, "host_permissions": hosts,
            "optional_permissions": [str(x) for x in (m.get("optional_permissions") or [])],
            "content_scripts": len(cs) if isinstance(cs, list) else 0,
            "content_matches": content_matches[:30],
            "background": bg_kind,
            "action_popup": action.get("default_popup") if isinstance(action, dict) else None,
            "options_page": options_page,
            "minimum_chrome_version": str(m.get("minimum_chrome_version") or ""),
            "files": nfiles, "bytes": nbytes, "warnings": warnings,
        }
        if sig is False:
            out["signature_verified"] = False
        return out
    finally:
        if tmp is not None:
            tmp.cleanup()


def _browser_data_roots():
    roots = []
    home = Path.home()
    if os.name == "nt":
        base = Path(os.environ.get("LOCALAPPDATA") or (home / "AppData" / "Local"))
        roots = [
            ("chrome", base / "Google" / "Chrome" / "User Data"),
            ("edge", base / "Microsoft" / "Edge" / "User Data"),
            ("chromium", base / "Chromium" / "User Data"),
            ("brave", base / "BraveSoftware" / "Brave-Browser" / "User Data"),
        ]
    elif sys.platform == "darwin":
        base = home / "Library" / "Application Support"
        roots = [
            ("chrome", base / "Google" / "Chrome"),
            ("edge", base / "Microsoft Edge"),
            ("chromium", base / "Chromium"),
            ("brave", base / "BraveSoftware" / "Brave-Browser"),
        ]
    else:
        base = home / ".config"
        roots = [
            ("chrome", base / "google-chrome"),
            ("edge", base / "microsoft-edge"),
            ("chromium", base / "chromium"),
            ("brave", base / "BraveSoftware" / "Brave-Browser"),
        ]
    return [(label, p) for label, p in roots if p.is_dir()]


def _ecosystem_extension_candidates():
    """发现 agent gjb 现有工具目录内自带的 Chromium 扩展（如 cat-catch/extension）。不复制、不执行。"""
    out = []
    for rec in ecosystem_plugins():
        p = Path(rec.get("path") or "")
        if not p.is_dir():
            continue
        for cand in (p / "extension", p / "ext", p / "src", p / "dist", p):
            if (cand / "manifest.json").is_file():
                meta = inspect_extension(cand)
                if meta.get("ok"):
                    eid = rec["id"] if rec["id"].endswith("-ext") else f"{rec['id']}-ext"
                    out.append({
                        "ref": eid, "id": eid, "toolkit_id": rec["id"], "source": "ecosystem",
                        "path": meta["path"], "name": meta.get("name"),
                        "version": meta.get("version"), "manifest_version": meta.get("manifest_version"),
                        "permissions": meta.get("permissions"), "host_permissions": meta.get("host_permissions"),
                        "description": meta.get("description"), "warnings": meta.get("warnings") or [],
                    })
                break
    by = {}
    for x in out:
        by.setdefault(x["id"], x)
    return list(by.values())


def discover_local_extensions(include_browser=True, limit=150):
    """列出本机可用的 Chromium 扩展来源：agent gjb 生态扩展 + 本机 Chrome/Edge 已安装扩展（只读 manifest）。"""
    eco = _ecosystem_extension_candidates()
    browser_exts = []
    roots_scanned = []
    if include_browser and limit > 0:
        for label, root in _browser_data_roots():
            roots_scanned.append({"browser": label, "path": str(root)})
            try:
                profs = [d for d in root.iterdir() if d.is_dir() and (d / "Extensions").is_dir()]
            except Exception:
                continue
            for prof in sorted(profs):
                ext_root = prof / "Extensions"
                try:
                    ext_dirs = sorted(x for x in ext_root.iterdir() if x.is_dir())
                except Exception:
                    continue
                for ed in ext_dirs:
                    if len(browser_exts) >= limit:
                        break
                    try:
                        vers = sorted([v for v in ed.iterdir() if v.is_dir() and (v / "manifest.json").is_file()],
                                      key=lambda v: (v.stat().st_mtime, v.name))
                    except Exception:
                        continue
                    if not vers:
                        continue
                    vd = vers[-1]
                    try:
                        meta = inspect_extension(vd)
                    except Exception:
                        continue
                    if not meta.get("ok"):
                        continue
                    browser_exts.append({
                        "ref": f"chrome:{ed.name}", "id": ed.name, "source": "browser-installed",
                        "browser": label, "profile": prof.name, "path": meta["path"],
                        "name": meta.get("name"), "version": meta.get("version"),
                        "manifest_version": meta.get("manifest_version"),
                        "permissions": meta.get("permissions"), "host_permissions": meta.get("host_permissions"),
                        "description": meta.get("description"), "warnings": meta.get("warnings") or [],
                    })
                if len(browser_exts) >= limit:
                    break
            if len(browser_exts) >= limit:
                break
    return {"ok": True, "ecosystem": eco, "browser_installed": browser_exts,
            "roots_scanned": roots_scanned, "browser_limit": limit}


def _resolve_installed_extension_dir(rec):
    ext = rec.get("extension") or {}
    rel = ext.get("path") or "extension"
    pdir = Path(rec.get("path") or "").resolve()
    d = (pdir / str(rel)).resolve()
    try:
        d.relative_to(pdir)
    except ValueError:
        return None
    if not (d / "manifest.json").is_file():
        return None
    return d


def _profiles_with_attachment(field, pid):
    try:
        from . import config
        doc = config.load_profiles_doc()
        return [name for name, prof in (doc.get("profiles") or {}).items()
                if isinstance(prof, dict) and pid in (prof.get(field) or [])]
    except Exception:
        return []


def extension_install(source, pid=None, enable=False, force=False, yes=False):
    """安装 Chromium 扩展为插件（本地目录/.zip/.crx、生态扩展 id、本机 Chrome/Edge 扩展 id、远程 URL 需 --yes）。"""
    src = str(source or "").strip()
    if not src:
        return {"ok": False, "code": "MISSING_SOURCE", "error": "需要扩展目录、.zip/.crx、扩展 id 或 URL"}
    tmp = None
    origin = {}
    fmt = "dir"
    sig = None
    try:
        p = Path(src).expanduser()
        if src.startswith(("http://", "https://")):
            if not yes:
                return {"ok": False, "code": "CONFIRM_REQUIRED",
                        "error": "从远程 URL 下载并安装第三方浏览器扩展需要 --yes 显式确认",
                        "hint": f"先核对来源；下载地址: {src}；安装后默认禁用"}
            tmp = tempfile.TemporaryDirectory(prefix="bk_ext_dl_")
            fn = Path(urllib.parse.urlparse(src).path).name or "extension.zip"
            if not fn.lower().endswith((".zip", ".crx")):
                fn += ".zip"
            dl = Path(tmp.name) / fn
            try:
                _download_bytes(src, dl)
            except Exception as e:  # noqa: BLE001
                return {"ok": False, "code": "EXTENSION_DOWNLOAD_FAILED", "error": f"{type(e).__name__}: {e}"}
            try:
                ex, fmt, sig = _extract_extension_archive(dl, Path(tmp.name) / "x")
            except Exception as e:  # noqa: BLE001
                return {"ok": False, "code": "EXTENSION_BAD_ARCHIVE", "error": f"{type(e).__name__}: {e}"}
            local_dir = _find_extension_dir(ex)
            if not local_dir:
                return {"ok": False, "code": "EXTENSION_MANIFEST_MISSING", "error": "下载包内缺少 manifest.json"}
            origin = {"source_url": src}
        elif p.exists():
            if p.is_dir():
                local_dir = p.resolve()
            elif p.suffix.lower() in (".zip", ".crx"):
                tmp = tempfile.TemporaryDirectory(prefix="bk_ext_arc_")
                try:
                    ex, fmt, sig = _extract_extension_archive(p, Path(tmp.name) / "x")
                except Exception as e:  # noqa: BLE001
                    return {"ok": False, "code": "EXTENSION_BAD_ARCHIVE", "error": f"{type(e).__name__}: {e}"}
                local_dir = _find_extension_dir(ex)
                if not local_dir:
                    return {"ok": False, "code": "EXTENSION_MANIFEST_MISSING", "error": "压缩包内缺少 manifest.json"}
                origin = {"archive": str(p)}
            else:
                return {"ok": False, "code": "EXTENSION_BAD_SOURCE",
                        "error": "本地来源需为扩展目录、.zip 或 .crx"}
        else:
            disc = discover_local_extensions(include_browser=True)
            cand = None
            for x in disc["ecosystem"]:
                if src in (x.get("ref"), x.get("id"), x.get("toolkit_id")):
                    cand = x
                    break
            if not cand:
                for x in disc["browser_installed"]:
                    if src in (x.get("ref"), x.get("id")):
                        cand = x
                        break
            if not cand:
                return {"ok": False, "code": "EXTENSION_NOT_FOUND",
                        "error": f"未找到扩展来源: {src}",
                        "hint": "bk plugin extension discover 查看生态扩展与本机 Chrome/Edge 扩展；或直接传解包目录/.crx/.zip 路径。"}
            local_dir = Path(cand["path"])
            origin = {"discovered": cand}
        meta = inspect_extension(local_dir)
        if not meta.get("ok"):
            return meta
        if meta.get("files", 0) > MAX_EXTENSION_FILES or meta.get("bytes", 0) > MAX_EXTENSION_BYTES:
            return {"ok": False, "code": "EXTENSION_TOO_LARGE",
                    "error": f"扩展过大: {meta.get('files')} 文件 / {meta.get('bytes')} 字节"}
        disc_meta = origin.get("discovered") or {}
        if pid:
            new_id = str(pid).strip().lower()
        elif disc_meta.get("id"):
            new_id = str(disc_meta["id"]).lower()
        else:
            slug = _slugify(meta.get("raw_name") or meta.get("name"), 36)
            new_id = ("ext-" + slug) if slug else ("ext-" + hashlib.sha1(str(meta["path"]).encode("utf-8")).hexdigest()[:10])
            if len(new_id) > 56:
                new_id = new_id[:56].rstrip("-")
        if not ID_RE.match(new_id):
            return {"ok": False, "code": "PLUGIN_BAD_ID",
                    "error": f"无法从扩展名生成合法 id（{new_id!r}）；请用 --id 指定 2-64 位小写字母/数字/._-"}
        target = plugin_home() / new_id
        if target.exists() and not force:
            return {"ok": False, "code": "PLUGIN_EXISTS", "error": f"扩展插件 {new_id} 已存在",
                    "hint": f"bk plugin remove {new_id} --yes 或 bk plugin extension install <src> --id {new_id} --force"}
        if target.exists():
            shutil.rmtree(target)
        plugin_home().mkdir(parents=True, exist_ok=True)
        tmp_inst = plugin_home() / (".installing-ext-" + new_id)
        if tmp_inst.exists():
            shutil.rmtree(tmp_inst)
        try:
            shutil.copytree(local_dir, tmp_inst / "extension",
                            ignore=shutil.ignore_patterns(".git", "__pycache__", "*.pyc", ".pytest_cache"))
            perms = ["browser"] + (["network"] if meta.get("host_permissions") else [])
            mv = meta.get("manifest_version")
            manifest = {
                "schema": SCHEMA, "id": new_id, "name": meta.get("raw_name") or meta.get("name") or new_id,
                "version": str(meta.get("version") or "0.0.0"),
                "description": meta.get("description") or "Chromium browser extension / 第三方浏览器扩展",
                "category": "extension", "author": meta.get("author") or "third-party extension",
                "license": meta.get("license") or "see upstream",
                "homepage": meta.get("homepage_url") or "",
                "tags": ["browser-extension", "chromium", f"manifest-v{mv}"] + (["ecosystem"] if origin.get("discovered") else []),
                "permissions": perms, "type": "extension",
                "extension": {
                    "path": "extension", "manifest_version": mv,
                    "chrome_id": (disc_meta.get("id") if disc_meta.get("source") == "browser-installed" else None),
                    "declared_permissions": meta.get("permissions") or [],
                    "host_permissions": meta.get("host_permissions") or [],
                    "content_scripts": meta.get("content_scripts") or 0,
                    "name": meta.get("raw_name") or meta.get("name"),
                    "version": meta.get("version"),
                },
                "compat": {"browser_engine": "chromium", "ecosystem": "chrome-extension",
                           "manifest_version": mv, **({"toolkit_id": disc_meta.get("toolkit_id")} if disc_meta.get("toolkit_id") else {})},
                "bk_min_version": "1.14.0", "source": "extension",
            }
            (tmp_inst / "plugin.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=1), encoding="utf-8")
            (tmp_inst / "README.md").write_text(
                f"# {new_id}\n\nImported Chromium extension / 导入的浏览器扩展：{meta.get('name')} v{meta.get('version')}\n\n"
                f"- 来源: {meta.get('path')}\n- Manifest V{mv}\n"
                f"- 权限声明: {', '.join(meta.get('permissions') or []) or '(none)'}\n"
                f"- 站点权限: {', '.join(meta.get('host_permissions') or []) or '(none)'}\n\n"
                f"启用并挂载到 profile：`bk plugin enable {new_id}` → `bk plugin extension attach {new_id} -p chrome`（engine=chromium）→ `bk open -p chrome`。\n"
                "注意：扩展代码在浏览器中运行，browserkit 不提供沙箱；只安装你信任的来源。\n",
                encoding="utf-8", newline="\n")
            tmp_inst.replace(target)
        except Exception:
            if tmp_inst.exists():
                shutil.rmtree(tmp_inst, ignore_errors=True)
            raise
        cfg = load_config()
        disabled = set(cfg["disabled"])
        if enable:
            disabled.discard(new_id)
        else:
            disabled.add(new_id)
        cfg["disabled"] = sorted(disabled)
        cfg.setdefault("installed", {})[new_id] = {
            "source": "extension", "installed_at": datetime.now().isoformat(timespec="seconds"),
            "version": manifest["version"], "permissions": manifest["permissions"],
            "manifest_version": mv, "origin": origin,
        }
        save_config(cfg)
        warnings = list(meta.get("warnings") or [])
        if sig is False:
            warnings.append("CRX 未做发布者签名校验（仅解包）")
        return {
            "ok": True, "plugin": new_id, "type": "extension", "installed": True,
            "enabled": bool(enable), "path": str(target),
            "extension": {k: manifest["extension"].get(k) for k in ("path", "manifest_version", "chrome_id", "declared_permissions", "host_permissions", "content_scripts")},
            "name": manifest["name"], "version": manifest["version"],
            "permissions": manifest["permissions"], "warnings": warnings, "format": fmt,
            "origin": origin,
            "hint": (f"bk plugin extension attach {new_id} -p chrome（profile 需 engine=chromium）" if enable else
                     f"已安装但默认禁用；核对扩展站点权限后 bk plugin enable {new_id}，再 bk plugin extension attach {new_id} -p chrome"),
        }
    finally:
        if tmp is not None:
            tmp.cleanup()


def extension_list(include_browser=False, limit=150):
    installed = []
    for r in installed_plugins(include_builtin=True, include_ecosystem=False):
        if r.get("type") != "extension":
            continue
        item = _compact(r)
        item["attached_profiles"] = _profiles_with_attachment("extensions", r["id"])
        item["extension_dir_ok"] = bool(_resolve_installed_extension_dir(r))
        installed.append(item)
    eco = _ecosystem_extension_candidates()
    out = {"ok": True, "installed": installed, "ecosystem_candidates": eco,
           "counts": {"installed": len(installed), "ecosystem_candidates": len(eco)},
           "hint": "bk plugin extension install <dir|id|chrome:extid>；enable 后 bk plugin extension attach <id> -p <profile>。"}
    if include_browser:
        disc = discover_local_extensions(include_browser=True, limit=limit)
        out["browser_installed"] = disc["browser_installed"]
        out["counts"]["browser_installed"] = len(disc["browser_installed"])
        out["roots_scanned"] = disc["roots_scanned"]
    return out


def extension_inspect(source):
    src = str(source or "").strip()
    if not src:
        return {"ok": False, "code": "MISSING_SOURCE", "error": "需要扩展目录/.zip/.crx 路径或扩展 id"}
    p = Path(src).expanduser()
    if p.exists():
        return inspect_extension(p)
    if src.startswith(("http://", "https://")):
        return {"ok": False, "code": "EXTENSION_BAD_SOURCE", "error": "inspect 只接受本地目录/.zip/.crx；远程源请先下载或用 install --yes"}
    disc = discover_local_extensions(include_browser=True)
    for x in disc["ecosystem"] + disc["browser_installed"]:
        if src in (x.get("ref"), x.get("id"), x.get("toolkit_id")):
            res = inspect_extension(x["path"])
            res["discovered"] = {k: x.get(k) for k in ("ref", "id", "source", "toolkit_id", "browser", "profile") if x.get(k)}
            return res
    return {"ok": False, "code": "EXTENSION_NOT_FOUND", "error": f"未找到扩展来源: {src}"}


def extension_attach(pid, profile="default", detach=False):
    pid = str(pid or "").strip().lower()
    profile = profile or "default"
    try:
        from . import config
        doc = config.load_profiles_doc()
        if profile not in (doc.get("profiles") or {}):
            return {"ok": False, "code": "PROFILE_NOT_FOUND", "error": f"profile '{profile}' 不存在"}
        rec = _installed_for(pid)
        if not detach:
            if not rec or rec.get("type") != "extension":
                return {"ok": False, "code": "PLUGIN_NOT_EXTENSION", "error": f"未找到扩展插件: {pid}",
                        "hint": "bk plugin extension list；bk plugin extension install <path>"}
            if not rec.get("enabled"):
                return {"ok": False, "code": "PLUGIN_DISABLED", "error": f"扩展插件 {pid} 已禁用",
                        "hint": f"bk plugin enable {pid} 后再 attach"}
            if not _resolve_installed_extension_dir(rec):
                return {"ok": False, "code": "EXTENSION_MANIFEST_MISSING", "error": "扩展目录或 manifest.json 缺失"}
        prof = {**config.DEFAULT_PROFILE, **doc["profiles"][profile]}
        cur = list(prof.get("extensions") or [])
        warnings = []
        if detach:
            new = [x for x in cur if x != pid]
        else:
            new = cur if pid in cur else cur + [pid]
            if (prof.get("engine") or "camoufox") != "chromium":
                warnings.append("该 profile 当前 engine 不是 chromium：Chromium 扩展只在 chromium(Patchright/Chrome) 会话生效；可用 bk profile set <name> --engine chromium 切换")
            if prof.get("headless"):
                warnings.append("profile.headless=true：部分 Chrome 版本的旧无头模式不加载扩展，建议有头运行或确认支持 --headless=new")
        config.update_profile(profile, extensions=new)
        return {"ok": True, "plugin": pid, "profile": profile, "attached": not detach,
                "extensions": new, "engine": prof.get("engine") or "camoufox", "warnings": warnings}
    except KeyError as e:
        return {"ok": False, "code": "PROFILE_NOT_FOUND", "error": str(e)}


def resolve_extensions(cfg):
    """供 session 启动前解析 profile.extensions：返回已启用且有效的扩展目录。"""
    out = {"ids": [], "dirs": [], "warnings": [], "requested": list(cfg.get("extensions") or [])}
    if not out["requested"]:
        return out
    if (cfg.get("engine") or "") == "camoufox":
        out["warnings"].append("Camoufox(Firefox) 引擎不支持 Chromium 扩展；请使用 engine=chromium 的 profile，或暂不 attach 扩展")
        return out
    for pid in out["requested"]:
        rec = _installed_for(pid)
        if not rec or rec.get("type") != "extension":
            out["warnings"].append(f"扩展插件不存在: {pid}")
            continue
        if not rec.get("enabled"):
            out["warnings"].append(f"扩展插件已禁用: {pid}")
            continue
        d = _resolve_installed_extension_dir(rec)
        if not d:
            out["warnings"].append(f"扩展目录/manifest.json 缺失: {pid}")
            continue
        out["ids"].append(pid)
        out["dirs"].append(str(d))
    return out


def extension_launch_args(dirs):
    """生成 Chromium 启动参数：只加载指定扩展目录（不影响用户系统 Chrome 已装扩展）。"""
    dirs = [str(Path(d).resolve()) for d in (dirs or []) if d]
    if not dirs:
        return []
    joined = ",".join(dirs)
    return [f"--disable-extensions-except={joined}", f"--load-extension={joined}"]


# ---------------------------------------------------------------- userscripts (.user.js)

def _pattern_to_regex(pattern):
    pat = str(pattern or "").strip()
    if not pat:
        return None
    if pat == "<all_urls>":
        return r"(?:https?|file|ftp)://.*"
    if len(pat) > 2 and pat.startswith("/") and pat.endswith("/"):
        return pat[1:-1]
    m = re.match(r"^(\*|https?|file|ftp)://([^/]*)(/.*)?$", pat)
    if not m:
        return ".*".join(re.escape(x) for x in pat.split("*"))
    scheme, host, path = m.groups()
    scheme_re = r"(?:https?|file|ftp)" if scheme == "*" else re.escape(scheme)
    if host == "*":
        host_re = r"[^/]+"
    elif host.startswith("*."):
        host_re = r"(?:[^/]+\.)?" + re.escape(host[2:])
    else:
        host_re = re.escape(host)
    path = path or "/*"
    path_re = ".*".join(re.escape(x) for x in path.split("*"))
    return f"^{scheme_re}://{host_re}{path_re}$"


def _parse_userscript_meta(text):
    block = re.search(r"//\s*==UserScript==(.*?)//\s*==/UserScript==", text, re.S)
    if not block:
        return None, "缺少 // ==UserScript== ... // ==/UserScript== 元数据块"
    meta = {"matches": [], "includes": [], "excludes": [], "exclude_matches": [],
            "grants": [], "requires": [], "connects": [], "resources": []}
    single = {
        "name": "name", "namespace": "namespace", "version": "version", "description": "description",
        "run-at": "run_at", "author": "author", "homepageurl": "homepage_url", "homepage": "homepage_url",
        "icon": "icon", "license": "license", "downloadurl": "download_url", "updateurl": "update_url",
        "supporturl": "support_url",
    }
    for line in block.group(1).splitlines():
        mm = re.match(r"\s*//\s*@(\S+)(?:\s+(.*?))?\s*$", line)
        if not mm:
            continue
        key = mm.group(1).lower()
        val = (mm.group(2) or "").strip()
        if key == "match":
            meta["matches"].append(val)
        elif key == "include":
            meta["includes"].append(val)
        elif key == "exclude":
            meta["excludes"].append(val)
        elif key in ("exclude-match", "exclude_match"):
            meta["exclude_matches"].append(val)
        elif key == "grant":
            meta["grants"].append(val)
        elif key == "require":
            meta["requires"].append(val)
        elif key == "connect":
            meta["connects"].append(val)
        elif key == "resource":
            meta["resources"].append(val)
        elif key in single and val and not meta.get(single[key]):
            meta[single[key]] = val
    if not meta.get("name"):
        return None, "用户脚本缺少 @name"
    if not meta["matches"] and not meta["includes"]:
        return None, "用户脚本缺少 @match 或 @include"
    ra = (meta.get("run_at") or "document-idle").strip().lower()
    if ra not in ("document-start", "document-end", "document-idle"):
        ra = "document-end" if ("end" in ra or "ready" in ra) else "document-idle"
    meta["run_at"] = ra
    warnings = []
    unsupported = []
    for g in meta["grants"]:
        if g in ("none", "GM_addStyle", "GM_log", "GM_info", "unsafeWindow"):
            continue
        unsupported.append(g)
    if unsupported:
        warnings.append("以下 GM_* API 未内置兼容层（仅提供 GM_addStyle/GM_log/GM_info/unsafeWindow）: " + ", ".join(unsupported[:8]))
    if meta.get("requires"):
        warnings.append("@require 远程依赖不会自动联网加载（需自行内置到脚本）")
    if meta.get("resources"):
        warnings.append("@resource 资源不会自动加载")
    meta["unsupported_grants"] = unsupported
    meta["warnings"] = warnings
    return meta, None


def userscript_matches(meta, url):
    inc_patterns = list(meta.get("matches") or []) + list(meta.get("includes") or [])
    exc_patterns = list(meta.get("excludes") or []) + list(meta.get("exclude_matches") or [])
    try:
        inc = [re.compile(_pattern_to_regex(p), re.I) for p in inc_patterns if _pattern_to_regex(p)]
        exc = [re.compile(_pattern_to_regex(p), re.I) for p in exc_patterns if _pattern_to_regex(p)]
    except re.error:
        return False
    if not any(r.search(str(url)) for r in inc):
        return False
    if any(r.search(str(url)) for r in exc):
        return False
    return True


def inspect_userscript(path):
    p = Path(path).expanduser()
    if not p.exists() or not p.is_file():
        return {"ok": False, "code": "USERSCRIPT_NOT_FOUND", "error": f"文件不存在: {p}"}
    try:
        raw = p.read_bytes()
    except OSError as e:
        return {"ok": False, "code": "USERSCRIPT_READ_FAILED", "error": str(e)}
    if len(raw) > MAX_USERSCRIPT_BYTES:
        return {"ok": False, "code": "USERSCRIPT_TOO_LARGE", "error": f"用户脚本超过 {MAX_USERSCRIPT_BYTES} 字节限制"}
    text = raw.decode("utf-8-sig", errors="replace")
    meta, err = _parse_userscript_meta(text)
    if err:
        return {"ok": False, "code": "USERSCRIPT_META_INVALID", "error": err, "path": str(p.resolve())}
    return {"ok": True, "path": str(p.resolve()), "file": p.name, "bytes": len(raw),
            **meta, "gm_compat": {"GM_addStyle": True, "GM_log": True, "GM_info": True, "unsafeWindow": True,
                                   "other_gm_api": False}}


def discover_ecosystem_userscripts(limit=80):
    """扫描 agent gjb 工具目录里已有的 .user.js（只读元数据，不自动安装）。"""
    root = toolkit_root()
    if not root or not (root / "tools").is_dir():
        return []
    out = []
    scanned = 0
    for cur, dirs, files in os.walk(root / "tools"):
        dirs[:] = [d for d in dirs if d not in ("node_modules", ".git", ".venv", "venv", "__pycache__", "dist", "build")]
        depth = len(Path(cur).relative_to(root / "tools").parts)
        if depth > 4:
            dirs[:] = []
            continue
        for fn in files:
            if not fn.lower().endswith(".user.js"):
                continue
            scanned += 1
            if scanned > 400 or len(out) >= limit:
                break
            p = Path(cur) / fn
            try:
                raw = p.read_bytes()
                if len(raw) > MAX_USERSCRIPT_BYTES:
                    continue
                meta, err = _parse_userscript_meta(raw.decode("utf-8-sig", errors="replace"))
            except Exception:
                continue
            if err:
                continue
            out.append({"path": str(p), "name": meta.get("name"), "version": meta.get("version"),
                        "description": _clean_text(meta.get("description") or "", 160),
                        "matches": meta.get("matches"), "includes": meta.get("includes"),
                        "run_at": meta.get("run_at"), "warnings": meta.get("warnings") or []})
        if scanned > 400 or len(out) >= limit:
            break
    return out


def userscript_install(source, pid=None, enable=False, force=False, yes=False):
    """安装 Tampermonkey/Greasemonkey 用户脚本为插件（本地 .user.js 或 URL 需 --yes）。"""
    src = str(source or "").strip()
    if not src:
        return {"ok": False, "code": "MISSING_SOURCE", "error": "需要 .user.js 文件路径或 URL"}
    raw = None
    origin_path = None
    if src.startswith(("http://", "https://")):
        if not yes:
            return {"ok": False, "code": "CONFIRM_REQUIRED",
                    "error": "从远程 URL 下载并安装第三方用户脚本需要 --yes 显式确认",
                    "hint": f"先核对来源；下载地址: {src}；安装后默认禁用"}
        try:
            req = urllib.request.Request(src, headers={"User-Agent": f"browserkit/{__version__}"})
            with urllib.request.urlopen(req, timeout=20) as resp:  # noqa: S310
                raw = resp.read(MAX_USERSCRIPT_BYTES + 1)
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "code": "USERSCRIPT_DOWNLOAD_FAILED", "error": f"{type(e).__name__}: {e}"}
        if len(raw) > MAX_USERSCRIPT_BYTES:
            return {"ok": False, "code": "USERSCRIPT_TOO_LARGE", "error": f"用户脚本超过 {MAX_USERSCRIPT_BYTES} 字节限制"}
    else:
        p = Path(src).expanduser()
        if not p.is_file():
            return {"ok": False, "code": "USERSCRIPT_NOT_FOUND", "error": f"文件不存在: {p}",
                    "hint": "可用 bk plugin userscript discover 查看 agent gjb 工具目录内已有 .user.js。"}
        try:
            raw = p.read_bytes()
        except OSError as e:
            return {"ok": False, "code": "USERSCRIPT_READ_FAILED", "error": str(e)}
        if len(raw) > MAX_USERSCRIPT_BYTES:
            return {"ok": False, "code": "USERSCRIPT_TOO_LARGE", "error": f"用户脚本超过 {MAX_USERSCRIPT_BYTES} 字节限制"}
        origin_path = str(p.resolve())
    text = raw.decode("utf-8-sig", errors="replace")
    meta, err = _parse_userscript_meta(text)
    if err:
        return {"ok": False, "code": "USERSCRIPT_META_INVALID", "error": err}
    if pid:
        new_id = str(pid).strip().lower()
    else:
        slug = _slugify(meta.get("name"), 40)
        new_id = ("us-" + slug) if slug else ("us-" + hashlib.sha1(raw).hexdigest()[:10])
        if len(new_id) > 56:
            new_id = new_id[:56].rstrip("-")
    if not ID_RE.match(new_id):
        return {"ok": False, "code": "PLUGIN_BAD_ID",
                "error": f"无法生成合法 id（{new_id!r}）；请用 --id 指定 2-64 位小写字母/数字/._-"}
    target = plugin_home() / new_id
    if target.exists() and not force:
        return {"ok": False, "code": "PLUGIN_EXISTS", "error": f"用户脚本插件 {new_id} 已存在",
                "hint": f"bk plugin remove {new_id} --yes 或加 --force 覆盖"}
    if target.exists():
        shutil.rmtree(target)
    plugin_home().mkdir(parents=True, exist_ok=True)
    tmp_inst = plugin_home() / (".installing-us-" + new_id)
    if tmp_inst.exists():
        shutil.rmtree(tmp_inst)
    try:
        tmp_inst.mkdir(parents=True, exist_ok=True)
        (tmp_inst / "script.user.js").write_bytes(raw)
        permissions = ["browser"] + (["network"] if (meta.get("requires") or meta.get("connects")) else [])
        manifest = {
            "schema": SCHEMA, "id": new_id, "name": meta.get("name") or new_id,
            "version": str(meta.get("version") or "0.0.0"),
            "description": meta.get("description") or "Userscript plugin / 用户脚本插件",
            "category": "userscript", "author": meta.get("author") or "",
            "license": meta.get("license") or "see upstream",
            "homepage": meta.get("homepage_url") or "",
            "tags": ["userscript", "tampermonkey", "greasemonkey"] + (["ecosystem"] if origin_path and toolkit_root() and str(toolkit_root()) in origin_path else []),
            "permissions": permissions, "type": "userscript",
            "userscript": {
                "file": "script.user.js", "name": meta.get("name"), "namespace": meta.get("namespace") or "",
                "version": meta.get("version") or "0.0.0", "description": meta.get("description") or "",
                "matches": meta.get("matches") or [], "includes": meta.get("includes") or [],
                "excludes": meta.get("excludes") or [], "exclude_matches": meta.get("exclude_matches") or [],
                "run_at": meta.get("run_at"), "grants": meta.get("grants") or [],
                "requires": meta.get("requires") or [], "connects": meta.get("connects") or [],
                "warnings": meta.get("warnings") or [],
            },
            "compat": {"ecosystem": "userscript", "browser_engine": "any"},
            "bk_min_version": "1.14.0", "source": "userscript",
        }
        (tmp_inst / "plugin.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=1), encoding="utf-8")
        (tmp_inst / "README.md").write_text(
            f"# {new_id}\n\nUserscript plugin / 用户脚本插件：{meta.get('name')} v{meta.get('version') or '0.0.0'}\n\n"
            f"- 来源: {origin_path or src}\n- 匹配: {', '.join((meta.get('matches') or []) + (meta.get('includes') or []))}\n"
            f"- run-at: {meta.get('run_at')}\n\n"
            f"启用并挂载：`bk plugin enable {new_id}` → `bk plugin userscript attach {new_id} -p <profile>` → `bk open -p <profile>`。\n"
            "脚本在页面上下文执行；browserkit 仅提供 GM_addStyle/GM_log/GM_info/unsafeWindow 兼容层，@require 不会自动联网加载。\n",
            encoding="utf-8", newline="\n")
        tmp_inst.replace(target)
    except Exception:
        if tmp_inst.exists():
            shutil.rmtree(tmp_inst, ignore_errors=True)
        raise
    cfg = load_config()
    disabled = set(cfg["disabled"])
    if enable:
        disabled.discard(new_id)
    else:
        disabled.add(new_id)
    cfg["disabled"] = sorted(disabled)
    cfg.setdefault("installed", {})[new_id] = {
        "source": "userscript", "installed_at": datetime.now().isoformat(timespec="seconds"),
        "version": manifest["version"], "permissions": permissions,
        "origin": {"path": origin_path} if origin_path else {"url": src},
    }
    save_config(cfg)
    warnings = list(meta.get("warnings") or [])
    return {"ok": True, "plugin": new_id, "type": "userscript", "installed": True,
            "enabled": bool(enable), "path": str(target), "userscript": _compact(manifest).get("userscript"),
            "permissions": permissions, "warnings": warnings,
            "hint": (f"bk plugin userscript attach {new_id} -p <profile>" if enable else
                     f"已安装但默认禁用；确认脚本行为后 bk plugin enable {new_id}，再 bk plugin userscript attach {new_id} -p <profile>")}


def userscript_list(include_ecosystem=True):
    installed = []
    for r in installed_plugins(include_builtin=True, include_ecosystem=False):
        if r.get("type") != "userscript":
            continue
        item = _compact(r)
        item["attached_profiles"] = _profiles_with_attachment("userscripts", r["id"])
        us = r.get("userscript") or {}
        item["warnings"] = list(us.get("warnings") or [])
        installed.append(item)
    out = {"ok": True, "installed": installed, "counts": {"installed": len(installed)},
           "hint": "bk plugin userscript install <file.user.js>；enable 后 bk plugin userscript attach <id> -p <profile>。"}
    if include_ecosystem:
        found = discover_ecosystem_userscripts()
        out["ecosystem_found"] = found
        out["counts"]["ecosystem_found"] = len(found)
    return out


def userscript_attach(pid, profile="default", detach=False):
    pid = str(pid or "").strip().lower()
    profile = profile or "default"
    try:
        from . import config
        doc = config.load_profiles_doc()
        if profile not in (doc.get("profiles") or {}):
            return {"ok": False, "code": "PROFILE_NOT_FOUND", "error": f"profile '{profile}' 不存在"}
        rec = _installed_for(pid)
        if not detach:
            if not rec or rec.get("type") != "userscript":
                return {"ok": False, "code": "PLUGIN_NOT_USERSCRIPT", "error": f"未找到用户脚本插件: {pid}",
                        "hint": "bk plugin userscript list；bk plugin userscript install <file.user.js>"}
            if not rec.get("enabled"):
                return {"ok": False, "code": "PLUGIN_DISABLED", "error": f"用户脚本插件 {pid} 已禁用",
                        "hint": f"bk plugin enable {pid} 后再 attach"}
        prof = {**config.DEFAULT_PROFILE, **doc["profiles"][profile]}
        cur = list(prof.get("userscripts") or [])
        if detach:
            new = [x for x in cur if x != pid]
        else:
            new = cur if pid in cur else cur + [pid]
        config.update_profile(profile, userscripts=new)
        return {"ok": True, "plugin": pid, "profile": profile, "attached": not detach,
                "userscripts": new, "engine": prof.get("engine") or "camoufox"}
    except KeyError as e:
        return {"ok": False, "code": "PROFILE_NOT_FOUND", "error": str(e)}


def build_userscript_injection(rec):
    """把用户脚本包成带 @match/@exclude/@run-at 守卫的 JS，交给 Playwright context.add_init_script。"""
    us = rec.get("userscript") or {}
    pdir = Path(rec.get("path") or "").resolve()
    rel = str(us.get("file") or "script.user.js")
    fp = (pdir / rel).resolve()
    try:
        fp.relative_to(pdir)
    except ValueError:
        return {"ok": False, "code": "USERSCRIPT_BAD_PATH", "error": "userscript.file 跳出插件目录"}
    if not fp.is_file():
        return {"ok": False, "code": "USERSCRIPT_NOT_FOUND", "error": f"用户脚本文件不存在: {rel}"}
    code = fp.read_text(encoding="utf-8-sig", errors="replace")
    meta, err = _parse_userscript_meta(code)
    if err:
        return {"ok": False, "code": "USERSCRIPT_META_INVALID", "error": err}
    inc = list(us.get("matches") or meta.get("matches") or []) + list(us.get("includes") or meta.get("includes") or [])
    exc = list(us.get("excludes") or meta.get("excludes") or []) + list(us.get("exclude_matches") or meta.get("exclude_matches") or [])
    inc_re = [_pattern_to_regex(p) for p in inc if _pattern_to_regex(p)]
    exc_re = [_pattern_to_regex(p) for p in exc if _pattern_to_regex(p)]
    if not inc_re:
        return {"ok": False, "code": "USERSCRIPT_META_INVALID", "error": "没有可用的 @match/@include 模式"}
    pattern_src = "|".join(f"(?:{r})" for r in inc_re)
    excl_src = "|".join(f"(?:{r})" for r in exc_re) if exc_re else ""
    run_at = str(us.get("run_at") or meta.get("run_at") or "document-idle")
    if run_at not in ("document-start", "document-end", "document-idle"):
        run_at = "document-idle"
    name = us.get("name") or meta.get("name") or rec.get("id")
    namespace = us.get("namespace") or meta.get("namespace") or ""
    version = us.get("version") or meta.get("version") or "0.0.0"
    description = us.get("description") or meta.get("description") or ""
    warnings = []
    unsupported = [g for g in (us.get("grants") or meta.get("grants") or [])
                   if g not in ("none", "GM_addStyle", "GM_log", "GM_info", "unsafeWindow")]
    if unsupported:
        warnings.append("未内置的 GM_* API: " + ", ".join(unsupported[:8]))
    if us.get("requires") or meta.get("requires"):
        warnings.append("@require 远程依赖不会自动联网加载")
    wrapper = f"""(function(){{
  try {{
    var __bkRe = new RegExp({json.dumps(pattern_src)});
    if (!__bkRe.test(location.href)) return;
    var __bkEx = {json.dumps(excl_src)};
    if (__bkEx && new RegExp(__bkEx).test(location.href)) return;
    var unsafeWindow = window;
    var GM_addStyle = function(css) {{
      try {{
        var s = document.createElement('style');
        s.textContent = String(css);
        (document.head || document.documentElement).appendChild(s);
        return s;
      }} catch (e) {{ return null; }}
    }};
    var GM_log = function() {{
      try {{ console.log.apply(console, arguments); }} catch (e) {{}}
    }};
    var GM_info = {{ script: {{ name: {json.dumps(name)}, namespace: {json.dumps(namespace)},
      version: {json.dumps(version)}, description: {json.dumps(description)} }} }};
    var __bkRun = function() {{
      try {{
{code}
      }} catch (e) {{
        try {{ console.error('[bk-userscript] ' + {json.dumps(str(name))}, e); }} catch (_e) {{}}
      }}
    }};
    var __bkRunAt = {json.dumps(run_at)};
    if (__bkRunAt === 'document-start') {{
      __bkRun();
    }} else if (__bkRunAt === 'document-end') {{
      if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', __bkRun, {{once: true}});
      else __bkRun();
    }} else {{
      if (document.readyState === 'complete') setTimeout(__bkRun, 0);
      else window.addEventListener('load', function() {{ setTimeout(__bkRun, 0); }}, {{once: true}});
    }}
  }} catch (e) {{}}
}})();
//# sourceURL=bk-userscript/{rec.get('id')}.user.js
"""
    return {"ok": True, "id": rec.get("id"), "name": name, "version": version,
            "matches": inc, "excludes": exc, "run_at": run_at, "code": wrapper,
            "file": str(fp), "warnings": warnings}


def resolve_userscripts(cfg):
    """供 session 启动时解析 profile.userscripts，返回待 add_init_script 的脚本列表。"""
    out = {"ids": [], "scripts": [], "warnings": [], "requested": list(cfg.get("userscripts") or [])}
    for pid in out["requested"]:
        rec = _installed_for(pid)
        if not rec or rec.get("type") != "userscript":
            out["warnings"].append(f"用户脚本插件不存在: {pid}")
            continue
        if not rec.get("enabled"):
            out["warnings"].append(f"用户脚本插件已禁用: {pid}")
            continue
        try:
            inj = build_userscript_injection(rec)
        except Exception as e:  # noqa: BLE001
            out["warnings"].append(f"用户脚本注入构建失败 {pid}: {type(e).__name__}: {e}")
            continue
        if not inj.get("ok"):
            out["warnings"].append(f"用户脚本不可用 {pid}: {inj.get('error')}")
            continue
        out["ids"].append(pid)
        out["scripts"].append(inj)
        out["warnings"].extend(f"{pid}: {w}" for w in inj.get("warnings") or [])
    return out


def ecosystem_overview():
    """外部生态适配矩阵（给 Agent/用户快速判断能接什么、怎么接）。"""
    eco = ecosystem_plugins()
    ext = _ecosystem_extension_candidates()
    usf = discover_ecosystem_userscripts(limit=20)
    return {
        "ok": True, "version": __version__,
        "bridges": {
            "chromium_extensions": {
                "supported": True, "engine": "chromium", "ecosystem": "Chrome Web Store / Edge Add-ons (Manifest V2 & V3)",
                "how": "bk plugin extension install <unpacked|zip|crx|ecosystem-id|chrome:extid> → enable → attach -p <profile> → open",
                "runtime": "Chromium --load-extension/--disable-extensions-except（仅会话内加载，不写入系统 Chrome）",
                "ecosystem_candidates": len(ext),
            },
            "userscripts": {
                "supported": True, "engine": "any", "ecosystem": "Tampermonkey / Greasemonkey / Violentmonkey (.user.js)",
                "how": "bk plugin userscript install <script.user.js> → enable → attach -p <profile> → open",
                "runtime": "context.add_init_script + @match/@include/@exclude/@run-at 守卫；最小 GM_addStyle/GM_log/GM_info/unsafeWindow 兼容层",
                "ecosystem_candidates": len(usf),
            },
            "agent_gjb_cli_tools": {
                "supported": True, "count": len(eco),
                "how": "bk plugin search / bk plugin install <tool-id> / bk plugin run <tool-id> -- ...",
            },
            "playwright_patchright_native": {
                "supported": True, "how": "browserkit 自身运行在 Patchright(Chromium) / Camoufox(Firefox) 上；外部 Playwright 脚本可用 type=script 插件包装",
            },
            "mcp": {
                "supported": True, "how": "browserkit 提供 MCP stdio server (`bk mcp`)，含 browser_plugin 工具；外部 MCP server 可在 Agent 侧并行接入",
            },
            "marketplace_registry": {
                "supported": True, "how": "本地 marketplace/index.json + 远程 registry JSON（只读元数据）；zip 安装需 --yes",
            },
        },
        "known_limits": [
            "Camoufox(Firefox) 不加载 Chromium 扩展；扩展仅 chromium profile 生效（Firefox .xpi 暂无适配）",
            "不绕过 Chrome Web Store 的在线安装/账号同步；需要本地解包目录、.zip/.crx 或本机已安装扩展",
            ".crx 解包不校验发布者签名（仅安装来源可信时使用）",
            "用户脚本不自动联网加载 @require/@resource，也不实现全部 GM_* API",
        ],
        "hint": "bk plugin extension discover / userscript discover 查看本机可适配来源；bk plugin ecosystem 查看本矩阵。",
    }
