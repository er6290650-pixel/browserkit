"""守护进程客户端：自动拉起守护进程 + HTTP JSON 调用。"""
from .log_utils import ignore as _log_ignore
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request

from . import __version__, paths

PORT = int(os.environ.get("BK_PORT", "8765"))
BASE = f"http://127.0.0.1:{PORT}"
TOKEN_FILENAME = "daemon.token"


def _read_token() -> str:
    """每次请求读取当前 daemon token（daemon 重启后会换新 token）。"""
    try:
        return (paths.DATA_DIR / TOKEN_FILENAME).read_text(encoding="utf-8").strip()
    except Exception:
        return ""


def _http(method, path, payload=None, timeout=240):
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else None
    headers = {"Content-Type": "application/json"}
    token = _read_token()
    if token:
        headers["X-BK-Token"] = token
    req = urllib.request.Request(BASE + path, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read().decode("utf-8")
            try:
                return json.loads(raw)
            except Exception:
                return {"ok": False, "error": f"守护进程返回了非 JSON: {raw[:300]}"}
    except urllib.error.HTTPError as e:
        detail = ""
        try:
            detail = e.read().decode("utf-8", "replace")[:500]
        except Exception:
            _log_ignore(__name__, "line 44")
        raise ConnectionError(f"browserkit 守护进程 HTTP {e.code}: {detail or e}") from e
    except (urllib.error.URLError, ConnectionError, OSError) as e:
        raise ConnectionError(f"无法连接 browserkit 守护进程 ({BASE}): {e}") from e


def health(timeout=1.5):
    try:
        return _http("GET", "/health", timeout=timeout)
    except Exception:
        return None


def _norm_root(p):
    try:
        return os.path.normcase(os.path.abspath(str(p)))
    except Exception:
        return str(p or "")


def _compatible_health(h):
    """当前客户端只接受同版本 + 同源码根目录的 daemon，避免升级后继续用旧代码。"""
    if not isinstance(h, dict) or not h.get("ok"):
        return False
    if h.get("service") != "browserkit-daemon":
        return False
    if str(h.get("version") or "") != __version__:
        return False
    root = h.get("root")
    if root and _norm_root(root) != _norm_root(paths.ROOT):
        return False
    return True


def _terminate_mismatched_daemon(h):
    """优雅停止旧 daemon；超时仍占用端口则按 /health 返回的 pid 终止其进程树。"""
    pid = h.get("pid") if isinstance(h, dict) else None
    try:
        _http("POST", "/shutdown", {}, timeout=8)
    except Exception:
        _log_ignore(__name__, "line 84")
    deadline = time.time() + 4
    while time.time() < deadline:
        time.sleep(0.25)
        cur = health(timeout=0.7)
        if not cur or not cur.get("ok"):
            return True
    if isinstance(pid, int) and pid != os.getpid():
        try:
            if os.name == "nt":
                subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"],
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10,
                               creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            else:
                os.kill(pid, 15)
        except Exception:
            _log_ignore(__name__, "line 100")
        deadline = time.time() + 4
        while time.time() < deadline:
            time.sleep(0.25)
            cur = health(timeout=0.7)
            if not cur or not cur.get("ok"):
                return True
    return not (health() or {}).get("ok")


def _spawn_daemon():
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


def ensure_daemon(start_timeout=30):
    h = health()
    if h and h.get("ok"):
        if _compatible_health(h):
            return h
        if h.get("service") == "browserkit-daemon":
            _terminate_mismatched_daemon(h)
        else:
            raise RuntimeError(
                f"端口 {PORT} 已被其他服务占用（service={h.get('service')!r}），"
                "请换端口（BK_PORT）或停止占用进程"
            )
    paths.ensure_dirs()
    _spawn_daemon()
    deadline = time.time() + start_timeout
    last = None
    while time.time() < deadline:
        time.sleep(0.4)
        h = health()
        if h and h.get("ok"):
            last = h
            if _compatible_health(h):
                return h
    if last:
        raise RuntimeError(
            f"守护进程版本/源码目录不匹配：客户端 {__version__} @ {paths.ROOT}，"
            f"实际运行 {last.get('version')} @ {last.get('root')}；可手动 bk stop 后重试"
        )
    raise RuntimeError(f"守护进程启动超时，日志见: {paths.DAEMON_LOG}")


def api_open(profile="default", url=None, engine=None, headless=None, proxy=None, fallback=None,
             allow_local_file=False, ephemeral=False):
    ensure_daemon()
    payload = {}
    if ephemeral:
        payload["ephemeral"] = True
        if profile is not None:
            payload["profile"] = profile
    else:
        payload["profile"] = profile if profile is not None else "default"
    if url:
        payload["url"] = url
    if allow_local_file:
        payload["allow_local_file"] = True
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


def api_batch(spec, profile=None, mode=None, compact=None, on_error=None,
              max_seconds=None, max_steps=None, dry_run=False, timeout=None):
    """v1.18 批量/声明式脚本工作流：一次 POST /batch 执行多个既有动作。"""
    from . import batch as _batch
    ensure_daemon()
    # 关键：未显式指定 mode 时优先采用 spec.mode，避免 script 流程被误当成 batch 校验拒绝。
    chosen_mode = mode or (spec.get("mode") if isinstance(spec, dict) else None) or "batch"
    payload = {"spec": spec, "mode": chosen_mode}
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


def api_pipeline(spec, workers=None, dry_run=False, timeout=None):
    """Geodesic 并行流水线：一次 POST /pipeline 在多个隔离 worker 上并发执行 jobs。"""
    from . import pipeline as _pipeline
    ensure_daemon()
    payload = {"spec": spec}
    if workers is not None:
        payload["workers"] = workers
    if dry_run:
        payload["dry_run"] = True
    if timeout is None:
        timeout = _pipeline.http_timeout(spec if isinstance(spec, dict) else None)
    return _http("POST", "/pipeline", payload, timeout=timeout)


def api_route(payload, timeout=None):
    """Geodesic 路线记忆【实验性】：POST /route（strategies/list/show/explain/run/distill/traces/evaluate/assign/remove/reset）。"""
    ensure_daemon()
    if timeout is None:
        from . import route as _route
        ms = payload.get("max_seconds") if isinstance(payload, dict) else None
        try:
            msf = float(ms) if ms is not None else _route.DEFAULT_MAX_SECONDS
            if msf <= 0 or msf > _route.MAX_SECONDS_LIMIT:
                msf = _route.DEFAULT_MAX_SECONDS
        except Exception:
            msf = _route.DEFAULT_MAX_SECONDS
        timeout = max(300.0, min(_route.MAX_SECONDS_LIMIT + 120.0, msf + 90.0))
    return _http("POST", "/route", payload, timeout=timeout)


def api_shutdown():
    return _http("POST", "/shutdown", {}, timeout=15)


def api_sessions():
    return _http("GET", "/sessions")
