"""Single-action executors for the Agent Protocol v1 act loop.

Extracted from act.py to flatten branching/nesting in _execute_action.
"""
from __future__ import annotations
from ..log_utils import ignore as _log_ignore

from pathlib import Path

from .. import humanize, paths, ui
from .contract import SCHEMA_VERSION, STATUS_FAILED, error_obj, guidance_for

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

async def _mark_secret(loc) -> None:
    try:
        await loc.evaluate("(el) => { try { el.setAttribute('data-bk-secret', '1'); } catch (e) {} }")
    except Exception:
        _log_ignore(__name__, "line 56")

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



async def _hittable(loc, timeout_ms: int, label: str, target) -> dict | None:
    try:
        await loc.scroll_into_view_if_needed(timeout=min(5000, timeout_ms))
    except Exception:
        _log_ignore(__name__, "line 78")
    hit = await loc.evaluate(HIT_TEST_JS)
    if hit.get("ok"):
        return None
    return _failed(
        hit.get("reason") or f"元素不可{label}", code=hit.get("code") or "HIT_TEST_FAILED",
        details={"handle": target, "occluder": hit.get("occluder")})


def _is_nav_error(exc: Exception) -> bool:
    msg = str(exc)
    return any(x in msg for x in (
        "Execution context was destroyed", "frame was detached",
        "most likely because of a navigation", "Target closed", "navigat"))


async def _wait_click_navigation(session, loc, before_url: str, timeout_ms: int) -> None:
    try:
        await session.page.wait_for_load_state("domcontentloaded", timeout=min(timeout_ms, 5000))
    except Exception:
        _log_ignore(__name__, "line 98")
    try:
        await loc.scroll_into_view_if_needed(timeout=1000)
    except Exception:
        _log_ignore(__name__, "line 102")
    if session.page.url == before_url:
        try:
            await session.page.wait_for_timeout(300)
        except Exception:
            _log_ignore(__name__, "line 107")


async def _click_action(session, loc, payload: dict, target, timeout_ms: int) -> tuple:
    err = await _hittable(loc, timeout_ms, "点击", target)
    if err:
        return None, err
    button = payload.get("button") or "left"
    click_count = int(payload.get("click_count") or 1)
    before_url = session.page.url
    try:
        if payload.get("fast_mode") or session.engine_kind != "chromium" or button != "left" or click_count != 1:
            await loc.click(button=button, click_count=click_count, timeout=timeout_ms)
        else:
            await humanize.human_click(session.page, loc, button=button, click_count=click_count)
        return {"ok": True, "clicked": target}, None
    except Exception as e:  # noqa: BLE001
        if not _is_nav_error(e):
            raise
        await _wait_click_navigation(session, loc, before_url, timeout_ms)
        return {"ok": True, "clicked": target, "navigation_during_click": True,
                 "note": str(e)[:160]}, None


async def _hold_action(session, loc, payload: dict, target, timeout_ms: int) -> tuple:
    err = await _hittable(loc, timeout_ms, "长按", target)
    if err:
        return None, err
    hold_ms = payload.get("hold_ms", payload.get("duration_ms", payload.get("ms", 5000)))
    held = await ui.perform_hold(
        session.page, loc, hold_ms=int(hold_ms or 5000),
        button=str(payload.get("button") or "left"), jitter=bool(payload.get("jitter", True)),
        timeout_ms=timeout_ms, engine_kind=session.engine_kind)
    return {"ok": True, "held": target, **held}, None


async def _drag_action(session, loc, payload: dict, target, dest_loc, dest_target, timeout_ms: int) -> tuple:
    err = await _hittable(loc, timeout_ms, "拖拽", target)
    if err:
        return None, err
    dst_pt = None
    if payload.get("to_x") is not None and payload.get("to_y") is not None:
        dst_pt = (float(payload["to_x"]), float(payload["to_y"]))
    drag_kwargs = dict(
        dest_locator=dest_loc, dest_point=dst_pt, dx=payload.get("dx"), dy=payload.get("dy"),
        steps=payload.get("steps"), duration_ms=payload.get("duration_ms"),
        button=str(payload.get("button") or "left"), jitter=bool(payload.get("jitter", True)),
        timeout_ms=timeout_ms, engine_kind=session.engine_kind)
    drag_res = await ui.perform_drag(session.page, loc, **drag_kwargs)
    return {"ok": True, "dragged": target, "to_target": dest_target, **drag_res}, None


async def _fill_action(loc, payload: dict, target, timeout_ms: int) -> dict:
    await loc.wait_for(state="visible", timeout=timeout_ms)
    await loc.fill(str(payload.get("text", "")), timeout=timeout_ms)
    if payload.get("secret"):
        await _mark_secret(loc)
    return {"ok": True, "filled": target}


async def _type_action(session, loc, payload: dict, target, timeout_ms: int) -> dict:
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
    return {"ok": True, "typed": target, "chars": len(text)}


