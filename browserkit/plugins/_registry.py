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

from ._base import ID_RE, PERMISSIONS, _load_json_file, cache_path, load_config, save_config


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
