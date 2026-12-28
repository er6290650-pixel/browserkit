"""本地策略遥测报告构建（从 telemetry.py 拆出，保持 _build_report 公共行为）。"""
from __future__ import annotations

from collections import defaultdict

from . import telemetry as _t

def _collect_action_stats(actions: list[dict]):
    by_action: dict[str, dict] = {}
    by_engine: dict[str, dict] = {}
    codes: dict[str, int] = {}
    hosts: dict[str, dict] = {}
    rules: dict[tuple[str, str], dict] = {}
    for e in actions:
        a = str(e.get("action") or "unknown")
        slot = by_action.setdefault(a, {"count": 0, "ok": 0, "fail": 0, "total_ms": 0.0, "total_receipt_bytes": 0})
        slot["count"] += 1
        slot["ok"] += int(e.get("ok") is True)
        slot["fail"] += int(e.get("ok") is False)
        slot["total_ms"] += float(e.get("duration_ms") or 0)
        slot["total_receipt_bytes"] += int(e.get("receipt_bytes") or 0)
        eng = str(e.get("engine") or "unknown")
        es = by_engine.setdefault(eng, {"count": 0, "ok": 0, "fail": 0, "total_ms": 0.0})
        es["count"] += 1
        es["ok"] += int(e.get("ok") is True)
        es["fail"] += int(e.get("ok") is False)
        es["total_ms"] += float(e.get("duration_ms") or 0)
        if e.get("ok") is False and e.get("code"):
            codes[str(e["code"])] = codes.get(str(e["code"]), 0) + 1
        host = str(e.get("host") or "")
        if host:
            hs = hosts.setdefault(host, {"count": 0, "ok": 0, "fail": 0, "total_ms": 0.0, "rules": set(), "codes": {}})
            hs["count"] += 1
            hs["ok"] += int(e.get("ok") is True)
            hs["fail"] += int(e.get("ok") is False)
            hs["total_ms"] += float(e.get("duration_ms") or 0)
            if e.get("rule_id"):
                hs["rules"].add(str(e["rule_id"]))
            if e.get("ok") is False and e.get("code"):
                c = str(e["code"])
                hs["codes"][c] = hs["codes"].get(c, 0) + 1
            rid = str(e.get("rule_id") or "")
            if rid:
                rs = rules.setdefault((host, rid), {"host": host, "rule_id": rid, "count": 0, "ok": 0,
                                                    "fail": 0, "total_ms": 0.0, "codes": {}})
                rs["count"] += 1
                if e.get("ok") is True:
                    rs["ok"] += 1
                elif e.get("ok") is False:
                    rs["fail"] += 1
                rs["total_ms"] += float(e.get("duration_ms") or 0)
                if e.get("ok") is False and e.get("code"):
                    c = str(e["code"])
                    rs["codes"][c] = rs["codes"].get(c, 0) + 1
    for slot in by_action.values():
        c = max(1, slot["count"])
        slot["avg_ms"] = round(slot["total_ms"] / c, 1)
        slot["avg_receipt_bytes"] = round(slot["total_receipt_bytes"] / c)
        slot.pop("total_ms", None)
        slot.pop("total_receipt_bytes", None)
    for slot in by_engine.values():
        c = max(1, slot["count"])
        slot["avg_ms"] = round(slot["total_ms"] / c, 1)
        slot["ok_rate"] = _t._rate(slot["ok"], slot["count"])
        slot.pop("total_ms", None)
    return by_action, by_engine, codes, hosts, rules

def _summarize_hosts(hosts: dict[str, dict]) -> list[dict]:
    host_rows = []
    for host, hs in hosts.items():
        c = max(1, hs["count"])
        host_rows.append({
            "host": host, "count": hs["count"], "fail": hs["fail"], "fail_rate": _t._rate(hs["fail"], hs["count"]),
            "avg_ms": round(hs["total_ms"] / c, 1), "rules": sorted(hs["rules"]),
            "failure_codes": dict(sorted(hs["codes"].items(), key=lambda kv: (-kv[1], kv[0]))[:8]),
        })
    host_rows.sort(key=lambda x: (-x["fail_rate"] if x["fail_rate"] is not None else 0, -x["count"], x["host"]))
    return host_rows

