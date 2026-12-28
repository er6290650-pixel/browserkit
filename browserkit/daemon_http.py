"""HTTP POST dispatch and exception-response helpers for daemon.py."""
from __future__ import annotations
from .log_utils import ignore as _log_ignore

import os
import sys
import threading
import traceback

_SHUTDOWN = object()


def _dispatch_post(handler, path: str, payload: dict, module=None):
    """按路径分发 POST 请求；未知路径返回 None，/shutdown 发送响应后返回 _SHUTDOWN。"""
    d = module
    if d is None:
        from browserkit import daemon as d
    routes = (
        ("/open", lambda: handler._run(d.handle_open(payload))),
        ("/close", lambda: handler._run(d.handle_close(payload))),
        ("/action", lambda: handler._run(d.handle_action(payload))),
        ("/batch", lambda: handler._run(d.handle_batch(payload), timeout=d._batch_http_timeout(payload))),
        ("/pipeline", lambda: handler._run(d.handle_pipeline(payload), timeout=d._pipeline_http_timeout(payload))),
        ("/route", lambda: handler._run(d.handle_route(payload), timeout=d._route_http_timeout(payload))),
        ("/v1/observe", lambda: handler._run(d.handle_v1("observe", payload))),
        ("/v1/candidates", lambda: handler._run(d.handle_v1("candidates", payload))),
        ("/v1/act", lambda: handler._run(d.handle_v1("act", payload))),
        ("/v1/state", lambda: handler._run(d.handle_v1("state", payload))),
    )
    for prefix, fn in routes:
        if path.startswith(prefix):
            return fn()
    if not path.startswith("/shutdown"):
        return None
    try:
        d.journal.record_event("daemon", "shutdown", ok=True, pid=os.getpid())
    except Exception as e:
        d._warn_swallow("record shutdown journal", e)
    handler._send(200, {"ok": True, "stopping": True})
    threading.Thread(target=lambda: d.LOOP.call_soon_threadsafe(d.STOP_EVENT.set), daemon=True).start()
    return _SHUTDOWN


def _handle_post_exception(handler, path: str, exc: Exception, module=None) -> None:
    d = module
    if d is None:
        from browserkit import daemon as d
    route_path = path.split("?", 1)[0]
    out = d.exception_guidance(exc, context=route_path)
    trace = traceback.format_exc(limit=4)
    try:
        print(f"[error] {route_path}: {trace}", file=sys.stderr, flush=True)
    except Exception:
        _log_ignore(__name__, "line 53")
    debug = os.environ.get("BK_DEBUG") == "1"
    if debug:
        out["trace"] = trace
    try:
        d.journal.record_event("error", action=route_path, ok=False,
                               code=out.get("code"), error=str(out.get("error") or exc)[:1000],
                               trace=trace[:2000] if debug else "")
    except Exception as je:
        d._warn_swallow("record daemon error journal", je)
    handler._send(200, out)
