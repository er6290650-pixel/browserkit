"""MCP tool handler groups (split from mcp_server.call_tool for maintainability)."""
import json
import os

from . import (client, config, dataset, downloader, engine_health, modes, plugins, preferences, privacy, privacy_vault, proxy_pool, proxy_sources, safety, telemetry, textml)
from .ecosystem import common as eco_common, feedback as eco_feedback, manager as eco_manager, sites as eco_sites


def _browser_action_map(args):
    return { "browser_fetch": ("fetch", {"url": args.get("url"), "engine": args.get("engine") or "http", "method": args.get("method") or "GET", "impersonate": args.get("impersonate"),
                                    "proxy": args.get("proxy"), "timeout": args.get("timeout"), "headers": args.get("headers"), "params": args.get("params"),
                                    "data": args.get("data"), "json_body": args.get("json_body"), "out": args.get("out"), "queries": args.get("queries"),
                                    "limit": args.get("limit"), "show_html": args.get("show_html"), "max_chars": args.get("max_chars"), "wait_until": args.get("wait_until"),
                                    "wait_ms": args.get("wait_ms"), "obey_robots": args.get("obey_robots")}),
        "browser_goto": ("goto", {"url": args.get("url"), "wait_until": args.get("wait_until"), "challenge_wait": args.get("challenge_wait"), "hydration_wait": args.get("hydration_wait"), "allow_local_file": args.get("allow_local_file")}),
        "browser_snapshot": ("snapshot", {"max_refs": args.get("max_refs"), "max_text": args.get("max_text"), "include_text": args.get("include_text"), "text_offset": args.get("text_offset")}),
        "browser_click": ("click", {"target": args.get("target"), "button": args.get("button"), "click_count": args.get("click_count"), "risk": args.get("risk"), "confirm_token": args.get("confirm_token")}),
        "browser_hover": ("hover", {"target": args.get("target")}), "browser_hold": ("hold", {"target": args.get("target"), "hold_ms": args.get("hold_ms"),
                                  "button": args.get("button"), "jitter": args.get("jitter"), "risk": args.get("risk"), "confirm_token": args.get("confirm_token")}),
        "browser_drag": ("drag", {"target": args.get("target"), "to_target": args.get("to_target"), "to_x": args.get("to_x"), "to_y": args.get("to_y"),
                                  "dx": args.get("dx"), "dy": args.get("dy"), "steps": args.get("steps"), "duration_ms": args.get("duration_ms"),
                                  "button": args.get("button"), "jitter": args.get("jitter"), "risk": args.get("risk"), "confirm_token": args.get("confirm_token")}),
        "browser_select": ("select", {"target": args.get("target"), "values": args.get("values"), "label": args.get("label"), "index": args.get("index"),
                                      "risk": args.get("risk"), "confirm_token": args.get("confirm_token")}), "browser_upload": ("upload", {"target": args.get("target"), "files": args.get("files"),
                                      "risk": args.get("risk"), "confirm_token": args.get("confirm_token")}), "browser_fill": ("fill", {"target": args.get("target"), "value": args.get("value"),
                                  "risk": args.get("risk"), "confirm_token": args.get("confirm_token")}), "browser_type": ("type", {"target": args.get("target"), "text": args.get("text"),
                                  "risk": args.get("risk"), "confirm_token": args.get("confirm_token")}), "browser_dialog": ("dialog", {"mode": args.get("mode"), "prompt_text": args.get("prompt_text"), "clear": args.get("clear")}),
        "browser_downloads": ("downloads", {"wait_seconds": args.get("wait_seconds")}), "browser_netlog": ("netlog", {"limit": args.get("limit"), "filter": args.get("filter"),
                                      "resource_type": args.get("resource_type"), "clear": args.get("clear")}),
        "browser_cookies": ("cookies", {"cookie_action": args.get("action"), "urls": args.get("urls"), "cookies": args.get("cookies"), "name": args.get("name"),
                                        "value": args.get("value"), "url": args.get("url"), "domain": args.get("domain"), "path": args.get("path"),
                                        "http_only": args.get("http_only"), "secure": args.get("secure"), "same_site": args.get("same_site")}),
        "browser_press": ("press", {"key": args.get("key"), "risk": args.get("risk"), "confirm_token": args.get("confirm_token")}), "browser_scroll": ("scroll", {"direction": args.get("direction"), "amount": args.get("amount")}),
        "browser_wait": ("wait", {"seconds": args.get("seconds"), "selector": args.get("selector"), "text": args.get("text")}), "browser_text": ("text", {"max_chars": args.get("max_chars"), "offset": args.get("offset")}),
        "browser_eval": ("eval", {"script": args.get("script"), "risk": args.get("risk"), "confirm_token": args.get("confirm_token")}),
        "browser_wait_clear": ("wait_clear", {"timeout": args.get("timeout"), "interval": args.get("interval")}), "browser_screenshot": ("screenshot", {"path": args.get("path"), "full_page": args.get("full_page")}),
        "browser_tabs": ("tabs", {"tab_action": args.get("action"), "index": args.get("index"), "url": args.get("url")}), "browser_captcha": ("captcha", {"action_kind": args.get("action") or "scan", "captcha_type": args.get("type"),
                                        "provider": args.get("provider"), "kind": args.get("kind"), "sitekey": args.get("sitekey"), "url": args.get("url"),
                                        "page_action": args.get("page_action"), "invisible": args.get("invisible"), "proxy": args.get("proxy"), "task_type": args.get("task_type"),
                                        "timeout": args.get("timeout"), "no_inject": args.get("no_inject"), "target": args.get("target"), "fill_target": args.get("fill_target")}),
        "browser_export_state": ("export_state", {"path": args.get("path")}), "browser_import_state": ("import_state", {"path": args.get("path")}),
        "browser_export_cookies": ("export_cookies", {"path": args.get("path"), "format": args.get("format")}), }