def _summarize_rules(rules: dict[tuple[str, str], dict]) -> tuple[list[dict], list[dict]]:
    rule_rows = []
    stale = []
    for rs in rules.values():
        c = max(1, rs["count"])
        row = {
            "host": rs["host"], "rule_id": rs["rule_id"], "count": rs["count"], "fail": rs["fail"],
            "fail_rate": _t._rate(rs["fail"], rs["count"]), "avg_ms": round(rs["total_ms"] / c, 1),
            "failure_codes": dict(sorted(rs["codes"].items(), key=lambda kv: (-kv[1], kv[0]))[:8]),
        }
        rule_rows.append(row)
        if rs["count"] >= _t.STALE_MIN_ACTIONS and rs["fail"] >= _t.STALE_MIN_FAILURES and (
                (row["fail_rate"] or 0) >= _t.STALE_FAIL_RATE):
            row2 = dict(row)
            row2["reason"] = f"失败 {rs['fail']}/{rs['count']}（{row['fail_rate']}%），达到规则失效候选阈值"
            row2["commands"] = [f"bk site show {rs['rule_id']}", f"bk site validate {rs['rule_id']}",
                                f"bk eco propose --site {rs['host']}"]
            stale.append(row2)
    stale.sort(key=lambda x: (-x["fail"], -(x["fail_rate"] or 0), x["host"], x["rule_id"]))
    rule_rows.sort(key=lambda x: (-x["fail"], x["count"], x["host"], x["rule_id"]))
    return rule_rows, stale

def _build_recommendations(stale: list[dict], total: int, ok: int, fail: int, codes: dict[str, int],
                           avg_steps: float, run_steps: list[int], fp: dict) -> list[dict]:
    recommendations = []
    for s in stale[:5]:
        recommendations.append({
            "id": "site_rule_stale_candidate", "severity": "warn",
            "message": f"站点规则 {s['rule_id']} 在 {s['host']} 上失败率 {s['fail_rate']}%（{s['fail']}/{s['count']}），可能已失效",
            "evidence": {"host": s["host"], "rule_id": s["rule_id"], "actions": s["count"],
                         "failures": s["fail"], "fail_rate": s["fail_rate"], "failure_codes": s["failure_codes"]},
            "commands": s["commands"],
        })
    if total and fail:
        recommendations.append({
            "id": "failure_review", "severity": "warn" if (fail / total) >= 0.2 else "info",
            "message": f"动作失败 {fail}/{total}（成功率 {round(ok / total * 100, 1) if total else 0}%），建议复盘高频失败码",
            "evidence": {"actions": total, "failed": fail,
                         "failure_codes": dict(sorted(codes.items(), key=lambda kv: (-kv[1], kv[0]))[:8])},
            "commands": ["bk logs stats"],
        })
    if avg_steps >= _t.HIGH_STEP_THRESHOLD and len(run_steps) >= 2:
        recommendations.append({
            "id": "high_step_runs", "severity": "info",
            "message": f"平均每个 run 需要 {avg_steps} 步（阈值 {_t.HIGH_STEP_THRESHOLD}），可考虑减少快照/文本开销或拆分流程",
            "evidence": {"runs": len(run_steps), "avg_steps_per_run": avg_steps, "max_steps_per_run": max(run_steps)},
            "commands": ["bk logs stats", "bk snap --no-text"],
        })
    latest = fp.get("latest") if isinstance(fp.get("latest"), dict) else None
    latest_score = latest.get("score") if latest else None
    if fp.get("samples") and (fp.get("trend") == "declining" or (
            latest_score is not None and float(latest_score) < _t.FINGERPRINT_LOW_SCORE)):
        recommendations.append({
            "id": "fingerprint_degraded", "severity": "warn",
            "message": f"指纹自检趋势 {fp.get('trend')}，最新分数 {latest_score}；建议运行引擎健康度检查",
            "evidence": fp, "commands": ["bk engine health --check", "bk engine matrix"],
        })
    return recommendations

