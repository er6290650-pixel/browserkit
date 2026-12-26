"""本地 REST 服务（仅 127.0.0.1）。薄路由：参数解析后直接调用 pool / sources。"""
import argparse
import json
import os
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote, urlsplit

from . import __version__, paths, pool, sources, store

SERVICE = "proxyd"

# 按需刷新：平时休眠，只有短时间内确实在频繁选路且免费池空了才后台补一次
DEMAND_WINDOW = 600       # 统计窗口（秒）
DEMAND_THRESHOLD = 3      # 窗口内至少这么多次选路/失败
DEMAND_COOLDOWN = 3600    # 两次自动刷新最少间隔（秒）
FREE_HINTS = ("free", "proxmint", "monosans", "goodips", "zdaye", "89ip", "geonode")
_demand_times = []
_demand_running = False
_demand_lock = threading.Lock()


def _demand_refresh(label=None):
    """记录一次真实需求；满足阈值且免费池没有健康节点时，后台刷新一次。"""
    global _demand_running
    now = time.time()
    with _demand_lock:
        _demand_times[:] = [t for t in _demand_times if now - t < DEMAND_WINDOW]
        _demand_times.append(now)
        if len(_demand_times) < DEMAND_THRESHOLD or _demand_running:
            return
    key = str(label or "").lower()
    if key and not any(h in key for h in FREE_HINTS):
        return  # BerryZee / 达拉斯等自管渠道不触发免费源拉取
    doc = store.load_doc()
    entries = [p for p in doc["proxies"] if not p.get("disabled")]
    if key:
        entries = [p for p in entries if key in str(p.get("label", "")).lower()]
        if any(p.get("healthy") is True for p in entries):
            return
        need = True
    else:
        if any(p.get("healthy") is True and not any(h in str(p.get("label", "")).lower() for h in FREE_HINTS)
               for p in entries):
            return  # 有 BerryZee 等稳定渠道兜底，不需要拉免费源
        need = not any(p.get("healthy") is True for p in entries)
    if not need:
        return
    with _demand_lock:
        if _demand_running:
            return
        rt = store.load_runtime()
        if now - float(rt.get("last_demand_refresh") or 0) < DEMAND_COOLDOWN:
            return
        rt["last_demand_refresh"] = now
        store.save_runtime(rt)
        _demand_running = True

    def run():
        global _demand_running
        try:
            sources.pull_free("auto", limit=2, timeout=8, enable=False)
        except Exception:  # noqa: BLE001
            pass
        finally:
            with _demand_lock:
                _demand_running = False

    threading.Thread(target=run, name="proxyd-demand-refresh", daemon=True).start()