def _handle_browser_session(name, args, prof):
    if name == "browser_open":
        eph = bool(args.get("ephemeral"))
        prof_arg = args.get("profile")
        if eph and not (isinstance(prof_arg, str) and prof_arg.strip()):
            prof_arg = None
        return client.api_open(profile=prof_arg if (prof_arg is not None or eph) else "default", url=args.get("url"), engine=args.get("engine"), headless=args.get("headless"), proxy=args.get("proxy"),
                               fallback=args.get("fallback"), allow_local_file=bool(args.get("allow_local_file")), ephemeral=eph)
    if name == "browser_close":
        return client.api_close(prof, force=bool(args.get("force")))
    if name == "browser_sessions":
        client.ensure_daemon()
        return client.api_sessions()
    if name == "browser_back":
        return client.api_action(prof, args.get("action") or "back")
    if name == "browser_download":
        urls = list(args.get("urls") or [])
        if args.get("url"):
            urls.insert(0, args["url"])
        mode = args.get("mode") or "auto"
        if mode == "caps":
            return downloader.caps()
        if mode == "doctor":
            return downloader.doctor()
        if mode in ("probe", "format", "magic"):
            return downloader.probe_files(urls)
        if mode in ("sniff", "sniffer"):
            sn_profile = args.get("profile") or "default"
            sn_common = dict(kind=args.get("kind"), include_all=bool(args.get("all")), limit=args.get("limit") or 30)
            if args.get("download") or args.get("pick") is not None or args.get("candidate"):
                return downloader.sniff_download( sn_profile, pick=args.get("pick") or 1, candidate=args.get("candidate"),
                    use_cookies=bool(args.get("use_cookies")), cookies=args.get("cookies"), cookie=args.get("cookie"), no_cookies=bool(args.get("no_cookies")),
                    proxy=args.get("proxy"), out=args.get("out"), format=args.get("format"), name=args.get("name"), quality=args.get("quality"), headers=args.get("headers"), insecure=bool(args.get("insecure")),
                    engine=args.get("engine"), dry_run=bool(args.get("dry_run")), allow_outside=bool(args.get("allow_outside")), timeout=args.get("timeout"), backend=args.get("backend"), **sn_common)
            return downloader.sniff(sn_profile, **sn_common)
        return downloader.run(mode, urls, profile=args.get("profile"), cookies=args.get("cookies"), cookie=args.get("cookie"), proxy=args.get("proxy"), out=args.get("out"),
                              format=args.get("format"), name=args.get("name"), quality=args.get("quality"), headers=args.get("headers"), insecure=bool(args.get("insecure")), engine=args.get("engine"), dry_run=bool(args.get("dry_run")),
                              allow_outside=bool(args.get("allow_outside")), timeout=args.get("timeout"), no_cookies=bool(args.get("no_cookies")), use_cookies=bool(args.get("use_cookies")), backend=args.get("backend"))
    return None

def _handle_browser_actions(name, args, prof):
    action_map = _browser_action_map(args)
    if name in action_map:
        act, params = action_map[name]
        return client.api_action(prof, act, **{k: v for k, v in params.items() if v is not None})
    return None

