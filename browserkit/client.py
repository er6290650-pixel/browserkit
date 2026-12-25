"""守护进程客户端：自动拉起守护进程 + HTTP JSON 调用。"""
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request

from . import paths

PORT = int(os.environ.get("BK_PORT", "8765"))
BASE = f"http://127.0.0.1:{PORT}"


def _http(method, path, payload=None, timeout=240):
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else None
    req = urllib.request.Request(BASE + path, data=data, method=method,
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read().decode("utf-8")
            try:
                return json.loads(raw)
            except Exception:
                return {"ok": False, "error": f"守护进程返回了非 JSON: {raw[:300]}"}
    except urllib.error.HTTPError as e:
        raise ConnectionError(f"browserkit 守护进程 HTTP {e.code}: {e}") from e
    except (urllib.error.URLError, ConnectionError, OSError) as e:
        raise ConnectionError(f"无法连接 browserkit 守护进程 ({BASE}): {e}") from e


def health(timeout=1.5):
    try:
        return _http("GET", "/health", timeout=timeout)
    except Exception:
        return None


def ensure_daemon(start_timeout=30):
    h = health()
    if h and h.get("ok"):
        return h
    paths.ensure_dirs()
    env = os.environ.copy()
    env["BK_PORT"] = str(PORT)
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONWARNINGS"] = "ignore"
    logf = open(paths.DAEMON_LOG, "ab")
    kwargs = dict(cwd=str(paths.ROOT), env=env, stdin=subprocess.DEVNULL, stdout=logf, stderr=logf, close_fds=True)
    if os.name == "nt":
        kwargs["creationflags"] = (subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
                                   | getattr(subprocess, "CREATE_NO_WINDOW", 0))
    subprocess.Popen([sys.executable, "-W", "ignore", "-m", "browserkit.daemon", "--port", str(PORT)], **kwargs)
    deadline = time.time() + start_timeout
    while time.time() < deadline:
        time.sleep(0.4)
        h = health()
        if h and h.get("ok"):
            return h
    raise RuntimeError(f"守护进程启动超时，日志见: {paths.DAEMON_LOG}")


def api_open(profile="default", url=None, engine=None, headless=None, proxy=None, fallback=None):
    ensure_daemon()
    payload = {"profile": profile}
    if url:
        payload["url"] = url
    if engine:
        payload["engine"] = engine
    if headless is not None:
        payload["headless"] = headless
    if proxy is not None:
        payload["proxy"] = proxy
    if fallback is not None:
        payload["fallback"] = fallback
    return _http("POST", "/open", payload)


def api_close(profile="default", force=False):
    ensure_daemon()
    payload = {"profile": profile}
    if force:
        payload["force"] = True
    return _http("POST", "/close", payload)


def api_action(profile="default", action="snapshot", **params):
    ensure_daemon()
    payload = {"profile": profile, "action": action}
    payload.update({k: v for k, v in params.items() if v is not None})
    return _http("POST", "/action", payload)


def api_batch(spec, profile=None, mode="batch", compact=None, on_error=None,
              max_seconds=None, max_steps=None, dry_run=False, timeout=None):
    """v1.18 批量/声明式脚本工作流：一次 POST /batch 执行多个既有动作。"""
    from . import batch as _batch
    ensure_daemon()
    payload = {"spec": spec, "mode": mode or "batch"}
    if profile is not None:
        payload["profile"] = profile
    if compact is not None:
        payload["compact"] = bool(compact)
    if on_error is not None:
        payload["on_error"] = on_error
    if max_seconds is not None:
        payload["max_seconds"] = max_seconds
    if max_steps is not None:
        payload["max_steps"] = max_steps
    if dry_run:
        payload["dry_run"] = True
    if timeout is None:
        timeout = _batch.http_timeout(spec if isinstance(spec, dict) else None, max_seconds=max_seconds)
    return _http("POST", "/batch", payload, timeout=timeout)


def api_shutdown():
    return _http("POST", "/shutdown", {}, timeout=15)


def api_sessions():
    return _http("GET", "/sessions")