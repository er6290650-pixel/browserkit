"""路线请求执行层：route.execute_request 的动作分发、探索/复用执行与回执组装。"""
from __future__ import annotations
import copy
from urllib.parse import urlsplit
from .route import (
    DEFAULT_MAX_SECONDS, DEFAULT_MAX_STEPS, RouteError, _clean_str, _domain_trials, _normalize_stats,
    _run_route_batch, _validate_run_url, assign_variant, batch_spec_for_route, compute_cost,
    evaluate_routes, load_store, log_run_decision, make_route_id, mark_experimental, normalize_id,
    normalize_intent, normalize_match, normalize_route, normalize_strategy, normalize_vars,
    normalize_verify, policy_explain, remove_route, reset_stats, route_summary, save_store,
    select_route, select_with_community, store_lock, store_path, strategies_info, update_stats,
    validate_batch_spec, verify_result,
)

def _control_action(action: str, req: dict, strategy: str, seed, p: str) -> dict:
    if action == "list":
        doc = load_store(p)
        total_by_intent: dict[str, int] = {}
        for r in doc["routes"].values():
            key = str(r.get("intent") or "").casefold()
            total_by_intent[key] = total_by_intent.get(key, 0) + _normalize_stats(r.get("stats"))["trials"]
        want = req.get("intent")
        routes_out = []
        for r in sorted(doc["routes"].values(), key=lambda x: (str(x.get("intent") or ""), str(x.get("id") or ""))):
            if want and str(r.get("intent") or "").casefold() != str(want).strip().casefold():
                continue
            total = total_by_intent.get(str(r.get("intent") or "").casefold(), 0)
            routes_out.append(route_summary(r, total, strategy=strategy, context={"intent": r.get("intent") or "", "url": ""}))
        return mark_experimental({
            "ok": True, "mode": "route", "path": p, "count": len(routes_out), "routes": routes_out, "strategy": strategy,
            "hint": ("首次用 bk route run --intent <意图> --url <url> --steps-file <steps.json> 探索；成功后自动固化，"
                     "后续直接 bk route run。可用 --strategy 切换策略（bk route strategies 查看，全部为实验性功能）。"),
        }, strategy)
    if action == "show":
        doc = load_store(p)
        rid = normalize_id(req.get("route_id"))
        r = doc["routes"].get(rid)
        if not r:
            raise RouteError("ROUTE_NOT_FOUND", f"找不到路线: {rid}", "bk route list 查看已有路线。")
        total = _domain_trials(doc, r.get("intent") or "")
        out = route_summary(r, total, include_steps=True, strategy=strategy, context={"intent": r.get("intent") or "", "url": ""})
        out.update({"ok": True, "mode": "route", "path": p, "strategy": strategy})
        return mark_experimental(out, strategy)
    if action == "explain":
        doc = load_store(p)
        intent = normalize_intent(req.get("intent"))
        url = req.get("url") or ""
        sel = select_route(doc, intent, url, route_id=req.get("route_id"), strategy=strategy, seed=seed)
        out = {"ok": True, "mode": "route", "intent": intent, "url": url, "selected": sel["selected"],
               "candidates": sel["candidates"], "strategy": strategy, "explore_choice": sel.get("explore_choice")}
        if sel.get("policy"):
            out["policy"] = sel["policy"]
        if not sel["selected"]:
            out["hint"] = "当前上下文没有匹配路线；用 bk route run --steps-file 探索一次即可固化。"
        return mark_experimental(out, strategy)
    if action == "remove":
        if req.get("yes") is not True:
            return mark_experimental({"ok": False, "code": "CONFIRM_REQUIRED",
                                      "error": "route remove 会删除路线及其统计；确认请加 yes=true / --yes"}, strategy)
        with store_lock(p):
            doc = load_store(p)
            removed = remove_route(doc, req.get("route_id"))
            save_store(doc, p)
        return mark_experimental({"ok": True, "mode": "route", "removed": route_summary(removed, 0, strategy=strategy), "path": p}, strategy)
    if action == "reset":
        if req.get("yes") is not True:
            return mark_experimental({"ok": False, "code": "CONFIRM_REQUIRED",
                                      "error": "route reset 会清零该路线的学习统计；确认请加 yes=true / --yes"}, strategy)
        with store_lock(p):
            doc = load_store(p)
            rid = normalize_id(req.get("route_id"))
            r = doc["routes"].get(rid)
            if not r:
                raise RouteError("ROUTE_NOT_FOUND", f"找不到路线: {rid}", "bk route list 查看已有路线。")
            reset_stats(r)
            save_store(doc, p)
            total = _domain_trials(doc, r.get("intent") or "")
            out = {"ok": True, "mode": "route", "route": route_summary(r, total, strategy=strategy), "path": p}
        return mark_experimental(out, strategy)
    if action in ("community_search", "community_import", "community_share", "community_list", "community_remove"):
        from .route_community import handle_action
        return mark_experimental(handle_action(action, req, local_path=p), strategy)
    return mark_experimental({"ok": False, "code": "USAGE", "error": f"未知 route 子命令: {action}", "hint": "strategies/list/show/explain/run/distill/traces/evaluate/assign/remove/reset/policy"}, strategy)