async def _select_action(session, loc, payload: dict, target, timeout_ms: int) -> tuple:
    vals = labs = idxs = None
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
        return None, None, _failed("select 需要 values/label/text/index 之一", code="SELECT_VALUE_REQUIRED")
    sel_res = await ui.select_control(
        session.page, loc, values=vals, label=labs, index=idxs,
        timeout_ms=timeout_ms, engine_kind=session.engine_kind)
    if not sel_res.get("ok"):
        return None, None, _failed(
            sel_res.get("error") or "下拉选项未找到", code="SELECT_OPTION_NOT_FOUND",
            details={"handle": target, "options": sel_res.get("options")})
    res = {"ok": True, "selected": sel_res.get("selected") or [],
           "mode": sel_res.get("mode"), "requested": sel_res.get("requested")}
    readback = None
    if sel_res.get("mode") == "aria_combobox":
        readback = {"selected": sel_res.get("selected") or [], "input_type": "",
                     "display": sel_res.get("display") or {}}
    return res, readback, None


async def _upload_action(loc, payload: dict, target, timeout_ms: int) -> tuple:
    files = payload.get("files")
    if files is None and payload.get("path") is not None:
        files = [payload.get("path")]
    if isinstance(files, (str, Path)):
        files = [files]
    resolved = []
    for f in files or []:
        fp = Path(str(f))
        if not fp.is_absolute():
            fp = paths.ROOT / fp
        fp = fp.resolve()
        if not fp.exists():
            return None, _failed(f"待上传文件不存在: {fp}", code="FILE_NOT_FOUND")
        resolved.append(str(fp))
    if not resolved:
        return None, _failed("upload 需要至少一个文件路径", code="FILES_REQUIRED")
    await loc.wait_for(state="attached", timeout=timeout_ms)
    await loc.set_input_files(resolved, timeout=timeout_ms)
    return {"ok": True, "uploaded": [Path(x).name for x in resolved], "count": len(resolved)}, None


async def _finalize(loc, action: str, res, readback: dict) -> tuple:
    if loc is not None and action in ("fill", "type", "upload"):
        readback = await _read_element(loc)
    elif loc is not None and action == "select" and readback.get("selected") is None:
        readback = await _read_element(loc)
    return res, readback, None


async def _execute_action(session, action: str, payload: dict, loc, target, timeout_ms: int,
                          timeout: float, dest_loc, dest_target) -> tuple:
    """执行单个动作；返回 (res, readback, 错误响应或 None)。"""
    readback = {}
    try:
        if action == "navigate":
            url = payload.get("url") or payload.get("value")
            if not url:
                return None, readback, _failed("navigate 需要 url", code="URL_REQUIRED")
            res = await session.goto(str(url), wait_until=payload.get("wait_until") or "domcontentloaded",
                                     timeout=timeout_ms)
            return await _finalize(loc, action, res, readback)
        if action == "click":
            res, err = await _click_action(session, loc, payload, target, timeout_ms)
            return (None, readback, err) if err else await _finalize(loc, action, res, readback)
        if action == "hold":
            res, err = await _hold_action(session, loc, payload, target, timeout_ms)
            return (None, readback, err) if err else await _finalize(loc, action, res, readback)
        if action in ("drag", "drag_to"):
            res, err = await _drag_action(session, loc, payload, target, dest_loc, dest_target, timeout_ms)
            return (None, readback, err) if err else await _finalize(loc, action, res, readback)
        if action == "fill":
            res = await _fill_action(loc, payload, target, timeout_ms)
            return await _finalize(loc, action, res, readback)
        if action == "type":
            res = await _type_action(session, loc, payload, target, timeout_ms)
            return await _finalize(loc, action, res, readback)
        if action == "press":
            key = str(payload.get("key") or "Enter")
            await session.page.keyboard.press(key)
            res = {"ok": True, "key": payload.get("key") or "Enter"}
            return await _finalize(loc, action, res, readback)
        if action == "scroll":
            res = await session.scroll(payload.get("direction") or "down", int(payload.get("amount") or 600))
            return await _finalize(loc, action, res, readback)
        if action == "select":
            res, sel_readback, err = await _select_action(session, loc, payload, target, timeout_ms)
            if err:
                return None, readback, err
            return await _finalize(loc, action, res, sel_readback or {})
        if action == "upload":
            res, err = await _upload_action(loc, payload, target, timeout_ms)
            return (None, readback, err) if err else await _finalize(loc, action, res, readback)
        if action in ("back", "forward", "reload"):
            res = await session.history(action)
            return await _finalize(loc, action, res, readback)
        if action == "wait_for":
            res = await session.wait(seconds=payload.get("seconds"), selector=payload.get("selector"),
                                     text=payload.get("text"), timeout=timeout_ms)
            return await _finalize(loc, action, res, readback)
        return None, readback, _failed(f"动作未实现: {action}", code="ACTION_NOT_IMPLEMENTED")
    except Exception as e:  # noqa: BLE001
        return None, readback, _failed(
            f"{type(e).__name__}: {e}", code="ACTION_EXCEPTION",
            details={"action": action, "target": target})
