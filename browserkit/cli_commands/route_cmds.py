"""Route CLI command implementations (split from route.py to keep functions small)."""
import json

from .. import client, route
from .route import _route_error_dict, _route_parse_vars, _route_run_once
from .workflows import _read_flow_text


def _route_policy_cmd(args):
    psub = getattr(args, "policy_cmd", None) or "show"
    if psub == "show":
        from ..route_policy import show_policy
        return show_policy()
    if psub == "evaluate":
        req = {"action": "policy_evaluate", "dataset": getattr(args, "dataset", None), "baseline": getattr(args, "baseline", None), "bootstrap": getattr(args, "bootstrap", None),
               "seed": getattr(args, "seed", None), "apply": bool(getattr(args, "apply", False)), "yes": bool(getattr(args, "yes", False))}
        raw = getattr(args, "strategies", None)
        if raw:
            req["strategies"] = [x.strip() for x in str(raw).split(",") if x.strip()]
        guard = {}
        for key in ("min_samples", "min_reward_improvement", "min_success_delta", "max_eval_warnings"):
            val = getattr(args, key, None)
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
        return handle_action("policy_promote", { "strategy": getattr(args, "strategy", None), "reason": getattr(args, "reason", "") or "manual promote", "yes": bool(getattr(args, "yes", False)), })
    if psub == "rollback":
        from ..route_policy import handle_action
        return handle_action("policy_rollback", { "reason": getattr(args, "reason", "") or "manual rollback", "yes": bool(getattr(args, "yes", False)), })
    return {"ok": False, "code": "USAGE", "error": f"未知 route policy 子命令: {psub}"}


def _route_eval_assign(args, sub):
    req = {"action": "evaluate", "dataset": getattr(args, "dataset", None), "baseline": getattr(args, "baseline",
        None), "bootstrap": getattr(args, "bootstrap", None), "seed": getattr(args, "seed", None)}
    raw = getattr(args, "strategies", None)
    if raw:
        req["strategies"] = [x.strip() for x in str(raw).split(",") if x.strip()]
    if sub == "evaluate":
        return route.evaluate_routes(req)
    return route.assign_variant({"unit": getattr(args, "unit", None), "variants": getattr(args, "variants", None), "salt": getattr(args, "salt", None)})


def _route_traces(args, strategy):
    payload = {"action": "traces"}
    if getattr(args, "profile", None):
        payload["profile"] = args.profile
    if getattr(args, "limit", None) is not None:
        payload["limit"] = args.limit
    return route.mark_experimental(client.api_route(payload), strategy)


def _route_distill(args, strategy, seed):
    payload = {"action": "distill", "intent": route.normalize_intent(args.intent), "strategy": strategy}
    if seed is not None:
        payload["seed"] = seed
    for k in ("trace_id", "url", "route_id", "host", "path_prefix", "name", "profile"):
        v = getattr(args, k, None)
        if v is not None:
            payload[k] = v
    verify_raw, err = _route_read_verify(args, None)
    if err:
        return err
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


def _route_read_verify(args, raw_obj):
    """Read --verify-file/--verify (or embedded verify in steps object); return (obj, error)."""
    verify_raw = None
    try:
        if getattr(args, "verify_file", None):
            vt, verr = _read_flow_text(args.verify_file)
            if verr:
                return None, {"ok": False, "code": "FILE_READ_FAILED", "error": verr}
            verify_raw = json.loads(vt)
        elif getattr(args, "verify", None):
            verify_raw = json.loads(args.verify)
        elif isinstance(raw_obj, dict) and raw_obj.get("verify") is not None:
            verify_raw = raw_obj.get("verify")
    except Exception as e:  # noqa: BLE001
        return None, {"ok": False, "code": "ROUTE_BAD_VERIFY", "error": f"verify 不是合法 JSON: {str(e)[:200]}", "hint": '例：{"require_ok":true,"text_contains":["价格"]}'}
    return verify_raw, None


