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

from .. import __version__, paths

from ._base import (
    _catalog_records, _download_bytes, _extract_zip, _install_from_dir, _write_adapter_manifest,
    all_records, enable_plugin, load_config, plugin_home, save_config,
)
from ._extensions import extension_install
from ._userscripts import userscript_install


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
