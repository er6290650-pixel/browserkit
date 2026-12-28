"""守护进程的工作流路由实现：/batch、/route、/pipeline（从 daemon.py 拆出）。

这些函数依赖 daemon 模块的会话表、路由轨迹缓冲、并发计数与 open/close/action 入口；
通过模块级惰性 `_daemon()` 访问，避免 import 期循环依赖。
"""
from .log_utils import ignore as _log_ignore
import asyncio
import secrets
import time

from browserkit import batch, ephemeral, journal, pipeline, privacy, route, telemetry
from browserkit import config as bk_config
from browserkit.agent.contract import enrich_failure, exception_guidance


def _daemon():
    from browserkit import daemon
    return daemon


def _safe_batch_profile(value):
    """只用于 daemon 日志/遥测的 profile 安全兜底（不改变返回给调用方的 profile 字段）。"""
    try:
        s = str(value or "").strip()
        if s and len(s) <= 64 and not any(ch in s for ch in ("/", "\\", "\x00")) and not any(ord(ch) < 32 for ch in s):
            return s
    except Exception:
        _log_ignore(__name__, "line 27")
    return "default"


async def _execute_batch_step(profile, action, params):
    """v1.18 批量单步执行器：复用既有 /open /close /action 管线（隐私/日志/遥测/确认刹车/插件 hooks 全部保留）。"""
    try:
        p = dict(params or {})
        p["profile"] = profile
        if action == "open":
            res = await _daemon().handle_open(p)
        elif action == "close":
            res = await _daemon().handle_close(p)
        else:
            p["action"] = action
            res = await _daemon().handle_action(p)
        if not isinstance(res, dict):
            return {"ok": bool(res), "result": res}
        return res
    except Exception as e:  # noqa: BLE001
        out = exception_guidance(e, context="/batch")
        out = enrich_failure(out, context="/batch")
        try:
            out = privacy.apply_action_result(out, action=str(action), params=params or {}, profile=profile)
        except Exception:
            _log_ignore(__name__, "line 52")
        return out


async def handle_batch(payload):
    """v1.18 批量/声明式脚本工作流入口（不持有会话锁，逐步骤调用 _daemon().handle_action/_daemon().handle_open/_daemon().handle_close）。"""
    t0 = time.time()
    payload = payload if isinstance(payload, dict) else {}
    raw = payload.get("spec")
    mode_in = payload.get("mode")
    if not mode_in and isinstance(raw, dict) and raw.get("mode") in batch.MODES:
        mode_in = raw.get("mode")
    mode = str(mode_in or batch.MODE_BATCH).strip().lower()
    if raw is None and isinstance(payload.get("steps"), list):
        raw = {"steps": payload.get("steps")}
        for k in ("name", "vars", "final_snapshot"):
            if payload.get(k) is not None:
                raw[k] = payload.get(k)
    elif isinstance(raw, dict) and isinstance(payload.get("vars"), dict):
        merged = raw.get("vars") if isinstance(raw.get("vars"), dict) else {}
        merged = dict(merged)
        merged.update(payload["vars"])
        raw = dict(raw)
        raw["vars"] = merged
    profile_arg = payload.get("profile")
    prof = profile_arg or (raw.get("profile") if isinstance(raw, dict) else None) or "default"
    dry_run = bool(payload.get("dry_run"))
    action_name = "script_run" if mode == batch.MODE_SCRIPT else "batch_run"
    res = None
    norm = None
    norm_compact = None
    try:
        if raw is None:
            res = {"ok": False, "code": "BATCH_INVALID", "errors": ["缺少 spec 或 steps"],
                   "hint": "POST /batch 需要 JSON: {\"spec\": {...}} 或 {\"steps\": [...]}；详见 docs/BATCH.md"}
            return res
        v = batch.validate_spec(raw, profile=profile_arg, mode=mode,
                                compact=payload.get("compact"), on_error=payload.get("on_error"),
                                max_seconds=payload.get("max_seconds"), max_steps=payload.get("max_steps"))
        if not v["ok"]:
            res = {"ok": False, "code": "BATCH_INVALID", "errors": v["errors"], "mode": mode,
                   "profile": prof, "dry_run": dry_run,
                   "hint": "修正步骤 JSON 后重试；batch 模式仅支持固定步骤序列，script 模式才支持 vars/控制节点。"}
            return res
        norm = v["spec"]
        prof = norm["profile"]
        norm_compact = bool(norm["compact"])
        if dry_run:
            res = dict(v["plan"])
            res["dry_run"] = True
            res["ok"] = True
            return res
        res = await batch.run(_execute_batch_step, norm)
        res["dry_run"] = False
        return res
    finally:
        dur = (time.time() - t0) * 1000
        if isinstance(res, dict) and not dry_run and not res.get("dry_run"):
            safe_prof = _safe_batch_profile(prof)
            try:
                journal.record_event(
                    "batch", action=action_name, profile=safe_prof,
                    ok=bool(res.get("ok")), code=res.get("code"), status=res.get("status"),
                    mode=mode, compact=bool(res.get("compact", norm_compact)),
                    executed=int(res.get("executed") or 0), succeeded=int(res.get("succeeded") or 0),
                    failed=int(res.get("failed") or 0), skipped=int(res.get("skipped") or 0),
                    steps_total=int(res.get("total") or 0), stopped_at=res.get("stopped_at"),
                    duration_ms=round(dur, 1),
                )
            except Exception:
                _log_ignore(__name__, "line 122")
            try:
                telemetry.observe_action(
                    safe_prof, action_name,
                    {"compact": bool(res.get("compact", norm_compact)),
                     "steps": int(res.get("executed") or 0)},
                    res, dur, session=None, kind="action",
                )
            except Exception:
                _log_ignore(__name__, "line 131")
            # 成功轨迹进入内存环形缓冲，供 route distill 自动参数化并重放校验（不落盘、不含正文）
            if (isinstance(norm, dict) and isinstance(res, dict) and res.get("ok")
                    and not payload.get("_no_trace")):
                try:
                    route.record_trace(_daemon().ROUTE_TRACES, profile=safe_prof, norm=norm, res=res)
                except Exception:
                    _log_ignore(__name__, "line 138")


