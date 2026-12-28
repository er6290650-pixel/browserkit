"""CLI route memory commands."""
import json
from .. import batch, client, route
from .workflows import _read_flow_text


def _route_error_dict(e):
    out = {"ok": False, "code": e.code, "error": e.message}
    if e.hint:
        out["hint"] = e.hint
    return out


def _route_parse_vars(arg_list):
    from .. import script as script_mod
    pairs, err = script_mod.parse_arg_pairs(list(arg_list or []))
    if err:
        return None, err
    out = {}
    for k, v in (pairs or {}).items():
        if k in ("u", "url", "id", "index"):
            return None, f"--var 不能覆盖保留变量 {k}（u/url/id/index）"
        try:
            out[k] = json.loads(v)
        except Exception:
            out[k] = v
    return out, None


def _route_run_once(route_obj, *, url, profile, extra_vars, compact=True):
    """执行一条路线并返回 batch 结果（异常也归一化为失败结果，便于记一次失败样本）。"""
    spec = route.batch_spec_for_route(route_obj, profile=profile, url=url,
                                      extra_vars=extra_vars, compact=compact)
    v = route.validate_batch_spec(spec)
    if not v.get("ok"):
        return {"ok": False, "code": "ROUTE_STEPS_INVALID", "errors": v.get("errors") or [],
                "duration_ms": 0.0, "steps": [], "executed": 0}, spec
    try:
        res = client.api_batch(v["spec"], timeout=batch.http_timeout(v["spec"]))
    except Exception as e:  # noqa: BLE001
        res = {"ok": False, "code": "ROUTE_DAEMON_ERROR",
               "error": f"调用浏览器守护进程失败: {type(e).__name__}: {str(e)[:200]}",
               "duration_ms": 0.0, "steps": [], "executed": 0}
    if not isinstance(res, dict):
        res = {"ok": False, "code": "ROUTE_BAD_RESPONSE", "error": "daemon 返回了非对象响应",
               "duration_ms": 0.0, "steps": [], "executed": 0}
    return res, v["spec"]