def _route_list(args, strategy):
    doc = route.load_store()
    total_by_intent = {}
    for r in doc["routes"].values():
        key = str(r.get("intent") or "").casefold()
        total_by_intent[key] = total_by_intent.get(key, 0) + route._normalize_stats(r.get("stats"))["trials"]
    want = getattr(args, "intent", None)
    routes_out = []
    for r in sorted(doc["routes"].values(), key=lambda x: (str(x.get("intent") or ""), str(x.get("id") or ""))):
        if want and str(r.get("intent") or "").casefold() != str(want).strip().casefold():
            continue
        total = total_by_intent.get(str(r.get("intent") or "").casefold(), 0)
        routes_out.append(route.route_summary(r, total, strategy=strategy, context={"intent": r.get("intent") or "", "url": ""}))
    return route.mark_experimental({ "ok": True, "mode": "route", "path": route.store_path(), "count": len(routes_out),
        "routes": routes_out, "strategy": strategy, "hint": ("首次用 bk route run --intent <意图> --url <url> --steps-file <steps.json> 探索；" "成功后自动固化，后续直接 bk route run。全部路线学习能力为实验性功能，" "可用 --strategy 切换（bk route strategies 查看）。"),
            }, strategy)


def _route_show(args, strategy):
    doc = route.load_store()
    rid = route.normalize_id(args.route_id)
    r = doc["routes"].get(rid)
    if not r:
        raise route.RouteError("ROUTE_NOT_FOUND", f"找不到路线: {rid}", "bk route list 查看已有路线。")
    total = route._domain_trials(doc, r.get("intent") or "")
    out = route.route_summary(r, total, include_steps=True, strategy=strategy, context={"intent": r.get("intent") or "", "url": ""})
    out.update({"ok": True, "mode": "route", "path": route.store_path(), "strategy": strategy})
    return route.mark_experimental(out, strategy)


def _route_explain(args, strategy, seed):
    doc = route.load_store()
    intent = route.normalize_intent(args.intent)
    sel = route.select_route(doc, intent, args.url or "", route_id=getattr(args, "route_id", None), strategy=strategy, seed=seed)
    out = {"ok": True, "mode": "route", "intent": intent, "url": args.url, "selected": sel["selected"],
        "candidates": sel["candidates"], "strategy": strategy, "explore_choice": sel.get("explore_choice")}
    if sel.get("policy"):
        out["policy"] = sel["policy"]
    if not sel["selected"]:
        out["hint"] = "当前上下文没有匹配路线；用 bk route run --steps-file 探索一次即可固化。"
    return route.mark_experimental(out, strategy)


def _route_remove_reset(args, sub, strategy):
    what = "会删除路线及其统计" if sub == "remove" else "会清零该路线的学习统计"
    if not getattr(args, "yes", False):
        return route.mark_experimental({"ok": False, "code": "CONFIRM_REQUIRED", "error": f"route {sub} {what}；确认请加 --yes"}, strategy)
    with route.store_lock():
        doc = route.load_store()
        if sub == "remove":
            removed = route.remove_route(doc, args.route_id)
            route.save_store(doc)
            return route.mark_experimental({"ok": True, "mode": "route", "removed": route.route_summary(removed, 0, strategy=strategy), "path": route.store_path()}, strategy)
        rid = route.normalize_id(args.route_id)
        r = doc["routes"].get(rid)
        if not r:
            raise route.RouteError("ROUTE_NOT_FOUND", f"找不到路线: {rid}", "bk route list 查看已有路线。")
        route.reset_stats(r)
        route.save_store(doc)
    return route.mark_experimental({"ok": True, "mode": "route", "route": route.route_summary(r, route._domain_trials(doc,
        r.get("intent") or ""), strategy=strategy), "path": route.store_path()}, strategy)


def _route_read_steps(args):
    text, err = _read_flow_text(args.steps_file)
    if err:
        return None, None, {"ok": False, "code": "FILE_READ_FAILED", "error": err}
    try:
        raw = json.loads(text)
    except ValueError as e:
        return None, None, {"ok": False, "code": "INVALID_JSON", "error": f"步骤文件不是合法 JSON: {str(e)[:200]}", "hint": "步骤文件可以是步骤数组，或含 steps 的对象。"}
    steps = raw.get("steps") if isinstance(raw, dict) else raw
    return raw, steps, None


