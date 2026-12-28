"""daemon open 处理实现（从 daemon.py 拆出，保持原行为与延迟导入边界）。"""
from __future__ import annotations
import time
from . import daemon as _d
from .log_utils import ignore as _log_ignore

def _cleanup_leaked(before_children):
    try:
        leaked = _d.proctree.descendant_pids() - before_children
        if leaked:
            _d.proctree.kill_pids(leaked)
    except Exception:  # noqa: BLE001
        _log_ignore(__name__, "cleanup_leaked")

def _validate_profile_name(payload, ephemeral_flag: bool):
    if not ephemeral_flag:
        return _d._open_profile_name(payload)
    raw = payload.get("profile")
    if raw is None:
        return None, None
    try:
        return _d.bk_config.validate_profile_name(str(raw).strip()), None
    except (OSError, ValueError) as e:
        return None, _d.enrich_failure({"ok": False, "code": "INVALID_PROFILE", "profile": str(raw),
            "error": f"{type(e).__name__}: {e}", "hint": "profile 名称需为 1~40 位字母/数字/-/_，且不能使用保留设备名。"})

def _create_ephemeral_profile(profile, payload):
    try:
        init = {k: payload[k] for k in ("engine", "headless") if payload.get(k) is not None}
        _d.bk_config.create_profile(profile, **init)
        _d.ephemeral.register(profile)
        return None
    except (OSError, ValueError) as e:
        return _d.enrich_failure({"ok": False, "code": "INVALID_PROFILE", "profile": profile, "error": f"{type(e).__name__}: {e}"})

def _prepare_profile(profile, payload, ephemeral_flag: bool):
    if not ephemeral_flag:
        try:
            return profile, _d._ensure_open_profile(profile, payload), False, None
        except (OSError, ValueError) as e:
            return profile, False, False, {"ok": False, "code": "INVALID_PROFILE", "profile": profile,
                "error": f"{type(e).__name__}: {e}", "retryable": False,
                "hint": "profile 名称需为 1~40 位字母/数字/-/_，且不能与已有 profile 冲突。",
                "next_action": {"action": "profile_create", "why": "先修正 profile 名称后重新 open"}}
    if profile is None:
        profile = _d.ephemeral.new_name()
    if profile in _d.bk_config.profile_names():
        if _d.ephemeral.is_ephemeral(profile) and profile in _d.SESSIONS:
            return profile, False, False, None  # 复用当前已打开的临时会话，不重建
        if not _d.ephemeral.is_ephemeral(profile):
            return profile, False, False, _d.enrich_failure({
                "ok": False, "code": "EPHEMERAL_PROFILE_EXISTS", "profile": profile,
                "error": f"profile '{profile}' 已是持久 profile，--ephemeral 不会覆盖它",
                "next_action": {"action": "open", "params": {"ephemeral": True},
                                "why": "省略 profile 名并加 --ephemeral，自动生成 eph_<随机> 临时 profile（不会覆盖已有持久 profile）"}})
        _d._cleanup_ephemeral(profile)
    err = _create_ephemeral_profile(profile, payload)
    if err:
        return profile, False, False, err
    return profile, True, True, None

async def _attach_open_context(s, snap, profile):
    s.rt.tick(s, "open")
    s.rt.note_action("open")
    s.rt.check_env(s)
    if s.page is not None:
        s.rt.note_nav(s.page.url)
    await _d.runtime.inject_clock(s)
    snap["session_clock"] = s.rt.clock_view()
    ch = s.rt.drain()
    if ch:
        snap["changes"] = ch
    await _d._attach_auto(s, snap, "open")
    try:
        hb = _d.engine_health.brief(profile, session=s)
        if hb.get("status") in ("degraded", "unsupported"):
            snap["engine_health_alert"] = hb
    except Exception:
        _log_ignore(__name__, "engine_health")

async def _reuse_session(s, payload, profile, url, allow_local):
    active_mode = _d.modes.active_mode_name()
    if getattr(s, "runtime_mode", None) and s.runtime_mode != active_mode:
        return _d.enrich_failure({
            "ok": False, "code": "MODE_CHANGED", "profile": profile,
            "session_mode": s.runtime_mode, "active_mode": active_mode,
            "error": f"运行模式已从 {s.runtime_mode} 切换为 {active_mode}，当前会话仍按旧模式启动。",
            "hint": (f"运行模式是启动期预设：先 `bk close -p {profile}`（必要时 --force）再重新 open；"
                     "若要继续旧会话，可 bk ack 但启动参数/资源拦截不会改变。"),
            "next_action": {"action": "close", "params": {"profile": profile, "force": True}}})
    s.last_used = time.time()
    if payload.get("fallback") in ("off", "dallas"):
        s.fallback = _d.normalize_fallback(payload["fallback"])  # 当前全局强制 off（IP 回退自动关闭）
    s.ensure_live_page()
    if url:
        try:
            await s.goto(url, allow_local_file=allow_local)
        except _d.UrlPolicyError as e:
            return _d.enrich_failure({**e.to_dict(), "profile": profile})
    snap = await s.snapshot()
    await _attach_open_context(s, snap, profile)
    if _d.journal.get_run(s) is None:
        try:
            _d.journal.session_start(s, profile)
        except Exception:
            _log_ignore(__name__, "reuse_journal_start")
    return {"ok": True, "already_open": True, "run_id": _d._run_id(s), **s.info(), **snap}

