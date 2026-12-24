"""Agent Protocol v1：动作执行（前置校验 → 执行 → settle → 后置校验 → 新观察）。"""
from __future__ import annotations

import asyncio
import re
import time
from pathlib import Path

from .. import humanize, paths, ui
from .contract import (
    ACTION_WHITELIST,
    SCHEMA_VERSION,
    STATUS_BLOCKED,
    STATUS_FAILED,
    STATUS_NOT_VERIFIED,
    STATUS_STALE,
    STATUS_VERIFIED,
    TARGET_REQUIRED,
    error_obj,
    guidance_for,
)
from .observe import agent_observe

_HANDLE_RE = re.compile(r"^h_[A-Za-z0-9_]+$")

HIT_TEST_JS = r"""
(el) => {
  const r = el.getBoundingClientRect();
  if (r.width < 2 || r.height < 2) return {ok: false, code: 'NOT_VISIBLE', reason: '元素尺寸过小'};
  const x = r.left + r.width / 2, y = r.top + r.height / 2;
  if (x < 0 || y < 0 || x > window.innerWidth || y > window.innerHeight) {
    return {ok: false, code: 'OUT_OF_VIEWPORT', reason: '元素不在视口内'};
  }
  const top = document.elementFromPoint(x, y);
  const contains = (p, c) => {
    let n = c, guard = 0;
    while (n && guard++ < 120) {
      if (n === p) return true;
      n = n.parentNode || n.host;
    }
    return false;
  };
  if (top && (contains(el, top) || contains(top, el))) return {ok: true};
  const t = top ? {
    tag: top.tagName || '',
    id: top.id || '',
    class: String(top.className || '').slice(0, 80),
    text: String(top.innerText || top.textContent || '').replace(/\s+/g, ' ').trim().slice(0, 60)
  } : null;
  return {ok: false, code: 'OCCLUDED', reason: '点击位置被其他元素遮挡', occluder: t};
}
"""

SETTLE_JS = r"""
async ({quiet, timeout}) => {
  const start = performance.now();
  let last = performance.now();
  let obs = null;
  try {
    obs = new MutationObserver(() => { last = performance.now(); });
    obs.observe(document.documentElement || document, {
      subtree: true, childList: true, attributes: true, characterData: true
    });
  } catch (e) {}
  return await new Promise(resolve => {
    const finish = (ok) => {
      try { if (obs) obs.disconnect(); } catch (e) {}
      resolve({settled: !!ok, waited_ms: Math.round(performance.now() - start), ready: document.readyState});
    };
    const tick = () => {
      const now = performance.now();
      const ready = document.readyState !== 'loading';
      if (now - start >= timeout) {
        finish(ready && (now - last) >= Math.min(quiet, 120));
        return;
      }
      if (ready && now - last >= quiet) { finish(true); return; }
      setTimeout(tick, 25);
    };
    tick();
  });
}
"""


def _stale(message: str, code="STALE_HANDLE", details=None) -> dict:
    g = guidance_for(code, message, details)
    return {
        "schema_version": SCHEMA_VERSION,
        "status": STATUS_STALE,
        "error": error_obj(code, message, details),
        "blocked": None,
        "next_action": g["next_action"],
        "hint": g["hint"],
        "retryable": g["retryable"],
    }


def _failed(message: str, code="ACTION_FAILED", details=None, status=STATUS_FAILED) -> dict:
    g = guidance_for(code, message, details)
    return {
        "schema_version": SCHEMA_VERSION,
        "status": status,
        "error": error_obj(code, message, details),
        "blocked": None,
        "next_action": g["next_action"],
        "hint": g["hint"],
        "retryable": g["retryable"],
    }


def _blocked(reason: str, message: str, details=None, blocked_obj=None) -> dict:
    b = blocked_obj or {"reason": reason, "human_required": True}
    b.setdefault("reason", reason)
    g = guidance_for(reason.upper(), message, details)
    return {
        "schema_version": SCHEMA_VERSION,
        "status": STATUS_BLOCKED,
        "error": error_obj(reason.upper(), message, details),
        "blocked": b,
        "next_action": g["next_action"],
        "hint": g["hint"],
        "retryable": g["retryable"],
    }


async def _find_handle(session, handle: str):
    for idx, fr in enumerate(session._frames()):
        try:
            loc = fr.locator(f'[data-bk-uid="{handle}"]').first
            if await loc.count() > 0:
                return idx, fr, loc
        except Exception:
            continue
    return None