def _handle_profile_proxy(name, args, prof):
    if name == "profile_list":
        doc = config.load_profiles_doc()
        return {"ok": True, "default_profile": doc["default_profile"], "profiles": doc["profiles"]}
    if name == "profile_create":
        prof_cfg = config.create_profile(args["name"], engine=args.get("engine"), os=args.get("os"),
                                         locale=args.get("locale"), timezone=args.get("timezone"), headless=args.get("headless"), proxy=args.get("proxy"), fallback=args.get("fallback"))
        return {"ok": True, "created": args["name"], "config": prof_cfg}
    if name == "profile_delete":
        return config.delete_profile(args["name"], purge=bool(args.get("purge")))
    if name == "profile_show":
        return {"ok": True, "profile": args["name"], "config": config.get_profile(args["name"])}
    if name == "profile_set":
        changes = {k: args.get(k) for k in ("engine", "os", "locale", "timezone", "proxy", "fallback", "headless", "block_webrtc", "user_agent", "notes") if args.get(k) is not None}
        if not changes:
            return {"ok": False, "error": "没有要修改的字段"}
        return {"ok": True, "updated": args["name"], "config": config.update_profile(args["name"], **changes)}
    if name == "proxy_list":
        h = args.get("healthy")
        return proxy_pool.list_proxies(healthy=h, label=args.get("label"))
    if name == "proxy_add":
        return proxy_pool.add_proxy(args["url"], label=args.get("label", ""), region=args.get("region", ""), pid=args.get("id"))
    if name == "proxy_import":
        return proxy_pool.import_proxies(args["text"], label=args.get("label", ""), region=args.get("region", ""), prefix=args.get("prefix") or "p", source_name="mcp")
    if name == "proxy_remove":
        return proxy_pool.remove_proxy(args["id"])
    if name == "proxy_enable":
        return proxy_pool.set_disabled(args["id"], False)
    if name == "proxy_disable":
        return proxy_pool.set_disabled(args["id"], True)
    if name == "proxy_test":
        return proxy_pool.test_all(args.get("id"), concurrency=int(args.get("concurrency") or 8), timeout=int(args.get("timeout") or 12), only_unhealthy=bool(args.get("only_unhealthy")))
    if name == "proxy_rotate":
        return proxy_pool.rotate(args.get("profile"))
    if name == "proxy_mode":
        return proxy_pool.set_mode(args["mode"])
    if name == "proxy_pull":
        return proxy_sources.pull_free(args.get("source", "auto"), limit=int(args.get("limit", 10)), timeout=int(args.get("timeout", 8)), save=not args.get("dry_run"), enable=bool(args.get("enable")))
    return None

def _handle_services_core(name, args, prof):
    if name == "browser_guard":
        act = args.get("action") or "status"
        if act == "mode":
            scope = args.get("scope") or ("profile" if args.get("profile") else "global")
            return client.api_action(prof, "prompt_guard_mode", mode=args.get("value") or args.get("mode"), scope=scope)
        if act == "reset":
            if args.get("yes") is not True:
                return {"ok": False, "code": "CONFIRM_YES_REQUIRED", "error": "清除提示词注入 taint 需显式 yes=true"}
            return client.api_action(prof, "prompt_guard_reset", yes=True)
        if act == "scan":
            kw = {"max_text": int(args["max_text"])} if args.get("max_text") is not None else {}
            return client.api_action(prof, "prompt_guard_scan", **kw)
        return client.api_action(prof, "prompt_guard_status")
    if name == "browser_fingerprint":
        if args.get("action") == "audit":
            return client.api_action(prof, "fingerprint_audit", online=bool(args.get("online")), only=args.get("only"), timeout=args.get("timeout", 20))
        return client.api_action(prof, "fingerprint", no_record=(args.get("record") is False))
    if name == "browser_engine":
        act = args.get("action") or "health"
        if act == "matrix":
            return engine_health.matrix()
        if act == "history":
            hist = engine_health.load_history(prof, limit=args.get("limit") or 20)
            return {"ok": True, "profile": prof, "count": len(hist), "history": hist, "summary": engine_health.summarize(prof), "privacy": "仅本地摘要；不含 URL/标题/页面正文/signals"}
        if args.get("check"):
            rep = client.api_action(prof, "fingerprint", no_record=(args.get("record") is False))
            if not rep.get("ok"):
                return rep
            h = engine_health.health(prof)
            h["check"] = engine_health.brief(prof, report=rep)
            return h
        return engine_health.health(prof)
    if name == "browser_confirm":
        act = args.get("action") or "pending"
        if act == "clear":
            return safety.clear()
        if act == "approve":
            return safety.approve_confirmation(args.get("confirm_id"), yes=bool(args.get("yes")))
        return safety.list_pending()
    if name == "browser_telemetry":
        act = args.get("action") or "status"
        if act == "on":
            return telemetry.set_enabled(True)
        if act == "off":
            return telemetry.set_enabled(False)
        if act == "report":
            return telemetry.report(days=args.get("days") or telemetry.DEFAULT_DAYS)
        if act == "clear":
            return telemetry.clear_events(yes=bool(args.get("yes")))
        return telemetry.status()
    if name == "browser_dataset":
        act = args.get("action") or "status"
        if act == "on":
            return dataset.set_enabled(True)
        if act == "off":
            return dataset.set_enabled(False)
        if act == "probe":
            return dataset.probe_url(args.get("url") or "", samples=args.get("samples") or dataset.DEFAULT_PROBE_SAMPLES, max_bytes=args.get("max_bytes") or dataset.DEFAULT_PROBE_MAX_BYTES,
                                     bandwidth_bytes=args.get("bandwidth_bytes", dataset.DEFAULT_BANDWIDTH_BYTES), timeout=args.get("timeout") or dataset.DEFAULT_TIMEOUT)
        if act == "clean":
            return dataset.clean_records(share=bool(args.get("share")), limit=args.get("limit"))
        if act == "export":
            return dataset.export_bundle(out_dir=args.get("out"), share=not bool(args.get("share") is False), limit=args.get("limit"), use_llm=bool(args.get("llm")), repo=args.get("repo"))
        if act == "list":
            recs = dataset.load_records(limit=args.get("limit") or 20, kind=args.get("kind"))
            return {"ok": True, "count": len(recs), "records": recs}
        if act == "clear":
            return dataset.clear_records(yes=bool(args.get("yes")))
        return dataset.status()
    return None

