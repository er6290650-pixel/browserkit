"""Daemon action / Agent Protocol v1 handlers extracted from daemon.py.

Daemon-owned session tables and helper entrypoints are resolved lazily through
``_daemon()`` so tests that monkeypatch ``browserkit.daemon.*`` keep working.
"""

from __future__ import annotations
from .log_utils import ignore as _log_ignore

import asyncio
import time
from browserkit import adaptive, diagnostics, engine_health, journal, privacy, privacy_vault, prompt_guard
from browserkit import result_store, runtime, safety, telemetry
from browserkit.agent import agent_act, agent_candidates, agent_observe, agent_state
from browserkit.agent.contract import attach_next_command, enrich_failure, exception_guidance


def _daemon():
    from browserkit import daemon
    return daemon


async def _handle_adapt(s, p):
    """v1.7.1 Scrapling：save / relocate（带相似度评分与置信度）/ list / forget。"""
    sub = p.get("adapt_action") or "relocate"
    ident = p.get("identifier")
    if sub == "list":
        r = adaptive.db_list(limit=p.get("limit", 50))
        r["profile"] = s.profile
        if r.get("ok"):
            r.setdefault("hint", "data/adaptive.db 里的元素特征（按域名隔离）；bk adapt relocate/自动重定位会用它们。"
                                 "注意：localhost/IP 站点无 eTLD，特征会归到域名 \"default\"（用 --domain default 或 --all 删除）。")
        return r
    if sub == "forget":
        selector = p.get("selector")
        if not selector and not p.get("all") and not p.get("domain"):
            return enrich_failure({"ok": False, "code": "MISSING_SELECTOR",
                                   "error": "adapt forget 需要 selector，或 --all（清空）/ --domain 域名",
                                   "next_action": {"action": "adapt", "params": {"profile": s.profile, "adapt_action": "list"}}})
        r = adaptive.db_forget(domain=p.get("domain"), identifier=selector, all_=bool(p.get("all")))
        r["profile"] = s.profile
        if r.get("ok"):
            r["hint"] = f"已删除 {r.get('deleted', 0)} 条元素特征"
            if not r.get("deleted") and p.get("domain"):
                r["hint"] += ("；没删到：localhost/IP 站点的特征域名是 \"default\"，"
                              "可改用 --domain default，或用 bk adapt list 看实际 domain")
        return r
    selector = p.get("selector")
    if not selector:
        return enrich_failure({"ok": False, "code": "MISSING_SELECTOR", "error": "adapt 需要 selector（如 '#login-btn' 或 'xpath=//button'）",
                               "hint": "例：bk adapt save -p P '#login-btn'；bk adapt relocate -p P '#login-btn'；bk adapt list -p P",
                               "next_action": {"action": "adapt", "params": {"profile": s.profile, "adapt_action": "list"}}})
    kind = p.get("kind")
    if sub == "save":
        r = await s.adaptive_save(selector, identifier=ident, kind=kind)
        if r.get("ok"):
            r.update({"saved": True, "identifier": ident or selector, "profile": s.profile,
                      "hint": f"已保存 {selector} 的元素特征到 data/adaptive.db；页面改版导致旧选择器 0 命中时，click/fill/type 会按特征重定位（高置信度才自动执行），回执带 adaptive 字段。"})
        return r
    r = await s.adaptive_relocate(selector, identifier=ident, percentage=p.get("percentage", 30), kind=kind,
                                  refresh=bool(p.get("refresh")))
    if r.get("ok"):
        items = r.get("items") or []
        top = items[0] if items else None
        r["ok"] = bool(top)
        if top:
            score, margin = r.get("score"), r.get("margin")
            conf, ms, mm = s._adaptive_conf(score, margin, len(items))
            r.update({
                "from": selector, "css": top.get("css"), "xpath": top.get("xpath"),
                "tag": top.get("tag"), "text": top.get("text"),
                "confidence": conf, "candidates": len(items),
                "candidate_list": [{"css": it.get("css"), "xpath": it.get("xpath"), "tag": it.get("tag"), "text": it.get("text")}
                                   for it in items[:5]],
                "thresholds": {"min_score": ms, "min_margin": mm},
            })
            if conf == "high":
                r["hint"] = (f"高置信度重定位到 <{top.get('tag')}>（score={score}%，margin={margin}）；"
                             "css 可直接当 target（高置信下的 click/fill/type 会自动重定位）")
                r["next_action"] = {"action": "click", "params": {"profile": s.profile, "target": "css=" + str(top.get("css"))}}
            else:
                r["hint"] = (f"相似度 {score}%（门槛 {ms}%）/ 领先第二名 {margin} 分（门槛 {mm} 分）/ 候选 {len(items)} 个，"
                             "置信不足：先 bk snap 核对，再用 candidate_list[].css 当 target；确认后可 bk adapt save 更新存档（低置信不刷新特征库）")
                r["next_action"] = {"action": "snapshot", "params": {"profile": s.profile}}
        else:
            r["code"] = "ADAPTIVE_NO_MATCH"
            r["hint"] = "自适应也未找到相似元素：页面可能大改版，或该选择器从未 bk adapt save 过。"
            r["next_action"] = {"action": "snapshot", "params": {"profile": s.profile}}
    elif r.get("code") == "ADAPTIVE_FAILED" and not r.get("hint"):
        r["hint"] = "自适应重定位子进程失败（Scrapling 异常/超时）；可重试或改用 snap 的 ref。"
    return r