def _prepare_explore_route(req: dict, *, intent: str, url: str, steps_in, p: str):
    try:
        verify = normalize_verify(req.get("verify"))
    except RouteError as e:
        if e.code == "ROUTE_INVALID":
            raise RouteError("ROUTE_BAD_VERIFY", e.message, '例：{"require_ok":true,"min_text_chars":50}') from e
        raise
    host_specified = "host" in req and req.get("host") is not None
    host = (_clean_str(req.get("host"), 255).lower() if host_specified else (urlsplit(url).hostname or "").lower())
    path_prefix = req.get("path_prefix")
    match_raw: dict = {}
    if host:
        match_raw["host"] = host
    if path_prefix:
        match_raw["path_prefix"] = path_prefix
    match = normalize_match(match_raw)
    rid = normalize_id(req.get("route_id")) if req.get("route_id") else make_route_id(intent, host, path_prefix or "")
    with store_lock(p, timeout=5.0):
        existing = load_store(p)["routes"].get(rid)
    cand = {
        "id": rid, "intent": intent,
        "name": req.get("name") or (existing or {}).get("name") or f"{intent} @ {host or 'any'}",
        "match": match, "steps": steps_in, "verify": verify,
        "max_seconds": (req.get("max_seconds") if req.get("max_seconds") is not None else (existing or {}).get("max_seconds") or DEFAULT_MAX_SECONDS),
        "max_steps": (req.get("max_steps") if req.get("max_steps") is not None else (existing or {}).get("max_steps") or DEFAULT_MAX_STEPS),
        "source": _clean_str(req.get("source"), 20) or "learned",
    }
    return rid, cand, existing, normalize_route(cand, existing=existing)

def _save_explore_route(p: str, rid: str, cand: dict, cost: dict, context: dict) -> dict:
    with store_lock(p):
        doc2 = load_store(p)
        saved = normalize_route(cand, existing=doc2["routes"].get(rid))
        update_stats(saved, verified=True, cost=cost, context=context)
        doc2["routes"][rid] = saved
        save_store(doc2, p)
    return saved

def _finalize_explore_result(res: dict, *, rid: str, intent: str, p: str, strategy: str, context: dict,
                             verification: dict, cost: dict, learned: bool, saved_route: dict) -> dict:
    total = _domain_trials(load_store(p), intent)
    out = dict(res)
    out["mode"], out["strategy"] = "route", strategy
    out["route"] = {"id": rid, "intent": intent, "name": saved_route["name"], "source": saved_route.get("source"),
                    "match": saved_route["match"], "verify": saved_route["verify"], "revision": saved_route["revision"],
                    "policy": policy_explain(saved_route, total, strategy=strategy, context=context),
                    "stats": _normalize_stats(saved_route.get("stats"))}
    out["verification"], out["cost"] = verification, cost
    out["reward"] = cost["success_reward"] if verification["ok"] else 0.0
    out["learned"] = out["stats_updated"] = learned
    out["path"] = p
    if not verification["ok"]:
        out.update({"ok": False, "code": "ROUTE_LEARN_FAILED", "batch_ok": res.get("ok"), "batch_code": res.get("code"),
                    "error": f"探索步骤未通过独立校验（{verification['reason']}）；未固化路线",
                    "hint": "查看 verification.checks 与 batch 步骤回执，修正步骤/verify 后重新 --steps-file 探索；失败样本未写入路线库。"})
    elif learned:
        out["hint"] = f"已学习并固化路线 {rid}；后续同上下文直接运行 bk route run --intent {intent} --url <url> 即可复用。"
    else:
        out["hint"] = "步骤已通过独立校验；no_learn=true：本次未写入路线库。"
    return mark_experimental(out, strategy)