def _route_explore(args, intent, url, profile, dry_run, steps_file, extra_vars, strategy):
    from urllib.parse import urlsplit
    doc = route.load_store()
    context = {"intent": intent, "url": url}
    raw, steps, serr = _route_read_steps(args)
    if serr:
        return serr
    verify_raw, verr = _route_read_verify(args, raw)
    if verr:
        return verr
    try:
        verify = route.normalize_verify(verify_raw or {})
    except Exception as e:  # noqa: BLE001
        if isinstance(e, route.RouteError):
            return _route_error_dict(e)
        return {"ok": False, "code": "ROUTE_BAD_VERIFY", "error": f"verify 不是合法 JSON/对象: {str(e)[:200]}", "hint": '例：--verify \'{"require_ok":true,"min_text_chars":50}\''}
    host = getattr(args, "host", None)
    host = (urlsplit(url).hostname or "").lower() if host is None else str(host).strip().lower()
    path_prefix = getattr(args, "path_prefix", None)
    match = route.normalize_match({"host": host} if host else {})
    if path_prefix:
        match = route.normalize_match({**match, "path_prefix": path_prefix})
    rid = (route.normalize_id(args.route_id) if getattr(args, "route_id", None) else route.make_route_id(intent, host, path_prefix or ""))
    existing = doc["routes"].get(rid)
    cand = _route_candidate(args, rid, intent, host, match, steps, verify, existing)
    route_obj = route.normalize_route(cand, existing=existing)
    spec = route.batch_spec_for_route(route_obj, profile=profile, url=url, extra_vars=extra_vars)
    if dry_run:
        return _route_explore_dry_run(spec, rid, intent, route_obj, existing, strategy)
    res, _ = _route_run_once(route_obj, url=url, profile=profile, extra_vars=extra_vars)
    return _route_explore_finish(args, res, cand, rid, intent, route_obj, doc, context, strategy)


def _route_candidate(args, rid, intent, host, match, steps, verify, existing):
    return { "id": rid, "intent": intent, "name": getattr(args, "name", None) or (existing or {}).get("name") or f"{intent} @ {host or 'any'}", "match": match, "steps": steps, "verify": verify,
        "max_seconds": getattr(args, "max_seconds", None) or (existing or {}).get("max_seconds") or route.DEFAULT_MAX_SECONDS,
        "max_steps": getattr(args, "max_steps", None) or (existing or {}).get("max_steps") or route.DEFAULT_MAX_STEPS, "source": "learned", }


def _route_explore_dry_run(spec, rid, intent, route_obj, existing, strategy):
    v = route.validate_batch_spec(spec)
    if not v.get("ok"):
        return route.mark_experimental({"ok": False, "code": "ROUTE_STEPS_INVALID", "errors": v.get("errors") or []}, strategy)
    plan = dict(v["plan"])
    plan.update({"ok": True, "mode": "route", "dry_run": True, "learn": True, "route": {"id": rid, "intent": intent,
        "match": route_obj["match"], "verify": route_obj["verify"]}, "would_create": existing is None, "strategy": strategy})
    return route.mark_experimental(plan, strategy)


def _route_explore_finish(args, res, cand, rid, intent, route_obj, doc, context, strategy):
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
    total = route._domain_trials(doc, intent)
    out = _route_explore_output(res, route_obj, rid, intent, total, verification, cost, learned, strategy, context)
    if not verification["ok"]:
        out.update({"ok": False, "code": "ROUTE_LEARN_FAILED", "batch_ok": res.get("ok"), "batch_code": res.get("code"), "error": f"探索步骤未通过独立校验（{verification['reason']}）；未固化路线",
                    "hint": "查看 verification.checks 与 batch 步骤回执，修正步骤/verify 后重新 --steps-file 探索；失败样本未写入路线库。"})
    else:
        out["hint"] = (f"已学习并固化路线 {rid}；后续同上下文直接运行 bk route run --intent {intent} --url <url> 即可复用。" + ("（--no-learn：本次未保存）" if getattr(args, "no_learn", False) else ""))
    return route.mark_experimental(out, strategy)


def _route_explore_output(res, route_obj, rid, intent, total, verification, cost, learned, strategy, context):
    out = dict(res)
    out.update({ "mode": "route", "strategy": strategy, "route": {"id": rid, "intent": intent, "name": route_obj["name"], "source": route_obj["source"],
                  "match": route_obj["match"], "verify": route_obj["verify"], "revision": route_obj["revision"], "policy": route.policy_explain(route_obj, total, strategy=strategy, context=context),
                  "stats": route._normalize_stats(route_obj["stats"])}, "verification": verification, "cost": cost,
        "reward": cost["success_reward"] if verification["ok"] else 0.0, "learned": learned, "stats_updated": learned, "path": route.store_path(), })
    return out