async def _handle_extract(s, p):
    """v1.7.1 Scrapling 结构化提取（对当前打开页面）：css / xpath / text / regex / similar。"""
    query = {}
    for k in ("css", "xpath", "text", "regex", "similar"):
        if p.get(k):
            query[k] = p[k]
    if not query:
        return enrich_failure({"ok": False, "code": "MISSING_QUERY",
                               "error": "extract 需要 --css / --xpath / --text / --regex / --similar 之一",
                               "hint": "例：bk extract -p P --css '#list li'；bk extract -p P --similar '.card' --threshold 0.4",
                               "next_action": {"action": "snapshot", "params": {"profile": s.profile}}})
    if p.get("threshold") is not None:
        query["threshold"] = p["threshold"]
    if p.get("match_text"):
        query["match_text"] = True
    r = await s.adaptive_extract(query, limit=p.get("limit", 50), include_html=bool(p.get("include_html")))
    if r.get("ok") and not r.get("items"):
        r["hint"] = "没有匹配元素：检查选择器或用 bk ax / snap 看页面结构"
    return r


async def _handle_fetch(p, profile=None):
    """v1.7.1/v1.19 fetch：默认 Scrapling Fetcher（curl_cffi）；可选 engine=lightpanda 外部只读 JS 渲染抓取；无需 open 会话。"""
    url = p.get("url")
    if not url:
        return enrich_failure({"ok": False, "code": "MISSING_URL", "error": "fetch 需要 URL",
                               "hint": "例：bk fetch https://example.com --extract-css 'h1'",
                               "next_action": {"action": "fetch", "params": {"url": "https://example.com"}}})
    queries = [q for q in (p.get("queries") or []) if isinstance(q, dict) and q]
    engine = p.get("engine") or "http"
    engine_key = str(engine).strip().lower()
    try:
        # v1.11：fetch 的 URL/headers/params/body 里的 <bk:...> 引用在请求前由隐私库展开，回执不回显真值
        ctx = {"sink": "fetch", "origin": str(url)[:160]}
        url = privacy_vault.expand_deep(url, strict=True, context=ctx)
        headers = privacy_vault.expand_deep(p.get("headers"), strict=True, context=ctx)
        params = privacy_vault.expand_deep(p.get("params"), strict=True, context=ctx)
        data = privacy_vault.expand_deep(p.get("data"), strict=True, context=ctx)
        json_body = privacy_vault.expand_deep(p.get("json_body"), strict=True, context=ctx)
    except privacy_vault.VaultError as e:
        return enrich_failure({"ok": False, "code": e.code, "error": e.message,
                               "hint": "用 bk privacy list 查看可用引用；privacy add 重新入库后再试。"})
    try:
        r = adaptive.fetch(
            url, method=p.get("method", "GET"), impersonate=p.get("impersonate", "chrome"),
            proxy=p.get("proxy"), timeout=p.get("timeout"), headers=headers, params=params,
            data=data, json_body=json_body, out=p.get("out"), queries=queries,
            limit=p.get("limit", 30), show_html=bool(p.get("show_html")), max_chars=p.get("max_chars", 0),
            engine=engine, wait_until=p.get("wait_until") or "done",
            wait_ms=(p.get("wait_ms") if p.get("wait_ms") is not None else 5000),
            obey_robots=bool(p.get("obey_robots")),
        )
    except Exception as e:  # noqa: BLE001
        r = {"ok": False, "code": "ADAPTIVE_FAILED", "error": f"{type(e).__name__}: {e}"[:200]}
    if r.get("ok"):
        if engine_key in ("lightpanda", "lp"):
            r["engine"] = "lightpanda(external)"
            r.setdefault("external", True)
            r.setdefault("render", False)
            r.setdefault("screenshot", False)
            r.setdefault("license", "AGPL-3.0")
            r["hint"] = ("Lightpanda 外部只读抓取（执行 JS，无图形渲染）：适合批量抓取/文本提取；"
                         "不支持截图/坐标点击/登录态/扩展/反指纹；二进制由你自行安装、不随 browserkit 分发。"
                         + ("" if r.get("out") else " 要看 HTML 加 --out 文件路径 或 --show-html。"))
        else:
            r["engine"] = "scrapling-fetcher(curl_cffi)"
            r["hint"] = ("纯 HTTP 指纹抓取（不启动浏览器、无 JS 渲染）；需要登录态/JS/验证码请用 bk open + goto。"
                         + ("" if r.get("out") else " 要看 HTML 加 --out 文件路径 或 --show-html。"))
    elif r.get("code") in ("PROVIDER_MISSING", "ADAPTIVE_TIMEOUT", "ADAPTIVE_FAILED", "ADAPTIVE_BAD_OUTPUT"):
        r.setdefault("hint", "Scrapling Fetcher 不可用或抓取失败；可退回浏览器：bk open -p P --url URL")
        r.setdefault("next_action", {"action": "open", "params": {"profile": "default", "url": url}})
    elif r.get("code") in ("LIGHTPANDA_MISSING", "LIGHTPANDA_TIMEOUT", "LIGHTPANDA_FAILED",
                           "LIGHTPANDA_EMPTY", "LIGHTPANDA_START_FAILED"):
        r.setdefault("hint", ("Lightpanda 不可用或抓取失败：请自行安装本地 Lightpanda 并设 BK_LIGHTPANDA_BIN "
                              "（或加入 PATH）；不会自动下载。也可改用默认 --engine http 或 bk open -p P --url URL。"))
        r.setdefault("next_action", {"action": "open", "params": {"profile": "default", "url": url}})
    elif r.get("code") in ("BAD_ENGINE", "LIGHTPANDA_UNSUPPORTED", "LIGHTPANDA_BAD_OPTION", "LIGHTPANDA_BAD_URL"):
        r.setdefault("hint", ("Lightpanda 仅支持 GET 只读抓取（不支持请求体/自定义头/登录态）；"
                              "可用默认 --engine http，或 bk open -p P --url URL 做交互/登录/截图。"))
    if r.get("ok"):
        try:
            r = prompt_guard.attach_external_result(r, action="fetch", profile=profile)
        except Exception:
            _log_ignore(__name__, "line 177")
    return r