def _batch_http_timeout(payload):
    ms = payload.get("max_seconds") if isinstance(payload, dict) else None
    if ms is None and isinstance(payload, dict) and isinstance(payload.get("spec"), dict):
        ms = payload["spec"].get("max_seconds")
    return batch.http_timeout(max_seconds=ms)


def _pipeline_http_timeout(payload):
    ms = payload.get("max_seconds") if isinstance(payload, dict) else None
    if ms is None and isinstance(payload, dict):
        spec = payload.get("spec") if isinstance(payload.get("spec"), dict) else payload
        ms = spec.get("max_seconds") if isinstance(spec, dict) else None
    return pipeline.http_timeout(max_seconds=ms)


def _pipeline_profile_name(run_id, idx):
    """为 pipeline worker 生成唯一的临时 profile 名（geo_<run>_<idx>，≤40 字符）。"""
    existing = set(_daemon().SESSIONS.keys()) | set(bk_config.profile_names()) | set(ephemeral.names())
    for attempt in range(20):
        token = run_id if attempt == 0 else secrets.token_hex(4)
        cand = f"geo_{token}_{idx}"[:40]
        if cand not in existing:
            return cand
    return f"geo_{secrets.token_hex(7)}_{idx}"[:40]


async def _route_call_batch(spec):
    """路线引擎的 batch 回调：daemon 内部直调 _daemon().handle_batch，不再走 HTTP；路线自身执行不重复记轨迹。"""
    return await _daemon().handle_batch({"spec": spec, "mode": spec.get("mode") or batch.MODE_SCRIPT, "_no_trace": True})


def _route_http_timeout(payload):
    ms = payload.get("max_seconds") if isinstance(payload, dict) else None
    try:
        msf = float(ms) if ms is not None else route.DEFAULT_MAX_SECONDS
        if msf <= 0 or msf > route.MAX_SECONDS_LIMIT:
            msf = route.DEFAULT_MAX_SECONDS
    except Exception:
        msf = route.DEFAULT_MAX_SECONDS
    return max(300.0, min(route.MAX_SECONDS_LIMIT + 120.0, msf + 90.0))