def _route_reuse(args, doc, intent, url, profile, extra_vars, dry_run, strategy, seed):
    sel, community_meta = route.select_with_community( doc, intent, url, route_id=getattr(args, "route_id", None), strategy=strategy, seed=seed, local_path=route.store_path())
    if not sel.get("route"):
        return route.mark_experimental({ "ok": False, "code": "ROUTE_NOT_FOUND", "error": f"没有匹配 intent={intent!r} 且 URL 对应 host 的路线", "intent": intent, "url": url, "strategy": strategy,
            "hint": "首次先探索并固化：bk route run --intent <意图> --url <url> --steps-file <steps.json>；" "或确认 --intent / --route-id / 目标 host。"}, strategy)
    route_obj = sel["route"]
    rid = route_obj["id"]
    spec = route.batch_spec_for_route(route_obj, profile=profile, url=url, extra_vars=extra_vars)
    if dry_run:
        return _route_reuse_dry_run(spec, rid, route_obj, sel, community_meta, strategy)
    res, _ = _route_run_once(route_obj, url=url, profile=profile, extra_vars=extra_vars)
    verification = route.verify_result(route_obj["verify"], res)
    cost = route.compute_cost(res)
    skip_stats = res.get("code") == "NOT_OPEN"
    context = {"intent": intent, "url": url}
    if not skip_stats:
        route_obj = _route_record_reuse(route_obj, rid, verification, cost, context, doc)
    total = route._domain_trials(doc, intent)
    out = _route_reuse_output(args, res, route_obj, rid, intent, total, sel, community_meta, verification, cost, skip_stats, url, strategy, context)
    return route.mark_experimental(out, strategy)


def _route_reuse_dry_run(spec, rid, route_obj, sel, community_meta, strategy):
    v = route.validate_batch_spec(spec)
    if not v.get("ok"):
        return route.mark_experimental({"ok": False, "code": "ROUTE_STEPS_INVALID", "errors": v.get("errors") or []}, strategy)
    plan = dict(v["plan"])
    plan.update({"ok": True, "mode": "route", "dry_run": True, "learn": False, "strategy": strategy, "route": {"id": rid,
        "name": route_obj.get("name"), "match": route_obj.get("match"), "verify": route_obj.get("verify")},
                 "selection": {"selected": sel["selected"], "policy": sel["policy"], "candidates": sel["candidates"], "strategy": strategy,
                               "community_used": bool(community_meta), "community": community_meta, "explore_choice": sel.get("explore_choice")}})
    return route.mark_experimental(plan, strategy)


def _route_record_reuse(route_obj, rid, verification, cost, context, doc):
    with route.store_lock():
        doc = route.load_store()
        target = doc["routes"].get(rid)
        if target is None:
            target = route_obj
            doc["routes"][rid] = target
        route.update_stats(target, verified=bool(verification["ok"]), cost=cost, error=None if verification["ok"] else verification["reason"], context=context)
        route.save_store(doc)
        return target


def _route_reuse_output(args, res, route_obj, rid, intent, total, sel, community_meta, verification, cost, skip_stats, url, strategy, context):
    out = dict(res)
    out.update({ "mode": "route", "strategy": strategy, "route": {"id": rid, "intent": route_obj["intent"], "name": route_obj["name"],
                  "source": route_obj.get("source"), "match": route_obj.get("match"), "verify": route_obj.get("verify"), "revision": route_obj.get("revision"),
                  "policy_before": sel["policy"], "policy_after": route.policy_explain(route_obj, total, strategy=strategy, context=context), "stats": route._normalize_stats(route_obj["stats"])},
        "selection": {"selected": sel["selected"], "candidates": sel["candidates"], "strategy": strategy, "community_used": bool(community_meta), "community": community_meta,
                      "explore_choice": sel.get("explore_choice")}, "verification": verification, "cost": cost, "reward": cost["success_reward"] if verification["ok"] else 0.0,
        "learned": False, "stats_updated": not skip_stats, "community_used": bool(community_meta), "path": route.store_path(), })
    if not skip_stats:
        _route_log_decision(out, args, intent, url, rid, verification, cost, strategy)
    _route_reuse_hint(out, res, rid, verification, skip_stats, cost, strategy)
    return out


