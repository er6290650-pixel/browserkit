"""Geodesic Route Evaluation（实验性）：路线学习策略的离线评估、决策日志与在线分流。

目标：给实验性路线学习补上可审计的科学评估工具链，而不是只凭直觉选默认策略。

支持：
1. **决策日志**：每次路线复用后追加一条 JSONL（脱敏 URL，不含查询串/变量/正文），
   记录 strategy / route_id / propensity / verified / reward / cost_norm。
2. **模拟回放（simulated_replay）**：样本带 ``candidates`` 候选真实结果时，
   在独立路线库副本上按顺序模拟各策略在线选择与学习，输出指标 + 95% CI + 相对基线显著性。
3. **日志离线策略评估（logged_off_policy）**：样本只有日志动作/奖励/propensity 时，
   输出 Direct Method（DM）、IPS、SNIPS、Doubly Robust（DR），并报告 propensity 覆盖率、
   有效样本量与高方差告警。
4. **确定性在线 A/B 分流**：按 unit 哈希稳定分配策略，便于真实流量对照实验。
边界：本模块不自动发起线上流量；所有结果仍是实验性评估，默认策略推荐需由真实数据检验。
"""
from __future__ import annotations
from .log_utils import ignore as _log_ignore

import copy
import hashlib
import json
import math
import os
import random
import secrets
import time
from typing import Any
from urllib.parse import urlsplit

from . import route

ENV_DECISION_LOG = "BK_ROUTE_DECISION_LOG"
DECISION_LOG_FILENAME = "decisions.jsonl"
MAX_DECISION_LOG_BYTES = 5 * 1024 * 1024
MAX_BOOTSTRAP = 2000
DEFAULT_BOOTSTRAP = 500
DEFAULT_EVAL_SEED = 42
DEFAULT_CONFIDENCE = 0.95
MIN_RELIABLE_SAMPLES = 30
MIN_PROPENSITY_COVERAGE = 0.80
HIGH_VARIANCE_WEIGHT = 50.0


def _now_epoch() -> float:
    return time.time()


def decision_log_path(store_path: str | None = None) -> str:
    """决策日志路径：优先环境变量 BK_ROUTE_DECISION_LOG，否则与路线库同目录 decisions.jsonl。"""
    env = os.environ.get(ENV_DECISION_LOG)
    if env:
        return env
    sp = store_path or route.store_path()
    return os.path.join(os.path.dirname(os.path.abspath(sp)), DECISION_LOG_FILENAME)


def sanitize_url(url: Any) -> str:
    """仅保留 scheme://host[:port]/path；去掉 query / fragment / userinfo，避免把参数写进日志。"""
    raw = str(url or "").strip()
    if not raw:
        return ""
    try:
        parts = urlsplit(raw)
        scheme = (parts.scheme or "").lower()
        host = (parts.hostname or "").lower()
        if not scheme or not host:
            return ""
        port = f":{parts.port}" if parts.port else ""
        return f"{scheme}://{host}{port}{parts.path or '/'}"
    except Exception:  # noqa: BLE001
        return ""


def append_decision(record: dict, path: str | None = None) -> str:
    """追加一条决策日志；超过 MAX_DECISION_LOG_BYTES 时滚动为 .1 后重写。"""
    p = path or decision_log_path()
    parent = os.path.dirname(os.path.abspath(p))
    os.makedirs(parent, exist_ok=True)
    try:
        if os.path.exists(p) and os.path.getsize(p) >= MAX_DECISION_LOG_BYTES:
            rotated = p + ".1"
            try:
                if os.path.exists(rotated):
                    os.remove(rotated)
                os.replace(p, rotated)
            except Exception:  # noqa: BLE001
                _log_ignore(__name__, "line 87")
    except Exception:  # noqa: BLE001
        _log_ignore(__name__, "line 89")
    line = json.dumps(record, ensure_ascii=False, separators=(",", ":"), allow_nan=False) + "\n"
    with open(p, "a", encoding="utf-8") as f:
        f.write(line)
    return p


def selection_propensity(strategy: str, selected_id: Any, selection: dict | None, *,
                         route_id_forced: bool = False) -> tuple[float | None, str]:
    """估计日志策略选择该动作的 propensity。

    - ucb / greedy / linucb 与显式 route_id：确定性选择，propensity=1.0；
    - epsilon_greedy：按 eps/k 与 1-eps+eps/k 精确计算；
    - thompson：基于候选项后验做固定种子蒙特卡洛近似（标记 monte_carlo_approx）；
      该值不是精确概率，IPS 使用时需注意近似误差。
    """
    strat = route.normalize_strategy(strategy)
    if route_id_forced:
        return 1.0, "forced"
    if strat in ("ucb", "greedy", "linucb"):
        return 1.0, "deterministic"
    sel = selection if isinstance(selection, dict) else {}
    cands = sel.get("candidates") if isinstance(sel.get("candidates"), list) else []
    k = len(cands)
    if strat == "epsilon_greedy":
        if k <= 0:
            return 1.0, "deterministic"
        eps = float(route.EPSILON_EXPLORE)
        if sel.get("explore_choice"):
            return round(max(1e-9, eps / k), 6), "exact"
        return round(max(1e-9, (1.0 - eps) + eps / k), 6), "exact"
    if strat == "thompson":
        rows: list[tuple[str, float, float, float]] = []
        for c in cands:
            if not isinstance(c, dict):
                continue
            pol = c.get("policy") if isinstance(c.get("policy"), dict) else {}
            try:
                a = float(pol.get("posterior_alpha"))
                b = float(pol.get("posterior_beta"))
                cond = float(pol.get("conditional_reward"))
                rid = str(c.get("id") or "")
            except Exception:  # noqa: BLE001
                _log_ignore(__name__, "line 132"); continue
            if rid and a > 0 and b > 0 and math.isfinite(cond):
                rows.append((rid, a, b, max(0.0, cond)))
        chosen = str(selected_id or "")
        if not rows or chosen not in {r[0] for r in rows}:
            return None, "unavailable"
        rng = random.Random(0)
        wins = 0
        n_mc = 500
        for _ in range(n_mc):
            best_id = None
            best_score = -1.0
            for rid, a, b, cond in rows:
                score = rng.betavariate(a, b) * cond
                if score > best_score:
                    best_score = score
                    best_id = rid
            if best_id == chosen:
                wins += 1
        return round(max(1e-4, wins / n_mc), 6), "monte_carlo_approx"
    return None, "unavailable"