def _build_insights(total: int, ok: int, fail: int, avg_steps: float, durations: list[float],
                    receipt_sizes: list[int], codes: dict[str, int], stale: list[dict], fp: dict) -> list[str]:
    insights = []
    if not total:
        insights.append("窗口内没有动作遥测样本：可继续保持关闭（按需只读 journal 复盘），或 bk telemetry on 后积累本地事件")
    else:
        insights.append(
            f"动作 {total} 次，成功 {ok}、失败 {fail}，成功率 {round(ok / total * 100, 1)}%；"
            f"平均每 run {avg_steps} 步，平均耗时 {round(sum(durations) / total, 1)}ms（P95 {_t._p95(durations)}ms）"
        )
        insights.append(
            f"回执大小（成本代理，非 token 计数）平均 {round(sum(receipt_sizes) / total)} 字节，"
            f"最大 {max(receipt_sizes) if receipt_sizes else 0} 字节"
        )
        if codes:
            top_code, top_n = sorted(codes.items(), key=lambda kv: (-kv[1], kv[0]))[0]
            insights.append(f"最常见失败码 {top_code}（{top_n} 次）")
        if stale:
            insights.append(f"发现 {len(stale)} 个可能的站点规则失效候选：{', '.join(s['rule_id'] for s in stale[:5])}")
    if fp.get("samples"):
        insights.append(f"指纹历史 {fp['samples']} 次，趋势 {fp['trend']}，最新分数 {(fp.get('latest') or {}).get('score')}")
    else:
        insights.append("暂无本地指纹自检历史；打开会话后可运行 bk fp check 建立基线")
    return insights

def build_report(events: list[dict], days: int, source: str, file_total: int, now: float) -> dict:
    actions = [e for e in events if e.get("kind") == "action"]
    opens = [e for e in events if e.get("kind") == "open"]
    total = len(actions)
    ok = sum(1 for e in actions if e.get("ok") is True)
    fail = sum(1 for e in actions if e.get("ok") is False)
    unknown_ok = total - ok - fail
    runs: dict[str, list[dict]] = defaultdict(list)
    for e in actions:
        if e.get("run"):
            runs[e["run"]].append(e)
    run_steps = [len(v) for v in runs.values()]
    avg_steps = round(sum(run_steps) / len(run_steps), 1) if run_steps else 0.0
    durations = [float(e.get("duration_ms") or 0) for e in actions]
    receipt_sizes = [int(e.get("receipt_bytes") or 0) for e in actions]
    by_action, by_engine, codes, hosts, rules = _collect_action_stats(actions)
    host_rows = _summarize_hosts(hosts)
    rule_rows, stale = _summarize_rules(rules)
    fp = _t._fingerprint_brief()
    recommendations = _build_recommendations(stale, total, ok, fail, codes, avg_steps, run_steps, fp)
    insights = _build_insights(total, ok, fail, avg_steps, durations, receipt_sizes, codes, stale, fp)
    return {
        "ok": True,
        "generated_at": _t._now_iso(now),
        "window": {"days": days, "since_ts": round(now - days * 86400.0, 3), "until_ts": round(now, 3)},
        "source": source,
        "telemetry_enabled": _t.enabled(),
        "events_file_total": file_total,
        "sample_counts": {"events": len(events), "actions": total, "opens": len(opens),
                          "runs": len(run_steps), "unknown_ok": unknown_ok},
        "totals": {
            "actions": total, "ok": ok, "fail": fail, "unknown_ok": unknown_ok, "ok_rate": _t._rate(ok, total),
            "blocked": sum(1 for e in actions if e.get("blocked")),
            "challenges": sum(1 for e in actions if e.get("challenge")),
            "confirmed_irreversible": sum(1 for e in actions if e.get("confirmed_irreversible")),
            "opens": len(opens),
        },
        "efficiency": {
            "runs": len(run_steps), "avg_steps_per_run": avg_steps,
            "max_steps_per_run": max(run_steps) if run_steps else 0,
            "avg_duration_ms": round(sum(durations) / total, 1) if total else 0.0,
            "p95_duration_ms": _t._p95(durations),
            "avg_receipt_bytes": round(sum(receipt_sizes) / total) if total else 0,
            "max_receipt_bytes": max(receipt_sizes) if receipt_sizes else 0,
            "total_receipt_bytes": sum(receipt_sizes),
            "cost_proxy_note": "receipt_bytes 仅作为上下文体积/成本代理，不等同于 token 计数",
        },
        "by_action": dict(sorted(by_action.items(), key=lambda kv: (-kv[1]["count"], kv[0]))),
        "by_engine": dict(sorted(by_engine.items(), key=lambda kv: (-kv[1]["count"], kv[0]))),
        "failure_codes": dict(sorted(codes.items(), key=lambda kv: (-kv[1], kv[0]))),
        "by_host": host_rows[:20], "by_rule": rule_rows[:20], "stale_candidates": stale[:10],
        "fingerprint_health": fp, "recommendations": recommendations, "insights": insights,
        "privacy": dict(_t.PRIVACY_CONTRACT),
        "local_only": True, "network": False, "upload": False, "repo_upload": False,
        "disclaimer": {"zh": _t.DISCLAIMER_ZH, "en": _t.DISCLAIMER_EN},
    }