class Handler(BaseHTTPRequestHandler):
    server_version = f"{SERVICE}/{__version__}"

    def log_message(self, fmt, *args):
        pass

    def _send(self, obj, status=200, content_type="application/json; charset=utf-8"):
        if isinstance(obj, (dict, list)):
            body = json.dumps(obj, ensure_ascii=False, default=str).encode("utf-8")
        else:
            body = str(obj).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _body(self):
        n = int(self.headers.get("Content-Length") or 0)
        if n <= 0:
            return {}
        raw = self.rfile.read(n)
        try:
            return json.loads(raw.decode("utf-8"))
        except Exception as e:  # noqa: BLE001
            raise ValueError(f"请求体不是合法 JSON: {e}")

    def _dispatch(self, method):
        u = urlsplit(self.path)
        path = u.path.rstrip("/") or "/"
        q = {k: v[-1] for k, v in parse_qs(u.query).items()}
        try:
            if method == "GET" and path == "/health":
                doc = store.load_doc()
                return self._send({"ok": True, "service": SERVICE, "version": __version__,
                                   "pid": os.getpid(), "port": self.server.server_address[1],
                                   "rotation": doc.get("rotation"), "stats": pool._stats(doc)})
            if method == "GET" and path == "/v1/proxies":
                healthy = None
                if q.get("healthy") in ("1", "true", "yes"):
                    healthy = True
                elif q.get("healthy") in ("0", "false", "no"):
                    healthy = False
                return self._send(pool.list_proxies(healthy=healthy, label=q.get("label")))
            if method == "POST" and path == "/v1/proxies":
                b = self._body()
                return self._send(pool.add_proxy(b.get("url"), label=b.get("label", ""),
                                                 region=b.get("region", ""), pid=b.get("id")))
            if method == "POST" and path == "/v1/import":
                b = self._body()
                return self._send(pool.import_proxies(b.get("text", ""), label=b.get("label", ""),
                                                      region=b.get("region", ""), prefix=b.get("prefix", "p"),
                                                      source_name=b.get("source_name", "")))
            if method == "DELETE" and path.startswith("/v1/proxies/"):
                return self._send(pool.remove_proxy(unquote(path.rsplit("/", 1)[-1])))
            if method == "POST" and path.startswith("/v1/proxies/"):
                parts = path.split("/")
                if len(parts) == 5 and parts[4] in ("enable", "disable"):
                    return self._send(pool.set_disabled(unquote(parts[3]), disabled=parts[4] == "disable"))
            if method == "POST" and path == "/v1/test":
                b = self._body()
                return self._send(pool.test_all(pid=b.get("id"), concurrency=b.get("concurrency", 8),
                                                timeout=b.get("timeout", 12),
                                                only_unhealthy=bool(b.get("only_unhealthy", False))))
            if method == "POST" and path == "/v1/mode":
                return self._send(pool.set_mode(self._body().get("mode")))
            if method == "POST" and path == "/v1/select":
                b = self._body()
                entry, mode = pool.select(consumer=b.get("consumer", "default"),
                                          profile_proxy=b.get("profile_proxy"), forced=b.get("forced"),
                                          mode_override=b.get("mode"), label=b.get("label"))
                if not b.get("forced") and not b.get("profile_proxy"):
                    _demand_refresh(b.get("label"))
                return self._send({"ok": True, "entry": entry, "mode": mode})
            if method == "POST" and path == "/v1/rotate":
                b = self._body()
                res = pool.rotate(consumer=b.get("consumer"))
                _demand_refresh()
                return self._send(res)
            if method == "POST" and path == "/v1/report":
                b = self._body()
                res = pool.report(b.get("id"), ok=bool(b.get("ok", True)),
                                  error=b.get("error"), ms=b.get("ms"),
                                  consumer=b.get("consumer"))
                if not b.get("ok", True):
                    _demand_refresh((res.get("proxy") or {}).get("label"))
                return self._send(res)
            if method == "POST" and path == "/v1/pull":
                b = self._body()
                return self._send(sources.pull_free(b.get("source", "auto"), limit=b.get("limit", 10),
                                                    timeout=b.get("timeout", 8),
                                                    save=not bool(b.get("dry_run", False))))
            if method == "GET" and path == "/v1/dallas":
                return self._send({"ok": True, "proxies": sources.dallas_proxies()})
            if method == "GET" and path == "/v1/sources":
                return self._send({"ok": True, "sources": list(sources.SOURCES), "auto_order": sources.AUTO_ORDER})
            if method == "GET" and path == "/v1/export":
                healthy = q.get("healthy") in ("1", "true", "yes")
                data = pool.export_urls(healthy=healthy, label=q.get("label"))
                if q.get("format", "json") == "txt":
                    return self._send("\n".join(p["url"] for p in data["proxies"]) + ("\n" if data["proxies"] else ""),
                                      content_type="text/plain; charset=utf-8")
                return self._send(data)
            return self._send({"ok": False, "error": f"not found: {method} {path}"}, 404)
        except KeyError as e:
            return self._send({"ok": False, "error": str(e.args[0] if e.args else e)}, 404)
        except ValueError as e:
            return self._send({"ok": False, "error": str(e)}, 400)
        except Exception as e:  # noqa: BLE001
            return self._send({"ok": False, "error": f"{type(e).__name__}: {e}"}, 500)

    def do_GET(self):
        self._dispatch("GET")

    def do_POST(self):
        self._dispatch("POST")

    def do_DELETE(self):
        self._dispatch("DELETE")


class Server(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True


def run(port=None, host="127.0.0.1"):
    port = int(port or paths.PORT)
    httpd = Server((host, port), Handler)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()


def main(argv=None):
    ap = argparse.ArgumentParser(prog="proxyd server")
    ap.add_argument("--port", type=int, default=paths.PORT)
    args = ap.parse_args(argv)
    run(port=args.port)


if __name__ == "__main__":
    main()