def record_decision(*, store_path: str | None, intent: str, url: str, route_id: str,
                    strategy: str, verified: bool, reward: float, cost: dict | None = None,
                    selection: dict | None = None, route_id_forced: bool = False) -> dict | None:
    """记录一次路线复用决策；失败不影响主流程。"""
    try:
        strat = route.normalize_strategy(strategy)
        prop, method = selection_propensity(strat, route_id, selection, route_id_forced=route_id_forced)
        cost = cost if isinstance(cost, dict) else {}
        sel = selection if isinstance(selection, dict) else {}
        rec = {
            "schema_version": 1,
            "ts": round(_now_epoch(), 3),
            "intent": str(intent or ""),
            "url": sanitize_url(url),
            "route_id": str(route_id or ""),
            "strategy": strat,
            "propensity": prop,
            "propensity_method": method,
            "explore_choice": sel.get("explore_choice"),
            "verified": bool(verified),
            "reward": round(float(reward or 0.0), 6),
            "cost_norm": round(float(cost.get("cost_norm") or 0.0), 6),
            "duration_ms": round(float(cost.get("duration_ms") or 0.0), 1),
            "steps": int(cost.get("steps") or 0),
        }
        path = append_decision(rec, decision_log_path(store_path))
        return {"path": path, "propensity": prop, "propensity_method": method}
    except Exception:  # noqa: BLE001
        return None


def _parse_variants(raw: Any) -> list[tuple[str, float]]:
    """解析 variants：dict / list / 逗号字符串，支持 'ucb:50,greedy:50'。"""
    def _w(value: Any, name: str) -> float:
        try:
            w = float(value)
        except Exception as e:  # noqa: BLE001
            raise route.RouteError("ROUTE_BAD_VARIANT", f"变体 {name} 的权重不是数字") from e
        if not math.isfinite(w) or w <= 0:
            raise route.RouteError("ROUTE_BAD_VARIANT", f"变体 {name} 的权重大于 0 且必须有限",
                                   "例：--variants ucb:50,greedy:50")
        return w

    items: list[tuple[str, float]] = []
    if isinstance(raw, dict):
        for k, v in raw.items():
            items.append((str(k), _w(v, str(k))))
    elif isinstance(raw, str):
        for part in raw.replace(";", ",").split(","):
            part = part.strip()
            if not part:
                continue
            if ":" in part:
                name, w = part.split(":", 1)
                items.append((name.strip(), _w(w, name.strip())))
            else:
                items.append((part, 1.0))
    elif isinstance(raw, (list, tuple)):
        for entry in raw:
            if isinstance(entry, dict):
                name = str(entry.get("strategy") or entry.get("id") or "")
                items.append((name, _w(entry.get("weight", 1.0), name)))
            elif isinstance(entry, str):
                if ":" in entry:
                    name, w = entry.split(":", 1)
                    items.append((name.strip(), _w(w, name.strip())))
                else:
                    items.append((entry.strip(), 1.0))
            else:
                raise route.RouteError("ROUTE_BAD_VARIANT", "variants 只能是策略名列表或 策略:权重 映射")
    else:
        raise route.RouteError("ROUTE_BAD_VARIANT", "variants 必须是列表、对象或逗号分隔字符串")
    out: list[tuple[str, float]] = []
    for name, w in items:
        if not name:
            continue
        strat = route.normalize_strategy(name)
        out.append((strat, w))
    if not out:
        raise route.RouteError("ROUTE_BAD_VARIANT", "没有有效变体", "例：variants=['ucb','greedy'] 或 {'ucb':50,'greedy':50}")
    return out


def assign_variant(req: dict) -> dict:
    """在线 A/B 确定性分流：sha256(salt:unit) 映射到加权变体，稳定可复现。"""
    req = req if isinstance(req, dict) else {}
    unit = str(req.get("unit") or "").strip()
    if not unit:
        raise route.RouteError("ROUTE_BAD_VARIANT", "assign 需要 unit（分流单元，如 host / 任务 id）")
    variants = _parse_variants(req.get("variants", "ucb,greedy"))
    salt = str(req.get("salt") if req.get("salt") is not None else "default")
    digest = hashlib.sha256(f"{salt}:{unit}".encode("utf-8")).hexdigest()
    bucket = int(digest[:16], 16) % 10000  # 0.00% - 99.99%
    total = sum(w for _, w in variants)
    point = bucket / 10000.0 * total
    acc = 0.0
    chosen = variants[-1][0]
    for name, w in variants:
        acc += w
        if point < acc:
            chosen = name
            break
    out = route.mark_experimental({
        "ok": True, "mode": "route", "action": "assign",
        "strategy": chosen,
        "unit_sha256_16": hashlib.sha256(unit.encode("utf-8")).hexdigest()[:16],
        "bucket": bucket,
        "salt": salt,
        "variants": [{"strategy": n, "weight": w, "share": round(w / total, 6)} for n, w in variants],
        "hint": ("把返回的 strategy 传给 bk route run --strategy <name>；同一 salt+unit 会稳定落到同一策略，"
                 "用于在线 A/B 对照（实验性）。"),
    }, chosen)
    out["strategy"] = chosen
    return out


