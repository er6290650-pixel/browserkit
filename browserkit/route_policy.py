"""Route policy guardrails for experimental route strategy selection (v1.33)."""
from __future__ import annotations
from .log_utils import ignore as _log_ignore

import copy
import json
import os
import tempfile
from datetime import datetime, timezone
from typing import Any

POLICY_SCHEMA_VERSION = 1
ENV_POLICY_PATH = "BK_ROUTE_POLICY_PATH"
POLICY_FILENAME = "policy.json"
HISTORY_MAX = 50
DEFAULT_GUARDRAILS = {
    "min_samples": 30,
    "min_reward_improvement": 0.02,
    "min_success_delta": -0.01,
    "require_significant": True,
    "require_no_drift": True,
    "max_eval_warnings": 0,
}
BLOCKING_WARNING_PATTERNS = (
    "置信区间", "不可靠", "方差很大", "偏差风险", "漂移", "路线库为空", "propensity 覆盖率",
)


def _now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def _route_module():
    from . import route
    return route


def policy_path(store_path: str | None = None) -> str:
    env = os.environ.get(ENV_POLICY_PATH)
    if env:
        return env
    base = store_path or _route_module().store_path()
    return os.path.join(os.path.dirname(os.path.abspath(base)), POLICY_FILENAME)


def _empty_policy() -> dict:
    return {
        "version": POLICY_SCHEMA_VERSION,
        "active_strategy": None,
        "previous_strategy": None,
        "updated_at": None,
        "updated_by": None,
        "reason": "",
        "guardrails": copy.deepcopy(DEFAULT_GUARDRAILS),
        "history": [],
    }


def _normalize_guardrails(raw: Any) -> tuple[dict, list[str]]:
    out = copy.deepcopy(DEFAULT_GUARDRAILS)
    errors: list[str] = []
    if raw is None:
        return out, errors
    if not isinstance(raw, dict):
        return out, ["guardrails 必须是对象，已忽略非法配置"]
    try:
        if "min_samples" in raw:
            out["min_samples"] = max(1, min(100000, int(raw["min_samples"])))
        if "min_reward_improvement" in raw:
            out["min_reward_improvement"] = max(-1.0, min(1.0, float(raw["min_reward_improvement"])))
        if "min_success_delta" in raw:
            out["min_success_delta"] = max(-1.0, min(1.0, float(raw["min_success_delta"])))
        if "require_significant" in raw:
            out["require_significant"] = bool(raw["require_significant"])
        if "require_no_drift" in raw:
            out["require_no_drift"] = bool(raw["require_no_drift"])
        if "max_eval_warnings" in raw:
            out["max_eval_warnings"] = max(0, min(100, int(raw["max_eval_warnings"])))
    except (TypeError, ValueError, OverflowError) as e:
        errors.append(f"guardrails 数值非法: {type(e).__name__}: {e}")
    return out, errors


def load_policy(store_path: str | None = None) -> dict:
    route = _route_module()
    p = policy_path(store_path)
    doc = _empty_policy()
    if not os.path.exists(p):
        return doc
    try:
        with open(p, "r", encoding="utf-8-sig") as fh:
            raw = json.load(fh)
    except (OSError, ValueError, TypeError) as e:
        doc["load_warning"] = f"策略文件无法解析（已使用默认 ucb）: {type(e).__name__}: {str(e)[:160]}"
        return doc
    if not isinstance(raw, dict):
        doc["load_warning"] = "策略文件结构无效（已使用默认 ucb）"
        return doc
    for key in ("active_strategy", "previous_strategy"):
        val = raw.get(key)
        if val:
            try:
                doc[key] = route.normalize_strategy(val, default=route.DEFAULT_ROUTE_STRATEGY)
            except route.RouteError:
                doc["load_warning"] = f"策略文件中的 {key} 非法，已忽略: {val!r}"
    doc["updated_at"] = raw.get("updated_at")
    doc["updated_by"] = raw.get("updated_by")
    doc["reason"] = str(raw.get("reason") or "")[:500]
    guardrails, errs = _normalize_guardrails(raw.get("guardrails"))
    doc["guardrails"] = guardrails
    if errs:
        doc["load_warning"] = errs[0]
    hist = raw.get("history")
    if isinstance(hist, list):
        doc["history"] = [x for x in hist if isinstance(x, dict)][-HISTORY_MAX:]
    return doc


