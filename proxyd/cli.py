"""proxyd CLI：所有管理动作走本地服务，输出 JSON（export --format txt 除外）。"""
import argparse
import json
import sys
from pathlib import Path

from . import __version__, client, paths, pool, sources, store


def out(obj, code=0):
    print(json.dumps(obj, ensure_ascii=False, indent=2, default=str))
    if code:
        sys.exit(code)


def _read_import_file(name):
    if name == "-":
        return sys.stdin.read(), "stdin"
    p = Path(name)
    return p.read_text(encoding="utf-8-sig", errors="replace"), p.stem


def build_parser():
    ap = argparse.ArgumentParser(prog="proxyd", description="本地代理池服务：JSON 存储 + REST（127.0.0.1:8766）+ CLI")
    ap.add_argument("--version", action="version", version=f"proxyd {__version__}")
    sub = ap.add_subparsers(dest="cmd", required=True)

    sub.add_parser("serve", help="前台运行服务（通常由客户端自动拉起）").add_argument("--port", type=int, default=paths.PORT)
    sub.add_parser("doctor", help="自检：依赖、数据文件、服务是否在跑")
    sub.add_parser("status", help="查看服务健康状态（自动拉起）")
    sub.add_parser("stats", help="代理池统计")

    p = sub.add_parser("list", help="列出代理（默认脱敏）")
    p.add_argument("--healthy", action="store_true")
    p.add_argument("--unhealthy", action="store_true")
    p.add_argument("--label")

    p = sub.add_parser("add")
    p.add_argument("url")
    p.add_argument("--id")
    p.add_argument("--label", default="")
    p.add_argument("--region", default="")

    p = sub.add_parser("import", help="批量导入代理文本：文件路径，- 表示 stdin")
    p.add_argument("file")
    p.add_argument("--label", default="")
    p.add_argument("--region", default="")
    p.add_argument("--prefix", default="p")

    for name in ("remove", "enable", "disable"):
        sub.add_parser(name).add_argument("id")

    p = sub.add_parser("test", help="并发验活（出口 IP/国家/时区/延迟）")
    p.add_argument("id", nargs="?")
    p.add_argument("--concurrency", type=int, default=8)
    p.add_argument("--timeout", type=int, default=12)
    p.add_argument("--only-unhealthy", action="store_true")

    p = sub.add_parser("mode")
    p.add_argument("mode", choices=list(pool.MODES))

    p = sub.add_parser("select", help="选路（browserkit 兼容语义）")
    p.add_argument("--consumer", default="default")
    p.add_argument("--profile-proxy")
    p.add_argument("--forced")
    p.add_argument("--mode", choices=list(pool.MODES))
    p.add_argument("--label")

    p = sub.add_parser("pick", help="通用工具取一个代理 URL")
    p.add_argument("--consumer", default="default")
    p.add_argument("--label")
    p.add_argument("--forced")
    p.add_argument("--mode", choices=list(pool.MODES))

    p = sub.add_parser("rotate")
    p.add_argument("consumer", nargs="?")

    p = sub.add_parser("report", help="回报代理实际使用结果（失败会标不健康并解绑）")
    p.add_argument("id")
    g = p.add_mutually_exclusive_group()
    g.add_argument("--ok", dest="ok", action="store_true", default=True)
    g.add_argument("--fail", dest="ok", action="store_false")
    p.add_argument("--error")
    p.add_argument("--ms", type=int)
    p.add_argument("--consumer")

    p = sub.add_parser("pull", help="从免登录免费源抓取、验活并入池（低频使用）")
    p.add_argument("--source", choices=["auto"] + list(sources.SOURCES), default="auto")
    p.add_argument("--limit", type=int, default=10)
    p.add_argument("--timeout", type=int, default=8)
    p.add_argument("--dry-run", action="store_true")

    sub.add_parser("dallas", help="查看达拉斯回退入口（脱敏）")

    p = sub.add_parser("export", help="导出代理列表（给 mubeng/gost 等外部工具）")
    p.add_argument("--healthy", action="store_true")
    p.add_argument("--label")
    p.add_argument("--format", choices=["json", "txt"], default="json")

    return ap