def _read_dataset_file(path: str) -> tuple[list[dict], dict]:
    """读取 JSON（数组 / {samples:[...]}）或 JSONL；返回 (samples, meta)。"""
    if not os.path.exists(path):
        raise route.RouteError("ROUTE_EVAL_NO_DATA", f"评估数据文件不存在: {path}",
                               "先运行 bk route run 自动写入 decisions.jsonl，或用 --dataset 提供 JSON/JSONL 数据集。")
    try:
        with open(path, "r", encoding="utf-8-sig") as f:
            text = f.read()
    except Exception as e:  # noqa: BLE001
        raise route.RouteError("ROUTE_EVAL_BAD_DATASET", f"读取评估数据失败: {type(e).__name__}: {str(e)[:160]}") from e
    stripped = text.strip()
    if not stripped:
        return [], {"format": "empty"}
    try:
        raw = json.loads(stripped)
        if isinstance(raw, dict) and isinstance(raw.get("samples"), list):
            meta = {k: raw.get(k) for k in ("name", "description", "source") if raw.get(k) is not None}
            meta["format"] = "json"
            return [s for s in raw["samples"] if isinstance(s, dict)], meta
        if isinstance(raw, list):
            return [s for s in raw if isinstance(s, dict)], {"format": "json"}
        if isinstance(raw, dict) and any(k in raw for k in ("intent", "url", "route_id", "candidates", "strategy")):
            # 单行决策日志本身也是合法 JSON 对象：按单样本 JSONL 处理
            return [raw], {"format": "jsonl"}
        raise route.RouteError("ROUTE_EVAL_BAD_DATASET",
                               "JSON 数据集必须是样本数组，或 {samples:[...]} 对象",
                               "字段：intent,url,route_id,propensity,verified,reward；模拟回放另带 candidates[]。")
    except route.RouteError:
        raise
    except Exception:  # noqa: BLE001
        _log_ignore(__name__, "line 301")
    samples: list[dict] = []
    for i, line in enumerate(text.splitlines(), 1):
        s = line.strip()
        if not s:
            continue
        try:
            obj = json.loads(s)
        except Exception as e:  # noqa: BLE001
            raise route.RouteError("ROUTE_EVAL_BAD_DATASET", f"JSONL 第 {i} 行不是合法 JSON: {str(e)[:120]}") from e
        if not isinstance(obj, dict):
            raise route.RouteError("ROUTE_EVAL_BAD_DATASET", f"JSONL 第 {i} 行必须是对象")
        samples.append(obj)
    return samples, {"format": "jsonl"}


def load_samples(req: dict, *, path: str | None = None) -> tuple[list[dict], dict]:
    """从 samples / dataset 路径 / 默认决策日志加载评估样本。"""
    req = req if isinstance(req, dict) else {}
    samples_raw = req.get("samples")
    if isinstance(samples_raw, dict) and isinstance(samples_raw.get("samples"), list):
        samples_raw = samples_raw["samples"]
    if isinstance(samples_raw, list):
        samples = [s for s in samples_raw if isinstance(s, dict)]
        return samples, {"source": "samples", "format": "inline"}
    dataset_path = req.get("dataset") or req.get("dataset_path")
    if dataset_path:
        samples, meta = _read_dataset_file(str(dataset_path))
        meta["source"] = "file"
        meta["path"] = str(dataset_path)
        return samples, meta
    log_path = decision_log_path(path)
    samples, meta = _read_dataset_file(log_path)
    meta["source"] = "decision_log"
    meta["path"] = log_path
    return samples, meta


def _finite_float(value: Any, field: str, idx: int, *, default: float | None = None,
                  lo: float | None = None, hi: float | None = None) -> float:
    if value is None:
        if default is None:
            raise route.RouteError("ROUTE_EVAL_BAD_DATASET", f"第 {idx} 条样本缺少字段 {field}")
        return float(default)
    try:
        v = float(value)
    except Exception as e:  # noqa: BLE001
        raise route.RouteError("ROUTE_EVAL_BAD_DATASET", f"第 {idx} 条样本字段 {field} 不是数字") from e
    if not math.isfinite(v):
        raise route.RouteError("ROUTE_EVAL_BAD_DATASET", f"第 {idx} 条样本字段 {field} 不是有限数字")
    if lo is not None and v < lo:
        v = lo
    if hi is not None and v > hi:
        v = hi
    return v