def save_policy(doc: dict, store_path: str | None = None) -> str:
    p = policy_path(store_path)
    parent = os.path.dirname(os.path.abspath(p))
    os.makedirs(parent, exist_ok=True)
    out = copy.deepcopy(doc)
    out["version"] = POLICY_SCHEMA_VERSION
    out["updated_at"] = out.get("updated_at") or _now_iso()
    out.setdefault("guardrails", copy.deepcopy(DEFAULT_GUARDRAILS))
    out.setdefault("history", [])
    out.pop("load_warning", None)
    fd, tmp = tempfile.mkstemp(prefix=".route-policy-", suffix=".tmp", dir=parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(out, fh, ensure_ascii=False, indent=2)
            fh.write("\n")
        os.replace(tmp, p)
    finally:
        if os.path.exists(tmp):
            try:
                os.remove(tmp)
            except OSError:
                _log_ignore(__name__, "line 139")
    return p


def active_strategy(store_path: str | None = None) -> str | None:
    route = _route_module()
    doc = load_policy(store_path)
    val = doc.get("active_strategy")
    if not val:
        return None
    try:
        return route.normalize_strategy(val, default=route.DEFAULT_ROUTE_STRATEGY)
    except route.RouteError:
        return None


def _history_item(action: str, old: str, new: str, *, by: str, reason: str,
                  evidence: dict | None = None) -> dict:
    item = {"at": _now_iso(), "action": action, "from": old, "to": new,
            "by": by[:80], "reason": reason[:500]}
    if evidence is not None:
        item["evidence"] = evidence
    return item


def _with_history(doc: dict, old: str, new: str, action: str, *, by: str, reason: str,
                  evidence: dict | None = None) -> dict:
    hist = list(doc.get("history") or [])
    hist.append(_history_item(action, old, new, by=by, reason=reason, evidence=evidence))
    doc["history"] = hist[-HISTORY_MAX:]
    return doc


def _env_info() -> dict:
    route = _route_module()
    raw = os.environ.get(route.ENV_ROUTE_STRATEGY)
    if not raw:
        return {"set": False, "value": None, "valid": None}
    try:
        return {"set": True, "value": route.normalize_strategy(raw), "valid": True}
    except route.RouteError:
        return {"set": True, "value": None, "valid": False}


def show_policy(store_path: str | None = None) -> dict:
    route = _route_module()
    doc = load_policy(store_path)
    active = doc.get("active_strategy") or route.DEFAULT_ROUTE_STRATEGY
    env = _env_info()
    effective = env["value"] if env.get("valid") else active
    out = {
        "ok": True, "mode": "route", "action": "policy_show",
        "path": policy_path(store_path),
        "exists": os.path.exists(policy_path(store_path)),
        "active_strategy": active,
        "previous_strategy": doc.get("previous_strategy"),
        "hard_default": route.DEFAULT_ROUTE_STRATEGY,
        "effective_strategy": effective,
        "env_override": env,
        "guardrails": doc.get("guardrails"),
        "history": doc.get("history") or [],
        "updated_at": doc.get("updated_at"),
        "updated_by": doc.get("updated_by"),
        "reason": doc.get("reason") or "",
        "hint": ("默认策略解析顺序：请求 strategy > BK_ROUTE_STRATEGY 环境变量 > policy.active_strategy > ucb。"
                 "用 bk route policy evaluate --dataset ... 按护栏评估；--apply --yes 自动切换，rollback --yes 回滚。"),
    }
    if doc.get("load_warning"):
        out["warning"] = doc["load_warning"]
    return route.mark_experimental(out, active)


def promote(strategy: Any, *, store_path: str | None = None, by: str = "manual",
            reason: str = "", evidence: dict | None = None,
            guardrails_raw: Any = None) -> dict:
    route = _route_module()
    target = route.normalize_strategy(strategy)
    with route.store_lock(policy_path(store_path)):
        doc = load_policy(store_path)
        old = doc.get("active_strategy") or route.DEFAULT_ROUTE_STRATEGY
        if old == target:
            return route.mark_experimental({
                "ok": True, "mode": "route", "action": "policy_promote", "changed": False,
                "active_strategy": old, "previous_strategy": doc.get("previous_strategy"),
                "path": policy_path(store_path), "reason": "目标策略已是当前默认策略",
            }, target)
        guardrails, errs = _normalize_guardrails(guardrails_raw if guardrails_raw is not None else doc.get("guardrails"))
        doc["guardrails"] = guardrails
        doc["previous_strategy"] = old
        doc["active_strategy"] = target
        doc["updated_at"] = _now_iso()
        doc["updated_by"] = by
        doc["reason"] = reason
        _with_history(doc, old, target, "promote", by=by, reason=reason, evidence=evidence)
        save_policy(doc, store_path)
        out = {
            "ok": True, "mode": "route", "action": "policy_promote", "changed": True,
            "active_strategy": target, "previous_strategy": old,
            "path": policy_path(store_path), "guardrails": guardrails,
            "hint": f"后续未显式传 --strategy 且未设 BK_ROUTE_STRATEGY 时默认使用 {target}；bk route policy rollback --yes 可回滚到 {old}。",
        }
        if errs:
            out["warnings"] = errs
        return route.mark_experimental(out, target)


def rollback(*, store_path: str | None = None, by: str = "manual", reason: str = "manual rollback") -> dict:
    route = _route_module()
    with route.store_lock(policy_path(store_path)):
        doc = load_policy(store_path)
        old = doc.get("active_strategy") or route.DEFAULT_ROUTE_STRATEGY
        target = doc.get("previous_strategy") or route.DEFAULT_ROUTE_STRATEGY
        if target == old:
            return route.mark_experimental({
                "ok": True, "mode": "route", "action": "policy_rollback", "changed": False,
                "active_strategy": old, "previous_strategy": doc.get("previous_strategy"),
                "path": policy_path(store_path), "reason": "没有可回滚的上一策略",
            }, old)
        doc["previous_strategy"] = old
        doc["active_strategy"] = target
        doc["updated_at"] = _now_iso()
        doc["updated_by"] = by
        doc["reason"] = reason
        _with_history(doc, old, target, "rollback", by=by, reason=reason)
        save_policy(doc, store_path)
        return route.mark_experimental({
            "ok": True, "mode": "route", "action": "policy_rollback", "changed": True,
            "active_strategy": target, "previous_strategy": old,
            "path": policy_path(store_path),
            "hint": f"已回滚默认策略为 {target}；再次 rollback 会在 {old} 与 {target} 间切换。",
        }, target)


def _comparison_for(evaluation: dict, strategy: str, baseline: str) -> dict | None:
    for item in evaluation.get("comparisons") or []:
        if item.get("strategy") == strategy and item.get("baseline") == baseline:
            return item
    return None


def _check_candidate(evaluation: dict, comparison: dict | None, strategy: str,
                     baseline: str, guardrails: dict, stability: dict | None) -> dict:
    checks: list[dict] = []

    def add(name: str, passed: bool | None, detail: str, skipped: bool = False) -> None:
        item = {"name": name, "passed": passed, "detail": detail}
        if skipped:
            item["skipped"] = True
        checks.append(item)

    n_used = int(((evaluation.get("dataset") or {}).get("n_used")) or 0)
    min_samples = int(guardrails["min_samples"])
    add("min_samples", n_used >= min_samples, f"n_used={n_used}, min_samples={min_samples}")
    if strategy == baseline:
        add("candidate_differs", False, "候选策略与当前基线相同，无需切换")
    else:
        add("candidate_differs", True, f"{strategy} != {baseline}")
    if comparison is None:
        add("reward_improvement", False, "缺少相对基线的配对比较结果")
        add("significance", False if guardrails["require_significant"] else None,
            "缺少显著性结果", skipped=not guardrails["require_significant"])
        add("success_guard", None, "缺少比较结果，跳过成功率护栏", skipped=True)
    else:
        diff = float(comparison.get("reward_diff") or 0.0)
        min_imp = float(guardrails["min_reward_improvement"])
        add("reward_improvement", diff >= min_imp, f"reward_diff={diff:.6f}, min={min_imp}")
        if guardrails["require_significant"]:
            signed = bool(comparison.get("significant_bonferroni", comparison.get("significant_0_05")))
            pval = comparison.get("p_value")
            add("significance", signed, f"Bonferroni 校正后显著={signed}, p={pval}")
        else:
            add("significance", None, "require_significant=false，跳过", skipped=True)
        sdiff = comparison.get("success_rate_diff")
        if sdiff is None:
            add("success_guard", None, "日志离线评估未提供成功率差，跳过", skipped=True)
        else:
            min_sdelta = float(guardrails["min_success_delta"])
            add("success_guard", float(sdiff) >= min_sdelta,
                f"success_rate_diff={float(sdiff):.6f}, min={min_sdelta}")
    blocking_warnings: list[str] = []
    for w in evaluation.get("warnings") or []:
        text = str(w)
        if any(pat in text for pat in BLOCKING_WARNING_PATTERNS):
            blocking_warnings.append(text)
    max_w = int(guardrails["max_eval_warnings"])
    add("warnings", len(blocking_warnings) <= max_w,
        f"blocking_warnings={len(blocking_warnings)}, max={max_w}" +
        (f"；{blocking_warnings[0][:160]}" if blocking_warnings else ""))
    drift_warning = bool(isinstance(stability, dict) and stability.get("warning"))
    if guardrails["require_no_drift"]:
        add("no_drift", not drift_warning,
            "日志前后半段无显著漂移" if not drift_warning else "检测到前后半段漂移警告")
    else:
        add("no_drift", None, "require_no_drift=false，跳过", skipped=True)
    passed = all(c["passed"] is True for c in checks if not c.get("skipped"))
    return {
        "strategy": strategy, "baseline": baseline,
        "eligible": passed, "checks": checks,
        "reward_diff": (comparison or {}).get("reward_diff"),
        "success_rate_diff": (comparison or {}).get("success_rate_diff"),
        "p_value": (comparison or {}).get("p_value"),
        "significant_bonferroni": (comparison or {}).get("significant_bonferroni"),
    }


def evaluate_guardrails(req: dict | None = None, *, store_path: str | None = None) -> dict:
    route = _route_module()
    req = req if isinstance(req, dict) else {}
    doc = load_policy(store_path)
    active = doc.get("active_strategy") or route.DEFAULT_ROUTE_STRATEGY
    guardrails, guard_warnings = _normalize_guardrails(
        req.get("guardrails") if req.get("guardrails") is not None else doc.get("guardrails"))
    eval_req = copy.deepcopy(req)
    eval_req["action"] = "evaluate"
    eval_req["baseline"] = req.get("baseline") or active
    if eval_req.get("strategies") in (None, "", []):
        names = [s for s in route.STRATEGY_NAMES if s != eval_req["baseline"]]
        names.append(eval_req["baseline"])
        eval_req["strategies"] = names
    try:
        evaluation = route.evaluate_routes(eval_req, path=store_path)
    except route.RouteError as e:
        return route.mark_experimental({
            "ok": False, "mode": "route", "action": "policy_evaluate",
            "code": e.code, "error": e.message, "hint": e.hint,
            "active_strategy": active, "guardrails": guardrails,
        }, active)
    baseline = evaluation.get("baseline") or active
    stability = evaluation.get("stability_check")
    evaluations = []
    eligible = []
    for strategy in evaluation.get("strategies") or []:
        if strategy == baseline:
            continue
        comp = _comparison_for(evaluation, strategy, baseline)
        item = _check_candidate(evaluation, comp, strategy, baseline, guardrails, stability)
        evaluations.append(item)
        if item["eligible"]:
            eligible.append(item)
    eligible.sort(key=lambda x: (-float(x.get("reward_diff") or 0.0), x["strategy"]))
    recommended = eligible[0]["strategy"] if eligible else baseline
    recommended_action = "promote" if recommended != baseline else "keep"
    apply_requested = bool(req.get("apply"))
    applied = False
    confirmation_required = False
    apply_error = None
    if apply_requested and recommended_action == "promote":
        if req.get("yes") is not True:
            confirmation_required = True
            apply_error = "apply=true 需要显式 yes=true / --yes 才切换默认策略"
        else:
            evidence = {
                "baseline": baseline,
                "candidate": recommended,
                "reward_diff": eligible[0].get("reward_diff") if eligible else None,
                "p_value": eligible[0].get("p_value") if eligible else None,
                "n_used": (evaluation.get("dataset") or {}).get("n_used"),
                "guardrails": guardrails,
            }
            promote(recommended, store_path=store_path, by="guardrail_auto",
                    reason="auto guardrail evaluation passed", evidence=evidence,
                    guardrails_raw=guardrails)
            applied = True
    out = {
        "ok": True, "mode": "route", "action": "policy_evaluate",
        "path": policy_path(store_path),
        "active_strategy": active,
        "baseline": baseline,
        "recommended_strategy": recommended,
        "recommended_action": recommended_action,
        "eligible": [x["strategy"] for x in eligible],
        "guardrail_results": evaluations,
        "guardrails": guardrails,
        "applied": applied,
        "confirmation_required": confirmation_required,
        "evaluation": evaluation,
        "hint": ("guardrail_results 中所有非 skipped 检查通过才算 eligible；"
                 "要自动切换默认策略请传 apply=true + yes=true（CLI: --apply --yes）。"
                 "评估基于离线/模拟数据，不等同于真实线上 A/B。"),
    }
    if apply_error:
        out["apply_note"] = apply_error
    if guard_warnings:
        out["warnings"] = guard_warnings
    return route.mark_experimental(out, recommended)


def handle_action(action: str, req: dict, *, store_path: str | None = None) -> dict:
    route = _route_module()
    if action == "policy_show":
        return show_policy(store_path)
    if action == "policy_evaluate":
        return evaluate_guardrails(req, store_path=store_path)
    if action == "policy_promote":
        if req.get("yes") is not True:
            return route.mark_experimental({
                "ok": False, "mode": "route", "action": "policy_promote",
                "code": "CONFIRM_REQUIRED",
                "error": "policy promote 会改变默认策略；确认请加 yes=true / --yes",
            })
        strategy = req.get("strategy")
        if not strategy:
            return route.mark_experimental({
                "ok": False, "mode": "route", "action": "policy_promote",
                "code": "USAGE", "error": "policy promote 需要 strategy",
            })
        return promote(strategy, store_path=store_path, by=str(req.get("by") or "manual"),
                       reason=str(req.get("reason") or "manual promote"),
                       guardrails_raw=req.get("guardrails"))
    if action == "policy_rollback":
        if req.get("yes") is not True:
            return route.mark_experimental({
                "ok": False, "mode": "route", "action": "policy_rollback",
                "code": "CONFIRM_REQUIRED",
                "error": "policy rollback 会改变默认策略；确认请加 yes=true / --yes",
            })
        return rollback(store_path=store_path, by=str(req.get("by") or "manual"),
                        reason=str(req.get("reason") or "manual rollback"))
    return route.mark_experimental({"ok": False, "mode": "route", "code": "USAGE",
                                    "error": f"未知 policy action: {action}"})


def default_strategy(default: str | None = None) -> str:
    """请求未指定策略时的默认值：显式 default > BK_ROUTE_STRATEGY > policy.active > ucb。"""
    if default is not None:
        return default
    return os.environ.get("BK_ROUTE_STRATEGY") or active_strategy(None) or "ucb"


def strategies_fields() -> dict:
    """供 route.strategies_info() 合并的当前策略/护栏摘要字段。"""
    p = show_policy()
    return {
        "active_strategy": p.get("active_strategy"),
        "previous_strategy": p.get("previous_strategy"),
        "effective_strategy": p.get("effective_strategy"),
        "policy_path": p.get("path"),
        "guardrails": p.get("guardrails"),
    }