def main(argv=None):
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    ap = build_parser()
    args = ap.parse_args(argv)
    cmd = args.cmd
    try:
        if cmd == "serve":
            paths.PORT = args.port
            from . import server
            server.run(port=args.port)
            return 0
        if cmd == "doctor":
            try:
                store._migrate_legacy()
            except Exception:
                pass
            checks = {"requests": False, "config_file": paths.PROXY_FILE.exists(), "runtime_file": paths.RUNTIME_FILE.exists()}
            try:
                import requests  # noqa: F401
                checks["requests"] = True
            except Exception:
                pass
            h = client.health()
            try:
                stats = pool.list_proxies()["stats"]
            except Exception as e:  # noqa: BLE001
                stats = f"ERROR: {e}"
            return out({"ok": bool(checks["requests"] and checks["config_file"]), "version": __version__,
                        "root": str(paths.ROOT), "port": paths.PORT, "server_running": bool(h and h.get("ok")),
                        "checks": checks, "stats": stats})
        if cmd == "status":
            return out(client.call("GET", "/health"))
        if cmd == "stats":
            res = client.list_proxies()
            return out({"ok": True, "rotation": res.get("rotation"), "stats": res.get("stats")})
        if cmd == "list":
            healthy = True if args.healthy else (False if args.unhealthy else None)
            return out(client.list_proxies(healthy=healthy, label=args.label))
        if cmd == "add":
            return out(client.call("POST", "/v1/proxies", {"url": args.url, "label": args.label,
                                                           "region": args.region, "id": args.id}))
        if cmd == "import":
            text, src = _read_import_file(args.file)
            return out(client.call("POST", "/v1/import", {"text": text, "label": args.label, "region": args.region,
                                                          "prefix": args.prefix, "source_name": src}))
        if cmd == "remove":
            return out(client.call("DELETE", f"/v1/proxies/{args.id}"))
        if cmd in ("enable", "disable"):
            return out(client.call("POST", f"/v1/proxies/{args.id}/{cmd}", {}))
        if cmd == "test":
            return out(client.call("POST", "/v1/test", {"id": args.id, "concurrency": args.concurrency,
                                                        "timeout": args.timeout,
                                                        "only_unhealthy": args.only_unhealthy}, timeout=600))
        if cmd == "mode":
            return out(client.call("POST", "/v1/mode", {"mode": args.mode}))
        if cmd == "select":
            return out(client.call("POST", "/v1/select", {"consumer": args.consumer, "profile_proxy": args.profile_proxy,
                                                          "forced": args.forced, "mode": args.mode, "label": args.label}))
        if cmd == "pick":
            res = client.select(consumer=args.consumer, forced=args.forced, mode=args.mode, label=args.label)
            entry = res.get("entry")
            return out({"ok": True, "mode": res.get("mode"), "url": entry.get("url") if entry else None,
                        "proxy": entry, "direct": entry is None})
        if cmd == "rotate":
            return out(client.rotate(args.consumer))
        if cmd == "report":
            return out(client.report(args.id, ok=args.ok, error=args.error, ms=args.ms, consumer=args.consumer))
        if cmd == "pull":
            return out(client.pull(args.source, args.limit, args.timeout, args.dry_run))
        if cmd == "dallas":
            return out({"ok": True, "proxies": [pool.mask_url(u) for u in client.dallas_proxies()]})
        if cmd == "export":
            q = []
            if args.healthy:
                q.append("healthy=1")
            if args.label:
                q.append("label=" + args.label)
            q.append("format=" + args.format)
            res = client.call("GET", "/v1/export?" + "&".join(q))
            if args.format == "txt":
                print(res if isinstance(res, str) else "\n".join(p["url"] for p in res.get("proxies", [])))
                return 0
            return out(res)
        return out({"ok": False, "error": f"未知命令: {cmd}"}, 1)
    except SystemExit:
        raise
    except Exception as e:  # noqa: BLE001
        return out({"ok": False, "error": f"{type(e).__name__}: {e}"}, 1)


if __name__ == "__main__":
    sys.exit(main())