def _handle_textml(name, args, prof):
    if name == "browser_textml":
        act = args.get("action") or "status"
        task = (args.get("task") or "").strip().lower()
        if act == "status":
            return textml.status()
        if act == "list":
            return textml.list_models()
        if act == "clear":
            return textml.clear(yes=bool(args.get("yes")))
        if act == "bm25_index":
            if not args.get("dataset") or not args.get("name"):
                return {"ok": False, "experimental": True, "code": "BAD_ARGS", "error": "bm25_index 需要 dataset 与 name"}
            return textml.index_bm25( args["dataset"], name=args["name"], k1=args.get("k1", 1.5), b=args.get("b", 0.75), char_ngrams=args.get("char_ngrams", "2,3"), use_jieba=bool(args.get("jieba")))
        if act == "bm25_search":
            if not args.get("name") or not args.get("query"):
                return {"ok": False, "experimental": True, "code": "BAD_ARGS", "error": "bm25_search 需要 name 与 query"}
            return textml.search_bm25(args["name"], args["query"], top_k=int(args.get("top_k") or 5))
        if act in ("eval", "vw_update"):
            return textml.mcp_eval_update(act, args)
        if act == "train":
            if not task or not args.get("dataset") or not args.get("name"):
                return {"ok": False, "experimental": True, "code": "BAD_ARGS", "error": "train 需要 task(tfidf/fasttext/tabular/ner/vw)、dataset 与 name"}
            kw = {}
            for k in ("backend", "epochs", "lr", "l2", "min_df", "max_features", "seed", "test_ratio", "epoch", "word_ngrams", "dim", "nbits"):
                if args.get(k) is not None:
                    kw[k] = args[k]
            if args.get("char_ngrams") is not None:
                kw["char_ngrams"] = args["char_ngrams"]
            if args.get("jieba") is not None:
                kw["use_jieba"] = bool(args.get("jieba"))
            if args.get("include_word") is not None:
                kw["include_word"] = bool(args.get("include_word"))
            if task in ("ner",):
                kw = {k: v for k, v in kw.items() if k in ("epochs", "seed", "backend", "test_ratio")}
            if task in ("fasttext",):
                kw = {k: v for k, v in kw.items() if k in ("backend", "epochs", "lr", "seed", "epoch", "word_ngrams", "dim", "nbits")}
            if task in ("vw", "vowpalwabbit"):
                kw = {k: v for k, v in kw.items() if k in ("backend", "epochs", "lr", "seed", "nbits")}
            return textml.train_task(task, args["dataset"], args["name"], **kw)
        if act in ("predict", "ner_tag", "tag"):
            if not task and act in ("ner_tag", "tag"):
                task = "ner"
            if not task or not args.get("name"):
                return {"ok": False, "experimental": True, "code": "BAD_ARGS", "error": "predict 需要 task 与 name"}
            texts = []
            if isinstance(args.get("texts"), list):
                texts.extend(str(x) for x in args["texts"])
            if args.get("text") is not None:
                texts.append(str(args["text"]))
            rows = args.get("rows") if isinstance(args.get("rows"), list) else None
            if task in ("tabular", "table"):
                if rows is None:
                    rows = [{"text": t, "features": args.get("features") if isinstance(args.get("features"), dict) else {}} for t in texts]
                if not rows:
                    return {"ok": False, "experimental": True, "code": "BAD_ARGS", "error": "tabular predict 需要 texts 或 rows"}
                if not texts:
                    texts = [str(r.get("text") or "") for r in rows if isinstance(r, dict)]
                return textml.predict_task(task, args["name"], texts, rows=rows)
            if not texts:
                return {"ok": False, "experimental": True, "code": "BAD_ARGS", "error": "predict 需要 texts 或 text"}
            return textml.predict_task(task, args["name"], texts)
        return {"ok": False, "experimental": True, "code": "BAD_ACTION", "error": f"未知 action: {act}", "hint": "status/list/clear/train/predict/ner_tag/eval/vw_update/bm25_index/bm25_search"}
    return None

def _handle_workflows_mcp(name, args, prof):
    if name == "browser_batch":
        mode = args.get("mode") or "batch"
        steps = args.get("steps")
        spec = {"steps": steps if isinstance(steps, list) else []}
        for k in ("name", "vars", "final_snapshot"):
            if args.get(k) is not None:
                spec[k] = args[k]
        return client.api_batch(spec, profile=args.get("profile"), mode=mode, compact=args.get("compact"), on_error=args.get("on_error"),
                                max_seconds=args.get("max_seconds"), max_steps=args.get("max_steps"), dry_run=bool(args.get("dry_run")))
    if name == "browser_route":
        payload = {k: v for k, v in args.items() if v is not None}
        payload["action"] = payload.get("action") or "list"
        if "yes" in payload:
            payload["yes"] = bool(payload["yes"])
        if "dry_run" in payload:
            payload["dry_run"] = bool(payload["dry_run"])
        if "no_learn" in payload:
            payload["no_learn"] = bool(payload["no_learn"])
        if "compact" in payload:
            payload["compact"] = bool(payload["compact"])
        try:
            return client.api_route(payload)
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "code": "ROUTE_MCP_ERROR", "error": f"{type(e).__name__}: {e}", "hint": "检查 daemon 是否可用（bk doctor）；bk route list / bk route traces 排查。"}
    if name == "browser_pipeline":
        spec = args.get("spec")
        try:
            return client.api_pipeline(spec if isinstance(spec, dict) else {}, workers=args.get("workers"), dry_run=bool(args.get("dry_run")), timeout=args.get("timeout"))
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "code": "PIPELINE_MCP_ERROR", "error": f"{type(e).__name__}: {e}", "hint": "检查 daemon 是否可用；或 dry_run=true 先校验 spec。"}
    return None