async def _pending_net_count(session, recent_s: float = 2.0) -> int:
    try:
        now_rel = time.time() - session.opened_at
        n = 0
        for e in list(session.net):
            if e.get("status") is None and not e.get("failed") and (now_rel - float(e.get("at") or 0)) <= recent_s:
                n += 1
        return n
    except Exception:
        return 0


async def _settle(session, timeout_ms: int = 3000, quiet_ms: int = 250) -> dict:
    t0 = time.perf_counter()
    page = session.page
    data = {"settled": False, "waited_ms": 0, "ready": ""}
    deadline = t0 + max(0.2, timeout_ms / 1000.0)
    # 导航类动作：先等文档可用
    try:
        await page.wait_for_load_state("domcontentloaded", timeout=min(5000, max(500, timeout_ms)))
    except Exception:
        pass
    for attempt in range(2):
        remain_ms = int(max(150, (deadline - time.perf_counter()) * 1000))
        try:
            data = await page.evaluate(SETTLE_JS, {"quiet": quiet_ms, "timeout": min(remain_ms, 2500)})
            break
        except Exception as e:  # 导航导致 context destroyed，稍后重试
            if attempt == 1:
                data = {"settled": False, "waited_ms": 0, "ready": "", "error": str(e)[:120]}
            else:
                await asyncio.sleep(0.15)
                try:
                    await page.wait_for_load_state("domcontentloaded", timeout=2500)
                except Exception:
                    pass
    # 轻量网络静默检查（只卡最近 2 秒内仍无 status 的请求，避免长连接误伤）
    while time.perf_counter() < deadline:
        pending = await _pending_net_count(session)
        if pending == 0:
            break
        await asyncio.sleep(0.06)
    waited = round((time.perf_counter() - t0) * 1000, 1)
    return {
        "settled": bool(data.get("settled")),
        "waited_ms": waited,
        "ready": data.get("ready") or "",
        **({"error": data["error"]} if data.get("error") else {}),
    }


async def _read_element(loc) -> dict:
    try:
        return await loc.evaluate("""(el) => ({
          value: (el.value !== undefined && el.value !== null) ? String(el.value) : null,
          value_len: (el.value !== undefined && el.value !== null) ? String(el.value).length : null,
          input_type: (el.getAttribute && (el.getAttribute('type') || '')) || '',
          checked: !!el.checked,
          selected: (el.tagName === 'SELECT') ? Array.from(el.selectedOptions || []).map(o => o.value) : null,
          files: (el.tagName === 'INPUT' && (el.getAttribute('type') || '').toLowerCase() === 'file') ? (el.files ? el.files.length : 0) : null,
          invalid: (el.getAttribute && el.getAttribute('aria-invalid') === 'true') || false
        })""")
    except Exception:
        return {}


def _expect_ok(expect: dict, after: dict, readback: dict, meta: dict | None = None) -> list[str]:
    failed = []
    if not isinstance(expect, dict):
        return failed
    meta = meta or {}
    url = after.get("url") or ""
    title = after.get("title") or ""
    page_text = ((after.get("text") or {}).get("content") or "")
    if expect.get("url_contains") and expect["url_contains"] not in url:
        failed.append("url_contains")
    if expect.get("url_equals") and expect["url_equals"] != url:
        failed.append("url_equals")
    if expect.get("title_contains") and expect["title_contains"] not in title:
        failed.append("title_contains")
    if expect.get("text_contains") and str(expect["text_contains"]).lower() not in page_text.lower():
        failed.append("text_contains")
    if expect.get("text_not_contains") and str(expect["text_not_contains"]).lower() in page_text.lower():
        failed.append("text_not_contains")
    if "new_tab" in expect:
        if bool(meta.get("new_tab")) != bool(expect.get("new_tab")):
            failed.append("new_tab")
    if "blocked" in expect:
        has = bool(after.get("blocked"))
        if has != bool(expect["blocked"]):
            failed.append("blocked")
    spec = expect.get("element_appears")
    if spec:
        found = False
        txt = page_text.lower()
        for e in after.get("elements") or []:
            if spec.get("role") and e.get("role") != spec.get("role"):
                continue
            nm = (e.get("name") or "").lower()
            want = str(spec.get("name_contains") or "").lower()
            if want and want not in nm and want not in txt:
                continue
            found = True
            break
        if not found:
            failed.append("element_appears")
    if "value_equals" in expect:
        want = str(expect.get("value_equals"))
        if readback.get("input_type") == "password":
            if readback.get("value_len") != len(want):
                failed.append("value_equals")
        elif readback.get("value") != want:
            failed.append("value_equals")
    return failed


