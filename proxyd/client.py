"""proxyd 薄客户端（仅标准库）：供 CLI、browserkit、tbx 等本地工具调用。"""
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from . import paths

ROOT = Path(__file__).resolve().parent.parent
PORT = int(os.environ.get("PROXYD_PORT", "8766"))
BASE = os.environ.get("PROXYD_URL", f"http://127.0.0.1:{PORT}")


def _request(method, path, payload=None, timeout=300):
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else None
    req = urllib.request.Request(BASE + path, data=data, method=method,
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read().decode("utf-8")
            ctype = r.headers.get("content-type", "")
            if "json" in ctype:
                return json.loads(raw)
            return raw
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", errors="replace")
        try:
            obj = json.loads(raw)
        except Exception:
            obj = {"ok": False, "error": raw[:300] or f"HTTP {e.code}"}
        return obj
    except (urllib.error.URLError, ConnectionError, OSError) as e:
        raise ConnectionError(f"无法连接 proxyd ({BASE}): {e}") from e


def health(timeout=1.0):
    try:
        return _request("GET", "/health", timeout=timeout)
    except Exception:
        return None


def _python_for_server():
    candidates = [os.environ.get("PROXYD_PYTHON"), str(ROOT / ".venv" / "Scripts" / "python.exe"),
                  r"C:\Program Files\Python312\python.exe"]
    for c in candidates:
        if c and Path(c).exists():
            return c
    return sys.executable


def ensure_server(start_timeout=15):
    h = health()
    if h and h.get("ok"):
        return h
    paths.ensure_dirs()
    env = os.environ.copy()
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONWARNINGS"] = "ignore"
    env["PROXYD_PORT"] = str(PORT)
    logf = open(paths.SERVER_LOG, "ab")
    kwargs = dict(cwd=str(paths.ROOT), env=env, stdin=subprocess.DEVNULL, stdout=logf, stderr=logf, close_fds=True)
    if os.name == "nt":
        kwargs["creationflags"] = (subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
                                   | getattr(subprocess, "CREATE_NO_WINDOW", 0))
    subprocess.Popen([_python_for_server(), "-W", "ignore", "-m", "proxyd", "serve", "--port", str(PORT)], **kwargs)
    deadline = time.time() + start_timeout
    while time.time() < deadline:
        time.sleep(0.25)
        h = health()
        if h and h.get("ok"):
            return h
    raise RuntimeError(f"proxyd 启动超时，日志见: {paths.SERVER_LOG}")


def call(method, path, payload=None, timeout=300, auto_start=True):
    if auto_start:
        ensure_server()
    return _request(method, path, payload, timeout=timeout)


def list_proxies(healthy=None, label=None):
    q = {}
    if healthy is not None:
        q["healthy"] = "1" if healthy else "0"
    if label:
        q["label"] = label
    qs = ("?" + urllib.parse.urlencode(q)) if q else ""
    return call("GET", "/v1/proxies" + qs)


def select(consumer="default", profile_proxy=None, forced=None, mode=None, label=None):
    payload = {"consumer": consumer}
    if profile_proxy is not None:
        payload["profile_proxy"] = profile_proxy
    if forced is not None:
        payload["forced"] = forced
    if mode is not None:
        payload["mode"] = mode
    if label is not None:
        payload["label"] = label
    return call("POST", "/v1/select", payload)


def pick(consumer="default", label=None, forced=None, mode=None):
    """通用工具取一个代理 URL；返回完整 URL（无可用代理时返回 None）。"""
    res = select(consumer=consumer, forced=forced, mode=mode, label=label)
    entry = (res or {}).get("entry") or {}
    return entry.get("url")


def report(pid, ok=True, error=None, ms=None, consumer=None):
    return call("POST", "/v1/report", {"id": pid, "ok": ok, "error": error, "ms": ms, "consumer": consumer})


def dallas_proxies():
    return (call("GET", "/v1/dallas") or {}).get("proxies") or []


def rotate(consumer=None):
    return call("POST", "/v1/rotate", {"consumer": consumer})


def pull(source="auto", limit=10, timeout=8, dry_run=False):
    return call("POST", "/v1/pull", {"source": source, "limit": limit, "timeout": timeout,
                                     "dry_run": dry_run}, timeout=600)