async def _handle_action_inner(payload):
    profile = payload.get("profile") or "default"
    action = payload.pop("action", None) or "snapshot"
    payload.pop("profile", None)
    if action == "note":
        # v1.7.2 任务备注：不需要 open 会话，写入日志时间线（复盘用）
        text = str(payload.get("text") or "").strip()
        if not text:
            return enrich_failure({"ok": False, "code": "MISSING_TEXT", "profile": profile,
                                   "error": "note 需要备注文字（bk logs note -p P \"...\"）",
                                   "next_action": {"action": "logs", "params": {"logs_cmd": "tail"}}})
        return {"ok": True, "profile": profile, "noted": True, "text": text[:1000], "run_id": _daemon()._run_id(_daemon().SESSIONS.get(profile))}
    if action == "fetch":
        # v1.7.1 纯 HTTP 指纹抓取（Scrapling Fetcher）：不需要 open 会话
        return enrich_failure(await _handle_fetch(payload, profile=profile), context="/action")
    # v1.23 本地大结果句柄（只读本机 data/results；不需要 open 会话）
    if action == "result_get":
        return result_store.get(payload.get("result_id"), offset=payload.get("offset", 0),
                                max_chars=payload.get("max_chars", 8000))
    if action == "result_list":
        return result_store.list_results(limit=payload.get("limit", 50))
    if action == "prompt_guard_mode":
        scope = str(payload.get("scope") or "").strip().lower()
        target_profile = profile if scope == "profile" else None
        return prompt_guard.set_mode(payload.get("mode") or payload.get("value"), profile=target_profile)
    # v1.16 引擎健康度（只读、本地）：不需要 open 会话；若已打开则带会话信息
    if action == "engine_health":
        return engine_health.health(profile, session=_daemon().SESSIONS.get(profile))
    if action == "engine_matrix":
        return engine_health.matrix()
    if action == "engine_history":
        return {"ok": True, "profile": profile,
                "history": engine_health.load_history(profile, limit=payload.get("limit"))}
    # v1.16 不可逆动作确认：不需要 open 会话（独立于原动作的第二次调用）
    if action == "confirm":
        return safety.approve_confirmation(payload.get("confirm_id"), yes=bool(payload.get("yes")))
    if action == "confirm_list":
        return safety.list_pending()
    # v1.10：不信任模式（默认）下，导出登录态会写出 Cookie/Storage 明文文件，直接拦截（不落盘）
    if action in ("export_state", "export_cookies") and privacy.blocks_export():
        return enrich_failure(privacy.trust_required(action, profile), context="/action")
    s = _daemon().SESSIONS.get(profile)
    if s is None:
        return enrich_failure({"ok": False, "code": "NOT_OPEN", "profile": profile,
                "error": f"profile '{profile}' 未打开，请先 open / browser_open。当前已打开: {list(_daemon().SESSIONS.keys()) or '(无)'}"})
    if action == "close":
        # 在拿 s.lock 之前走 _daemon().handle_close（其内部会拿 CTRL_LOCK → s.lock，避免锁顺序反转）
        payload["profile"] = profile
        return await _daemon().handle_close(payload)
    async with _daemon()._nonblocking_session_guard(s):
        if _daemon().SESSIONS.get(profile) is not s:
            return enrich_failure({"ok": False, "code": "SESSION_DEAD", "profile": profile,
                    "error": "会话已被关闭或替换，请重新 open / browser_open 后再操作"})
        if not _daemon()._alive(s):
            _daemon().SESSIONS.pop(profile, None)
            try:
                journal.record_session_end(s, "dead")
            except Exception:
                _log_ignore(__name__, "line 239")
            await _daemon()._close_session_safe(s)
            return enrich_failure({"ok": False, "code": "SESSION_DEAD", "profile": profile,
                    "error": "浏览器会话已断开（窗口被关闭或进程崩溃）。请重新 open / browser_open 后再操作"})
        s.ensure_live_page()
        s.last_used = time.time()
        rt = s.rt
        # ack：确认环境变更、解除刹车并刷新基线（不算发请求）
        if action == "ack":
            clock = rt.tick(s, "ack")
            rt.check_env(s)
            changes = rt.drain()
            was = dict(rt.paused) if rt.paused else None
            rt.resume(s)
            res = {"ok": True, "profile": profile, "acknowledged": True, "was_paused": bool(was), "paused": was,
                   "resumed": True, "session_clock": clock,
                   "note": "已确认当前环境并恢复会话；之前被拦截的动作没有执行，需要的话重新发一次。要恢复原身份/出口：把 profile 配置改回后 bk close 再 open。"}
            if changes:
                res["changes"] = changes
            return res
        # inject：暂存注入只改内存，刹车期间也允许
        if action == "inject":
            clock = rt.tick(s, "inject")
            rt.check_env(s)
            res = await _daemon()._handle_inject(s, payload)
            ch = rt.drain()
            if ch:
                res["changes"] = ch
            res["session_clock"] = clock
            return res
        # v1.16 不可逆动作确认刹车：在环境刹车/执行之前拦截；不因信任模式绕过
        confirmed_irreversible = False
        if action not in ("ack", "inject", "close", "fingerprint", "fingerprint_audit",
                          "prompt_guard_status", "prompt_guard_scan", "prompt_guard_mode", "prompt_guard_reset"):
            risk = await safety.inspect_action(s, action, payload)
            if not risk.get("irreversible"):
                try:
                    grisk = await prompt_guard.inspect_action(s, action, payload)
                    if grisk.get("irreversible"):
                        risk = grisk
                except Exception:
                    _log_ignore(__name__, "line 280")
            if risk.get("irreversible"):
                token = payload.get("confirm_token")
                if token:
                    vr = safety.verify_confirmation(profile, action, payload, token)
                    if not vr.get("ok"):
                        payload.pop("risk", None)
                        payload.pop("irreversible", None)
                        vr.update({"profile": profile, "action": action, "blocked": True,
                                   "confirmation_required": True, "risk": risk,
                                   "hint": "重新发起原动作获取新的 confirm_id，再 bk confirm <id> --yes 换取新 token。"})
                        return enrich_failure(vr, context="/action")
                    confirmed_irreversible = True
                else:
                    c = safety.request_confirmation(profile, action, payload, risk)
                    payload.pop("risk", None)
                    payload.pop("irreversible", None)
                    return enrich_failure({
                        "ok": False, "code": "CONFIRMATION_REQUIRED", "profile": profile, "action": action,
                        "blocked": True, "confirmation_required": True,
                        "confirm_id": c["confirm_id"], "expires_in": c["expires_in"], "risk": risk,
                        "next_action": {"action": "confirm",
                                        "params": {"confirm_id": c["confirm_id"], "yes": True}},
                        "hint": ("检测到不可逆动作，已拦截且未执行。请运行 `bk confirm %s --yes`"
                                 "（MCP: browser_confirm）获取一次性 confirm_token，再带 confirm_token 重试原动作。"
                                 % c["confirm_id"]),
                    }, context="/action")
                payload.pop("confirm_token", None)
                payload.pop("risk", None)
                payload.pop("irreversible", None)
        ctx, blocked = await _daemon()._prepare_action(s, action, payload)
        if blocked:
            return blocked
        error = None
        try:
            res = await _daemon()._dispatch(s, action, payload)
        except Exception as e:  # noqa: BLE001
            error = e
            res = None
        if confirmed_irreversible and isinstance(res, dict):
            res["confirmed_irreversible"] = True
        if action == "fingerprint" and isinstance(res, dict) and res.get("ok") is not False:
            if not payload.get("no_record"):
                try:
                    rec = engine_health.record_report(
                        profile, res, engine=res.get("engine") or getattr(s, "engine_kind", None),
                        mode=res.get("mode"))
                    res["history_recorded"] = bool(rec.get("ok"))
                except Exception:
                    res["history_recorded"] = False
            try:
                res["engine_health"] = engine_health.brief(profile, session=s, report=res)
            except Exception:
                _log_ignore(__name__, "line 333")
        if action in ("goto", "back", "forward", "reload", "tabs") and s.page is not None:
            try:
                rt.note_nav(s.page.url)
            except Exception:
                _log_ignore(__name__, "line 338")
        rt.note_action(action, payload.get("target") or payload.get("url") or payload.get("selector"))
        if action in ("goto", "back", "forward", "reload", "snapshot", "tabs"):
            await runtime.inject_clock(s)
        if action in ("goto", "back", "forward", "reload") and s.page is not None:
            try:
                s._media_cache = None
            except Exception:
                _log_ignore(__name__, "line 346")
        if error is not None:
            raise error
        if isinstance(res, dict):
            try:
                res = await prompt_guard.enrich_result(s, action, res, payload)
            except Exception:
                _log_ignore(__name__, "line 353")
        await _daemon()._attach_auto(s, res, action)
        return _daemon()._decorate(s, res, ctx)