async def _spawn_session(profile, payload, url, allow_local, ephemeral_created):
    try:
        before_children = _d.proctree.descendant_pids()
    except Exception:  # noqa: BLE001
        before_children = set()
    try:
        s = await _d.open_session(profile, url=url, engine=payload.get("engine"),
                                  headless=payload.get("headless"), proxy_override=payload.get("proxy"),
                                  fallback_override=payload.get("fallback"), allow_local_file=allow_local)
    except _d.UrlPolicyError as e:
        _cleanup_leaked(before_children)
        if ephemeral_created:
            _d._cleanup_ephemeral(profile)
        return None, _d.enrich_failure({**e.to_dict(), "profile": profile})
    except Exception as e:  # noqa: BLE001
        _cleanup_leaked(before_children)
        if ephemeral_created:
            _d._cleanup_ephemeral(profile)
        code = getattr(e, "code", None)
        if code:
            return None, _d.enrich_failure({"ok": False, "code": str(code), "profile": profile,
                                            "error": f"{type(e).__name__}: {e}"})
        return None, _d.enrich_failure({
            "ok": False, "code": "OPEN_FAILED", "profile": profile, "error": f"{type(e).__name__}: {e}",
            "hint": "可运行 bk doctor 检查引擎 / 内核 / Chrome / 指纹模型"})
    try:
        s._child_pids = sorted(_d.proctree.descendant_pids() - before_children)
    except Exception:  # noqa: BLE001
        s._child_pids = []
    _d.SESSIONS[profile] = s
    s.last_used = time.time()
    return s, None

async def _finalize_new_session(s, profile, admission_warnings, profile_created, ephemeral_created):
    try:
        snap = await s.snapshot()
    except Exception as e:  # noqa: BLE001
        _d.SESSIONS.pop(profile, None)
        await _d._close_session_safe(s)
        if ephemeral_created:
            _d._cleanup_ephemeral(profile)
        return _d.enrich_failure({
            "ok": False, "code": "OPEN_FAILED", "profile": profile, "error": f"{type(e).__name__}: {e}",
            "hint": "浏览器已启动但首屏 snapshot 失败：运行 bk doctor 并在 open 后重试 snapshot；若页面卡死可 force close 后重开。"})
    await _attach_open_context(s, snap, profile)
    try:
        _d.journal.session_start(s, profile)
    except Exception:
        _log_ignore(__name__, "new_journal_start")
    out = {"ok": True, "already_open": False, "run_id": _d._run_id(s), **s.info(), **snap}
    if admission_warnings:
        out["memory_warning"] = {"level": "warn", "messages": admission_warnings,
            "memory": {**_d._memory_info(), "level": _d._memory_level(_d._memory_info().get("used_pct")),
                       "warn_pct": _d.MEM_WARN_PCT, "reject_pct": _d.MEM_REJECT_PCT, "evict_pct": _d.MEM_EVICT_PCT}}
    if profile_created:
        out["profile_created"] = True
        if _d.ephemeral.is_ephemeral(profile):
            out["profile_created_note"] = f"已创建临时 profile '{profile}'（--ephemeral）；close / 空闲回收 / daemon 重启时自动删除配置与数据。"
        else:
            out["profile_created_note"] = f"profile '{profile}' 不存在，已按本次 open 的 engine/headless 自动创建；之后可用 bk profile set 调整或 bk profile delete 删除。"
    if _d.ephemeral.is_ephemeral(profile):
        out["ephemeral"] = True
        out["ephemeral_note"] = "临时 profile：close 或空闲回收时自动删除，不写入长期配置；若需保留请改用普通 profile。"
    return out

async def handle_open_inner(payload):
    ephemeral_flag = bool(payload.get("ephemeral"))
    profile, err = _validate_profile_name(payload, ephemeral_flag)
    if err:
        return err
    url = payload.get("url")
    allow_local = bool(payload.get("allow_local_file"))
    if url:
        try:
            url = _d.validate_navigation_url(url, allow_local_file=allow_local)
        except _d.UrlPolicyError as e:
            return _d.enrich_failure({**e.to_dict(), "profile": profile or "default"})
    profile, profile_created, ephemeral_created, err = _prepare_profile(profile, payload, ephemeral_flag)
    if err:
        return err
    async with _d.CTRL_LOCK:
        s = _d.SESSIONS.get(profile)
        if s is not None and not _d._alive(s):
            try:
                _d.journal.record_session_end(s, "dead")
            except Exception:
                _log_ignore(__name__, "dead_session_end")
            _d.SESSIONS.pop(profile, None)
            await _d._close_session_safe(s)
            s = None
        if s is not None:
            return await _reuse_session(s, payload, profile, url, allow_local)
        admission_err, admission_warnings = await _d._admission_check(profile)
        if admission_err is not None:
            if ephemeral_created:
                _d._cleanup_ephemeral(profile)
            return _d.enrich_failure(admission_err)
        s, err = await _spawn_session(profile, payload, url, allow_local, ephemeral_created)
        if err:
            return err
        return await _finalize_new_session(s, profile, admission_warnings, profile_created, ephemeral_created)