def _observed_change(before: dict, after: dict) -> dict:
    prev_e = {e.get("handle"): e for e in (before.get("elements") or []) if e.get("handle")}
    cur_e = {e.get("handle"): e for e in (after.get("elements") or []) if e.get("handle")}
    added = [h for h in cur_e if h not in prev_e]
    removed = [h for h in prev_e if h not in cur_e]
    changed = []
    for h, c in cur_e.items():
        p = prev_e.get(h)
        if not p:
            continue
        if (any(p.get(k) != c.get(k) for k in ("role", "name", "value", "risk"))
                or p.get("state") != c.get("state")):
            changed.append(h)

    def bs(o):
        b = (o or {}).get("blocked")
        return None if not b else (b.get("reason"), b.get("widget_family"))

    prev_text = ((before.get("text") or {}).get("content") or "")
    cur_text = ((after.get("text") or {}).get("content") or "")
    return {
        "url_changed": (before.get("url") or "") != (after.get("url") or ""),
        "title_changed": (before.get("title") or "") != (after.get("title") or ""),
        "text_changed": prev_text != cur_text,
        "dom_changed": bool(added or removed or changed),
        "added": added[:20],
        "removed": removed[:20],
        "changed": changed[:20],
        "blocked_changed": bs(before) != bs(after),
    }


async def _mark_secret(loc) -> None:
    try:
        await loc.evaluate("(el) => { try { el.setAttribute('data-bk-secret', '1'); } catch (e) {} }")
    except Exception:
        pass


async def _maybe_switch_new_tab(session, before_pages: list, wait_ms: int = 350) -> dict:
    """点击/回车可能打开新标签页：短暂轮询并切过去，保证后续观察作用在新页面。"""
    before_ids = {id(p) for p in (before_pages or [])}
    deadline = time.monotonic() + max(50, int(wait_ms)) / 1000.0
    pages_now = []
    while True:
        try:
            pages_now = [p for p in session.ctx.pages if not p.is_closed()]
            new_pages = [p for p in pages_now if id(p) not in before_ids]
            if new_pages:
                np = new_pages[-1]
                try:
                    await np.wait_for_load_state("domcontentloaded", timeout=min(5000, max(1000, wait_ms * 4)))
                except Exception:
                    pass
                session.page = np
                try:
                    session._attach_page(np)
                except Exception:
                    pass
                try:
                    await np.bring_to_front()
                except Exception:
                    pass
                return {"new_tab": True, "tab_count": len(pages_now), "url": np.url}
        except Exception:
            break
        if time.monotonic() >= deadline:
            break
        await asyncio.sleep(0.05)
    try:
        pages_now = [p for p in session.ctx.pages if not p.is_closed()]
    except Exception:
        pages_now = before_pages or []
    return {"new_tab": False, "tab_count": len(pages_now), "url": getattr(session.page, "url", "")}


