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
        except (ValueError, TypeError):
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
    from .route_cmds import cmd_route_impl
    return cmd_route_impl(args)