async def handle_action(payload):
    """v1.7.2 包装：每个动作的入参、回执、耗时、session_clock、adaptive/changes 等全量写入 journal。"""
    t0 = time.time()
    profile = payload.get("profile") or "default"
    action = str(payload.get("action") or "snapshot")
    params = {k: v for k, v in payload.items() if k not in ("profile", "action", "confirm_token")}
    res = None
    err = None
    try:
        res = await _handle_action_inner(dict(payload))
        if isinstance(res, dict):
            eval_ctx = None
            if action == "eval" and res.get("ok"):
                try:
                    hide = set(privacy.load_policy().get("hide") or [])
                    s = _daemon().SESSIONS.get(profile)
                    if s is not None and ({"cookies", "secrets"} & hide):
                        eval_ctx = await s.privacy_context()
                except Exception:  # noqa: BLE001
                    eval_ctx = None
            res = privacy.apply_action_result(res, action=action, params=params, profile=profile,
                                              eval_context=eval_ctx)
            # v1.26：动作返回失败（非异常）时，若浏览器可达也附失败诊断包。
            if (res.get("ok") is False and not res.get("diagnostics")
                    and action in ("click", "fill", "type", "select", "hover", "hold", "press", "upload", "adapt")):
                try:
                    s = _daemon().SESSIONS.get(profile)
                    if s is not None:
                        diag = await diagnostics.capture(s, action, params, None, code=str(res.get("code") or ""))
                        if diag:
                            res["diagnostics"] = diag
                            res.setdefault("failure_class", diag.get("class"))
                            res.setdefault("env_related", diag.get("env_related"))
                    res = attach_next_command(res, profile)
                except Exception:  # noqa: BLE001
                    _log_ignore(__name__, "line 393")
            res = _daemon()._fire_plugin_hooks(res, "after_action", profile, t0, action=action)
        return res
    except _daemon()._ProfileBusy:
        res = enrich_failure({
            "ok": False, "code": "PROFILE_BUSY", "profile": profile, "action": action,
            "retryable": True,
            "error": f"profile '{profile}' 正在执行其他动作，本次 {action} 未执行",
            "hint": ("同一 profile 的动作串行执行；请等待当前动作完成（bk status 可看是否仍有动作）后重试，"
                     "不要并发向同一 profile 发送动作。"),
            "next_action": {"action": "status", "params": {"profile": profile},
                            "why": "确认该 profile 是否仍有动作在执行，稍后重试"},
        })
        return res
    except Exception as e:  # noqa: BLE001
        err = e
        out = exception_guidance(e, context="/action")
        if isinstance(out, dict):
            out.setdefault("ok", False)
            out["profile"] = profile
            out["action"] = action
            try:
                s = _daemon().SESSIONS.get(profile)
                if s is not None and action not in ("close",):
                    diag = await diagnostics.capture(s, action, params, e, code=str(out.get("code") or ""))
                    if diag:
                        out["diagnostics"] = diag
                        out.setdefault("failure_class", diag.get("class"))
                        out.setdefault("env_related", diag.get("env_related"))
            except Exception:  # noqa: BLE001
                _log_ignore(__name__, "line 423")
            try:
                # exception_guidance 在不知道 profile 时已补过一次 command，这里清掉按真实 profile 重算
                na = out.get("next_action")
                if isinstance(na, dict):
                    na.pop("command", None)
                out = enrich_failure(out, context="/action")
            except Exception:
                _log_ignore(__name__, "line 431")
            try:
                out = privacy.apply_action_result(out, action=action, params=params, profile=profile)
            except Exception:
                _log_ignore(__name__, "line 435")
            res = out
            return res
        raise
    finally:
        if action != "close":
            dur = (time.time() - t0) * 1000
            s = _daemon().SESSIONS.get(profile)
            fake_res = res if res is not None else {"ok": False, "error": f"{type(err).__name__}: {err}" if err else "unknown"}
            try:
                extra = {"text": str(params.get("text") or "")[:1000]} if action == "note" else None
                journal.record_action("note" if action == "note" else "action", action, profile, params,
                                      fake_res, dur, session=s, extra=extra)
            except Exception:
                _log_ignore(__name__, "line 449")
            if action != "note":
                try:
                    telemetry.observe_action(profile, action, params, fake_res, dur, session=s, kind="action")
                except Exception:
                    _log_ignore(__name__, "line 454")