async def _run_fill_many(session, before: dict, payload: dict, timeout_ms: int, observe_after: bool) -> dict:
    fields = payload.get("fields") or payload.get("items")
    if not isinstance(fields, list) or not fields:
        return _failed("fill_many 需要非空 fields 列表", code="FIELDS_REQUIRED")
    if len(fields) > 30:
        return _failed("fill_many 单次最多 30 个字段", code="TOO_MANY_FIELDS")
    timeout = timeout_ms / 1000.0
    t0 = time.perf_counter()
    results = []
    all_ok = True
    for idx, item in enumerate(fields):
        if not isinstance(item, dict):
            return _failed(f"fields[{idx}] 必须是对象", code="INVALID_FIELD")
        handle = str(item.get("target") or item.get("handle") or "")
        if not _HANDLE_RE.match(handle):
            return _failed(f"fields[{idx}] 非法 handle: {handle!r}", code="INVALID_HANDLE")
        target_el = next((e for e in (before.get("elements") or []) if e.get("handle") == handle), None)
        if target_el is None:
            return _stale(f"handle {handle} 不属于当前快照", code="STALE_HANDLE")
        st = target_el.get("state") or {}
        if not st.get("visible", True) or not st.get("enabled", True):
            return _failed(f"元素不可操作: {handle}", code="ELEMENT_NOT_ACTIONABLE",
                           details={"handle": handle, "state": st})
        found = await _find_handle(session, handle)
        if not found:
            return _stale(f"handle {handle} 已不在 DOM 中，请重新 observe", code="STALE_HANDLE")
        _frame_idx, _fr, loc = found
        text = str(item.get("text", ""))
        try:
            await loc.wait_for(state="visible", timeout=timeout_ms)
            await loc.fill(text, timeout=timeout_ms)
            if item.get("secret"):
                await _mark_secret(loc)
            readback = await _read_element(loc)
        except Exception as e:  # noqa: BLE001
            return _failed(f"fill_many fields[{idx}] 失败: {type(e).__name__}: {e}",
                           code="ACTION_EXCEPTION", details={"handle": handle})
        is_secret = bool(item.get("secret")) or (readback.get("input_type") or "").lower() == "password"
        if is_secret:
            ok_val = readback.get("value_len") == len(text)
        else:
            ok_val = readback.get("value") == text
        all_ok = all_ok and ok_val
        results.append({
            "target": handle,
            "verified": ok_val,
            "secret": is_secret,
            "value_len": readback.get("value_len"),
            "input_type": readback.get("input_type") or target_el.get("type"),
            "invalid": bool(readback.get("invalid")),
        })
    exec_ms = round((time.perf_counter() - t0) * 1000, 1)
    settle = await _settle(session, timeout_ms=min(3500, max(400, timeout_ms)))
    after = await agent_observe(session, {
        "mode": "viewport", "max_elements": 120, "max_text": 3000,
        "auto_captcha": bool(payload.get("auto_captcha")),
        "captcha_timeout": payload.get("captcha_timeout"),
    })
    change = _observed_change(before, after)
    expect_failed = _expect_ok(payload.get("expect") or {}, after, {}, {"new_tab": False}) if payload.get("expect") else []
    status = STATUS_VERIFIED if all_ok else STATUS_NOT_VERIFIED
    verify_error = None
    if not all_ok:
        verify_error = error_obj("FILL_MANY_PARTIAL", "部分输入框读回值未确认", {"fields": results})
    if expect_failed:
        status = STATUS_NOT_VERIFIED
        verify_error = error_obj("EXPECTATION_FAILED", "未满足显式 expect", {"failed": expect_failed})
    blocked = after.get("blocked")
    if blocked:
        status = STATUS_BLOCKED
        verify_error = error_obj(str(blocked.get("reason") or "BLOCKED").upper(),
                                 "页面进入需要外部处理的阻塞状态", blocked)
    result = {
        "schema_version": SCHEMA_VERSION,
        "status": status,
        "action": "fill_many",
        "snapshot_id": after.get("snapshot_id"),
        "filled_count": sum(1 for r in results if r["verified"]),
        "fields": results,
        "settled": settle.get("settled"),
        "settle_ms": settle.get("waited_ms"),
        "exec_ms": exec_ms,
        "observed_change": change,
        "blocked": blocked,
        "error": verify_error,
    }
    if after.get("captcha_auto"):
        result["captcha_auto"] = after.get("captcha_auto")
    if observe_after:
        result["observation"] = after
    return result