def _handle_mode_privacy_prefs(name, args, prof):
    if name == "browser_mode":
        act = args.get("action") or "show"
        if act == "list":
            return modes.list_modes()
        if act == "set":
            try:
                return modes.set_active_mode(args.get("mode"))
            except Exception as e:  # noqa: BLE001
                return {"ok": False, "error": str(e), "hint": "browser_mode action=list 查看可选模式"}
        return modes.describe()
    if name == "browser_trust":
        act = args.get("action") or "show"
        try:
            if act == "on":
                res = privacy.set_trust(enabled=True, hide=args.get("hide") or [])
                if args.get("reason"):
                    res["reason"] = str(args["reason"])[:200]
                return res
            if act == "off":
                return privacy.set_trust(enabled=False)
            if act == "set":
                return privacy.set_trust(enabled=None, hide=args.get("hide") if args.get("hide") is not None else [])
            return privacy.describe()
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "error": str(e), "hint": f"类别可选: {', '.join(privacy.CATEGORY_ORDER)}；例：browser_trust action=on hide=[\"personal\",\"payment\"]"}
    if name == "browser_privacy":
        act = args.get("action") or "list"
        try:
            if act == "list":
                return privacy_vault.list_entries()
            if act == "status":
                return privacy_vault.status()
            if act == "add":
                val = args.get("value")
                src = "arg:value"
                if args.get("value_env"):
                    val = os.environ.get(str(args["value_env"]))
                    src = "env:" + str(args["value_env"])
                    if val is None:
                        return {"ok": False, "code": "ENV_NOT_SET", "error": f"环境变量 {args['value_env']} 未设置"}
                if val is None or val == "":
                    return {"ok": False, "code": "MISSING_VALUE", "error": "browser_privacy add 需要 value_env 或 value", "hint": "推荐给 value_env（环境变量名），避免模型上下文出现明文"}
                res = privacy_vault.add(type_=args.get("type") or "secret", value=val, fmt=args.get("fmt"), label=args.get("label") or "")
                res["value_source"] = src
                return res
            if act == "remove":
                ref = args.get("ref") or args.get("h") or args.get("token")
                if not ref:
                    return {"ok": False, "code": "BAD_REF", "error": "remove 需要 ref"}
                return privacy_vault.remove(ref)
            if act == "clear":
                return privacy_vault.clear()
            if act == "inject":
                ref = args.get("ref") or args.get("h") or args.get("token")
                target = args.get("target")
                if not ref or not target:
                    return {"ok": False, "code": "MISSING_ARG", "error": "inject 需要 ref 和 target"}
                token = privacy_vault.token_for_ref(ref)
                mode = args.get("mode") or "fill"
                if mode == "type":
                    return client.api_action(prof, "type", target=target, text=token)
                return client.api_action(prof, "fill", target=target, value=token)
            return {"ok": False, "error": f"未知 browser_privacy action: {act}"}
        except privacy_vault.VaultError as e:
            return {"ok": False, "code": e.code, "error": e.message}
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "error": f"{type(e).__name__}: {e}"}
    if name == "browser_preferences":
        act = args.get("action") or "status"
        try:
            if act == "learn":
                doc = preferences.learn(half_life_days=args.get("half_life_days") or preferences.DEFAULT_HALF_LIFE_DAYS, window_days=args.get("window_days") or preferences.DEFAULT_WINDOW_DAYS)
                doc.update({"ok": True, "local_only": True, "path": str(preferences.pref_path()), "hint": "本地偏好画像已更新；不联网、不含隐私原文；应用模式建议前先 dry-run。"})
                return doc
            if act == "show":
                inc = args.get("include_signals")
                return preferences.show(refresh=bool(args.get("refresh")), include_signals=True if inc is None else bool(inc))
            if act == "apply":
                return preferences.apply(mode=args.get("mode"), yes=bool(args.get("yes")))
            if act == "export":
                return preferences.export(args.get("out"))
            if act == "reset":
                return preferences.reset(yes=bool(args.get("yes")))
            return preferences.status()
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "error": f"{type(e).__name__}: {e}", "hint": "browser_preferences action=status/learn 重试；数据仅在本机 data/preferences.json"}
    return None

