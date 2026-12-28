"""v1.26：临时 profile 生命周期（open --ephemeral + doctor --clean）。"""
from __future__ import annotations
from .log_utils import ignore as _log_ignore

import json
import os
import secrets
import shutil
import tempfile
import time
from pathlib import Path

from . import config, paths


def _registry_file() -> Path:
    return paths.DATA_DIR / "ephemeral_profiles.json"


def _atomic_write(path: Path, data: dict):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), suffix=".tmp")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)


def load_registry() -> dict:
    p = _registry_file()
    if not p.exists():
        return {"profiles": {}}
    try:
        doc = json.loads(p.read_text(encoding="utf-8"))
        if isinstance(doc, dict) and isinstance(doc.get("profiles"), dict):
            return doc
    except Exception:
        _log_ignore(__name__, "line 36")
    return {"profiles": {}}


def save_registry(doc: dict):
    _atomic_write(_registry_file(), doc if isinstance(doc, dict) else {"profiles": {}})


def names() -> list[str]:
    return sorted(load_registry().get("profiles", {}).keys())


def is_ephemeral(name: str) -> bool:
    return str(name or "") in load_registry().get("profiles", {})


def new_name() -> str:
    existing = set(config.profile_names()) | set(names())
    for _ in range(20):
        cand = "eph_" + secrets.token_hex(3)
        if cand not in existing:
            return cand
    return "eph_" + secrets.token_hex(7)


def register(name: str):
    name = config.validate_profile_name(name)
    doc = load_registry()
    doc["profiles"][name] = {"created_at": time.strftime("%Y-%m-%d %H:%M:%S")}
    save_registry(doc)


def unregister(name: str):
    doc = load_registry()
    if name in doc["profiles"]:
        doc["profiles"].pop(name, None)
        save_registry(doc)


def cleanup_profile(name: str) -> dict:
    """删除临时 profile 的配置与磁盘数据（可重复调用）。"""
    result = {"profile": name, "removed_config": False, "purged_profile": False,
              "purged_downloads": False, "removed_registry": False}
    reg_doc = load_registry()
    registered = str(name) in reg_doc.get("profiles", {})
    if registered:
        unregister(name)
        result["removed_registry"] = True
    try:
        if name in config.profile_names():
            config.delete_profile(name, purge=True)
            result["removed_config"] = True
    except Exception:
        # 至少保留一个 profile 时 config.delete_profile 会拒绝；临时 profile 一般不会触发，
        # 即便如此仍清理目录。
        try:
            doc = config.load_profiles_doc()
            if name in doc.get("profiles", {}) and len(doc["profiles"]) > 1:
                doc["profiles"].pop(name, None)
                config.save_profiles_doc(doc)
                result["removed_config"] = True
        except Exception:
            _log_ignore(__name__, "line 98")
    pdir = paths.PROFILES_DIR / name
    ddir = paths.DOWNLOADS_DIR / name
    for d in (pdir, ddir):
        if d.exists():
            shutil.rmtree(d, ignore_errors=True)
    # config.delete_profile(purge=True) 也可能已删掉目录；以最终是否清理干净为准
    result["purged_profile"] = not pdir.exists()
    result["purged_downloads"] = not ddir.exists()
    return result


def cleanup_registered(active_names=None) -> list[dict]:
    active = set(active_names or [])
    out = []
    for name in list(load_registry().get("profiles", {}).keys()):
        if name in active:
            continue
        out.append(cleanup_profile(name))
    return out


def scan(orphan_dirs: bool = False, active_names=None) -> dict:
    active = set(active_names or [])
    registered = list(load_registry().get("profiles", {}).keys())
    configured = set(config.profile_names())
    ephemeral_names = [n for n in registered if n not in active]
    orphans = []
    if orphan_dirs and paths.PROFILES_DIR.exists():
        try:
            dirs = sorted(p.name for p in paths.PROFILES_DIR.iterdir() if p.is_dir())
        except Exception:
            dirs = []
        for name in dirs:
            if name in configured or name in active:
                continue
            if name.startswith("eph_") or name.startswith("tmp"):
                orphans.append(name)
            else:
                orphans.append(name)
    return {"ephemeral": ephemeral_names, "orphans": orphans, "registered": registered}


def clean(dry_run: bool = True, orphan: bool = False, active_names=None) -> dict:
    """清理残留临时 profile；orphan=True 时同时清理 data/profiles 下不在 profiles.json 的目录。

    默认 dry-run；只有调用方显式传入 dry_run=False（CLI --yes）才真正删除。
    """
    active = set(active_names or [])
    info = scan(orphan_dirs=orphan, active_names=active)
    if dry_run:
        return {
            "ok": True, "dry_run": True,
            "ephemeral_remaining": info["ephemeral"],
            "orphan_dirs": info["orphans"],
            "removed": [], "hint": "预演：未删除任何数据；加 --yes 才真正清理",
        }
    removed = []
    for name in info["ephemeral"]:
        if name in active:
            continue
        removed.append(cleanup_profile(name))
    for name in info["orphans"]:
        if name in active:
            continue
        d = paths.PROFILES_DIR / name
        try:
            shutil.rmtree(d, ignore_errors=True)
            dl = paths.DOWNLOADS_DIR / name
            if dl.exists():
                shutil.rmtree(dl, ignore_errors=True)
            removed.append({"profile": name, "removed_config": False, "purged_profile": not d.exists(),
                            "purged_downloads": not dl.exists(), "removed_registry": False, "orphan": True})
        except Exception as e:  # noqa: BLE001
            removed.append({"profile": name, "orphan": True, "error": f"{type(e).__name__}: {e}"})
    return {"ok": True, "dry_run": False, "removed": removed,
            "ephemeral_remaining": scan(orphan_dirs=orphan, active_names=active)["ephemeral"],
            "orphan_dirs": scan(orphan_dirs=orphan, active_names=active)["orphans"]}
