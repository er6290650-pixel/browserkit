"""v1.24 本地数据占用统计与安全清理（`bk data status` / `bk data clean`）。

只读统计 data/ 下可清理类别；清理默认 dry-run，必须显式 `--yes` 才删除，并且只删除早于
`--older-than` 天的普通文件。永久排除：隐私库/密钥、profiles 登录态、config 配置、插件安装目录。
不联网、不上传；不是安全擦除工具。
"""
from __future__ import annotations
from .log_utils import ignore as _log_ignore

import os
import time
from pathlib import Path

from . import journal, paths, result_store, telemetry

DEFAULT_WHAT = ("results", "journal", "logs", "screenshots", "downloads", "exports")
CLEANABLE = ("results", "journal", "logs", "screenshots", "downloads", "exports", "health", "telemetry",
             "dataset", "textml", "humanity")
_CATEGORY_DESC = {
    "results": "结果句柄 data/results（自动保留最近 200 条、单条上限 2MB）",
    "journal": "操作日志 data/logs/journal + data/logs/cli（自动保留 BK_JOURNAL_RETENTION_DAYS，默认 14 天）",
    "logs": "data/logs 下其它日志（如 daemon.log）",
    "screenshots": "截图 data/screenshots",
    "downloads": "下载文件 data/downloads（含各工具目录）",
    "exports": "导出文件 data/exports",
    "health": "健康度/指纹摘要 data/health（无自动上限，可选清理）",
    "telemetry": "本地遥测 data/telemetry（自动 20000 条/8MB 裁剪，默认关闭）",
    "dataset": "本地全量隐私消除数据集 data/dataset（v1.28 默认本地采集，可用 bk dataset clear --yes 清理）",
    "textml": "实验性 TextML 模型与 BM25 索引 data/textml（v1.29；可能含训练词表/原文，可用 bk textml clear --yes 清理）",
    "humanity": "实验性拟人度评分本地事件与 last_seen 状态 data/humanity（v1.31；只含动作节奏/来源标签，可用 bk humanity clear --yes 清理）",
}

DISCLAIMER_CN = (
    "本地数据统计与清理只操作 browserkit 自己的 data/ 目录，不联网、不上传；"
    "默认只预演，加 --yes 才删除早于指定天数的普通文件；不会触碰隐私库/密钥、profiles 登录态、"
    "config 配置与插件安装目录，也不保证安全擦除（SSD/快照/备份请自行处理）。"
)
DISCLAIMER_EN = (
    "Local data status/clean only operates on browserkit's own data/ directory and never uses the network "
    "or uploads anything. It only previews by default; --yes is required to delete regular files older than "
    "the given age. It never touches the privacy vault/keys, profile login state, config, or installed plugins, "
    "and it is not a secure-erase tool (handle SSD snapshots/backups separately)."
)


def _is_file(p: Path) -> bool:
    try:
        return p.is_file() and not p.is_symlink()
    except OSError:
        return False


def _walk(root: Path) -> list[Path]:
    if not root.exists() or not root.is_dir():
        return []
    out = []
    try:
        for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
            dirnames[:] = [d for d in dirnames if not (Path(dirpath) / d).is_symlink()]
            for name in filenames:
                p = Path(dirpath) / name
                if _is_file(p):
                    out.append(p)
    except OSError:
        _log_ignore(__name__, "line 64")
    return out


def _files_for(category: str) -> list[Path]:
    if category == "results":
        root = paths.RESULTS_DIR
        if not root.exists():
            return []
        return [p for p in root.iterdir() if _is_file(p) and (p.name.startswith("res-") or p.name.endswith(".tmp"))]
    if category == "journal":
        files = _walk(journal.journal_root()) + _walk(journal.cli_root())
        return [p for p in files if p.suffix.lower() == ".jsonl"]
    if category == "logs":
        root = paths.LOGS_DIR
        if not root.exists():
            return []
        skip = {journal.journal_root().resolve(), journal.cli_root().resolve()}
        out = []
        for p in _walk(root):
            try:
                if any(p.resolve().is_relative_to(s) for s in skip):
                    continue
            except (OSError, ValueError):
                _log_ignore(__name__, "line 88")
            out.append(p)
        return out
    if category == "screenshots":
        return _walk(paths.SHOTS_DIR)
    if category == "downloads":
        return _walk(paths.DOWNLOADS_DIR)
    if category == "exports":
        return _walk(paths.EXPORTS_DIR)
    if category == "health":
        return _walk(paths.DATA_DIR / "health")
    if category == "telemetry":
        return _walk(paths.DATA_DIR / "telemetry")
    if category == "dataset":
        return _walk(paths.DATA_DIR / "dataset")
    if category == "textml":
        return _walk(paths.DATA_DIR / "textml")
    if category == "humanity":
        try:
            from . import humanity
            return _walk(humanity.data_dir())
        except Exception:
            return _walk(paths.DATA_DIR / "humanity")
    return []


def _dir_for(category: str) -> Path:
    return {
        "results": paths.RESULTS_DIR,
        "journal": paths.LOGS_DIR,
        "logs": paths.LOGS_DIR,
        "screenshots": paths.SHOTS_DIR,
        "downloads": paths.DOWNLOADS_DIR,
        "exports": paths.EXPORTS_DIR,
        "health": paths.DATA_DIR / "health",
        "telemetry": paths.DATA_DIR / "telemetry",
        "dataset": paths.DATA_DIR / "dataset",
        "textml": paths.DATA_DIR / "textml",
        "humanity": paths.DATA_DIR / "humanity",
    }[category]


