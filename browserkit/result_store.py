"""v1.23 本机结果句柄存储：把大段页面文本/结果落到 data/results，供分页与压缩后恢复。

只读写本机文件，不联网、不上传；文件内容可能包含页面数据，沿用 browserkit 本地数据目录权限。
"""
from __future__ import annotations
from .log_utils import ignore as _log_ignore

import json
import os
import re
import secrets
import tempfile
import time
from pathlib import Path

from . import paths

_ID_RE = re.compile(r"^res-[a-z0-9][a-z0-9-]{5,39}$")
MAX_FILES = 200
MAX_BYTES = 2 * 1024 * 1024  # 单条结果最多 2 MB，避免无界写盘


def results_dir() -> Path:
    paths.ensure_dirs()
    d = paths.RESULTS_DIR
    d.mkdir(parents=True, exist_ok=True)
    return d


def _norm_id(result_id) -> str | None:
    rid = str(result_id or "").strip().lower()
    return rid if _ID_RE.match(rid) else None


def _path_for(rid: str) -> Path:
    return results_dir() / f"{rid}.json"


def _prune(keep: str, limit: int = MAX_FILES):
    try:
        files = sorted(results_dir().glob("res-*.json"), key=lambda p: p.stat().st_mtime, reverse=True)
        for p in files[limit:]:
            if p.stem != keep:
                try:
                    p.unlink()
                except OSError:
                    _log_ignore(__name__, "line 46")
    except Exception:
        _log_ignore(__name__, "line 48")


def save_text(session=None, action: str = "text", text: str = "", meta: dict | None = None) -> dict:
    """保存完整文本，返回 {ok, id, path, chars, bytes}；失败不抛异常。"""
    try:
        body = str(text or "")
        raw = body.encode("utf-8", "replace")
        if len(raw) > MAX_BYTES:
            body = raw[:MAX_BYTES].decode("utf-8", "ignore")
            raw = body.encode("utf-8", "replace")
        rid = f"res-{int(time.time() * 1000):x}-{secrets.token_hex(3)}"
        doc = {
            "id": rid,
            "created_at": time.time(),
            "profile": str(getattr(session, "profile", "") or "")[:80],
            "action": str(action or "text")[:40],
            "meta": meta if isinstance(meta, dict) else {},
            "text": body,
            "chars": len(body),
            "bytes": len(raw),
        }
        d = results_dir()
        fd, tmp = tempfile.mkstemp(dir=str(d), suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(doc, f, ensure_ascii=False)
            os.replace(tmp, d / f"{rid}.json")
        finally:
            try:
                if os.path.exists(tmp):
                    os.unlink(tmp)
            except OSError:
                _log_ignore(__name__, "line 81")
        _prune(rid)
        return {"ok": True, "id": rid, "path": str(d / f"{rid}.json"), "chars": len(body), "bytes": len(raw)}
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": f"{type(e).__name__}: {e}"[:160]}


def load(result_id) -> dict:
    rid = _norm_id(result_id)
    if not rid:
        return {"ok": False, "code": "RESULT_BAD_ID", "error": "result_id 格式非法（应为 res-...）"}
    p = _path_for(rid)
    if not p.exists():
        return {"ok": False, "code": "RESULT_NOT_FOUND", "error": f"找不到结果句柄: {rid}"}
    try:
        with open(p, "r", encoding="utf-8") as f:
            doc = json.load(f)
        if not isinstance(doc, dict):
            raise ValueError("bad result document")
        return {"ok": True, "doc": doc, "path": str(p)}
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "code": "RESULT_READ_FAILED", "error": f"{type(e).__name__}: {e}"[:160]}


def list_results(limit: int = 50) -> dict:
    """列出本机结果句柄（只读元数据，不含正文）。"""
    try:
        lim = max(1, min(200, int(limit or 50)))
    except Exception:
        lim = 50
    items = []
    try:
        files = sorted(results_dir().glob("res-*.json"), key=lambda p: p.stat().st_mtime, reverse=True)
        for p in files[:lim]:
            try:
                with open(p, "r", encoding="utf-8") as f:
                    doc = json.load(f)
                items.append({"result_id": doc.get("id") or p.stem, "action": doc.get("action"),
                              "profile": doc.get("profile"), "chars": int(doc.get("chars") or 0),
                              "created_at": doc.get("created_at"), "path": str(p)})
            except Exception:
                _log_ignore(__name__, "line 122"); continue
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "code": "RESULT_LIST_FAILED", "error": f"{type(e).__name__}: {e}"[:160]}
    return {"ok": True, "count": len(items), "results": items, "dir": str(results_dir())}


def get(result_id, offset: int = 0, max_chars: int = 8000) -> dict:
    """按字符分页读取已保存文本；返回 next_offset 便于继续读取。"""
    r = load(result_id)
    if not r.get("ok"):
        return r
    doc = r["doc"]
    text = str(doc.get("text") or "")
    try:
        off = max(0, int(offset or 0))
    except Exception:
        off = 0
    try:
        mc = max(1, min(50000, int(max_chars or 8000)))
    except Exception:
        mc = 8000
    total = len(text)
    off = min(off, total)
    part = text[off:off + mc]
    end = off + len(part)
    out = {
        "ok": True,
        "result_id": doc.get("id"),
        "action": doc.get("action"),
        "profile": doc.get("profile"),
        "meta": doc.get("meta") or {},
        "offset": off,
        "max_chars": mc,
        "total_chars": total,
        "text": part,
        "truncated": end < total,
        "path": r.get("path"),
    }
    if end < total:
        out["next_offset"] = end
    return out

def stats() -> dict:
    """只读统计本机结果目录（条数/总字节），供 /health 资源指标使用；不读取正文。"""
    count = 0
    total = 0
    try:
        d = results_dir()
        for p in d.glob("res-*.json"):
            try:
                total += p.stat().st_size
                count += 1
            except OSError:
                _log_ignore(__name__, "line 175"); continue
    except Exception:  # noqa: BLE001
        _log_ignore(__name__, "line 177")
    return {"count": count, "bytes": total, "max_files": MAX_FILES, "max_result_bytes": MAX_BYTES}