def _route_log_decision(out, args, intent, url, rid, verification, cost, strategy):
    info = route.log_run_decision(route.store_path(), intent=intent, url=url, route_id=rid, strategy=strategy, verified=bool(verification["ok"]),
                                  reward=out["reward"], cost=cost, selection=out["selection"], route_id_forced=bool(getattr(args, "route_id", None)))
    out["decision_logged"] = bool(info)
    if info:
        out["decision_log"] = {"path": info["path"], "propensity": info["propensity"], "propensity_method": info["propensity_method"]}


def _route_reuse_hint(out, res, rid, verification, skip_stats, cost, strategy):
    if not verification["ok"]:
        out.update({"ok": False, "code": "ROUTE_VERIFY_FAILED" if res.get("ok") else (res.get("code") or "ROUTE_EXEC_FAILED"), "batch_ok": res.get("ok"), "batch_code": res.get("code")})
        if skip_stats:
            out["error"] = "profile 未打开（NOT_OPEN）；未执行路线，也未计入学习统计"
            out["hint"] = "先打开 profile：bk open <profile> --headless --url about:blank，再重试 bk route run。"
        else:
            out["error"] = f"路线 {rid} 未通过独立校验（{verification['reason']}）；已记失败并降权"
            out["hint"] = ("查看 verification.checks 与 batch 步骤回执；站点变更时用 " "bk route run --intent ... --url ... --steps-file 重新探索更新路线，或 bk route explain 查看候选。")
    else:
        out["hint"] = (f"路线 {rid} 执行成功并通过独立校验；已更新奖励统计" f"（cost_norm={cost['cost_norm']}, reward={out['reward']}，strategy={strategy}）。")


def cmd_route_impl(args):
    from ..url_guard import validate_navigation_url
    sub = getattr(args, "route_cmd", None) or "list"
    try:
        if sub == "policy":
            return _route_policy_cmd(args)
        if sub in ("evaluate", "assign"):
            return _route_eval_assign(args, sub)
        strategy = route.normalize_strategy(getattr(args, "strategy", None))
        seed = getattr(args, "seed", None)
        if sub in ("community", "share"):
            return route.route_community_cli(args, sub)
        if sub == "traces":
            return _route_traces(args, strategy)
        if sub == "strategies":
            return route.strategies_info()
        if sub == "distill":
            return _route_distill(args, strategy, seed)
        if sub == "list":
            return _route_list(args, strategy)
        if sub == "show":
            return _route_show(args, strategy)
        if sub == "explain":
            return _route_explain(args, strategy, seed)
        if sub in ("remove", "reset"):
            return _route_remove_reset(args, sub, strategy)
        if sub != "run":
            return route.mark_experimental({"ok": False, "code": "USAGE", "error": f"未知 route 子命令: {sub}",
                "hint": "bk route strategies/list/show/explain/run/distill/traces/evaluate/assign/policy/remove/reset"}, strategy)
        intent = route.normalize_intent(args.intent)
        try:
            url = validate_navigation_url(str(args.url).strip(), allow_local_file=False)
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "code": "ROUTE_INVALID_URL", "error": str(e)[:200], "hint": "route run 只接受 http/https URL。"}
        extra_vars, verr = _route_parse_vars(getattr(args, "var", []))
        if verr:
            return {"ok": False, "code": "ROUTE_BAD_VAR", "error": verr, "hint": "例：--var query=耳机 --var limit=20"}
        profile = getattr(args, "profile", None) or "default"
        dry_run = bool(getattr(args, "dry_run", False))
        steps_file = getattr(args, "steps_file", None)
        doc = route.load_store()
        if steps_file:
            return _route_explore(args, intent, url, profile, dry_run, steps_file, extra_vars, strategy)
        return _route_reuse(args, doc, intent, url, profile, extra_vars, dry_run, strategy, seed)
    except route.RouteError as e:
        return route.mark_experimental(_route_error_dict(e))
    except Exception as e:  # noqa: BLE001
        return route.mark_experimental({"ok": False, "code": "ROUTE_CLI_ERROR", "error": f"{type(e).__name__}: {e}", "hint": "bk route list / bk route explain 排查；详见 docs/ROUTE.md"})