def _normalize_sample(raw: dict, idx: int) -> dict:
    try:
        intent = route.normalize_intent(raw.get("intent"))
    except route.RouteError as e:
        raise route.RouteError("ROUTE_EVAL_BAD_DATASET", f"第 {idx} 条样本 intent 无效: {e.message}") from e
    try:
        url = route._validate_run_url(raw.get("url"))
    except route.RouteError as e:
        raise route.RouteError("ROUTE_EVAL_BAD_DATASET", f"第 {idx} 条样本 URL 无效: {e.message}") from e
    context = {"intent": intent, "url": url}
    chosen = raw.get("route_id") or raw.get("chosen_route_id") or raw.get("selected_route_id")
    chosen = str(chosen).strip() if chosen is not None else ""
    prop_raw = raw.get("propensity")
    propensity: float | None = None
    if prop_raw is not None:
        propensity = _finite_float(prop_raw, "propensity", idx)
        if propensity <= 0:
            propensity = None

    candidate_outcomes: list[dict] | None = None
    if isinstance(raw.get("candidates"), list):
        candidate_outcomes = []
        for j, c in enumerate(raw["candidates"]):
            if not isinstance(c, dict):
                raise route.RouteError("ROUTE_EVAL_BAD_DATASET", f"第 {idx} 条样本 candidates[{j}] 不是对象")
            cid = str(c.get("route_id") or c.get("id") or "").strip()
            if not cid:
                raise route.RouteError("ROUTE_EVAL_BAD_DATASET", f"第 {idx} 条样本 candidates[{j}] 缺少 route_id")
            verified = c.get("verified")
            if verified is None:
                verified = c.get("success")
            if verified is None:
                verified = bool((c.get("reward") or 0) > 0)
            reward = _finite_float(c.get("reward"), "candidates.reward", idx, default=1.0 if verified else 0.0)
            cost_norm = _finite_float(c.get("cost_norm"), "candidates.cost_norm", idx, default=0.0, lo=0.0, hi=1.0)
            duration_ms = _finite_float(c.get("duration_ms"), "candidates.duration_ms", idx, default=0.0, lo=0.0)
            steps = int(_finite_float(c.get("steps"), "candidates.steps", idx, default=1.0, lo=0.0))
            candidate_outcomes.append({
                "route_id": cid,
                "verified": bool(verified),
                "reward": reward,
                "cost_norm": cost_norm,
                "duration_ms": duration_ms,
                "steps": steps,
                "success_reward": reward if verified else 0.0,
            })
        if not candidate_outcomes:
            raise route.RouteError("ROUTE_EVAL_BAD_DATASET", f"第 {idx} 条样本 candidates 为空")

    verified = raw.get("verified")
    if verified is None:
        verified = raw.get("success")
    if verified is None:
        if candidate_outcomes is not None and chosen:
            matched = next((c for c in candidate_outcomes if c["route_id"] == chosen), None)
            verified = bool(matched["verified"]) if matched else bool((raw.get("reward") or 0) > 0)
        else:
            verified = bool((_finite_float(raw.get("reward"), "reward", idx, default=0.0)) > 0)
    reward = _finite_float(raw.get("reward"), "reward", idx, default=1.0 if verified else 0.0)
    cost_norm = _finite_float(raw.get("cost_norm"), "cost_norm", idx, default=0.0, lo=0.0, hi=1.0)
    duration_ms = _finite_float(raw.get("duration_ms"), "duration_ms", idx, default=0.0, lo=0.0)
    steps = int(_finite_float(raw.get("steps"), "steps", idx, default=0.0, lo=0.0))
    return {
        "idx": idx,
        "intent": intent,
        "url": url,
        "context": context,
        "chosen_route_id": chosen or None,
        "propensity": propensity,
        "verified": bool(verified),
        "reward": reward,
        "cost_norm": cost_norm,
        "duration_ms": duration_ms,
        "steps": steps,
        "candidates": candidate_outcomes,
    }


def _bootstrap_ci(n: int, stat_fn, *, B: int, rng: random.Random) -> list[float] | None:
    if n <= 0 or B <= 0:
        return None
    vals: list[float] = []
    for _ in range(B):
        idx = [rng.randrange(n) for _ in range(n)]
        try:
            v = float(stat_fn(idx))
        except Exception:  # noqa: BLE001
            v = 0.0
        vals.append(v if math.isfinite(v) else 0.0)
    vals.sort()
    lo = vals[max(0, int(0.025 * (B - 1)))]
    hi = vals[min(B - 1, int(0.975 * (B - 1)))]
    return [round(lo, 6), round(hi, 6)]


def _bootstrap_p_value(n: int, stat_fn, *, B: int, rng: random.Random) -> float | None:
    """配对 bootstrap 双侧近似 p 值（H0: 差值为 0）。"""
    if n <= 0 or B <= 0:
        return None
    vals: list[float] = []
    for _ in range(B):
        idx = [rng.randrange(n) for _ in range(n)]
        vals.append(float(stat_fn(idx)))
    le = sum(1 for v in vals if v <= 0.0)
    ge = sum(1 for v in vals if v >= 0.0)
    p = 2.0 * min((le + 1.0) / (B + 2.0), (ge + 1.0) / (B + 2.0))
    return round(min(1.0, max(0.0, p)), 6)


def _wilson_ci(successes: int, n: int, z: float = 1.96) -> list[float] | None:
    if n <= 0:
        return None
    p = successes / n
    denom = 1.0 + z * z / n
    center = (p + z * z / (2.0 * n)) / denom
    half = z * math.sqrt((p * (1.0 - p) + z * z / (4.0 * n)) / n) / denom
    return [round(max(0.0, center - half), 6), round(min(1.0, center + half), 6)]


def _mean(values: list[float]) -> float:
    return sum(values) / len(values) if values else 0.0


def _empirical_reward(route_obj: dict) -> float:
    s = route._normalize_stats(route_obj.get("stats"))
    n = s["trials"]
    life = (s["sum_reward"] + route.PRIOR_REWARD * route.PRIOR_WEIGHT) / (n + route.PRIOR_WEIGHT)
    recent = s["ema_reward"] if n > 0 else route.PRIOR_REWARD
    return max(0.0, min(1.0, route.LIFETIME_WEIGHT * life + (1.0 - route.LIFETIME_WEIGHT) * recent))


def _predicted_reward(route_obj: dict | None, strategy: str, total_trials: int,
                      context: dict | None, rng: random.Random | None = None) -> float:
    if not isinstance(route_obj, dict):
        return 0.0
    try:
        pol = route.policy_explain(route_obj, total_trials, strategy=strategy, context=context, rng=rng)
        if strategy == "linucb" and pol.get("linucb_mean") is not None:
            return max(0.0, min(1.0, float(pol["linucb_mean"])))
        return max(0.0, min(1.0, float(pol.get("mean_reward") or 0.0)))
    except Exception:  # noqa: BLE001
        return _empirical_reward(route_obj)


def _host_of(url: str) -> str:
    try:
        return (urlsplit(url).hostname or "").lower()
    except Exception:  # noqa: BLE001
        return ""


