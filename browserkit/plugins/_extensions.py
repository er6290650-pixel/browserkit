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
    ID_RE, MAX_EXTENSION_BYTES, MAX_EXTENSION_FILES, SCHEMA, _clean_text, _compact,
    _download_bytes, _extract_zip, _installed_for, _load_json_file, _tree_stats,
    ecosystem_plugins, installed_plugins, load_config, plugin_home, save_config,
)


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
                _log_ignore(__name__, "line 90")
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
                _log_ignore(__name__, "line 262"); continue
            for prof in sorted(profs):
                ext_root = prof / "Extensions"
                try:
                    ext_dirs = sorted(x for x in ext_root.iterdir() if x.is_dir())
                except Exception:
                    _log_ignore(__name__, "line 268"); continue
                for ed in ext_dirs:
                    if len(browser_exts) >= limit:
                        break
                    try:
                        vers = sorted([v for v in ed.iterdir() if v.is_dir() and (v / "manifest.json").is_file()],
                                      key=lambda v: (v.stat().st_mtime, v.name))
                    except Exception:
                        _log_ignore(__name__, "line 276"); continue
                    if not vers:
                        continue
                    vd = vers[-1]
                    try:
                        meta = inspect_extension(vd)
                    except Exception:
                        _log_ignore(__name__, "line 283"); continue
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
        from .. import config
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
        from .. import config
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
