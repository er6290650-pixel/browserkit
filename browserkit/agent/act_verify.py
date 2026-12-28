"""Agent Protocol v1：动作结果校验与响应组装（从 act.py 抽离）。"""
from __future__ import annotations

from .contract import (
    SCHEMA_VERSION,
    STATUS_BLOCKED,
    STATUS_NOT_VERIFIED,
    STATUS_VERIFIED,
    error_obj,
)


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


def _evaluate_outcome(action: str, payload: dict, readback: dict, target_el, before: dict, after: dict,
                      change: dict, tab_info: dict, target) -> tuple:
    expect = payload.get("expect")
    expect_failed = _expect_ok(expect or {}, after, readback, {"new_tab": tab_info.get("new_tab")}) if expect else []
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
    return status, verify_error, blocked


def _build_act_result(action: str, target, after: dict, settle: dict, exec_ms: float, tab_info: dict,
                      change: dict, blocked, verify_error, readback: dict, target_el, res: dict,
                      dest_target, observe_after) -> dict:
    result = {
        "schema_version": SCHEMA_VERSION,
        "status": None,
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