async def _execute_explore(req: dict, *, call_batch, p: str, intent: str, url: str, extra_vars: dict,
                           profile: str, compact: bool, dry_run: bool, strategy: str, context: dict, steps_in) -> dict:
    rid, cand, existing, route_obj = _prepare_explore_route(req, intent=intent, url=url, steps_in=steps_in, p=p)
    spec = batch_spec_for_route(route_obj, profile=profile, url=url, extra_vars=extra_vars, compact=compact)
    if dry_run:
        v = validate_batch_spec(spec)
        if not v.get("ok"):
            return mark_experimental({"ok": False, "code": "ROUTE_STEPS_INVALID", "errors": v.get("errors") or []}, strategy)
        plan = dict(v["plan"])
        plan.update({"ok": True, "mode": "route", "dry_run": True, "learn": True,
                     "route": {"id": rid, "intent": intent, "match": route_obj["match"], "verify": route_obj["verify"]},
                     "would_create": existing is None, "strategy": strategy})
        return mark_experimental(plan, strategy)
    res, _ = await _run_route_batch(route_obj, url=url, profile=profile, extra_vars=extra_vars, compact=compact, call_batch=call_batch)
    verification, cost = verify_result(route_obj["verify"], res), compute_cost(res)
    learned = bool(verification["ok"] and not bool(req.get("no_learn")))
    saved = _save_explore_route(p, rid, cand, cost, context) if learned else route_obj
    return _finalize_explore_result(res, rid=rid, intent=intent, p=p, strategy=strategy, context=context,
                                    verification=verification, cost=cost, learned=learned, saved_route=saved)

def _reuse_not_found(intent: str, url: str, strategy: str) -> dict:
    return mark_experimental({
        "ok": False, "code": "ROUTE_NOT_FOUND", "error": f"没有匹配 intent={intent!r} 且 URL 对应 host 的路线",
        "intent": intent, "url": url, "strategy": strategy,
        "hint": ("首次先探索并固化：bk route run --intent <意图> --url <url> --steps-file <steps.json>；"
                 "或 bk route community search --intent ... --url ... 查找/导入社区路线。"),
    }, strategy)

def _reuse_dry_run(spec: dict, *, rid: str, route_obj: dict, sel: dict, community_meta, strategy: str) -> dict:
    v = validate_batch_spec(spec)
    if not v.get("ok"):
        return mark_experimental({"ok": False, "code": "ROUTE_STEPS_INVALID", "errors": v.get("errors") or []}, strategy)
    plan = dict(v["plan"])
    selection = {"selected": sel["selected"], "policy": sel["policy"], "candidates": sel["candidates"], "strategy": strategy,
                 "community_used": bool(community_meta), "community": community_meta, "explore_choice": sel.get("explore_choice")}
    plan.update({"ok": True, "mode": "route", "dry_run": True, "learn": False, "strategy": strategy,
                 "route": {"id": rid, "name": route_obj.get("name"), "match": route_obj.get("match"), "verify": route_obj.get("verify")},
                 "selection": selection, "community_used": bool(community_meta), "community": community_meta})
    return mark_experimental(plan, strategy)

def _update_reuse_stats(p: str, rid: str, route_obj: dict, verification: dict, cost: dict, context: dict, skip_stats: bool):
    if skip_stats:
        return route_obj, load_store(p)
    with store_lock(p):
        doc2 = load_store(p)
        target = doc2["routes"].get(rid)
        if target is None:
            target = copy.deepcopy(route_obj)
            target["stats"] = _normalize_stats(target.get("stats"))
            doc2["routes"][rid] = target
        update_stats(target, verified=bool(verification["ok"]), cost=cost,
                     error=None if verification["ok"] else verification["reason"], context=context)
        save_store(doc2, p)
        saved = target
    return saved, load_store(p)

def _build_reuse_result(res: dict, *, rid: str, p: str, intent: str, strategy: str, context: dict, sel: dict,
                        community_meta, verification: dict, cost: dict, saved_route: dict, skip_stats: bool) -> dict:
    total = _domain_trials(load_store(p), intent)
    out = dict(res)
    out["mode"], out["strategy"] = "route", strategy
    out["route"] = {"id": rid, "intent": saved_route["intent"], "name": saved_route["name"],
                    "source": saved_route.get("source"), "match": saved_route.get("match"),
                    "verify": saved_route.get("verify"), "revision": saved_route.get("revision"),
                    "policy_before": sel["policy"],
                    "policy_after": policy_explain(saved_route, total, strategy=strategy, context=context),
                    "stats": _normalize_stats(saved_route.get("stats"))}
    out["selection"] = {"selected": sel["selected"], "candidates": sel["candidates"], "strategy": strategy,
                         "community_used": bool(community_meta), "community": community_meta,
                         "explore_choice": sel.get("explore_choice")}
    out["community_used"] = bool(community_meta)
    out["verification"], out["cost"] = verification, cost
    out["reward"] = cost["success_reward"] if verification["ok"] else 0.0
    out["learned"], out["stats_updated"], out["path"] = False, not skip_stats, p
    return out

