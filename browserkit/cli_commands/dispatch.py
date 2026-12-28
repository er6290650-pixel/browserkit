"""CLI command dispatch for the main parser (keeps cli.main focused on I/O and errors)."""
import json, os, sys, time
from pathlib import Path
from .. import (client, config, data_clean, dataset, downloader, ephemeral, modes, preferences, privacy,
                privacy_vault, prompt_guard, proxy_pool, proxy_sources, result_store, session, spec, telemetry)
from ..agent.contract import enrich_failure
from .diag import _cmd_confirm, _cmd_dataset, _cmd_engine, _cmd_logs, _cmd_telemetry
from .ml import _cmd_humanity, _cmd_textml
from .plugin import _cmd_plugin
from .route import _cmd_route
from .workflows import _cmd_batch, _cmd_crawl, _cmd_pipeline, _cmd_script


def _csv(value):
    """逗号分隔字符串 -> 去重列表（None 返回 None，空串返回 []）。"""
    if value is None:
        return None
    raw = value if isinstance(value, (list, tuple)) else str(value).split(",")
    return list(dict.fromkeys(x for x in (str(v).strip() for v in raw) if x))


def _guarded(handler, args, out, err_code, hint=None, *, experimental=False, require_ok=False):
    """Run a CLI handler with the standard JSON error envelope."""
    try:
        res = handler(args)
        ok = bool(res.get("ok")) if require_ok else res.get("ok") is not False
        return out(res, 0 if ok else 1)
    except Exception as e:  # noqa: BLE001
        payload = {"ok": False, "code": err_code, "error": f"{type(e).__name__}: {e}"}
        if experimental:
            payload["experimental"] = True
        if hint:
            payload["hint"] = hint
        return out(payload, 1)