def _stats(files: list[Path]) -> dict:
    total = 0
    newest = 0.0
    oldest = 0.0
    for p in files:
        try:
            st = p.stat()
        except OSError:
            _log_ignore(__name__, "line 138"); continue
        total += int(st.st_size)
        ts = float(st.st_mtime)
        newest = max(newest, ts) if newest else ts
        oldest = min(oldest, ts) if oldest else ts
    return {"files": len(files), "bytes": total,
            "newest_mtime": newest or None, "oldest_mtime": oldest or None}


def _parse_what(what) -> list[str]:
    if what is None or what == "":
        return list(DEFAULT_WHAT)
    if isinstance(what, str):
        items = [x.strip().lower() for x in what.split(",") if x.strip()]
    else:
        items = [str(x).strip().lower() for x in what if str(x).strip()]
    if not items or items == ["all"]:
        return list(CLEANABLE)
    out = []
    for x in items:
        if x not in out:
            out.append(x)
    return out


def status() -> dict:
    cats = []
    total_files = 0
    total_bytes = 0
    for name in CLEANABLE:
        files = _files_for(name)
        st = _stats(files)
        total_files += st["files"]
        total_bytes += st["bytes"]
        cats.append({
            "name": name,
            "path": str(_dir_for(name)),
            "description": _CATEGORY_DESC[name],
            "cleanable": True,
            "default_clean": name in DEFAULT_WHAT,
            **st,
        })
    policies = {
        "results_max_files": result_store.MAX_FILES,
        "results_max_bytes": result_store.MAX_BYTES,
        "journal_retention_days": journal.retention_days(),
        "telemetry_max_events": telemetry.MAX_EVENTS,
        "telemetry_max_bytes": telemetry.MAX_BYTES,
        "telemetry_trim_keep": telemetry.TRIM_KEEP,
        "never_touch": ["data/privacy_vault.json", "data/privacy_vault.key", "data/profiles", "config", "data/plugins"],
    }
    return {
        "ok": True,
        "data_root": str(paths.DATA_DIR),
        "total_files": total_files,
        "total_bytes": total_bytes,
        "categories": cats,
        "policies": policies,
        "default_clean": list(DEFAULT_WHAT),
        "hint": "清理预演：bk data clean --dry-run；确认删除：bk data clean --older-than 14 --yes",
        "disclaimer": {"zh": DISCLAIMER_CN, "en": DISCLAIMER_EN},
    }


def clean(what=None, older_than_days: float = 14, dry_run: bool = True, yes: bool = False) -> dict:
    if not dry_run and not yes:
        return {"ok": False, "code": "CONFIRM_REQUIRED",
                "error": "实际删除需要显式 --yes；不加 --yes 只做 dry-run 预演",
                "hint": "先 bk data clean --dry-run 查看，再 bk data clean --older-than 14 --yes"}
    try:
        days = float(older_than_days)
    except (TypeError, ValueError):
        return {"ok": False, "code": "BAD_OLDER_THAN", "error": "older_than_days 必须是 >=0 的数字"}
    if days < 0:
        return {"ok": False, "code": "BAD_OLDER_THAN", "error": "older_than_days 必须 >=0"}
    names = _parse_what(what)
    bad = [x for x in names if x not in CLEANABLE]
    if bad:
        return {"ok": False, "code": "BAD_CATEGORY",
                "error": f"不支持清理类别: {', '.join(bad)}",
                "choices": list(CLEANABLE),
                "hint": "隐私库/密钥、profiles 登录态、config 配置永远不会被清理"}
    cutoff = time.time() - days * 86400.0
    now_dry = bool(dry_run) or not yes
    cats = []
    matched_files = matched_bytes = deleted_files = deleted_bytes = 0
    errors = []
    for name in names:
        files = []
        for p in _files_for(name):
            try:
                st = p.stat()
            except OSError:
                _log_ignore(__name__, "line 231"); continue
            if st.st_mtime <= cutoff:
                files.append((p, int(st.st_size)))
        c_match = len(files)
        c_bytes = sum(sz for _, sz in files)
        c_deleted = 0
        c_deleted_bytes = 0
        if not now_dry:
            for p, sz in files:
                try:
                    p.unlink()
                    c_deleted += 1
                    c_deleted_bytes += sz
                except OSError as e:
                    errors.append({"path": str(p), "error": f"{type(e).__name__}: {e}"[:160]})
        cats.append({
            "name": name,
            "path": str(_dir_for(name)),
            "matched_files": c_match,
            "matched_bytes": c_bytes,
            "deleted_files": c_deleted,
            "deleted_bytes": c_deleted_bytes,
        })
        matched_files += c_match
        matched_bytes += c_bytes
        deleted_files += c_deleted
        deleted_bytes += c_deleted_bytes
    return {
        "ok": not errors,
        "dry_run": now_dry,
        "what": names,
        "older_than_days": days,
        "matched_files": matched_files,
        "matched_bytes": matched_bytes,
        "deleted_files": deleted_files,
        "deleted_bytes": deleted_bytes,
        "categories": cats,
        "errors": errors[:50],
        "never_touched": ["data/privacy_vault.json", "data/privacy_vault.key", "data/profiles", "config", "data/plugins"],
        "hint": ("预演完成，未删除任何文件；加 --yes 才实际删除" if now_dry else "已按 older-than 清理过期文件"),
        "disclaimer": {"zh": DISCLAIMER_CN, "en": DISCLAIMER_EN},
    }