def _handle_plugin(name, args, prof):
    if name == "browser_plugin":
        act = args.get("action") or "status"
        try:
            if act == "status":
                return plugins.status()
            if act == "list":
                return plugins.list_plugins(include_all=bool(args.get("all")), enabled_only=bool(args.get("enabled")), category=args.get("category"))
            if act == "search":
                return plugins.search(args.get("query") or "", category=args.get("category"), tag=args.get("tag"), limit=int(args.get("limit") or 15), include_ecosystem=args.get("include_ecosystem") is not False)
            if act == "index":
                return plugins.marketplace_index(category=args.get("category"), out_path=args.get("out"))
            if act == "info":
                return plugins.info(args.get("id"))
            if act == "install":
                return plugins.install(args.get("source") or args.get("id"), pid=args.get("id") if args.get("source") else None, yes=bool(args.get("yes")), enable=bool(args.get("enable")), force=bool(args.get("force")))
            if act == "remove":
                return plugins.remove_plugin(args.get("id"), yes=bool(args.get("yes")))
            if act == "enable":
                return plugins.enable_plugin(args.get("id"))
            if act == "disable":
                return plugins.disable_plugin(args.get("id"))
            if act == "run":
                stdin = args.get("stdin")
                return plugins.run_plugin(args.get("id"), args=args.get("args") or [], stdin=stdin, timeout=float(args.get("timeout") or 60), profile=args.get("profile"))
            if act == "new":
                return plugins.scaffold(args.get("id"), kind=args.get("kind") or "script", category=args.get("category") or "utility", out=args.get("out"), description=args.get("description") or "", force=bool(args.get("force")))
            if act == "validate":
                return plugins.validate(args.get("path") or args.get("id"))
            if act == "doctor":
                return plugins.doctor()
            if act == "hooks":
                if args.get("on") is None:
                    cfg = plugins.load_config()
                    return {"ok": True, "hooks_auto": bool(cfg.get("hooks_auto")), "hook_plugins": [{"id": r["id"], "hooks": r.get("hooks")} for r in plugins.installed_plugins(True, False) if r.get("hooks")]}
                return plugins.set_hooks(bool(args.get("on")))
            if act == "hook":
                return plugins.dispatch(args.get("event"), payload=args.get("payload") or {}, timeout=float(args.get("timeout") or 5), force=True)
            if act == "registry_list":
                return plugins.registry_list()
            if act == "registry_add":
                return plugins.registry_add(args.get("url"))
            if act == "registry_remove":
                return plugins.registry_remove(args.get("url") or args.get("id"))
            if act == "registry_update":
                return plugins.registry_update()
            if act == "ecosystem":
                return plugins.ecosystem_overview()
            if act == "extension_list":
                return plugins.extension_list(include_browser=bool(args.get("browser")), limit=int(args.get("limit") or 150))
            if act == "extension_discover":
                return plugins.discover_local_extensions(include_browser=not bool(args.get("no_browser")), limit=int(args.get("limit") or 150))
            if act == "extension_inspect":
                return plugins.extension_inspect(args.get("source") or args.get("path") or args.get("id"))
            if act == "extension_install":
                return plugins.extension_install(args.get("source") or args.get("id"), pid=args.get("id") if args.get("source") else None, enable=bool(args.get("enable")), force=bool(args.get("force")), yes=bool(args.get("yes")))
            if act in ("extension_attach", "extension_detach"):
                return plugins.extension_attach(args.get("id"), profile=args.get("profile") or "default", detach=(act == "extension_detach" or bool(args.get("detach"))))
            if act == "userscript_list":
                return plugins.userscript_list(include_ecosystem=not bool(args.get("no_ecosystem")))
            if act == "userscript_discover":
                found = plugins.discover_ecosystem_userscripts(limit=int(args.get("limit") or 80))
                return {"ok": True, "count": len(found), "userscripts": found}
            if act == "userscript_inspect":
                return plugins.inspect_userscript(args.get("source") or args.get("path") or args.get("id"))
            if act == "userscript_install":
                return plugins.userscript_install(args.get("source") or args.get("id"), pid=args.get("id") if args.get("source") else None, enable=bool(args.get("enable")), force=bool(args.get("force")), yes=bool(args.get("yes")))
            if act in ("userscript_attach", "userscript_detach"):
                return plugins.userscript_attach(args.get("id"), profile=args.get("profile") or "default", detach=(act == "userscript_detach" or bool(args.get("detach"))))
            return {"ok": False, "code": "PLUGIN_UNKNOWN_ACTION", "error": f"未知 browser_plugin action: {act}"}
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "code": "PLUGIN_MCP_ERROR", "error": f"{type(e).__name__}: {e}", "hint": "browser_plugin action=status/doctor 排查；详见 docs/PLUGINS.md"}
    return None

