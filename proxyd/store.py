"""JSON 持久化：代理池 + 运行时绑定。写入统一走原子替换。"""
import copy
import json
import os
import tempfile
import threading
from pathlib import Path

from . import paths

LOCK = threading.RLock()
DEFAULT_DOC = {"rotation": "sticky", "proxies": []}
DEFAULT_RUNTIME = {"proxy_bindings": {}, "rr_index": 0}


def atomic_write(path: Path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), suffix=".tmp")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)


def _load_json(path: Path, default):
    if not path.exists():
        return copy.deepcopy(default)
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return copy.deepcopy(default)


def _migrate_legacy():
    """proxyd 文件不存在时，把 browserkit 旧池和绑定搬过来一次。"""
    paths.ensure_dirs()
    if not paths.PROXY_FILE.exists() and paths.LEGACY_PROXY_FILE.exists():
        atomic_write(paths.PROXY_FILE, _load_json(paths.LEGACY_PROXY_FILE, DEFAULT_DOC))
    if not paths.RUNTIME_FILE.exists() and paths.LEGACY_RUNTIME_FILE.exists():
        atomic_write(paths.RUNTIME_FILE, _load_json(paths.LEGACY_RUNTIME_FILE, DEFAULT_RUNTIME))


def load_doc():
    with LOCK:
        _migrate_legacy()
        doc = _load_json(paths.PROXY_FILE, DEFAULT_DOC)
        doc.setdefault("rotation", "sticky")
        doc.setdefault("proxies", [])
        return doc


def save_doc(doc):
    with LOCK:
        paths.ensure_dirs()
        atomic_write(paths.PROXY_FILE, doc)


def load_runtime():
    with LOCK:
        _migrate_legacy()
        rt = _load_json(paths.RUNTIME_FILE, DEFAULT_RUNTIME)
        rt.setdefault("proxy_bindings", {})
        rt.setdefault("rr_index", 0)
        return rt


def save_runtime(rt):
    with LOCK:
        paths.ensure_dirs()
        atomic_write(paths.RUNTIME_FILE, rt)