def _sim_route(rid: str, intent: str, url: str, existing: dict | None) -> dict:
    """构造用于模拟回放的候选路线对象（保留已有统计；匹配确保包含在该样本候选中）。"""
    host = _host_of(url) or "example.com"
    base = copy.deepcopy(existing) if isinstance(existing, dict) else {}
    if base:
        base["id"] = rid
        base["intent"] = intent
        base["stats"] = route._normalize_stats(base.get("stats"))
        if not route.match_url(base, url):
            base["match"] = {"host": host}
        return base
    return {
        "id": rid, "intent": intent, "name": rid,
        "match": {"host": host},
        "steps": [{"action": "goto", "url": "${u}"}],
        "verify": {"require_ok": True},
        "source": "simulated", "revision": 1,
        "stats": route._normalize_stats({}),
    }


def _metrics_from_outcomes(outcomes: list[dict]) -> dict:
    n = len(outcomes)
    if n == 0:
        return {"n": 0}
    rewards = [float(o["reward"]) for o in outcomes]
    successes = [1 if o["verified"] else 0 for o in outcomes]
    succ_n = sum(successes)
    return {
        "n": n,
        "success_rate": round(succ_n / n, 6),
        "success_rate_ci95": _wilson_ci(succ_n, n),
        "mean_reward": round(_mean(rewards), 6),
        "mean_cost_norm": round(_mean([float(o["cost_norm"]) for o in outcomes]), 6),
        "mean_steps": round(_mean([float(o["steps"]) for o in outcomes]), 4),
        "mean_duration_ms": round(_mean([float(o["duration_ms"]) for o in outcomes]), 2),
    }


def _evaluate_simulated(base_doc: dict, samples: list[dict], strategies: list[str], *,
                        baseline: str, B: int, seed: int) -> tuple[list[dict], list[dict], list[str]]:
    """在候选真实结果上进行顺序模拟回放，各策略独立从同一初始路线统计出发。"""
    warnings: list[str] = []
    n = len(samples)
    if n < MIN_RELIABLE_SAMPLES:
        warnings.append(f"样本量 {n} < {MIN_RELIABLE_SAMPLES}，置信区间与显著性检验可能不可靠。")
    per_strategy_outcomes: dict[str, list[dict]] = {}
    strategy_rows: list[dict] = []
    for si, strat in enumerate(strategies):
        state: dict[str, dict] = {}
        outcomes: list[dict] = []
        for i, sample in enumerate(samples):
            intent, url = sample["intent"], sample["url"]
            cand_outcomes = {c["route_id"]: c for c in (sample.get("candidates") or [])}
            sim_doc = {"version": 1, "routes": {}}
            for cid in cand_outcomes:
                existing = base_doc.get("routes", {}).get(cid)
                src = copy.deepcopy(existing) if isinstance(existing, dict) else None
                if cid in state:
                    if src is None:
                        src = {}
                    src["stats"] = copy.deepcopy(state[cid]["stats"])
                r = _sim_route(cid, intent, url, src)
                sim_doc["routes"][cid] = r
            sel = route.select_route(sim_doc, intent, url, strategy=strat, seed=seed + i)
            chosen = sel.get("selected") or next(iter(cand_outcomes))
            oc = cand_outcomes.get(chosen)
            if oc is None:
                oc = {"route_id": chosen, "verified": False, "reward": 0.0, "cost_norm": 1.0,
                      "duration_ms": 0.0, "steps": 0, "success_reward": 0.0}
            # 回写本次选择路线的统计，供后续样本学习
            route_obj = sim_doc["routes"].get(chosen)
            if route_obj is not None:
                cost = {
                    "success_reward": oc["reward"] if oc["verified"] else 0.0,
                    "cost_norm": oc["cost_norm"], "duration_ms": oc["duration_ms"],
                    "steps": oc["steps"],
                }
                route.update_stats(route_obj, verified=oc["verified"], cost=cost,
                                   error=None if oc["verified"] else "verify_failed",
                                   context={"intent": intent, "url": url})
                state[chosen] = {"stats": copy.deepcopy(route_obj["stats"])}
            outcomes.append({
                "strategy": strat, "idx": i, "route_id": chosen,
                "verified": bool(oc["verified"]), "reward": float(oc["reward"]),
                "cost_norm": float(oc["cost_norm"]), "duration_ms": float(oc["duration_ms"]),
                "steps": int(oc["steps"]),
            })
        per_strategy_outcomes[strat] = outcomes
        row = {"strategy": strat, "experimental": True}
        row.update(_metrics_from_outcomes(outcomes))
        # 奖励 bootstrap 置信区间
        rewards = [o["reward"] for o in outcomes]
        rng = random.Random(seed + 1000 + si)
        row["mean_reward_ci95"] = _bootstrap_ci(n, lambda idx, arr=rewards: sum(arr[i] for i in idx) / len(idx),
                                                B=B, rng=rng)
        strategy_rows.append(row)
    comparisons = _build_comparisons(
        per_strategy_outcomes, strategies,
        baseline=baseline, B=B, seed=seed + 5000,
    )
    return strategy_rows, comparisons, warnings