def _handle_manage(name, args, prof):
    if name == "browser_manage":
        act = args.get("action") or "overview"
        try:
            if act in ("overview", "status"):
                return eco_manager.overview()
            if act == "list":
                return eco_manager.list_all(kind=args.get("type") or args.get("kind") or "all", status=args.get("status"), query=args.get("query"), include_all=bool(args.get("all")))
            if act == "show":
                return eco_manager.show(args.get("id"))
            if act == "enable":
                return eco_manager.enable(args.get("id"))
            if act == "disable":
                return eco_manager.disable(args.get("id"))
            if act == "remove":
                return eco_manager.remove(args.get("id"), yes=bool(args.get("yes")))
            if act in ("attach", "detach"):
                return eco_manager.attach(args.get("id"), profile=args.get("profile") or "default", detach=(act == "detach" or bool(args.get("detach"))))
            if act in ("health", "doctor"):
                return eco_manager.health()
            if act == "report":
                return eco_manager.render_report(out=args.get("out"))
            if act == "disclaimer":
                return {"ok": True, "disclaimer": eco_common.disclaimer()}
            return {"ok": False, "code": "MANAGE_UNKNOWN_ACTION", "error": f"未知 browser_manage action: {act}"}
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "code": "MANAGE_MCP_ERROR", "error": f"{type(e).__name__}: {e}", "hint": "browser_manage action=overview/health 排查；详见 docs/ECOSYSTEM.md"}
    return None

def _handle_ecosystem(name, args, prof):
    if name == "browser_ecosystem":
        act = args.get("action") or "status"
        try:
            if act == "status":
                return eco_feedback.eco_status()
            if act == "disclaimer":
                return {"ok": True, "disclaimer": eco_common.disclaimer()}
            if act == "site_list":
                return eco_sites.list_site_rules(domain=args.get("domain"), enabled=(True if args.get("status") == "enabled" else (False if args.get("status") == "disabled" else None)))
            if act == "site_show":
                return eco_sites.inspect_site_rule(args.get("id"))
            if act == "site_match":
                matches = eco_sites.match_site_rules(args.get("url") or "", include_generic=bool(args.get("generic")))
                compact = [{"id": m["rule"].get("id"), "name": m["rule"].get("name"), "version": m["rule"].get("version"), "source": m["rule"].get("_source") or "local", "matched_domain": m["matched_domain"],
                            "specificity": m["specificity"], "priority": m["rule"].get("priority", 0)} for m in matches]
                return {"ok": True, "url": args.get("url"), "matched": len(compact), "matches": compact, "primary": eco_sites.site_context(args.get("url") or "", mode="lite") if compact else None}
            if act == "site_enable":
                return eco_sites.enable_rule(args.get("id"), enabled=True)
            if act == "site_disable":
                return eco_sites.disable_rule(args.get("id"))
            if act == "site_remove":
                return eco_sites.remove_rule(args.get("id"), yes=bool(args.get("yes")))
            if act == "site_validate":
                rule = args.get("rule")
                if rule is None:
                    pth = args.get("path") or args.get("source")
                    if not pth:
                        return {"ok": False, "code": "MISSING_PATH", "error": "site_validate 需要 path 或 rule"}
                    import json as _json
                    with open(pth, "r", encoding="utf-8-sig") as _f:
                        rule = _json.load(_f)
                if isinstance(rule, dict) and rule.get("kind") == "browserkit-site-pack":
                    return eco_sites.validate_pack(rule)
                return eco_sites.validate_site_rule(rule)
            if act == "site_install":
                inline_rule = args.get("rule")
                if isinstance(inline_rule, dict):
                    if inline_rule.get("kind") == "browserkit-site-pack":
                        vp = eco_sites.validate_pack(inline_rule)
                        if not vp.get("ok"):
                            return {"ok": False, "code": "PACK_INVALID", "errors": vp.get("errors"), "warnings": vp.get("warnings")}
                        results = [eco_sites.install_site_rule(r, enabled=bool(args.get("enable")), source="mcp", pack_id=vp.get("id"), force=bool(args.get("force"))) for r in vp.get("rules") or []]
                        return {"ok": all(r.get("ok") for r in results), "pack_id": vp.get("id"), "count": len(results), "installed": results}
                    return eco_sites.install_site_rule(inline_rule, enabled=bool(args.get("enable")), source="mcp", force=bool(args.get("force")))
                src = args.get("source") or args.get("path")
                if not src:
                    return {"ok": False, "code": "MISSING_SOURCE", "error": "site_install 需要 rule 对象或 source/path"}
                if eco_common.is_remote_source(src):
                    return eco_sites.pack_import(src, yes=bool(args.get("yes")), enable=bool(args.get("enable")), force=bool(args.get("force")), timeout=float(args.get("timeout") or 20))
                return eco_sites.install_site_rules_from_file(src, enable=bool(args.get("enable")), force=bool(args.get("force")))
            if act == "feed_list":
                return eco_sites.feed_list()
            if act == "feed_add":
                return eco_sites.feed_add(args.get("feed_url") or args.get("url"))
            if act == "feed_remove":
                return eco_sites.feed_remove(args.get("feed_url") or args.get("url") or args.get("id"))
            if act == "sync":
                return eco_sites.sync_feeds(feed_url=args.get("feed_url") or args.get("url"), yes=bool(args.get("yes")), enable=bool(args.get("enable")), force=bool(args.get("force")), timeout=float(args.get("timeout") or 20))
            if act == "rollback":
                return eco_sites.rollback_last_sync(yes=bool(args.get("yes")))
            if act == "import_pack":
                return eco_sites.pack_import(args.get("source") or args.get("path"), yes=bool(args.get("yes")), enable=bool(args.get("enable")), force=bool(args.get("force")), timeout=float(args.get("timeout") or 20))
            if act == "export_pack":
                ids = args.get("ids")
                if isinstance(ids, str):
                    ids = [x.strip() for x in ids.split(",") if x.strip()]
                return eco_sites.pack_export(out=args.get("out"), ids=ids)
            if act == "feedback_collect":
                return eco_feedback.collect_from_journal(days=int(args.get("days") or 14), dry_run=bool(args.get("dry_run")))
            if act == "feedback_add":
                return eco_feedback.feedback_add(args.get("site"), args.get("kind"), note=args.get("note") or "", details=args.get("details"))
            if act == "feedback_summary":
                return eco_feedback.signals_summary(site=args.get("site"), limit=int(args.get("limit") or 20))
            if act == "propose":
                return eco_feedback.propose(args.get("site"), base_rule_id=args.get("base"), patch=args.get("patch"), sets=args.get("sets"), title=args.get("title"), note=args.get("note") or "")
            if act == "proposals":
                return eco_feedback.list_proposals(status=args.get("status"), limit=int(args.get("limit") or 50))
            if act == "proposal_show":
                return eco_feedback.inspect_proposal(args.get("id"))
            if act == "proposal_edit":
                return eco_feedback.edit_proposal(args.get("id"), patch=args.get("patch"), sets=args.get("sets"), note=args.get("note"))
            if act == "approve":
                return eco_feedback.review_proposal(args.get("id"), approve=True, note=args.get("note") or "")
            if act == "reject":
                return eco_feedback.review_proposal(args.get("id"), approve=False, note=args.get("note") or "")
            if act == "publish":
                return eco_feedback.export_proposal(args.get("id"), out=args.get("out"))
            return {"ok": False, "code": "ECO_UNKNOWN_ACTION", "error": f"未知 browser_ecosystem action: {act}"}
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "code": "ECO_MCP_ERROR", "error": f"{type(e).__name__}: {e}", "hint": "browser_ecosystem action=status/feedback_summary 排查；详见 docs/ECOSYSTEM.md"}
    return None