async def _run_pipeline_job(profile, job, norm):
    """在指定 worker profile 上执行一个 job：普通 pipeline 走 batch；route 模式走路线引擎。"""
    if norm.get("mode") == pipeline.MODE_ROUTE:
        req = {
            "action": "run",
            "intent": norm.get("intent"),
            "url": job.get("url") or "",
            "profile": profile,
            "vars": job.get("vars") or {},
            "compact": bool(norm.get("compact", True)),
        }
        if norm.get("route_id"):
            req["route_id"] = norm["route_id"]
        if norm.get("strategy"):
            req["strategy"] = norm["strategy"]
        if norm.get("seed") is not None:
            req["seed"] = norm["seed"]
        if norm.get("steps") is not None:
            req.update({
                "steps": norm["steps"],
                "verify": norm.get("verify") or {},
                "no_learn": bool(norm.get("no_learn")),
                "source": norm.get("source") or "learned",
                "max_seconds": norm.get("job_timeout_seconds"),
                "max_steps": norm.get("max_steps"),
            })
            if norm.get("path_prefix") is not None:
                req["path_prefix"] = norm.get("path_prefix")
        try:
            return await route.execute_request(req, call_batch=_route_call_batch)
        except route.RouteError as e:
            out = {"ok": False, "code": e.code, "error": e.message, "status": "failed",
                   "duration_ms": 0.0, "steps": [], "executed": 0}
            if e.hint:
                out["hint"] = e.hint
            return out
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "code": "ROUTE_JOB_FAILED", "error": f"{type(e).__name__}: {e}"[:300],
                    "status": "failed", "duration_ms": 0.0, "steps": [], "executed": 0}
    spec = pipeline.batch_spec_for_job(norm, job, profile)
    v = batch.validate_spec(spec, profile=profile, mode=batch.MODE_SCRIPT,
                            compact=norm.get("compact"), on_error="stop",
                            max_seconds=norm.get("job_timeout_seconds"),
                            max_steps=norm.get("max_steps"))
    if not v.get("ok"):
        return {"ok": False, "code": "BATCH_INVALID", "status": "failed",
                "errors": v.get("errors") or []}
    return await batch.run(_execute_batch_step, v["spec"])