async def _execute_reuse(req: dict, *, call_batch, p: str, intent: str, url: str, extra_vars: dict,
                         profile: str, compact: bool, dry_run: bool, strategy: str, seed, context: dict) -> dict:
    doc = load_store(p)
    sel, community_meta = select_with_community(doc, intent, url, route_id=req.get("route_id"), strategy=strategy, seed=seed, local_path=p)
    if not sel.get("route"):
        return _reuse_not_found(intent, url, strategy)
    route_obj = copy.deepcopy(sel["route"])
    rid = route_obj["id"]
    spec = batch_spec_for_route(route_obj, profile=profile, url=url, extra_vars=extra_vars, compact=compact)
    if dry_run:
        return _reuse_dry_run(spec, rid=rid, route_obj=route_obj, sel=sel, community_meta=community_meta, strategy=strategy)
    res, _ = await _run_route_batch(route_obj, url=url, profile=profile, extra_vars=extra_vars, compact=compact, call_batch=call_batch)
    verification, cost = verify_result(route_obj["verify"], res), compute_cost(res)
    skip_stats = res.get("code") == "NOT_OPEN"
    saved, _doc2 = _update_reuse_stats(p, rid, route_obj, verification, cost, context, skip_stats)
    out = _build_reuse_result(res, rid=rid, p=p, intent=intent, strategy=strategy, context=context, sel=sel,
                              community_meta=community_meta, verification=verification, cost=cost, saved_route=saved, skip_stats=skip_stats)
    if not skip_stats:
        info = log_run_decision(p, intent=intent, url=url, route_id=rid, strategy=strategy,
                                verified=bool(verification["ok"]), reward=out["reward"], cost=cost,
                                selection=out["selection"], route_id_forced=bool(req.get("route_id")))
        out["decision_logged"] = bool(info)
        if info:
            out["decision_log"] = {"path": info["path"], "propensity": info["propensity"], "propensity_method": info["propensity_method"]}
    if not verification["ok"]:
        batch_ok, batch_code = bool(out.get("ok")), out.get("code")
        out.update({"ok": False, "code": "ROUTE_VERIFY_FAILED" if batch_ok else (batch_code or "ROUTE_EXEC_FAILED"),
                    "batch_ok": batch_ok, "batch_code": batch_code})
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
    return mark_experimental(out, strategy)

async def execute_request(req: dict, *, call_batch, path: str | None = None) -> dict:
    """执行一次路线请求（纯逻辑，不依赖 CLI/HTTP）；实验性功能。"""
    if not isinstance(req, dict):
        raise RouteError("ROUTE_INVALID", "请求必须是 JSON 对象")
    action = str(req.get("action") or "list").strip().lower()
    seed, p = req.get("seed"), path or store_path()
    if action == "strategies":
        return strategies_info()
    if action == "evaluate": return evaluate_routes(req, path=p)
    if action == "assign": return assign_variant(req)
    if action.startswith("policy_"):
        from .route_policy import handle_action
        return handle_action(action, req, store_path=p)
    strategy = normalize_strategy(req.get("strategy"))
    if action != "run":
        return _control_action(action, req, strategy, seed, p)
    intent, url = normalize_intent(req.get("intent")), _validate_run_url(req.get("url"))
    extra_vars, profile = normalize_vars(req.get("vars")), str(req.get("profile") or "default")
    compact, dry_run = bool(req.get("compact", True)), bool(req.get("dry_run", False))
    context = {"intent": intent, "url": url}
    steps_in = req.get("steps")
    if isinstance(steps_in, dict) and isinstance(steps_in.get("steps"), list):
        steps_in = steps_in.get("steps")
    if steps_in is not None:
        return await _execute_explore(req, call_batch=call_batch, p=p, intent=intent, url=url, extra_vars=extra_vars,
                                      profile=profile, compact=compact, dry_run=dry_run, strategy=strategy, context=context, steps_in=steps_in)
    return await _execute_reuse(req, call_batch=call_batch, p=p, intent=intent, url=url, extra_vars=extra_vars,
                                profile=profile, compact=compact, dry_run=dry_run, strategy=strategy, seed=seed, context=context)
