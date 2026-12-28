"""CLI plugin ecosystem dispatch."""
import json, sys
from pathlib import Path
from .. import plugins


def _cmd_plugin(args):
    """v1.13 插件生态 CLI 分发。"""
    scmd = getattr(args, "plugin_cmd", None) or "status"
    if scmd == "status":
        return plugins.status()
    if scmd == "list":
        return plugins.list_plugins(include_all=bool(args.all), enabled_only=bool(args.enabled), category=args.category)
    if scmd == "search":
        return plugins.search(args.query, category=args.category, tag=args.tag, limit=args.limit,
                              include_ecosystem=not args.no_ecosystem)
    if scmd == "index":
        return plugins.marketplace_index(category=args.category, out_path=args.out)
    if scmd == "info":
        return plugins.info(args.id)
    if scmd == "install":
        return plugins.install(args.source, pid=args.pid, yes=args.yes, enable=args.enable, force=args.force)
    if scmd == "remove":
        return plugins.remove_plugin(args.id, yes=args.yes)
    if scmd == "enable":
        return plugins.enable_plugin(args.id)
    if scmd == "disable":
        return plugins.disable_plugin(args.id)
    if scmd == "run":
        argv = list(args.args or [])
        if argv and argv[0] == "--":
            argv = argv[1:]
        stdin = args.stdin
        if isinstance(stdin, str) and stdin.startswith("@"):
            try:
                stdin = Path(stdin[1:]).read_text(encoding="utf-8")
            except Exception as e:  # noqa: BLE001
                return {"ok": False, "code": "PLUGIN_BAD_STDIN", "error": f"读取 stdin 文件失败: {e}"}
        return plugins.run_plugin(args.id, args=argv, stdin=stdin, timeout=args.timeout, profile=args.profile)
    if scmd == "new":
        return plugins.scaffold(args.id, kind=args.kind, category=args.category, out=args.out,
                                description=args.description, force=args.force)
    if scmd == "validate":
        return plugins.validate(args.path)
    if scmd == "doctor":
        return plugins.doctor()
    if scmd == "hooks":
        if args.state == "on":
            return plugins.set_hooks(True)
        if args.state == "off":
            return plugins.set_hooks(False)
        cfg = plugins.load_config()
        return {"ok": True, "hooks_auto": bool(cfg.get("hooks_auto")),
                "hook_plugins": [{"id": r["id"], "hooks": r.get("hooks")} for r in plugins.installed_plugins(True, False)
                                 if r.get("hooks") and r.get("hooks_enabled", True)],
                "events": list(plugins.HOOK_EVENTS),
                "hint": "默认关闭；bk plugin hooks on 开启后，daemon 每次动作后会调用 after_action hook 插件（失败不影响动作）。"}
    if scmd == "hook":
        try:
            payload = json.loads(args.payload or "{}")
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "code": "PLUGIN_BAD_PAYLOAD", "error": f"payload 不是合法 JSON: {e}"}
        return plugins.dispatch(args.event, payload=payload, timeout=args.timeout, force=True)
    if scmd in ("extension", "ext"):
        ecmd = getattr(args, "ext_cmd", None) or "list"
        if ecmd == "list":
            return plugins.extension_list(include_browser=bool(getattr(args, "browser", False)), limit=getattr(args, "limit", 150))
        if ecmd == "discover":
            return plugins.discover_local_extensions(include_browser=not bool(getattr(args, "no_browser", False)), limit=getattr(args, "limit", 150))
        if ecmd == "inspect":
            return plugins.extension_inspect(args.source)
        if ecmd == "install":
            return plugins.extension_install(args.source, pid=args.pid, enable=bool(args.enable), force=bool(args.force), yes=bool(args.yes))
        if ecmd == "attach":
            return plugins.extension_attach(args.id, profile=args.profile, detach=False)
        if ecmd == "detach":
            return plugins.extension_attach(args.id, profile=args.profile, detach=True)
        return {"ok": False, "code": "PLUGIN_UNKNOWN_CMD", "error": f"未知 extension 子命令: {ecmd}"}
    if scmd in ("userscript", "us"):
        ucmd = getattr(args, "us_cmd", None) or "list"
        if ucmd == "list":
            return plugins.userscript_list(include_ecosystem=not bool(getattr(args, "no_ecosystem", False)))
        if ucmd == "discover":
            found = plugins.discover_ecosystem_userscripts(limit=getattr(args, "limit", 80))
            return {"ok": True, "count": len(found), "userscripts": found,
                    "hint": "用 bk plugin userscript inspect <path> 查看元数据，bk plugin userscript install <path> 安装。"}
        if ucmd == "inspect":
            return plugins.inspect_userscript(args.path)
        if ucmd == "install":
            return plugins.userscript_install(args.source, pid=args.pid, enable=bool(args.enable), force=bool(args.force), yes=bool(args.yes))
        if ucmd == "attach":
            return plugins.userscript_attach(args.id, profile=args.profile, detach=False)
        if ucmd == "detach":
            return plugins.userscript_attach(args.id, profile=args.profile, detach=True)
        return {"ok": False, "code": "PLUGIN_UNKNOWN_CMD", "error": f"未知 userscript 子命令: {ucmd}"}
    if scmd == "ecosystem":
        return plugins.ecosystem_overview()
    if scmd == "registry":
        rcmd = args.reg_cmd or "list"
        if rcmd == "add":
            res = plugins.registry_add(args.url)
            if res.get("ok") and getattr(args, "update", False):
                res["update"] = plugins.registry_update()
            return res
        if rcmd == "remove":
            return plugins.registry_remove(args.url)
        if rcmd == "update":
            return plugins.registry_update()
        return plugins.registry_list(update=bool(getattr(args, "update", False)))
    return {"ok": False, "code": "PLUGIN_UNKNOWN_CMD", "error": f"未知 plugin 子命令: {scmd}"}