async def handle_route(payload):
    """Geodesic Route Memory 守护进程入口：路线库操作、运行/学习、成功轨迹蒸馏。"""
    t0 = time.time()
    payload = payload if isinstance(payload, dict) else {}
    action = str(payload.get("action") or "list").strip().lower()
    res = None
    trace_to_drop = None
    try:
        if action in ("traces", "distill"):
            route.prune_traces(_daemon().ROUTE_TRACES)
        if action == "traces":
            try:
                limit = max(1, min(route.TRACE_BUFFER_MAX, int(payload.get("limit") or 20)))
            except Exception:
                limit = 20
            items = [route.trace_summary(t) for t in list(_daemon().ROUTE_TRACES)[-limit:]]
            items.reverse()  # 最新在前
            return route.mark_experimental({"ok": True, "mode": "route", "action": "traces",
                                            "count": len(items), "max": route.TRACE_BUFFER_MAX,
                                            "stats": route.trace_stats(_daemon().ROUTE_TRACES), "traces": items,
                                            "hint": "只返回元数据，不返回步骤/变量/URL/正文；成功 batch/script 自动进入内存，daemon 重启后清空。"})

        if action == "distill":
            trace = route.pick_trace(_daemon().ROUTE_TRACES, trace_id=payload.get("trace_id"),
                                     profile=payload.get("profile"))
            if trace is None:
                raise route.RouteError(
                    "ROUTE_TRACE_NOT_FOUND", "没有找到匹配的成功轨迹",
                    "先成功执行一次 bk batch run / browser_batch；bk route traces 查看最近轨迹；或检查 trace_id/profile。")
            if not payload.get("dry_run"):
                trace_to_drop = trace.get("trace_id")
            cand = route.distill_trace(trace, payload)
            caller_vars = route.normalize_vars(payload.get("vars"))
            run_vars = dict(cand.get("runtime_vars") or {})
            run_vars.update(caller_vars)
            run_req = {
                "action": "run",
                "intent": cand["intent"],
                "url": cand["url"],
                "host": cand["host"],
                "profile": payload.get("profile") or trace.get("profile") or "default",
                "vars": run_vars,
                "steps": cand["steps"],
                "verify": cand["verify"],
                "source": "distilled",
                "compact": bool(payload.get("compact", True)),
                "dry_run": bool(payload.get("dry_run")),
                "no_learn": bool(payload.get("no_learn")),
            }
            for k in ("route_id", "name", "max_seconds", "max_steps", "strategy", "seed"):
                if payload.get(k) is not None:
                    run_req[k] = payload[k]
            if cand.get("path_prefix") is not None:
                run_req["path_prefix"] = cand["path_prefix"]
            res = await route.execute_request(run_req, call_batch=_route_call_batch)
            res["distill"] = cand["info"]
            if not res.get("ok") and res.get("code") == "ROUTE_LEARN_FAILED":
                res["code"] = "ROUTE_DISTILL_FAILED"
                res["error"] = f"蒸馏候选未通过独立重放校验（{res.get('verification', {}).get('reason', 'verify_failed')}）；未固化路线"
                res["hint"] = ("查看 verification.checks 与 distill.warnings；轨迹里的 ref/时序/页面状态可能已变化，"
                               "可补充 verify 或改用显式步骤重新探索。")
            return res

        req = dict(payload)
        req["action"] = action
        res = await route.execute_request(req, call_batch=_route_call_batch)
        return res
    except route.RouteError as e:
        out = route.mark_experimental({"ok": False, "code": e.code, "error": e.message, "mode": "route"})
        if e.hint:
            out["hint"] = e.hint
        return out
    except Exception as e:  # noqa: BLE001
        return route.mark_experimental({"ok": False, "code": "ROUTE_DAEMON_ERROR", "error": f"{type(e).__name__}: {e}"[:300],
                                        "mode": "route", "hint": "bk route list / bk route traces 排查；详见 docs/ROUTE.md"})
    finally:
        if trace_to_drop:
            route.drop_trace(_daemon().ROUTE_TRACES, trace_to_drop)
        if action in ("run", "distill") and isinstance(res, dict) and not res.get("dry_run"):
            try:
                journal.record_event(
                    "route", action=f"route_{action}",
                    profile=_safe_batch_profile(payload.get("profile") or "default"),
                    ok=bool(res.get("ok")), code=res.get("code"),
                    learned=bool(res.get("learned")), stats_updated=bool(res.get("stats_updated")),
                    reward=res.get("reward"), route_id=(res.get("route") or {}).get("id"),
                    duration_ms=round((time.time() - t0) * 1000, 1),
                )
            except Exception:  # noqa: BLE001
                _log_ignore(__name__, "line 322")