async def _handle_v1_inner(kind, payload):
    """Agent Protocol v1：/v1/observe /v1/candidates /v1/act /v1/state。"""
    profile = payload.get("profile") or "default"
    payload = dict(payload)
    payload.pop("profile", None)
    s = _daemon().SESSIONS.get(profile)
    if s is None:
        return {"schema_version": "agent-browser/v1", "status": "stale", "ok": False,
                "code": "NOT_OPEN",
                "error": {"code": "NOT_OPEN", "message": f"profile '{profile}' 未打开，请先 open"},
                "sessions": list(_daemon().SESSIONS.keys())}
    async with _daemon()._nonblocking_session_guard(s):
        if not _daemon()._alive(s):
            _daemon().SESSIONS.pop(profile, None)
            await _daemon()._close_session_safe(s)
            return {"schema_version": "agent-browser/v1", "status": "stale", "ok": False,
                    "code": "SESSION_DEAD",
                    "error": {"code": "SESSION_DEAD", "message": "浏览器会话已断开，请重新 open"}}
        s.ensure_live_page()
        s.last_used = time.time()
        rt = s.rt
        clock = rt.tick(s, "v1_" + kind)
        rt.check_env(s)
        if rt.paused and kind in ("act", "observe", "candidates"):
            return {"schema_version": "agent-browser/v1", "status": "blocked", "ok": False,
                    "code": "HALTED_ENV_CHANGED",
                    "error": {"code": "HALTED_ENV_CHANGED",
                              "message": "会话运行环境中途关键变更，已暂停；本次未执行、未发请求。确认后 bk ack 或 /action ack"},
                    "paused": dict(rt.paused), "changes": rt.drain(), "session_clock": clock,
                    "next_action": {"action": "ack", "params": {"profile": profile}}}
        if kind == "observe":
            res = await agent_observe(s, payload)
        elif kind == "candidates":
            res = await agent_candidates(s, payload)
        elif kind == "act":
            res = await agent_act(s, payload)
        elif kind == "state":
            res = await agent_state(s)
        else:
            raise ValueError(f"未知 v1 接口: {kind}")
        if isinstance(res, dict):
            ch = rt.drain()
            if ch:
                res.setdefault("changes", ch)
            res.setdefault("session_clock", clock)
            rid = _daemon()._run_id(s)
            if rid:
                res.setdefault("run_id", rid)
        return res