def _build_comparisons(per_strategy: dict[str, list[dict]], strategies: list[str], *,
                       baseline: str, B: int, seed: int, include_success: bool = True) -> list[dict]:
    if baseline not in per_strategy:
        return []
    base_rows = per_strategy[baseline]
    out: list[dict] = []
    alpha_bonf = 0.05 / max(1, len(strategies) - 1)
    for si, strat in enumerate(strategies):
        if strat == baseline:
            continue
        rows = per_strategy.get(strat) or []
        n = min(len(base_rows), len(rows))
        if n <= 0:
            continue
        diffs = [rows[i]["reward"] - base_rows[i]["reward"] for i in range(n)]
        rng = random.Random(seed + si * 97)
        diff_mean = _mean(diffs)
        diff_ci = _bootstrap_ci(n, lambda idx, arr=diffs: sum(arr[i] for i in idx) / len(idx), B=B, rng=rng)
        p_val = _bootstrap_p_value(n, lambda idx, arr=diffs: sum(arr[i] for i in idx) / len(idx), B=B, rng=rng)
        ci_excl0 = bool(diff_ci and (diff_ci[0] > 0 or diff_ci[1] < 0))
        significant = bool(p_val is not None and p_val < 0.05 and ci_excl0)
        item = {
            "strategy": strat, "baseline": baseline, "n_paired": n,
            "reward_diff": round(diff_mean, 6),
            "reward_diff_ci95": diff_ci,
            "p_value": p_val,
            "p_value_method": "paired_bootstrap_two_sided",
            "wins": sum(1 for d in diffs if d > 1e-12),
            "ties": sum(1 for d in diffs if abs(d) <= 1e-12),
            "losses": sum(1 for d in diffs if d < -1e-12),
            "significant_0_05": significant,
            "alpha_bonferroni": round(alpha_bonf, 6),
            "significant_bonferroni": bool(p_val is not None and p_val < alpha_bonf and ci_excl0),
        }
        if include_success:
            sdiffs = [int(bool(rows[i]["verified"])) - int(bool(base_rows[i]["verified"])) for i in range(n)]
            sdiff_mean = _mean(sdiffs)
            rng2 = random.Random(seed + si * 97 + 1)
            sdiff_ci = _bootstrap_ci(n, lambda idx, arr=sdiffs: sum(arr[i] for i in idx) / len(idx), B=B, rng=rng2)
            sp_val = _bootstrap_p_value(n, lambda idx, arr=sdiffs: sum(arr[i] for i in idx) / len(idx), B=B, rng=rng2)
            item.update({
                "success_rate_diff": round(sdiff_mean, 6),
                "success_rate_diff_ci95": sdiff_ci,
                "success_rate_p_value": sp_val,
            })
        out.append(item)
    return out


def _logged_estimates(curve: dict[str, dict]) -> dict[str, list[float]]:
    """把每条样本的估计值展开成按样本顺序的数组，供配对比较使用。"""
    out: dict[str, list[float]] = {}
    for strat, row in curve.items():
        out[strat] = list(row.get("_per_sample", []))
    return out