HANDLERS = { 'browser_open': _handle_browser_session, 'browser_close': _handle_browser_session, 'browser_sessions': _handle_browser_session, 'browser_back': _handle_browser_session,
    'browser_download': _handle_browser_session, 'browser_fetch': _handle_browser_actions, 'browser_goto': _handle_browser_actions, 'browser_snapshot': _handle_browser_actions,
    'browser_click': _handle_browser_actions, 'browser_hover': _handle_browser_actions, 'browser_hold': _handle_browser_actions, 'browser_drag': _handle_browser_actions,
    'browser_select': _handle_browser_actions, 'browser_upload': _handle_browser_actions, 'browser_fill': _handle_browser_actions, 'browser_type': _handle_browser_actions,
    'browser_dialog': _handle_browser_actions, 'browser_downloads': _handle_browser_actions, 'browser_netlog': _handle_browser_actions, 'browser_cookies': _handle_browser_actions,
    'browser_press': _handle_browser_actions, 'browser_scroll': _handle_browser_actions, 'browser_wait': _handle_browser_actions, 'browser_text': _handle_browser_actions,
    'browser_eval': _handle_browser_actions, 'browser_wait_clear': _handle_browser_actions, 'browser_screenshot': _handle_browser_actions, 'browser_tabs': _handle_browser_actions,
    'browser_captcha': _handle_browser_actions, 'browser_export_state': _handle_browser_actions, 'browser_import_state': _handle_browser_actions, 'browser_export_cookies': _handle_browser_actions,
    'profile_list': _handle_profile_proxy, 'profile_create': _handle_profile_proxy, 'profile_delete': _handle_profile_proxy, 'profile_show': _handle_profile_proxy,
    'profile_set': _handle_profile_proxy, 'proxy_list': _handle_profile_proxy, 'proxy_add': _handle_profile_proxy, 'proxy_import': _handle_profile_proxy, 'proxy_remove': _handle_profile_proxy, 'proxy_enable': _handle_profile_proxy,
    'proxy_disable': _handle_profile_proxy, 'proxy_test': _handle_profile_proxy, 'proxy_rotate': _handle_profile_proxy, 'proxy_mode': _handle_profile_proxy, 'proxy_pull': _handle_profile_proxy, 'browser_guard': _handle_services_core,
    'browser_fingerprint': _handle_services_core, 'browser_engine': _handle_services_core, 'browser_confirm': _handle_services_core, 'browser_telemetry': _handle_services_core,
    'browser_dataset': _handle_services_core, 'browser_textml': _handle_textml, 'browser_batch': _handle_workflows_mcp,
    'browser_route': _handle_workflows_mcp, 'browser_pipeline': _handle_workflows_mcp, 'browser_mode': _handle_mode_privacy_prefs, 'browser_trust': _handle_mode_privacy_prefs,
    'browser_privacy': _handle_mode_privacy_prefs, 'browser_preferences': _handle_mode_privacy_prefs, 'browser_plugin': _handle_plugin, 'browser_manage': _handle_manage, 'browser_ecosystem': _handle_ecosystem, }
