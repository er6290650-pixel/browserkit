"""Agent Protocol v1：验证码自动调度（仅支持 YesCaptcha 已覆盖的验证码族）。"""
from __future__ import annotations

import time
from typing import Any


def _summarize_solve(res: dict[str, Any], elapsed_ms: float) -> dict[str, Any]:
    injected = res.get("injected") if isinstance(res.get("injected"), dict) else {}
    out: dict[str, Any] = {
        "attempted": True,
        "ok": bool(res.get("ok")),
        "elapsed_ms": round(elapsed_ms, 1),
        "captcha_type": res.get("captcha_type"),
        "taskType": res.get("taskType"),
        "price_points": res.get("price_points"),
        "errorCode": res.get("errorCode"),
        "errorDescription": res.get("errorDescription") or res.get("error"),
    }
    if injected:
        out["injected"] = {
            k: injected.get(k)
            for k in ("ok", "skipped", "error", "callbackCalled", "callbackMode", "fields")
            if k in injected
        }
    return {k: v for k, v in out.items() if v is not None}


async def try_auto_solve(session, blocked: dict | None, payload: dict) -> dict[str, Any] | None:
    """如果页面被支持的验证码阻塞且 payload.auto_captcha 开启，则调用 YesCaptcha 注入。

    返回摘要（不包含 token / solution，避免日志泄漏）；不需要处理时返回 None。
    """
    if not blocked or blocked.get("reason") != "captcha":
        return None
    if not payload.get("auto_captcha"):
        return None
    if blocked.get("human_required") or not blocked.get("supported_by_captcha_plugin"):
        return {
            "attempted": False,
            "ok": False,
            "skipped": True,
            "reason": "unsupported_captcha_family",
            "widget_family": blocked.get("widget_family"),
            "human_required": True,
        }
    from ..captcha import captcha_action  # 延迟导入，避免模块循环

    timeout = float(payload.get("captcha_timeout") or 120)
    timeout = max(10.0, min(210.0, timeout))
    t0 = time.perf_counter()
    try:
        res = await captcha_action(session, "solve", captcha_type="auto", timeout=timeout)
    except Exception as e:  # noqa: BLE001
        return {
            "attempted": True,
            "ok": False,
            "elapsed_ms": round((time.perf_counter() - t0) * 1000, 1),
            "error": f"{type(e).__name__}: {e}",
        }
    return _summarize_solve(res if isinstance(res, dict) else {}, (time.perf_counter() - t0) * 1000)