def _cmd_route(args):
    """Geodesic Route Memory：探索 -> 独立校验 -> 奖励 -> 持久化 -> UCB 复用。"""
    from urllib.parse import urlsplit
    from ..url_guard import validate_navigation_url
    sub = getattr(args, "route_cmd", None) or "list"
    try:
        if sub == "policy":
            psub = getattr(args, "policy_cmd", None) or "show"
            if psub == "show":
                from ..route_policy import show_policy
                return show_policy()
            if psub == "evaluate":
                req = {"action": "policy_evaluate", "dataset": getattr(args, "dataset", None),
                       "baseline": getattr(args, "baseline", None),
                       "bootstrap": getattr(args, "bootstrap", None),
                       "seed": getattr(args, "seed", None),
                       "apply": bool(getattr(args, "apply", False)),
                       "yes": bool(getattr(args, "yes", False))}
                raw_strats = getattr(args, "strategies", None)
                if raw_strats:
                    req["strategies"] = [x.strip() for x in str(raw_strats).split(",") if x.strip()]
                guard = {}
                for flag, key in (("min_samples", "min_samples"),
                                  ("min_reward_improvement", "min_reward_improvement"),
                                  ("min_success_delta", "min_success_delta"),
                                  ("max_eval_warnings", "max_eval_warnings")):
                    val = getattr(args, flag, None)
                    if val is not None:
                        guard[key] = val
                if getattr(args, "no_significant", False):
                    guard["require_significant"] = False
                if getattr(args, "allow_drift", False):
                    guard["require_no_drift"] = False
                if guard:
                    req["guardrails"] = guard
                from ..route_policy import evaluate_guardrails
                return evaluate_guardrails(req)
            if psub == "promote":
                from ..route_policy import handle_action
                return handle_action("policy_promote", {
                    "strategy": getattr(args, "strategy", None),
                    "reason": getattr(args, "reason", "") or "manual promote",
                    "yes": bool(getattr(args, "yes", False)),
                })
            if psub == "rollback":
                from ..route_policy import handle_action
                return handle_action("policy_rollback", {
                    "reason": getattr(args, "reason", "") or "manual rollback",
                    "yes": bool(getattr(args, "yes", False)),
                })
            return {"ok": False, "code": "USAGE", "error": f"未知 route policy 子命令: {psub}"}
        if sub == "evaluate":
            req = {"action": "evaluate", "dataset": getattr(args, "dataset", None),
                   "baseline": getattr(args, "baseline", None),
                   "bootstrap": getattr(args, "bootstrap", None),
                   "seed": getattr(args, "seed", None)}
            raw_strats = getattr(args, "strategies", None)
            if raw_strats:
                req["strategies"] = [x.strip() for x in str(raw_strats).split(",") if x.strip()]
            return route.evaluate_routes(req)
        if sub == "assign":
            return route.assign_variant({"unit": getattr(args, "unit", None),
                                         "variants": getattr(args, "variants", None),
                                         "salt": getattr(args, "salt", None)})
        strategy = route.normalize_strategy(getattr(args, "strategy", None)); seed = getattr(args, "seed", None)
        if sub in ("community", "share"): return route.route_community_cli(args, sub)
        if sub == "traces":
            payload = {"action": "traces"}
            if getattr(args, "profile", None):
                payload["profile"] = args.profile
            if getattr(args, "limit", None) is not None:
                payload["limit"] = args.limit
            return route.mark_experimental(client.api_route(payload), strategy)
        if sub == "strategies":
            return route.strategies_info()
        if sub == "distill":
            payload = {"action": "distill", "intent": route.normalize_intent(args.intent),
                       "strategy": strategy}
            if seed is not None:
                payload["seed"] = seed
            for k in ("trace_id", "url", "route_id", "host", "path_prefix", "name", "profile"):
                v = getattr(args, k, None)
                if v is not None:
                    payload[k] = v
            verify_raw = None
            if getattr(args, "verify_file", None):
                vt, verr2 = _read_flow_text(args.verify_file)
                if verr2:
                    return {"ok": False, "code": "FILE_READ_FAILED", "error": verr2}
                try:
                    verify_raw = json.loads(vt)
                except Exception as e:  # noqa: BLE001
                    return {"ok": False, "code": "ROUTE_BAD_VERIFY", "error": f"verify 文件不是合法 JSON: {str(e)[:200]}",
                            "hint": '例：{"require_ok":true,"text_contains":["价格"]}'}
            elif getattr(args, "verify", None):
                try:
                    verify_raw = json.loads(args.verify)
                except Exception as e:  # noqa: BLE001
                    return {"ok": False, "code": "ROUTE_BAD_VERIFY", "error": f"verify 不是合法 JSON: {str(e)[:200]}",
                            "hint": '例：{"require_ok":true,"text_contains":["价格"]}'}
            if verify_raw is not None:
                payload["verify"] = verify_raw
            extra_vars, verr = _route_parse_vars(getattr(args, "var", []))
            if verr:
                return {"ok": False, "code": "ROUTE_BAD_VAR", "error": verr}
            if extra_vars:
                payload["vars"] = extra_vars
            for k in ("max_seconds", "max_steps"):
                v = getattr(args, k, None)
                if v is not None:
                    payload[k] = v
            for k in ("no_learn", "dry_run", "compact"):
                if getattr(args, k, False):
                    payload[k] = True
            return route.mark_experimental(client.api_route(payload, timeout=None), strategy)
        if sub == "list":
            doc = route.load_store()
            total_by_intent: dict[str, int] = {}
            for r in doc["routes"].values():
                key = str(r.get("intent") or "").casefold()
                total_by_intent[key] = total_by_intent.get(key, 0) + route._normalize_stats(r.get("stats"))["trials"]
            want = getattr(args, "intent", None)
            routes_out = []
            for r in sorted(doc["routes"].values(), key=lambda x: (str(x.get("intent") or ""), str(x.get("id") or ""))):
                if want and str(r.get("intent") or "").casefold() != str(want).strip().casefold():
                    continue
                total = total_by_intent.get(str(r.get("intent") or "").casefold(), 0)
                routes_out.append(route.route_summary(r, total, strategy=strategy,
                                                      context={"intent": r.get("intent") or "", "url": ""}))
            return route.mark_experimental({
                "ok": True, "mode": "route", "path": route.store_path(), "count": len(routes_out),
                "routes": routes_out, "strategy": strategy,
                "hint": ("首次用 bk route run --intent <意图> --url <url> --steps-file <steps.json> 探索；"
                         "成功后自动固化，后续直接 bk route run。全部路线学习能力为实验性功能，"
                         "可用 --strategy 切换（bk route strategies 查看）。"),
            }, strategy)
        if sub == "show":
            doc = route.load_store()
            rid = route.normalize_id(args.route_id)
            r = doc["routes"].get(rid)
            if not r:
                raise route.RouteError("ROUTE_NOT_FOUND", f"找不到路线: {rid}", "bk route list 查看已有路线。")
            total = route._domain_trials(doc, r.get("intent") or "")
            out = route.route_summary(r, total, include_steps=True, strategy=strategy,
                                      context={"intent": r.get("intent") or "", "url": ""})
            out.update({"ok": True, "mode": "route", "path": route.store_path(), "strategy": strategy})
            return route.mark_experimental(out, strategy)
        if sub == "explain":
            doc = route.load_store()
            intent = route.normalize_intent(args.intent)
            sel = route.select_route(doc, intent, args.url or "", route_id=getattr(args, "route_id", None),
                                     strategy=strategy, seed=seed)
            out = {"ok": True, "mode": "route", "intent": intent, "url": args.url,
                   "selected": sel["selected"], "candidates": sel["candidates"],
                   "strategy": strategy, "explore_choice": sel.get("explore_choice")}
            if sel.get("policy"):
                out["policy"] = sel["policy"]
            if not sel["selected"]:
                out["hint"] = "当前上下文没有匹配路线；用 bk route run --steps-file 探索一次即可固化。"
            return route.mark_experimental(out, strategy)
        if sub == "remove":
            if not getattr(args, "yes", False):
                return route.mark_experimental({"ok": False, "code": "CONFIRM_REQUIRED",
                                                "error": "route remove 会删除路线及其统计；确认请加 --yes"}, strategy)
            with route.store_lock():
                doc = route.load_store()
                removed = route.remove_route(doc, args.route_id)
                route.save_store(doc)
            return route.mark_experimental({"ok": True, "mode": "route",
                                            "removed": route.route_summary(removed, 0, strategy=strategy),
                                            "path": route.store_path()}, strategy)
        if sub == "reset":
            if not getattr(args, "yes", False):
                return route.mark_experimental({"ok": False, "code": "CONFIRM_REQUIRED",
                                                "error": "route reset 会清零该路线的学习统计；确认请加 --yes"}, strategy)
            with route.store_lock():
                doc = route.load_store()
                rid = route.normalize_id(args.route_id)
                r = doc["routes"].get(rid)
                if not r:
                    raise route.RouteError("ROUTE_NOT_FOUND", f"找不到路线: {rid}", "bk route list 查看已有路线。")
                route.reset_stats(r)
                route.save_store(doc)
            return route.mark_experimental({"ok": True, "mode": "route",
                                            "route": route.route_summary(r, route._domain_trials(doc, r.get("intent") or ""),
                                                                         strategy=strategy),
                                            "path": route.store_path()}, strategy)
        if sub != "run":
            return route.mark_experimental({"ok": False, "code": "USAGE",
                                            "error": f"未知 route 子命令: {sub}",
                                            "hint": "bk route strategies/list/show/explain/run/distill/traces/evaluate/assign/policy/remove/reset"}, strategy)
        intent = route.normalize_intent(args.intent)
        try:
            url = validate_navigation_url(str(args.url).strip(), allow_local_file=False)
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "code": "ROUTE_INVALID_URL", "error": str(e)[:200],
                    "hint": "route run 只接受 http/https URL。"}
        extra_vars, verr = _route_parse_vars(getattr(args, "var", []))
        if verr:
            return {"ok": False, "code": "ROUTE_BAD_VAR", "error": verr,
                    "hint": "例：--var query=耳机 --var limit=20"}
        profile = getattr(args, "profile", None) or "default"
        dry_run = bool(getattr(args, "dry_run", False))
        steps_file = getattr(args, "steps_file", None)
        doc = route.load_store()
        context = {"intent": intent, "url": url}

        if steps_file:
            # 探索模式：用本次显式步骤执行；独立校验通过且非 --no-learn 时固化/更新路线。
            text, err = _read_flow_text(steps_file)
            if err:
                return {"ok": False, "code": "FILE_READ_FAILED", "error": err}
            try:
                raw = json.loads(text)
            except Exception as e:  # noqa: BLE001
                return {"ok": False, "code": "INVALID_JSON", "error": f"步骤文件不是合法 JSON: {str(e)[:200]}",
                        "hint": "步骤文件可以是步骤数组，或含 steps 的对象。"}
            steps = raw.get("steps") if isinstance(raw, dict) else raw
            try:
                verify_raw = None
                if getattr(args, "verify_file", None):
                    vt, verr2 = _read_flow_text(args.verify_file)
                    if verr2:
                        return {"ok": False, "code": "FILE_READ_FAILED", "error": verr2}
                    verify_raw = json.loads(vt)
                elif getattr(args, "verify", None):
                    verify_raw = json.loads(args.verify)
                elif isinstance(raw, dict) and raw.get("verify") is not None:
                    verify_raw = raw.get("verify")
                verify = route.normalize_verify(verify_raw or {})
            except Exception as e:  # noqa: BLE001
                if isinstance(e, route.RouteError):
                    return _route_error_dict(e)
                return {"ok": False, "code": "ROUTE_BAD_VERIFY", "error": f"verify 不是合法 JSON/对象: {str(e)[:200]}",
                        "hint": '例：--verify \'{"require_ok":true,"min_text_chars":50}\''}
            host = getattr(args, "host", None)
            if host is None:
                host = (urlsplit(url).hostname or "").lower()
            else:
                host = str(host).strip().lower()
            path_prefix = getattr(args, "path_prefix", None)
            match = route.normalize_match({"host": host} if host else {})
            if path_prefix:
                match = route.normalize_match({**match, "path_prefix": path_prefix})
            rid = (route.normalize_id(args.route_id) if getattr(args, "route_id", None)
                   else route.make_route_id(intent, host, path_prefix or ""))
            existing = doc["routes"].get(rid)
            cand = {
                "id": rid, "intent": intent, "name": getattr(args, "name", None) or (existing or {}).get("name") or f"{intent} @ {host or 'any'}",
                "match": match, "steps": steps, "verify": verify,
                "max_seconds": getattr(args, "max_seconds", None) or (existing or {}).get("max_seconds") or route.DEFAULT_MAX_SECONDS,
                "max_steps": getattr(args, "max_steps", None) or (existing or {}).get("max_steps") or route.DEFAULT_MAX_STEPS,
                "source": "learned",
            }
            route_obj = route.normalize_route(cand, existing=existing)
            spec = route.batch_spec_for_route(route_obj, profile=profile, url=url, extra_vars=extra_vars)
            if dry_run:
                v = route.validate_batch_spec(spec)
                if not v.get("ok"):
                    return route.mark_experimental({"ok": False, "code": "ROUTE_STEPS_INVALID",
                                                    "errors": v.get("errors") or []}, strategy)
                plan = dict(v["plan"])
                plan.update({"ok": True, "mode": "route", "dry_run": True, "learn": True,
                             "route": {"id": rid, "intent": intent, "match": route_obj["match"], "verify": route_obj["verify"]},
                             "would_create": existing is None, "strategy": strategy})
                return route.mark_experimental(plan, strategy)
            res, _ = _route_run_once(route_obj, url=url, profile=profile, extra_vars=extra_vars)
            verification = route.verify_result(route_obj["verify"], res)
            cost = route.compute_cost(res)
            learned = bool(verification["ok"] and not bool(getattr(args, "no_learn", False)))
            if learned:
                with route.store_lock():
                    doc = route.load_store()
                    route_obj = route.normalize_route(cand, existing=doc["routes"].get(rid))
                    route.update_stats(route_obj, verified=True, cost=cost, context=context)
                    doc["routes"][rid] = route_obj
                    route.save_store(doc)
            out = dict(res)
            total = route._domain_trials(doc, intent)
            out["mode"] = "route"
            out["strategy"] = strategy
            out["route"] = {"id": rid, "intent": intent, "name": route_obj["name"], "source": route_obj["source"],
                            "match": route_obj["match"], "verify": route_obj["verify"], "revision": route_obj["revision"],
                            "policy": route.policy_explain(route_obj, total, strategy=strategy, context=context),
                            "stats": route._normalize_stats(route_obj["stats"])}
            out["verification"] = verification
            out["cost"] = cost
            out["reward"] = cost["success_reward"] if verification["ok"] else 0.0
            out["learned"] = learned
            out["stats_updated"] = learned
            out["path"] = route.store_path()
            if not verification["ok"]:
                out["ok"] = False
                out["code"] = "ROUTE_LEARN_FAILED"
                out["batch_ok"] = res.get("ok")
                out["batch_code"] = res.get("code")
                out["error"] = f"探索步骤未通过独立校验（{verification['reason']}）；未固化路线"
                out["hint"] = "查看 verification.checks 与 batch 步骤回执，修正步骤/verify 后重新 --steps-file 探索；失败样本未写入路线库。"
            else:
                out["hint"] = (f"已学习并固化路线 {rid}；后续同上下文直接运行 bk route run --intent {intent} --url <url> 即可复用。"
                               + ("（--no-learn：本次未保存）" if getattr(args, "no_learn", False) else ""))
            return route.mark_experimental(out, strategy)

        # 复用模式：从路线库按所选策略选择（默认成本感知 UCB）
        sel, community_meta = route.select_with_community(doc, intent, url, route_id=getattr(args, "route_id", None),
                                   strategy=strategy, seed=seed, local_path=route.store_path())
        if not sel.get("route"):
            return route.mark_experimental({"ok": False, "code": "ROUTE_NOT_FOUND",
                                            "error": f"没有匹配 intent={intent!r} 且 URL 对应 host 的路线",
                                            "intent": intent, "url": url, "strategy": strategy,
                                            "hint": "首次先探索并固化：bk route run --intent <意图> --url <url> --steps-file <steps.json>；"
                                                    "或确认 --intent / --route-id / 目标 host。"}, strategy)
        route_obj = sel["route"]
        rid = route_obj["id"]
        spec = route.batch_spec_for_route(route_obj, profile=profile, url=url, extra_vars=extra_vars)
        if dry_run:
            v = route.validate_batch_spec(spec)
            if not v.get("ok"):
                return route.mark_experimental({"ok": False, "code": "ROUTE_STEPS_INVALID",
                                                "errors": v.get("errors") or []}, strategy)
            plan = dict(v["plan"])
            plan.update({"ok": True, "mode": "route", "dry_run": True, "learn": False,
                         "strategy": strategy,
                         "route": {"id": rid, "name": route_obj.get("name"), "match": route_obj.get("match"),
                                   "verify": route_obj.get("verify")},
                         "selection": {"selected": sel["selected"], "policy": sel["policy"],
                                       "candidates": sel["candidates"], "strategy": strategy, "community_used": bool(community_meta), "community": community_meta,
                                       "explore_choice": sel.get("explore_choice")}})
            return route.mark_experimental(plan, strategy)
        res, _ = _route_run_once(route_obj, url=url, profile=profile, extra_vars=extra_vars)
        verification = route.verify_result(route_obj["verify"], res)
        cost = route.compute_cost(res)
        # 会话未打开属于调用前置条件缺失，不是路线本身失败：不计学习样本、不降权。
        skip_stats = res.get("code") == "NOT_OPEN"
        if not skip_stats:
            with route.store_lock():
                doc = route.load_store()
                target = doc["routes"].get(rid)
                if target is None:
                    target = route_obj
                    doc["routes"][rid] = target
                route.update_stats(target, verified=bool(verification["ok"]), cost=cost,
                                   error=None if verification["ok"] else verification["reason"], context=context)
                route.save_store(doc)
                route_obj = target
        total = route._domain_trials(doc, intent)
        out = dict(res)
        out["mode"] = "route"
        out["strategy"] = strategy
        out["route"] = {"id": rid, "intent": route_obj["intent"], "name": route_obj["name"],
                        "source": route_obj.get("source"), "match": route_obj.get("match"),
                        "verify": route_obj.get("verify"), "revision": route_obj.get("revision"),
                        "policy_before": sel["policy"],
                        "policy_after": route.policy_explain(route_obj, total, strategy=strategy, context=context),
                        "stats": route._normalize_stats(route_obj["stats"])}
        out["selection"] = {"selected": sel["selected"], "candidates": sel["candidates"],
                            "strategy": strategy, "community_used": bool(community_meta), "community": community_meta, "explore_choice": sel.get("explore_choice")}
        out["verification"] = verification
        out["cost"] = cost
        out["reward"] = cost["success_reward"] if verification["ok"] else 0.0
        out["learned"] = False
        out["stats_updated"] = not skip_stats; out["community_used"] = bool(community_meta)
        out["path"] = route.store_path()
        if not skip_stats:
            info = route.log_run_decision(route.store_path(), intent=intent, url=url, route_id=rid,
                                          strategy=strategy, verified=bool(verification["ok"]),
                                          reward=out["reward"], cost=cost, selection=out["selection"],
                                          route_id_forced=bool(getattr(args, "route_id", None)))
            out["decision_logged"] = bool(info)
            if info:
                out["decision_log"] = {"path": info["path"], "propensity": info["propensity"],
                                       "propensity_method": info["propensity_method"]}
        if not verification["ok"]:
            out["ok"] = False
            out["code"] = "ROUTE_VERIFY_FAILED" if res.get("ok") else (res.get("code") or "ROUTE_EXEC_FAILED")
            out["batch_ok"] = res.get("ok")
            out["batch_code"] = res.get("code")
            if skip_stats:
                out["error"] = "profile 未打开（NOT_OPEN）；未执行路线，也未计入学习统计"
                out["hint"] = f"先打开 profile：bk open {profile} --headless --url about:blank，再重试 bk route run。"
            else:
                out["error"] = f"路线 {rid} 未通过独立校验（{verification['reason']}）；已记失败并降权"
                out["hint"] = ("查看 verification.checks 与 batch 步骤回执；站点变更时用 "
                               "bk route run --intent ... --url ... --steps-file 重新探索更新路线，或 bk route explain 查看候选。")
        else:
            out["hint"] = (f"路线 {rid} 执行成功并通过独立校验；已更新奖励统计"
                           f"（cost_norm={cost['cost_norm']}, reward={out['reward']}，strategy={strategy}）。")
        return route.mark_experimental(out, strategy)
    except route.RouteError as e:
        return route.mark_experimental(_route_error_dict(e))
    except Exception as e:  # noqa: BLE001
        return route.mark_experimental({"ok": False, "code": "ROUTE_CLI_ERROR", "error": f"{type(e).__name__}: {e}",
                                        "hint": "bk route list / bk route explain 排查；详见 docs/ROUTE.md"})
