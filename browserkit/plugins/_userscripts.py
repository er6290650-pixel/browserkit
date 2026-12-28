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

from ._base import (
    ID_RE, MAX_USERSCRIPT_BYTES, SCHEMA, _clean_text, _compact, _installed_for,
    installed_plugins, load_config, plugin_home, save_config, toolkit_root,
)
from ._extensions import _profiles_with_attachment, _slugify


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
                _log_ignore(__name__, "line 172"); continue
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
        from .. import config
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