def _evaluate_logged(store_path: str, samples: list[dict], strategies: list[str], *,
                     baseline: str, B: int, seed: int) -> tuple[list[dict], list[dict], list[str]]:
    """日志离线策略评估：DM / IPS / SNIPS / DR。"""
    doc = route.load_store(store_path)
    all_routes = doc.get("routes") or {}
    warnings: list[str] = []
    n = len(samples)
    if n < MIN_RELIABLE_SAMPLES:
        warnings.append(f"样本量 {n} < {MIN_RELIABLE_SAMPLES}，离线估计置信区间可能不可靠。")
    valid_prop = sum(1 for s in samples if s.get("propensity") is not None)
    prop_coverage = (valid_prop / n) if n else 0.0
    if valid_prop < n:
        warnings.append(f"propensity 覆盖率 {prop_coverage:.1%}（{valid_prop}/{n}），"
                        "IPS/SNIPS/DR 只在该子集上计算；缺失 propensity 的旧日志只能用 Direct Method。")
    if prop_coverage < MIN_PROPENSITY_COVERAGE:
        warnings.append(f"propensity 覆盖率低于 {MIN_PROPENSITY_COVERAGE:.0%}，离线估计偏差风险较高。")
    if not all_routes:
        warnings.append("路线库为空：Direct Method 没有可用的历史奖励模型，预测值退化为先验 0.5。")

    strategy_rows: list[dict] = []
    per_sample_by_strategy: dict[str, list[dict]] = {}
    for si, strat in enumerate(strategies):
        n_rows: list[dict] = []
        total_trials = sum(route._normalize_stats(r.get("stats"))["trials"] for r in all_routes.values())
        # DM 对全部样本生效；IPS/SNIPS/DR 只对有有效 propensity 的样本生效
        for i, sample in enumerate(samples):
            context = sample["context"]
            intent, url = sample["intent"], sample["url"]
            sel = route.select_route(doc, intent, url, strategy=strat, seed=seed + i)
            target_id = sel.get("selected")
            target_route = all_routes.get(target_id) if target_id else None
            target_pred = _predicted_reward(target_route, strat, total_trials, context,
                                            rng=random.Random(seed + i))
            logged_id = sample.get("chosen_route_id")
            logged_route = all_routes.get(logged_id) if logged_id else None
            logged_pred = _empirical_reward(logged_route) if logged_route else route.PRIOR_REWARD
            reward = float(sample["reward"])
            propensity = sample.get("propensity")
            matched = bool(target_id is not None and logged_id is not None and target_id == logged_id)
            valid_p = propensity is not None and propensity > 0 and math.isfinite(propensity)
            weight = (1.0 / float(propensity)) if (valid_p and matched) else 0.0
            dm = float(target_pred)
            ips = weight * reward if valid_p else None
            dr = (dm + weight * (reward - logged_pred)) if valid_p else None
            n_rows.append({
                "idx": i,
                "valid_p": valid_p,
                "weight": weight,
                "reward": reward,
                "dm": dm,
                "ips": ips,
                "snips_num": weight * reward if valid_p else None,
                "dr": dr,
                "matched": matched,
                "verified": bool(sample["verified"]),
            })
        # 聚合
        dms = [r["dm"] for r in n_rows]
        valid_rows = [r for r in n_rows if r["valid_p"]]
        n_valid = len(valid_rows)
        ips_vals = [float(r["ips"]) for r in valid_rows]
        dr_vals = [float(r["dr"]) for r in valid_rows]
        weights = [float(r["weight"]) for r in valid_rows]
        snips_num = [float(r["snips_num"]) for r in valid_rows]
        sum_w = sum(weights)
        sum_w2 = sum(w * w for w in weights)
        n_eff = (sum_w * sum_w / sum_w2) if sum_w2 > 0 else 0.0
        max_weight = max(weights) if weights else 0.0
        if max_weight > HIGH_VARIANCE_WEIGHT:
            warnings.append(f"策略 {strat} 的最大 IPS 权重为 {max_weight:.1f} > {HIGH_VARIANCE_WEIGHT:g}，估计方差很大。")
        if sum_w > 0:
            ips_est = _mean(ips_vals)
            snips_est = sum(snips_num) / sum_w
            dr_est = _mean(dr_vals)
            rng_ips = random.Random(seed + 2000 + si * 13)
            ips_ci = _bootstrap_ci(n_valid, lambda idx, arr=ips_vals: sum(arr[i] for i in idx) / len(idx),
                                   B=B, rng=rng_ips)
            rng_sn = random.Random(seed + 3000 + si * 13)
            snips_ci = _bootstrap_ci(
                n_valid,
                lambda idx, num=snips_num, ww=weights: (
                    (sum(num[i] for i in idx) / sum(ww[i] for i in idx))
                    if sum(ww[i] for i in idx) > 0 else 0.0),
                B=B, rng=rng_sn)
            rng_dr = random.Random(seed + 4000 + si * 13)
            dr_ci = _bootstrap_ci(n_valid, lambda idx, arr=dr_vals: sum(arr[i] for i in idx) / len(idx),
                                  B=B, rng=rng_dr)
        else:
            ips_est = snips_est = dr_est = None
            ips_ci = snips_ci = dr_ci = None
        dm_est = _mean(dms) if dms else 0.0
        rng_dm = random.Random(seed + 1000 + si * 13)
        dm_ci = _bootstrap_ci(len(dms), lambda idx, arr=dms: sum(arr[i] for i in idx) / len(idx),
                              B=B, rng=rng_dm)
        use_dr = n_valid > 0 and (n_valid / n if n else 0) >= MIN_PROPENSITY_COVERAGE
        primary = "dr" if use_dr else "direct_method"
        primary_vals = dr_vals if use_dr else dms
        primary_est = dr_est if use_dr else dm_est
        primary_ci = dr_ci if use_dr else dm_ci
        row = {
            "strategy": strat, "n": n, "n_valid_propensity": n_valid,
            "propensity_coverage": round(n_valid / n, 6) if n else 0.0,
            "observed_logged_success_rate": round(sum(1 for r in n_rows if r["verified"]) / n, 6) if n else 0.0,
            "direct_method": {"estimate": round(dm_est, 6), "ci95": dm_ci},
            "ips": {"estimate": round(ips_est, 6) if ips_est is not None else None, "ci95": ips_ci,
                    "n_valid": n_valid, "n_effective": round(n_eff, 2),
                    "max_weight": round(max_weight, 4)},
            "snips": {"estimate": round(snips_est, 6) if snips_est is not None else None, "ci95": snips_ci,
                      "n_valid": n_valid, "n_effective": round(n_eff, 2),
                      "max_weight": round(max_weight, 4)},
            "dr": {"estimate": round(dr_est, 6) if dr_est is not None else None, "ci95": dr_ci,
                   "n_valid": n_valid, "n_effective": round(n_eff, 2),
                   "max_weight": round(max_weight, 4)},
            "primary_estimator": primary,
            "estimate": round(primary_est, 6) if primary_est is not None else None,
            "estimate_ci95": primary_ci,
            "experimental": True,
        }
        # 供配对比较的按样本估计值（primary 对应样本子集；未匹配/无倾向时用 DM 保持长度一致）
        curve = []
        for r in n_rows:
            if primary == "dr" and r["valid_p"]:
                curve.append({"reward": float(r["dr"]), "verified": bool(r["verified"])})
            else:
                curve.append({"reward": float(r["dm"]), "verified": bool(r["verified"])})
        per_sample_by_strategy[strat] = curve
        strategy_rows.append(row)
    comparisons = _build_comparisons(per_sample_by_strategy, strategies,
                                     baseline=baseline, B=B, seed=seed + 5000,
                                     include_success=False)
    # 日志离线评估无法直接观测目标策略成功率，只比较奖励估计值
    for c in comparisons:
        c["success_rate_diff"] = None
        c["success_rate_diff_ci95"] = None
        c["success_rate_p_value"] = None
        c["estimate_note"] = ("混合口径：有有效 propensity 时用 DR 逐样本估计，否则用 DM；"
                              "配对比较基于同一批日志样本。")
    return strategy_rows, comparisons, warnings


def _parse_bootstrap(value: Any) -> int:
    if value is None:
        return DEFAULT_BOOTSTRAP
    try:
        b = int(value)
    except Exception as e:  # noqa: BLE001
        raise route.RouteError("ROUTE_EVAL_BAD_PARAM", "bootstrap 必须是整数") from e
    if b < 0 or b > MAX_BOOTSTRAP:
        raise route.RouteError("ROUTE_EVAL_BAD_PARAM", f"bootstrap 必须在 0..{MAX_BOOTSTRAP} 之间")
    return b


def _temporal_stability(samples: list[dict]) -> dict | None:
    """按样本顺序对半切分，提示非平稳/漂移风险（仅描述，不做因果推断）。"""
    n = len(samples)
    if n < 20:
        return None
    mid = n // 2
    a, b = samples[:mid], samples[mid:]

    def _stats(part: list[dict]) -> tuple[float, float]:
        r = _mean([float(s["reward"]) for s in part])
        sr = _mean([1.0 if s["verified"] else 0.0 for s in part])
        return r, sr

    ra, sa = _stats(a)
    rb, sb = _stats(b)
    dr = rb - ra
    ds = sb - sa
    warn = abs(dr) > 0.15 or abs(ds) > 0.15
    return {
        "n_first_half": len(a), "n_second_half": len(b),
        "first_half_mean_reward": round(ra, 6), "second_half_mean_reward": round(rb, 6),
        "delta_reward": round(dr, 6),
        "first_half_success_rate": round(sa, 6), "second_half_success_rate": round(sb, 6),
        "delta_success_rate": round(ds, 6),
        "warning": warn,
        "note": "按样本顺序对半切分的日志结果稳定性检查，仅提示非平稳/漂移风险；不替代专门的时间序列漂移检测。",
    }