async def agent_act(session, payload: dict | None = None) -> dict:
    payload = payload or {}
    before = getattr(session, "_agent_last_obs", None)
    snapshot_id = payload.get("snapshot_id")
    if not before:
        return _stale("还没有当前快照，请先调用 /v1/observe", code="SNAPSHOT_REQUIRED")
    if not snapshot_id:
        return _stale("act 需要携带 snapshot_id", code="SNAPSHOT_REQUIRED")
    if snapshot_id != before.get("snapshot_id"):
        return _stale("snapshot_id 已过期，请重新 observe", code="STALE_SNAPSHOT",
                      details={"current_snapshot_id": before.get("snapshot_id"), "given": snapshot_id})

    action = str(payload.get("action") or "").strip()
    if action not in ACTION_WHITELIST:
        return _failed(f"不支持的动作: {action!r}", code="INVALID_ACTION")
    target = payload.get("target") or payload.get("handle")
    timeout_ms = max(1000, min(120000, int(payload.get("timeout_ms") or 15000)))
    timeout = timeout_ms / 1000.0
    observe_after = payload.get("observe_after", True)
    if action == "fill_many":
        return await _run_fill_many(session, before, payload, timeout_ms, bool(observe_after))
    try:
        before_pages = [p for p in session.ctx.pages if not p.is_closed()]
    except Exception:
        before_pages = []

    # 目标元素前置校验
    target_el = None
    loc = None
    frame_idx = None
    dest_loc = None
    dest_target = payload.get("to_target") or payload.get("to_handle") or payload.get("dest_target")
    if action in TARGET_REQUIRED:
        if not target:
            return _failed(f"{action} 需要 target handle", code="TARGET_REQUIRED")
        if not _HANDLE_RE.match(str(target)):
            return _failed(f"非法 handle: {target!r}", code="INVALID_HANDLE")
        for e in before.get("elements") or []:
            if e.get("handle") == target:
                target_el = e
                break
        if target_el is None:
            return _stale(f"handle {target} 不属于当前快照", code="STALE_HANDLE",
                          details={"snapshot_id": before.get("snapshot_id")})
        st = target_el.get("state") or {}
        if not st.get("visible", True) or not st.get("enabled", True):
            return _failed(f"元素不可操作: {target}", code="ELEMENT_NOT_ACTIONABLE",
                           details={"state": st, "role": target_el.get("role"), "name": target_el.get("name")})
        # 危险动作策略
        risk = target_el.get("risk") or "safe"
        if risk in ("destructive", "payment") and not payload.get("confirm_risk"):
            return _blocked(
                "risk_confirm",
                f"操作命中风险类型 {risk}，需要人工确认",
                details={"handle": target, "name": target_el.get("name"), "risk": risk},
                blocked_obj={"reason": "risk_confirm", "risk": risk, "handle": target,
                             "name": target_el.get("name"), "human_required": True},
            )
        found = await _find_handle(session, str(target))
        if not found:
            return _stale(f"handle {target} 已不在 DOM 中，请重新 observe", code="STALE_HANDLE")
        frame_idx, _fr, loc = found
        # 拖拽目标：handle（须属于当前快照）或页面坐标或 dx/dy 偏移
        if action in ("drag", "drag_to"):
            has_point = payload.get("to_x") is not None and payload.get("to_y") is not None
            has_offset = payload.get("dx") is not None or payload.get("dy") is not None
            if dest_target:
                if not _HANDLE_RE.match(str(dest_target)):
                    return _failed(f"非法 to_target handle: {dest_target!r}", code="INVALID_HANDLE")
                dest_el = next((e for e in (before.get("elements") or [])
                                if e.get("handle") == dest_target), None)
                if dest_el is None:
                    return _stale(f"to_target {dest_target} 不属于当前快照", code="STALE_HANDLE",
                                  details={"snapshot_id": before.get("snapshot_id")})
                dst_state = dest_el.get("state") or {}
                if not dst_state.get("visible", True) or not dst_state.get("enabled", True):
                    return _failed(f"拖拽目标不可操作: {dest_target}", code="ELEMENT_NOT_ACTIONABLE",
                                   details={"handle": dest_target, "state": dst_state})
                found_dest = await _find_handle(session, str(dest_target))
                if not found_dest:
                    return _stale(f"to_target {dest_target} 已不在 DOM 中，请重新 observe", code="STALE_HANDLE")
                _dfr_idx, _dfr, dest_loc = found_dest
            elif not has_point and not has_offset:
                return _failed(
                    "drag 需要 to_target（目标元素 handle）、to_x+to_y（页面坐标）或 dx/dy（偏移）之一",
                    code="TARGET_REQUIRED", details={"action": action},
                )

    t_exec0 = time.perf_counter()
    error = None
    readback = {}
    try:
        if action == "navigate":
            url = payload.get("url") or payload.get("value")
            if not url:
                return _failed("navigate 需要 url", code="URL_REQUIRED")
            res = await session.goto(str(url), wait_until=payload.get("wait_until") or "domcontentloaded",
                                     timeout=timeout_ms)
        elif action == "click":
            try:
                await loc.scroll_into_view_if_needed(timeout=min(5000, timeout_ms))
            except Exception:
                pass
            hit = await loc.evaluate(HIT_TEST_JS)
            if not hit.get("ok"):
                return _failed(hit.get("reason") or "元素不可点击", code=hit.get("code") or "HIT_TEST_FAILED",
                               details={"handle": target, "occluder": hit.get("occluder")})
            button = payload.get("button") or "left"
            click_count = int(payload.get("click_count") or 1)
            before_url = session.page.url
            try:
                if payload.get("fast_mode") or session.engine_kind != "chromium" or button != "left" or click_count != 1:
                    await loc.click(button=button, click_count=click_count, timeout=timeout_ms)
                else:
                    await humanize.human_click(session.page, loc, button=button, click_count=click_count)
                res = {"ok": True, "clicked": target}
            except Exception as e:  # noqa: BLE001
                msg = str(e)
                nav_err = any(x in msg for x in (
                    "Execution context was destroyed", "frame was detached",
                    "most likely because of a navigation", "Target closed",
                    "navigat"))
                if not nav_err:
                    raise
                # 点击触发了整页导航时，Playwright 的 click 可能因旧执行上下文销毁而抛错；
                # 这不是动作失败，等新文档就绪后继续走 settle + 后置观察。
                try:
                    await session.page.wait_for_load_state("domcontentloaded", timeout=min(timeout_ms, 5000))
                except Exception:
                    pass
                try:
                    await loc.scroll_into_view_if_needed(timeout=1000)
                except Exception:
                    pass
                if session.page.url == before_url:
                    try:
                        await session.page.wait_for_timeout(300)
                    except Exception:
                        pass
                res = {"ok": True, "clicked": target, "navigation_during_click": True,
                       "note": msg[:160]}
        elif action == "hold":
            try:
                await loc.scroll_into_view_if_needed(timeout=min(5000, timeout_ms))
            except Exception:
                pass
            hit = await loc.evaluate(HIT_TEST_JS)
            if not hit.get("ok"):
                return _failed(hit.get("reason") or "元素不可长按", code=hit.get("code") or "HIT_TEST_FAILED",
                               details={"handle": target, "occluder": hit.get("occluder")})
            hold_ms = payload.get("hold_ms", payload.get("duration_ms", payload.get("ms", 5000)))
            held = await ui.perform_hold(
                session.page, loc,
                hold_ms=int(hold_ms or 5000),
                button=str(payload.get("button") or "left"),
                jitter=bool(payload.get("jitter", True)),
                timeout_ms=timeout_ms,
                engine_kind=session.engine_kind,
            )
            res = {"ok": True, "held": target, **held}
        elif action in ("drag", "drag_to"):
            try:
                await loc.scroll_into_view_if_needed(timeout=min(5000, timeout_ms))
            except Exception:
                pass
            hit = await loc.evaluate(HIT_TEST_JS)
            if not hit.get("ok"):
                return _failed(hit.get("reason") or "元素不可拖拽", code=hit.get("code") or "HIT_TEST_FAILED",
                               details={"handle": target, "occluder": hit.get("occluder")})
            dst_pt = None
            if payload.get("to_x") is not None and payload.get("to_y") is not None:
                dst_pt = (float(payload["to_x"]), float(payload["to_y"]))
            drag_kwargs = dict(
                dest_locator=dest_loc, dest_point=dst_pt,
                dx=payload.get("dx"), dy=payload.get("dy"),
                steps=payload.get("steps"), duration_ms=payload.get("duration_ms"),
                button=str(payload.get("button") or "left"),
                jitter=bool(payload.get("jitter", True)),
                timeout_ms=timeout_ms, engine_kind=session.engine_kind,
            )
            drag_res = await ui.perform_drag(session.page, loc, **drag_kwargs)
            res = {"ok": True, "dragged": target, "to_target": dest_target, **drag_res}
        elif action == "fill":
            await loc.wait_for(state="visible", timeout=timeout_ms)
            await loc.fill(str(payload.get("text", "")), timeout=timeout_ms)
            if payload.get("secret"):
                await _mark_secret(loc)
            res = {"ok": True, "filled": target}
        elif action == "type":
            await loc.wait_for(state="visible", timeout=timeout_ms)
            text = str(payload.get("text", ""))
            if payload.get("fast_mode") or session.engine_kind != "chromium":
                await loc.fill(text, timeout=timeout_ms)
            else:
                try:
                    await loc.focus(timeout=min(5000, timeout_ms))
                except Exception:
                    await loc.click(timeout=timeout_ms)
                await humanize.human_type(session.page, text)
            if payload.get("secret"):
                await _mark_secret(loc)
            res = {"ok": True, "typed": target, "chars": len(text)}
        elif action == "press":
            await session.page.keyboard.press(str(payload.get("key") or "Enter"))
            res = {"ok": True, "key": payload.get("key") or "Enter"}
        elif action == "scroll":
            res = await session.scroll(payload.get("direction") or "down", int(payload.get("amount") or 600))
        elif action == "select":
            vals = None
            labs = None
            idxs = None
            if payload.get("values") is not None:
                v = payload["values"]
                vals = [str(x) for x in v] if isinstance(v, (list, tuple)) else [str(v)]
            elif payload.get("value") is not None:
                vals = [str(payload["value"])]
            elif payload.get("label") is not None:
                v = payload["label"]
                labs = [str(x) for x in v] if isinstance(v, (list, tuple)) else [str(v)]
            elif payload.get("text") is not None:
                labs = [str(payload["text"])]
            elif payload.get("index") is not None:
                v = payload["index"]
                idxs = [int(x) for x in v] if isinstance(v, (list, tuple)) else [int(v)]
            else:
                return _failed("select 需要 values/label/text/index 之一", code="SELECT_VALUE_REQUIRED")
            sel_res = await ui.select_control(
                session.page, loc, values=vals, label=labs, index=idxs,
                timeout_ms=timeout_ms, engine_kind=session.engine_kind,
            )
            if not sel_res.get("ok"):
                return _failed(sel_res.get("error") or "下拉选项未找到", code="SELECT_OPTION_NOT_FOUND",
                               details={"handle": target, "options": sel_res.get("options")})
            res = {"ok": True, "selected": sel_res.get("selected") or [],
                   "mode": sel_res.get("mode"), "requested": sel_res.get("requested")}
            if sel_res.get("mode") == "aria_combobox":
                readback = {"selected": sel_res.get("selected") or [], "input_type": "",
                            "display": sel_res.get("display") or {}}
        elif action == "upload":
            files = payload.get("files")
            if files is None and payload.get("path") is not None:
                files = [payload.get("path")]
            if isinstance(files, (str, Path)):
                files = [files]
            resolved = []
            for f in files or []:
                p = Path(str(f))
                if not p.is_absolute():
                    p = paths.ROOT / p
                p = p.resolve()
                if not p.exists():
                    return _failed(f"待上传文件不存在: {p}", code="FILE_NOT_FOUND")
                resolved.append(str(p))
            if not resolved:
                return _failed("upload 需要至少一个文件路径", code="FILES_REQUIRED")
            await loc.wait_for(state="attached", timeout=timeout_ms)
            await loc.set_input_files(resolved, timeout=timeout_ms)
            res = {"ok": True, "uploaded": [Path(x).name for x in resolved], "count": len(resolved)}
        elif action in ("back", "forward", "reload"):
            res = await session.history(action)
        elif action == "wait_for":
            res = await session.wait(seconds=payload.get("seconds"), selector=payload.get("selector"),
                                     text=payload.get("text"), timeout=timeout_ms)
        else:
            return _failed(f"动作未实现: {action}", code="ACTION_NOT_IMPLEMENTED")

        if loc is not None and action in ("fill", "type", "upload"):
            readback = await _read_element(loc)
        elif loc is not None and action == "select" and readback.get("selected") is None:
            readback = await _read_element(loc)
    except Exception as e:  # noqa: BLE001
        error = error_obj("ACTION_EXCEPTION", f"{type(e).__name__}: {e}")
        return _failed(f"{type(e).__name__}: {e}", code="ACTION_EXCEPTION",
                       details={"action": action, "target": target})
    tab_info = {"new_tab": False, "tab_count": 0, "url": ""}
    if action in ("click", "press", "hold", "drag", "drag_to"):
        tab_info = await _maybe_switch_new_tab(session, before_pages)
    exec_ms = round((time.perf_counter() - t_exec0) * 1000, 1)

    # settle + 后置观察
    settle = await _settle(session, timeout_ms=min(3500, max(400, timeout_ms)))
    after = await agent_observe(session, {
        "mode": "viewport", "max_elements": 120, "max_text": 3000,
        "auto_captcha": bool(payload.get("auto_captcha")),
        "captcha_timeout": payload.get("captcha_timeout"),
    })
    change = _observed_change(before, after)

    # 显式预期
    expect = payload.get("expect")
    expect_failed = _expect_ok(expect or {}, after, readback, {"new_tab": tab_info.get("new_tab")}) if expect else []

    # 自动后置校验
    status = STATUS_VERIFIED
    verify_error = None
    if action in ("fill", "type"):
        want = str(payload.get("text", ""))
        pwd = (readback.get("input_type") or "").lower() == "password" or (target_el or {}).get("type") == "password"
        got = readback.get("value")
        if pwd:
            ok_val = readback.get("value_len") == len(want)
        else:
            ok_val = got == want
        if not ok_val:
            status = STATUS_NOT_VERIFIED
            verify_error = error_obj("VALUE_NOT_CONFIRMED", "输入后读回值与预期不一致",
                                     {"handle": target, "expected_len": len(want),
                                      "actual_len": readback.get("value_len")})
    elif action == "select":
        sel = readback.get("selected")
        if sel is not None and len(sel) == 0:
            status = STATUS_NOT_VERIFIED
            verify_error = error_obj("SELECT_NOT_CONFIRMED", "下拉选择后没有选中值", {"handle": target})
    elif action == "upload":
        if readback.get("files") == 0:
            status = STATUS_NOT_VERIFIED
            verify_error = error_obj("UPLOAD_NOT_CONFIRMED", "文件输入框未收到文件", {"handle": target})
    elif action in ("click", "press", "hold", "drag", "drag_to"):
        changed = (change["url_changed"] or change["title_changed"] or change["dom_changed"]
                   or change["text_changed"] or change["blocked_changed"]
                   or tab_info.get("new_tab"))
        if not changed:
            status = STATUS_NOT_VERIFIED
            verify_error = error_obj("NO_OBSERVED_CHANGE", "动作已发出，但页面没有可观察变化",
                                     {"action": action, "target": target})
    elif action == "scroll":
        prev_y = (((before.get("page_state") or {}).get("scroll")) or {}).get("y")
        new_y = (((after.get("page_state") or {}).get("scroll")) or {}).get("y")
        max_y = (((after.get("page_state") or {}).get("scroll")) or {}).get("max_y") or 0
        if prev_y == new_y and max_y > 0:
            status = STATUS_NOT_VERIFIED
            verify_error = error_obj("NO_SCROLL_CHANGE", "滚动后位置没有变化",
                                     {"before_y": prev_y, "after_y": new_y, "max_y": max_y})

    if expect_failed:
        status = STATUS_NOT_VERIFIED
        verify_error = error_obj("EXPECTATION_FAILED", "未满足显式 expect", {"failed": expect_failed})

    blocked = after.get("blocked")
    if blocked:
        status = STATUS_BLOCKED
        verify_error = error_obj(str(blocked.get("reason") or "BLOCKED").upper(),
                                 "页面进入需要外部处理的阻塞状态", blocked)

    result = {
        "schema_version": SCHEMA_VERSION,
        "status": status,
        "action": action,
        "target": target,
        "snapshot_id": after.get("snapshot_id"),
        "settled": settle.get("settled"),
        "settle_ms": settle.get("waited_ms"),
        "exec_ms": exec_ms,
        "new_tab": bool(tab_info.get("new_tab")),
        "tab_count": tab_info.get("tab_count"),
        "observed_change": change,
        "blocked": blocked,
        "error": verify_error,
        "timing_ms": {"exec": exec_ms, "settle": settle.get("waited_ms")},
    }
    if after.get("captcha_auto"):
        result["captcha_auto"] = after.get("captcha_auto")
    if action in ("fill", "type"):
        # 不返回明文，仅返回校验摘要
        result["input_readback"] = {
            "value_len": readback.get("value_len"),
            "input_type": readback.get("input_type") or (target_el or {}).get("type"),
            "invalid": bool(readback.get("invalid")),
        }
    if action == "upload":
        result["uploaded_count"] = readback.get("files")
    if action == "select":
        result["select"] = {"mode": res.get("mode"), "selected": res.get("selected"),
                            "requested": res.get("requested")}
    if action == "hold":
        result["hold"] = {"held_ms": res.get("held_ms"), "requested_ms": res.get("requested_ms"),
                          "button": res.get("button"), "box": res.get("box")}
    if action in ("drag", "drag_to"):
        result["drag"] = {
            "to_target": dest_target,
            "from_point": res.get("from_point"),
            "to_point": res.get("to_point"),
            "dx": res.get("dx"),
            "dy": res.get("dy"),
            "steps": res.get("steps"),
            "duration_ms": res.get("duration_ms"),
            "source_box": res.get("source_box"),
            "dest_box": res.get("dest_box"),
        }
    if observe_after:
        result["observation"] = after
    return result