async def handle_pipeline(payload):
    """Geodesic 并行流水线入口：校验 → 隔离 worker 并发执行多个 job → 结构化汇总。"""
    t0 = time.time()
    pipeline_active_inc = False
    payload = payload if isinstance(payload, dict) else {}
    raw = payload.get("spec")
    if raw is None and isinstance(payload.get("jobs"), list):
        raw = {k: v for k, v in payload.items() if k != "dry_run"}
        workers_override = None
    else:
        workers_override = payload.get("workers")
    dry_run = bool(payload.get("dry_run"))
    res = None
    norm = None
    worker_profiles: list[str] = []
    try:
        ev = pipeline.validate_spec(raw, workers=workers_override)
        if not ev.get("ok"):
            bad_mode = (pipeline.MODE_ROUTE if isinstance(raw, dict)
                        and str(raw.get("mode") or "").strip().lower() == pipeline.MODE_ROUTE
                        else pipeline.MODE_PIPELINE)
            res = {
                "ok": False, "code": "PIPELINE_INVALID", "mode": bad_mode,
                "errors": ev.get("errors") or [], "dry_run": dry_run,
                "hint": "修正 jobs/steps/workers（route 模式还需 intent/每个 job 的 url）后重试；bk pipeline validate <file> 只校验不打开浏览器。",
            }
            return res
        norm = ev["spec"]
        # P1：按本机 CPU/可用内存动态裁剪 worker 数，避免多开浏览器把系统内存打满
        effective_workers, workers_budget = _daemon()._worker_budget(norm)
        if dry_run:
            res = dict(ev["plan"])
            res["dry_run"] = True
            res["ok"] = True
            res["workers_budget"] = workers_budget
            return res
        norm["workers"] = effective_workers

        run_id = secrets.token_hex(4)
        _daemon().PIPELINE_RUNS_ACTIVE += 1
        pipeline_active_inc = True
        worker_profiles = [_pipeline_profile_name(run_id, i) for i in range(norm["workers"])]

        async def _open_worker(idx):
            name = worker_profiles[idx]
            open_payload = {"profile": name, "ephemeral": True,
                            "headless": bool(norm.get("headless", True))}
            if norm.get("engine"):
                open_payload["engine"] = norm["engine"]
            opened = await _daemon().handle_open(open_payload)
            if not isinstance(opened, dict):
                return {"ok": bool(opened), "profile": name}
            if opened.get("ok"):
                return {"ok": True, "profile": opened.get("profile") or name}
            return {"ok": False, "code": opened.get("code") or "WORKER_OPEN_FAILED",
                    "error": opened.get("error") or ""}

        async def _close_worker(idx, profile):
            try:
                await _daemon().handle_close({"profile": profile, "force": True, "reason": "pipeline"})
            except Exception:  # noqa: BLE001
                _log_ignore(__name__, "line 386")

        res = await pipeline.run(
            norm,
            open_worker=_open_worker,
            run_job=lambda idx, profile, job: _run_pipeline_job(profile, job, norm),
            close_worker=_close_worker,
        )
        res["engine"] = norm.get("engine")
        res["headless"] = norm.get("headless")
        if isinstance(res, dict):
            res["workers_budget"] = workers_budget
            res["workers_requested"] = int(norm.get("workers_requested") or workers_budget.get("requested") or effective_workers)
            res["workers_trimmed"] = bool(workers_budget.get("trimmed"))
        return res
    finally:
        if pipeline_active_inc:
            _daemon().PIPELINE_RUNS_ACTIVE = max(0, _daemon().PIPELINE_RUNS_ACTIVE - 1)
        # 兜底回收：正常路径已在 worker 退出时关闭；这里处理取消/打开中断/异常等残留。
        for name in worker_profiles:
            try:
                if name in _daemon().SESSIONS:
                    await _daemon().handle_close({"profile": name, "force": True, "reason": "pipeline_cleanup"})
                elif ephemeral.is_ephemeral(name):
                    _daemon()._cleanup_ephemeral(name)
            except Exception:  # noqa: BLE001
                _log_ignore(__name__, "line 412")
        dur = (time.time() - t0) * 1000
        if (isinstance(res, dict) and not dry_run and not res.get("dry_run")
                and res.get("code") != "PIPELINE_INVALID"):
            try:
                journal.record_event(
                    "pipeline", action="pipeline_run", profile="pipeline",
                    ok=bool(res.get("ok")), code=res.get("code"), status=res.get("status"),
                    workers=int(res.get("workers") or 0),
                    workers_opened=int(res.get("workers_opened") or 0),
                    jobs_total=int(res.get("jobs") or 0),
                    processed=int(res.get("processed") or 0),
                    succeeded=int(res.get("succeeded") or 0),
                    failed=int(res.get("failed") or 0),
                    unprocessed=int(res.get("unprocessed") or 0),
                    steps_executed=int(res.get("steps_executed") or 0),
                    roundtrips=1, duration_ms=round(dur, 1),
                )
            except Exception:  # noqa: BLE001
                _log_ignore(__name__, "line 431")
            try:
                telemetry.observe_action(
                    "pipeline", "pipeline_run",
                    {"workers": int(res.get("workers") or 0), "jobs": int(res.get("jobs") or 0)},
                    res, dur, session=None, kind="action",
                )
            except Exception:  # noqa: BLE001
                _log_ignore(__name__, "line 439")
        elif isinstance(res, dict) and dry_run:
            res["dry_run"] = True