def evaluate(req: dict | None = None, *, store_path: str | None = None) -> dict:
    """执行路线策略离线评估（自动识别 simulated_replay / logged_off_policy）。"""
    req = req if isinstance(req, dict) else {}
    p = store_path or route.store_path()
    warnings: list[str] = []
    raw_strats = req.get("strategies")
    if raw_strats is None or raw_strats == "" or raw_strats == []:
        strategy_names = list(route.STRATEGY_NAMES)
    else:
        if isinstance(raw_strats, str):
            parts = [x.strip() for x in raw_strats.split(",") if x.strip()]
        elif isinstance(raw_strats, (list, tuple)):
            parts = [str(x).strip() for x in raw_strats if str(x).strip()]
        else:
            raise route.RouteError("ROUTE_BAD_STRATEGY", "strategies 必须是策略名列表或逗号分隔字符串")
        strategy_names = []
        for name in parts:
            norm = route.normalize_strategy(name)
            if norm not in strategy_names:
                strategy_names.append(norm)
        if not strategy_names:
            raise route.RouteError("ROUTE_BAD_STRATEGY", "strategies 不能为空")
    baseline = route.normalize_strategy(req.get("baseline") or None)
    if baseline not in strategy_names:
        strategy_names.append(baseline)
        warnings.append(f"基线策略 {baseline} 不在 strategies 列表中，已自动加入评估。")
    B = _parse_bootstrap(req.get("bootstrap"))
    try:
        seed = int(req.get("seed") if req.get("seed") is not None else DEFAULT_EVAL_SEED)
    except Exception as e:  # noqa: BLE001
        raise route.RouteError("ROUTE_EVAL_BAD_PARAM", "seed 必须是整数") from e
    raw_samples, meta = load_samples(req, path=p)
    if not raw_samples:
        raise route.RouteError(
            "ROUTE_EVAL_EMPTY", "没有可评估的样本",
            "先运行 bk route run 自动写入 decisions.jsonl，或用 --dataset 提供非空 JSON/JSONL 数据集。")
    samples = [_normalize_sample(s, i + 1) for i, s in enumerate(raw_samples)]
    has_sim = any(s.get("candidates") is not None for s in samples)
    all_sim = all(s.get("candidates") is not None for s in samples)
    if has_sim and not all_sim:
        raise route.RouteError("ROUTE_EVAL_BAD_DATASET",
                               "同一数据集里部分样本含 candidates、部分不含；请统一为模拟回放数据或日志数据")
    if has_sim:
        dataset_mode = "simulated_replay"
        base_doc = route.load_store(p)
        results, comparisons, w2 = _evaluate_simulated(
            base_doc, samples, strategy_names, baseline=baseline, B=B, seed=seed)
        warnings.extend(w2)
    else:
        dataset_mode = "logged_off_policy"
        results, comparisons, w2 = _evaluate_logged(
            p, samples, strategy_names, baseline=baseline, B=B, seed=seed)
        warnings.extend(w2)
    if len(strategy_names) > 2:
        warnings.append("进行多策略对比时请关注 Bonferroni 校正后的显著性，避免多重比较假阳性。")
    if B == 0:
        warnings.append("bootstrap=0：未计算置信区间与显著性 p 值。")
    stability = _temporal_stability(samples) if dataset_mode == "logged_off_policy" else None
    if stability and stability.get("warning"):
        warnings.append("前后半段日志结果差异较大（reward 或成功率差 > 0.15），可能存在站点改版/漂移；建议分段评估。")
    out = {
        "ok": True, "mode": "route", "action": "evaluate",
        "dataset": {
            "source": meta.get("source"), "path": meta.get("path"),
            "format": meta.get("format"), "n_raw": len(raw_samples), "n_used": len(samples),
            "dataset_mode": dataset_mode,
        },
        "baseline": baseline,
        "strategies": strategy_names,
        "bootstrap": B,
        "seed": seed,
        "confidence_level": DEFAULT_CONFIDENCE,
        "results": results,
        "comparisons": comparisons,
        "stability_check": stability,
        "methodology": {
            "dataset_mode": dataset_mode,
            "min_reliable_samples": MIN_RELIABLE_SAMPLES,
            "confidence_interval": "95%（成功率 Wilson；均值/差值 paired bootstrap 百分位）",
            "paired_test": "paired bootstrap two-sided p-value（近似）",
            "multiple_comparison": "Bonferroni alpha = 0.05 / (策略数 - 1)",
            "off_policy_estimators": (["direct_method", "ips", "snips", "dr"]
                                      if dataset_mode == "logged_off_policy" else []),
            "simulation": ("按样本顺序在路线库副本上模拟策略选择与在线统计更新；"
                           "候选结果视为完整反事实结果（需人工保证数据质量）"
                           if dataset_mode == "simulated_replay" else None),
            "assumptions": [
                "独立同分布/平稳性假设（非平稳站点需分段评估或在线 A/B 验证）",
                "propensity 必须来自实际日志策略；Thompson 的日志倾向为蒙特卡洛近似（如启用）",
                "评估结果不替代真实流量 A/B；默认策略推荐需用线上数据检验",
            ],
        },
        "warnings": warnings,
        "hint": ("离线评估只用于筛选候选策略；上线前请用 bk route assign 做小流量 A/B，"
                 "并设置成功率/耗时护栏后逐步切换默认策略（实验性功能）。"),
    }
    return route.mark_experimental(out)