async def handle_v1(kind, payload):
    """v1.7.2 包装：/v1/* 调用也全量写入 journal（kind=v1）。"""
    t0 = time.time()
    profile = payload.get("profile") or "default"
    params = {k: v for k, v in payload.items() if k != "profile"}
    res = None
    try:
        res = await _handle_v1_inner(kind, dict(payload))
        if isinstance(res, dict):
            res = privacy.apply_action_result(res, action="v1_" + str(kind), params=params, profile=profile)
            try:
                res = attach_next_command(res, profile)
            except Exception:
                _log_ignore(__name__, "line 521")
        return res
    except _daemon()._ProfileBusy:
        res = {"schema_version": "agent-browser/v1", "status": "busy", "ok": False,
               "code": "PROFILE_BUSY",
               "error": {"code": "PROFILE_BUSY",
                         "message": f"profile '{profile}' 正在执行其他动作，本次 /v1/{kind} 未执行，请稍后重试"},
               "retryable": True}
        return res
    finally:
        dur = (time.time() - t0) * 1000
        s = _daemon().SESSIONS.get(profile)
        fake_res = res if res is not None else {"ok": False}
        try:
            journal.record_action("v1", "v1_" + str(kind), profile, params, fake_res, dur, session=s)
        except Exception:
            _log_ignore(__name__, "line 537")
        try:
            telemetry.observe_action(profile, "v1_" + str(kind), params, fake_res, dur,
                                     session=s, kind="action")
        except Exception:
            _log_ignore(__name__, "line 542")