def dispatch_command(cmd, args, parser, p, out, doctor_fn):
    if cmd in ("download", "dl"):
        mode = args.mode or "auto"
        urls = list(args.urls or [])
        if mode in ("caps", "list"):
            return out(downloader.caps())
        if mode == "doctor":
            return out(downloader.doctor())
        if mode in ("probe", "format", "magic"):
            res = downloader.probe_files(urls)
            return out(res, 0 if res.get("ok") else 1)
        if mode in ("sniff", "sniffer"):
            sn_profile = args.profile or "default"
            if args.download or args.pick is not None or args.candidate:
                res = downloader.sniff_download(
                    sn_profile, kind=args.kind, pick=args.pick or 1, candidate=args.candidate,
                    include_all=args.all,
                    limit=args.limit or 30, use_cookies=args.use_cookies, cookies=args.cookies,
                    cookie=args.cookie, no_cookies=args.no_cookies, proxy=args.proxy, out=args.out,
                    format=args.format, name=args.name, quality=args.quality,
                    headers=args.header or None, insecure=args.insecure, engine=args.engine,
                    dry_run=args.dry_run, timeout=args.timeout, backend=args.backend,
                    allow_outside=args.allow_outside)
            else:
                res = downloader.sniff(sn_profile, kind=args.kind, include_all=args.all,
                                       limit=args.limit or 30)
            res = privacy.apply_action_result(res, action="download_sniff", params={"mode": mode}, profile=sn_profile)
            return out(res, 0 if res.get("ok") else 1)
        if "://" in mode or mode.lower().startswith("magnet:"):
            urls.insert(0, mode)
            mode = "auto"
        res = downloader.run(mode, urls, profile=args.profile, cookies=args.cookies, cookie=args.cookie,
                             proxy=args.proxy, out=args.out, format=args.format, name=args.name,
                             quality=args.quality, headers=args.header or None, insecure=args.insecure,
                             engine=args.engine, dry_run=args.dry_run, timeout=args.timeout,
                             no_cookies=args.no_cookies, use_cookies=args.use_cookies, backend=args.backend,
                             allow_outside=args.allow_outside)
        res = privacy.apply_action_result(res, action="download_" + str(mode),
                                          params={"mode": mode}, profile=args.profile)
        return out(res, 0 if res.get("ok") else 1)
    if cmd == "mode":
        mcmd = getattr(args, "mode_cmd", None) or "show"
        if mcmd == "list":
            return out(modes.list_modes())
        if mcmd == "set":
            try:
                return out(modes.set_active_mode(args.mode_value))
            except Exception as e:  # noqa: BLE001
                return out({"ok": False, "error": str(e), "hint": "bk mode list 查看可选模式"}, 1)
        return out(modes.describe())
    if cmd == "trust":
        tcmd = getattr(args, "trust_cmd", None) or "show"
        try:
            if tcmd == "on":
                res = privacy.set_trust(enabled=True, hide=args.hide if args.hide is not None else [])
                if getattr(args, "reason", ""):
                    res["reason"] = str(args.reason)[:200]
                return out(res)
            if tcmd == "off":
                res = privacy.set_trust(enabled=False)
                return out(res)
            if tcmd == "set":
                return out(privacy.set_trust(enabled=None, hide=args.hide))
            desc = privacy.describe()
            if tcmd == "list":
                desc.pop("usage", None)
                desc["ok"] = True
            return out(desc)
        except Exception as e:  # noqa: BLE001
            return out({"ok": False, "error": str(e),
                        "hint": f"类别可选: {', '.join(privacy.CATEGORY_ORDER)}；例：bk trust on --hide personal,payment"})
    if cmd == "privacy":
        pcmd = getattr(args, "privacy_cmd", None) or "list"
        try:
            if pcmd == "list":
                res = privacy_vault.list_entries()
                res["trust"] = privacy.compact()
                return out(res)
            if pcmd == "status":
                res = privacy_vault.status()
                res["trust"] = privacy.compact()
                return out(res)
            if pcmd == "add":
                raw = None
                src = None
                if args.value_env:
                    raw = os.environ.get(args.value_env)
                    src = f"env:{args.value_env}"
                    if raw is None:
                        return out({"ok": False, "code": "ENV_NOT_SET",
                                    "error": f"环境变量 {args.value_env} 未设置"}, 1)
                elif args.value_file:
                    if args.value_file == "-":
                        raw = sys.stdin.read()
                    else:
                        try:
                            raw = Path(args.value_file).read_text(encoding="utf-8-sig")
                        except Exception as e:  # noqa: BLE001
                            return out({"ok": False, "code": "FILE_READ_FAILED",
                                        "error": f"读取 --value-file 失败: {e}"}, 1)
                    raw = raw.rstrip("\r\n")
                    src = args.value_file
                elif args.value_stdin:
                    raw = sys.stdin.read().rstrip("\r\n")
                    src = "stdin"
                else:
                    return out({"ok": False, "code": "MISSING_VALUE",
                                "error": "privacy add 需要 --value-env / --value-file / --value-stdin 之一",
                                "hint": "例：bk privacy add --type api_key --value-env OPENAI_KEY --fmt sk-*** --label openai"}, 1)
                res = privacy_vault.add(type_=args.type, value=raw, fmt=args.fmt, label=args.label)
                res["value_source"] = src
                res["trust"] = privacy.compact()
                res["hint"] = f"已入库；把 {res['entry']['token']} 交给 Agent 使用，原值不会进入回执/日志。"
                return out(res)
            if pcmd == "remove":
                res = privacy_vault.remove(args.ref)
                return out(res, 0 if res.get("ok") else 1)
            if pcmd == "clear":
                if not args.yes:
                    return out({"ok": False, "code": "CONFIRM_REQUIRED",
                                "error": "privacy clear 会删除全部隐私项；确认请加 --yes"}, 1)
                return out(privacy_vault.clear())
            if pcmd == "inject":
                token = privacy_vault.token_for_ref(args.ref)
                prof = getattr(args, "profile", "default") or "default"
                if args.mode == "type":
                    res = client.api_action(prof, "type", target=args.target, text=token)
                else:
                    res = client.api_action(prof, "fill", target=args.target, value=token)
                res = privacy.apply_action_result(res, action=args.mode, params={"target": args.target}, profile=prof)
                return out(res, 0 if res.get("ok") else 1)
            return out({"ok": False, "error": f"未知 privacy 子命令: {pcmd}"}, 1)
        except privacy_vault.VaultError as e:
            return out({"ok": False, "code": e.code, "error": e.message,
                        "hint": "bk privacy list 查看可用引用；bk privacy status 查看库状态。"}, 1)
        except Exception as e:  # noqa: BLE001
            return out({"ok": False, "error": f"{type(e).__name__}: {e}"}, 1)
    if cmd in ("pref", "prefs"):
        scmd = getattr(args, "pref_cmd", None) or "status"
        try:
            if scmd == "learn":
                doc = preferences.learn(half_life_days=args.half_life, window_days=args.window_days,
                                        max_entries=args.max_entries)
                doc.update({"ok": True, "local_only": True, "path": str(preferences.pref_path()),
                            "hint": "已更新本地偏好画像；查看 bk pref show，应用模式建议 bk pref apply --yes（默认 dry-run）"})
                return out(doc)
            if scmd == "show":
                return out(preferences.show(refresh=args.refresh, include_signals=not args.no_signals))
            if scmd == "apply":
                res = preferences.apply(mode=args.mode, yes=args.yes)
                return out(res, 0 if res.get("ok") else 1)
            if scmd == "export":
                res = preferences.export(args.out)
                return out(res, 0 if res.get("ok") else 1)
            if scmd == "reset":
                res = preferences.reset(yes=args.yes)
                return out(res, 0 if res.get("ok") else 1)
            return out(preferences.status())
        except Exception as e:  # noqa: BLE001
            return out({"ok": False, "error": f"{type(e).__name__}: {e}",
                        "hint": "bk pref status / bk pref learn 重试；数据仅在本机 data/preferences.json"}, 1)
    if cmd in ("plugin", "plugins", "market", "marketplace"):
        return _guarded(_cmd_plugin, args, out, "PLUGIN_CLI_ERROR",
                        "bk plugin status / doctor 排查；详见 docs/PLUGINS.md")
    if cmd in ("manage", "hub", "eco", "ecosystem", "site"):
        try:
            from ..ecosystem.cli import dispatch as _ecosystem_dispatch
            res = _ecosystem_dispatch(args)
            return out(res, 0 if res.get("ok") is not False else 1)
        except Exception as e:  # noqa: BLE001
            return out({"ok": False, "code": "ECOSYSTEM_CLI_ERROR", "error": f"{type(e).__name__}: {e}",
                        "hint": "bk manage overview / bk eco status / bk site list 排查；详见 docs/ECOSYSTEM.md"}, 1)
    if cmd in ("fingerprint", "fp"):
        # 需要已打开会话；daemon 自动拉起/返回 NOT_OPEN 提示；默认记录本地健康摘要
        if getattr(args, "fp_cmd", None) == "audit":
            res = client.api_action(p, "fingerprint_audit", online=bool(getattr(args, "online", False)),
                                    only=getattr(args, "only", None), timeout=getattr(args, "timeout", 20))
            return out(res, 0 if res.get("ok") else 1)
        res = client.api_action(p, "fingerprint", no_record=bool(getattr(args, "no_record", False)))
        return out(res, 0 if res.get("ok") else 1)
    if cmd in ("guard", "pg"):
        gcmd = getattr(args, "guard_cmd", None) or "status"
        if gcmd == "mode":
            try:
                return out(prompt_guard.set_mode(getattr(args, "value", None),
                                                 profile=getattr(args, "profile", None)))
            except Exception as e:  # noqa: BLE001
                return out({"ok": False, "error": str(e),
                            "hint": "bk guard mode off|warn|strict [-p <profile>]"}, 1)
        if gcmd == "reset":
            if not getattr(args, "yes", False):
                return out({"ok": False, "code": "CONFIRM_YES_REQUIRED",
                            "error": "清除提示词注入 taint 需显式 --yes",
                            "hint": "bk guard reset -p <profile> --yes"}, 1)
            res = client.api_action(p, "prompt_guard_reset", yes=True)
            return out(res, 0 if res.get("ok") else 1)
        if gcmd == "scan":
            mt = getattr(args, "max_text", None)
            res = client.api_action(p, "prompt_guard_scan", **({"max_text": int(mt)} if mt is not None else {}))
        else:
            res = client.api_action(p, "prompt_guard_status")
        return out(res, 0 if res.get("ok") else 1)
    if cmd in ("context", "ctx"):
        ccmd = getattr(args, "context_cmd", None) or "status"
        if ccmd == "mode":
            res = session.set_context_mode(getattr(args, "value", None))
            return out(res, 0 if res.get("ok") else 1)
        return out(session.context_mode_status())
    if cmd in ("result", "res"):
        rcmd = getattr(args, "result_cmd", None) or "list"
        if rcmd == "get":
            res = result_store.get(args.result_id, offset=args.offset, max_chars=args.max_chars)
        else:
            res = result_store.list_results(limit=args.limit)
        return out(res, 0 if res.get("ok") else 1)
    if cmd == "data":
        dcmd = getattr(args, "data_cmd", None) or "status"
        if dcmd == "clean":
            dry = bool(getattr(args, "dry_run", False) or not getattr(args, "yes", False))
            res = data_clean.clean(what=getattr(args, "what", None), older_than_days=getattr(args, "older_than", 14),
                                   dry_run=dry, yes=bool(getattr(args, "yes", False)))
            return out(res, 0 if res.get("ok") else 1)
        return out(data_clean.status())
    if cmd in ("engine", "eng"):
        return _guarded(_cmd_engine, args, out, "ENGINE_CLI_ERROR",
                        "bk engine matrix / bk engine health；详见 docs/HEALTH_SAFETY.md")
    if cmd == "confirm":
        return _guarded(_cmd_confirm, args, out, "CONFIRM_CLI_ERROR", require_ok=True)
    if cmd in ("telemetry", "tele"):
        return _guarded(_cmd_telemetry, args, out, "TELEMETRY_CLI_ERROR",
                        "bk telemetry status；详见 docs/TELEMETRY.md", require_ok=True)
    if cmd in ("dataset", "ds"):
        return _guarded(_cmd_dataset, args, out, "DATASET_CLI_ERROR",
                        "bk dataset status；详见 docs/DATASET.md", require_ok=True)
    if cmd in ("textml", "tml"):
        return _guarded(_cmd_textml, args, out, "TEXTML_CLI_ERROR",
                        "bk textml status；详见 docs/TEXTML.md", experimental=True, require_ok=True)
    if cmd in ("humanity", "hl"):
        return _guarded(_cmd_humanity, args, out, "HUMANITY_CLI_ERROR",
                        "bk humanity status / bk humanity score；详见 docs/HUMANITY.md", experimental=True)
    if cmd == "batch":
        return _guarded(_cmd_batch, args, out, "BATCH_CLI_ERROR",
                        "bk batch validate <file>；详见 docs/BATCH.md")
    if cmd == "script":
        return _guarded(_cmd_script, args, out, "SCRIPT_CLI_ERROR",
                        "bk script run flow.json --dry-run；详见 docs/BATCH.md")
    if cmd == "crawl":
        return _guarded(_cmd_crawl, args, out, "CRAWL_CLI_ERROR",
                        "bk crawl --dry-run 校验 URL 列表；先 bk open -p <profile>。")
    if cmd == "pipeline":
        return _guarded(_cmd_pipeline, args, out, "PIPELINE_CLI_ERROR",
                        "bk pipeline validate <file> 校验规格；详见 docs/ARCHITECTURE.md")
    if cmd == "route":
        return _guarded(_cmd_route, args, out, "ROUTE_CLI_ERROR",
                        "bk route list / bk route explain 查看；详见 docs/ROUTE.md")
    if cmd == "logs":
        return out(_cmd_logs(args))
    if cmd == "serve":
        from .. import daemon
        daemon.main(["--port", str(args.port)])
        return
    if cmd == "mcp":
        from ..mcp_server import serve
        serve()
        return
    if cmd == "spec":
        return out(spec.build_spec(parser, command_filter=getattr(args, "command", None)))
    if cmd == "doctor":
        if getattr(args, "clean", False):
            active = set()
            try:
                h = client.health()
                if isinstance(h, dict):
                    active = set(h.get("sessions") or [])
            except Exception:
                pass
            clean_res = ephemeral.clean(dry_run=not bool(getattr(args, "yes", False)),
                                        orphan=bool(getattr(args, "orphan", False)),
                                        active_names=active)
            clean_res["active_sessions"] = sorted(active)
            return out(clean_res)
        res = doctor_fn()
        try:
            res["ephemeral_profiles"] = ephemeral.names()
            res["ephemeral_note"] = "bk doctor --clean 可预演清理残留临时 profile；--yes 才真正删除"
        except Exception:
            pass
        return out(res)
    if cmd == "status":
        h = client.health()
        return out(h or {"ok": False, "running": False, "hint": "守护进程未运行；执行任意动作命令会自动拉起"})
    if cmd == "stop":
        try:
            return out(client.api_shutdown())
        except Exception as e:  # noqa: BLE001
            return out({"ok": False, "error": str(e)})
    if cmd == "sessions":
        client.ensure_daemon()
        return out(client.api_sessions())

    # --- 会话 ---
    if cmd == "open":
        ephemeral_flag = bool(getattr(args, "ephemeral", False))
        if ephemeral_flag:
            if args.profile_pos is not None:
                prof = args.profile_pos
            elif args.profile is not None:
                prof = args.profile
            else:
                prof = None
        elif args.profile_pos is not None:
            prof = args.profile_pos
        elif args.profile is not None:
            prof = args.profile
        else:
            prof = "default"
        res = client.api_open(profile=prof, url=args.url, engine=args.engine, headless=args.headless,
                              proxy=args.proxy, fallback=args.fallback,
                              allow_local_file=bool(args.allow_local_file), ephemeral=ephemeral_flag)
        if args.no_snapshot:
            res.pop("refs", None)
            res.pop("text", None)
            res.pop("refs_count", None)
            res.pop("hint", None)
        return out(res)
    if cmd == "close":
        return out(client.api_close(p, force=bool(args.force)))

    # --- 页面动作 ---
    if cmd == "goto":
        return out(client.api_action(p, "goto", url=args.url, wait_until=args.wait_until, timeout=args.timeout,
                                     challenge_wait=args.challenge_wait,
                                     hydration_wait=getattr(args, "hydration_wait", 3.5),
                                     allow_local_file=bool(args.allow_local_file)))
    if cmd == "snap":
        return out(client.api_action(p, "snapshot", max_refs=args.max_refs, max_text=args.max_text,
                                     include_text=not args.no_text, ax=args.ax, max_ax_nodes=args.max_ax_nodes,
                                     text_offset=args.text_offset))

    # --- v1.7：体感 / 暂存注入 / 无障碍树 / 自适应定位 ---
    if cmd == "ack":
        return out(client.api_action(p, "ack"))
    if cmd == "inject":
        cookies, storage, scripts = {}, {}, []
        for item in args.cookie or []:
            if "=" not in item:
                return out({"ok": False, "error": f"--cookie 需要 NAME=VALUE，收到: {item}"}, 1)
            k, v = item.split("=", 1)
            cookies[k.strip()] = v
        for item in args.storage or []:
            if "=" not in item:
                return out({"ok": False, "error": f"--storage 需要 KEY=VALUE，收到: {item}"}, 1)
            k, v = item.split("=", 1)
            storage[k.strip()] = v
        for sc in args.init_script or []:
            if sc.startswith("@") and len(sc) > 1:
                try:
                    scripts.append(Path(sc[1:]).read_text(encoding="utf-8-sig", errors="replace"))
                except Exception as e:  # noqa: BLE001
                    return out({"ok": False, "error": f"读取 init-script 文件失败: {e}"}, 1)
            elif sc == "-":
                scripts.append(sys.stdin.read())
            else:
                scripts.append(sc)
        return out(client.api_action(p, "inject", inject_action=args.inject_action, cookies=cookies,
                                     storage=storage, init_scripts=scripts, url=args.url, domain=args.domain,
                                     cookie_url=args.cookie_url, index=args.index))
    if cmd == "ax":
        return out(client.api_action(p, "ax", max_nodes=args.max_nodes))
    if cmd == "adapt":
        return out(client.api_action(p, "adapt", adapt_action=args.adapt_action, selector=args.selector,
                                     identifier=args.identifier, kind=args.kind, percentage=args.percentage,
                                     refresh=args.refresh, limit=args.limit, all=args.all, domain=args.domain))
    if cmd == "extract":
        return out(client.api_action(p, "extract", css=args.css, xpath=args.xpath, text=args.text,
                                     regex=args.regex, similar=args.similar, threshold=args.threshold,
                                     match_text=args.match_text, limit=args.limit, include_html=args.include_html))
    if cmd == "fetch":
        headers = {}
        for item in args.header or []:
            if ":" in item:
                k, v = item.split(":", 1)
                headers[k.strip()] = v.strip()
        params = {}
        for item in args.param or []:
            if "=" in item:
                k, v = item.split("=", 1)
                params[k.strip()] = v
        queries = []
        for sel in args.extract_css or []:
            queries.append({"css": sel})
        for sel in args.extract_xpath or []:
            queries.append({"xpath": sel})
        for txt in args.extract_text or []:
            queries.append({"text": txt})
        for rx in args.extract_regex or []:
            queries.append({"regex": rx})
        json_body = None
        if args.json_body:
            try:
                json_body = json.loads(args.json_body)
            except Exception as e:  # noqa: BLE001
                return out({"ok": False, "error": f"--json 不是合法 JSON: {e}"}, 1)
        return out(client.api_action(
            p, "fetch", url=args.url, method=args.method, impersonate=args.impersonate, proxy=args.proxy,
            timeout=args.timeout, headers=headers or None, params=params or None, data=args.data,
            json_body=json_body, out=args.out, queries=queries, limit=args.limit,
            show_html=args.show_html, max_chars=args.max_chars, engine=args.engine,
            wait_until=args.wait_until, wait_ms=args.wait_ms, obey_robots=args.obey_robots))
    if cmd == "click":
        return out(client.api_action(p, "click", target=args.target, button=args.button, click_count=args.count,
                                     risk=args.risk, confirm_token=args.confirm_token))
    if cmd == "hover":
        return out(client.api_action(p, "hover", target=args.target))
    if cmd == "hold":
        return out(client.api_action(p, "hold", target=args.target, hold_ms=args.ms,
                                     button=args.button, jitter=not args.no_jitter,
                                     risk=args.risk, confirm_token=args.confirm_token))
    if cmd == "drag":
        return out(client.api_action(
            p, "drag", target=args.source, to_target=args.to_target or args.dest,
            to_x=args.to_x, to_y=args.to_y, from_x=args.from_x, from_y=args.from_y,
            dx=args.dx, dy=args.dy, steps=args.steps, duration_ms=args.duration_ms,
            button=args.button, jitter=not args.no_jitter,
            risk=args.risk, confirm_token=args.confirm_token))
    if cmd == "phase":
        return out(client.api_action(p, "phase"))
    if cmd == "select":
        if args.label:
            return out(client.api_action(p, "select", target=args.target, label=args.values,
                                         risk=args.risk, confirm_token=args.confirm_token))
        if args.index:
            return out(client.api_action(p, "select", target=args.target, index=[int(x) for x in args.values],
                                         risk=args.risk, confirm_token=args.confirm_token))
        return out(client.api_action(p, "select", target=args.target, values=args.values,
                                     risk=args.risk, confirm_token=args.confirm_token))
    if cmd == "upload":
        return out(client.api_action(p, "upload", target=args.target, files=args.files,
                                     risk=args.risk, confirm_token=args.confirm_token))
    if cmd == "fill":
        return out(client.api_action(p, "fill", target=args.target, value=args.value))
    if cmd == "type":
        return out(client.api_action(p, "type", target=args.target, text=args.text))
    if cmd == "press":
        return out(client.api_action(p, "press", key=args.key, risk=args.risk, confirm_token=args.confirm_token))
    if cmd == "scroll":
        return out(client.api_action(p, "scroll", direction=args.direction, amount=args.amount))
    if cmd == "text":
        return out(client.api_action(p, "text", max_chars=args.max_chars, offset=args.offset,
                                     save=bool(getattr(args, "save", True))))
    if cmd == "eval":
        script = args.script
        if args.script_file:
            if args.script_file == "-":
                script = sys.stdin.read()
            else:
                script = Path(args.script_file).read_text(encoding="utf-8-sig", errors="replace")
        if not script or not script.strip():
            return out({"ok": False, "error": "eval 需要位置参数 script，或用 --file <路径|-> 传入脚本"}, 1)
        return out(client.api_action(p, "eval", script=script, risk=args.risk, confirm_token=args.confirm_token))
    if cmd == "wait-clear":
        return out(client.api_action(p, "wait_clear", timeout=args.timeout, interval=args.interval))
    if cmd == "shot":
        return out(client.api_action(p, "screenshot", path=args.path, full_page=args.full))
    if cmd == "tabs":
        return out(client.api_action(p, "tabs", tab_action=args.action, index=args.index, url=args.url))
    if cmd in ("back", "forward", "reload"):
        return out(client.api_action(p, cmd))
    if cmd == "wait":
        return out(client.api_action(p, "wait", seconds=args.seconds, selector=args.selector, text=args.text, timeout=args.timeout))
    if cmd == "dialog":
        return out(client.api_action(p, "dialog", mode=args.mode, prompt_text=args.prompt_text, clear=args.clear))
    if cmd == "downloads":
        return out(client.api_action(p, "downloads", wait_seconds=args.wait))
    if cmd == "netlog":
        return out(client.api_action(p, "netlog", limit=args.limit, filter=args.filter,
                                     resource_type=args.resource_type, clear=args.clear))
    if cmd == "cookies":
        if args.cookie_action == "get":
            return out(client.api_action(p, "cookies", cookie_action="get", urls=args.urls))
        if args.cookie_action == "set":
            if not args.name:
                return out({"ok": False, "error": "cookies set 需要 NAME VALUE"}, 1)
            if not args.urls and not args.domain:
                return out({"ok": False, "error": "cookies set 需要 --url https://... 或 --domain ..."}, 1)
            return out(client.api_action(
                p, "cookies", cookie_action="set", name=args.name, value=args.value or "",
                url=(args.urls[0] if args.urls else None), domain=args.domain, path=args.cookie_path,
                http_only=args.http_only, secure=args.secure))
        return out(client.api_action(p, "cookies", cookie_action="clear"))

    # --- 验证码（验证码辅助服务） ---
    if cmd == "captcha":
        return out(client.api_action(
            p, "captcha", action_kind=args.action, captcha_type=args.captcha_type, sitekey=args.sitekey,
            url=args.url, page_action=args.page_action, invisible=args.invisible, proxy=args.proxy,
            task_type=args.task_type, timeout=args.timeout, no_inject=args.no_inject,
            provider=args.provider, kind=args.kind,
            target=args.target, fill_target=args.fill_target))

    # --- 登录态 ---
    if cmd == "export-state":
        return out(client.api_action(p, "export_state", path=args.path))
    if cmd == "import-state":
        return out(client.api_action(p, "import_state", path=args.path))
    if cmd == "export-cookies":
        return out(client.api_action(p, "export_cookies", path=args.path, format=args.format))

    # --- profile ---
    if cmd == "profile":
        if args.action == "list":
            doc = config.load_profiles_doc()
            profs = {}
            for k, v in doc["profiles"].items():
                merged = {**config.DEFAULT_PROFILE, **v}
                if merged.get("proxy"):
                    merged["proxy"] = proxy_pool._mask(merged["proxy"]) if "://" in str(merged["proxy"]) else merged["proxy"]
                profs[k] = merged
            return out({"ok": True, "default_profile": doc["default_profile"], "profiles": profs})
        if args.action == "show":
            return out({"ok": True, "profile": args.name, "config": config.get_profile(args.name)})
        if args.action == "create":
            try:
                prof = config.create_profile(args.name, engine=args.engine, os=args.os, locale=args.locale,
                                             timezone=args.timezone,
                                             proxy=args.proxy, fallback=args.fallback, headless=args.headless, user_agent=args.user_agent,
                                             extensions=_csv(args.extensions), userscripts=_csv(args.userscripts))
            except (ValueError, KeyError) as e:
                code = "PROFILE_EXISTS" if "already exists" in str(e).lower() or "已存在" in str(e) else "INVALID_PROFILE"
                return out(enrich_failure({"ok": False, "code": code, "profile": args.name,
                                           "error": f"{type(e).__name__}: {e}"}), 1)
            return out({"ok": True, "created": args.name, "config": prof})
        if args.action == "delete":
            return out(config.delete_profile(args.name, purge=args.purge))
        if args.action == "set":
            changes = {}
            for k in ("engine", "os", "locale", "timezone", "proxy", "fallback", "headless", "block_webrtc", "user_agent", "notes"):
                v = getattr(args, k, None)
                if v is not None:
                    changes[k] = v
            for k in ("extensions", "userscripts"):
                v = getattr(args, k, None)
                if v is not None:
                    changes[k] = _csv(v)
            if not changes:
                return out({"ok": False, "error": "没有要修改的字段"}, 1)
            try:
                updated = config.update_profile(args.name, **changes)
            except (ValueError, KeyError) as e:
                return out(enrich_failure({"ok": False, "code": "INVALID_PROFILE", "profile": args.name,
                                           "error": f"{type(e).__name__}: {e}"}), 1)
            return out({"ok": True, "updated": args.name, "config": updated})

    # --- proxy ---
    if cmd == "proxy":
        if args.action == "list":
            h = True if args.healthy else (False if args.unhealthy else None)
            return out(proxy_pool.list_proxies(healthy=h, label=args.label))
        if args.action == "add":
            return out(proxy_pool.add_proxy(args.url, label=args.label, region=args.region, pid=args.id))
        if args.action == "import":
            if args.file == "-":
                text, src = sys.stdin.read(), "stdin"
            else:
                pth = Path(args.file)
                text, src = pth.read_text(encoding="utf-8-sig", errors="replace"), pth.stem
            return out(proxy_pool.import_proxies(text, label=args.label, region=args.region,
                                                 prefix=args.prefix, source_name=src))
        if args.action == "remove":
            return out(proxy_pool.remove_proxy(args.id))
        if args.action == "enable":
            return out(proxy_pool.set_disabled(args.id, False))
        if args.action == "disable":
            return out(proxy_pool.set_disabled(args.id, True))
        if args.action == "test":
            return out(proxy_pool.test_all(args.id, concurrency=args.concurrency, timeout=args.timeout,
                                           only_unhealthy=args.only_unhealthy))
        if args.action == "rotate":
            return out(proxy_pool.rotate(args.profile))
        if args.action == "mode":
            return out(proxy_pool.set_mode(args.mode))
        if args.action == "pull":
            return out(proxy_sources.pull_free(args.source, limit=args.limit, timeout=args.timeout,
                                               save=not args.dry_run, enable=bool(args.enable)))

    return out({"ok": False, "error": f"未知命令: {cmd}"}, 1)
