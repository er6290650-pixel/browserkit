"""Geodesic Route Evaluation（实验性）：决策日志、离线/模拟评估、CI/显著性与 A/B 分流。"""
import asyncio
import json

import pytest

from browserkit import cli, client, daemon, mcp_server, route, route_eval


def _steps():
    return [
        {"action": "goto", "url": "${u}", "as": "nav"},
        {"action": "text", "max_chars": 100, "when": "${nav.ok}"},
    ]


def _route(rid="good@shop.example", host="shop.example", **kw):
    raw = {
        "id": rid, "intent": "pricecrawl", "name": rid,
        "match": {"host": host}, "steps": _steps(),
        "verify": {"require_ok": True, "text_contains": ["价格"]},
    }
    raw.update(kw)
    return route.normalize_route(raw)


def _cost(ok=True):
    return {"duration_ms": 1000, "steps": 2, "cost_norm": 0.05,
            "success_reward": 0.95 if ok else 0.0}


def _stats_for(r, *, successes=0, failures=0):
    for _ in range(successes):
        route.update_stats(r, verified=True, cost=_cost(True))
    for _ in range(failures):
        route.update_stats(r, verified=False, cost=_cost(False), error="verify_failed")
    return r["stats"]


def _res(url="https://shop.example/p/1", text="价格 9 元"):
    return {
        "ok": True, "code": "OK", "status": "completed", "duration_ms": 1000,
        "executed": 2, "total": 2,
        "steps": [
            {"action": "goto", "ok": True, "url": url, "title": "P"},
            {"action": "text", "ok": True, "url": url, "title": "P", "text": text},
        ],
    }


def _save_routes(tmp_path, monkeypatch):
    store = str(tmp_path / "routes.json")
    monkeypatch.setenv("BK_ROUTES_PATH", store)
    monkeypatch.delenv(route_eval.ENV_DECISION_LOG, raising=False)
    good = _route("good@shop.example")
    bad = _route("bad@shop.example")
    _stats_for(good, successes=20)
    _stats_for(bad, failures=20)
    doc = route.load_store(store)
    doc["routes"][good["id"]] = good
    doc["routes"][bad["id"]] = bad
    route.save_store(doc, store)
    return store, good, bad


def test_sanitize_url_and_selection_propensity(monkeypatch):
    assert route_eval.sanitize_url("https://user:pass@Shop.Example/p/1?token=secret#frag") == "https://shop.example/p/1"
    assert route_eval.sanitize_url("not a url") == ""
    assert route_eval.selection_propensity("ucb", "a", None) == (1.0, "deterministic")
    assert route_eval.selection_propensity("greedy", "a", None, route_id_forced=True) == (1.0, "forced")
    monkeypatch.setattr(route, "EPSILON_EXPLORE", 0.2)
    sel_top = {"candidates": [{"id": "a"}, {"id": "b"}], "explore_choice": False}
    p_top, method = route_eval.selection_propensity("epsilon_greedy", "a", sel_top)
    assert method == "exact" and p_top == pytest.approx(0.9)
    sel_exp = {"candidates": [{"id": "a"}, {"id": "b"}], "explore_choice": True}
    p_exp, _ = route_eval.selection_propensity("epsilon_greedy", "a", sel_exp)
    assert p_exp == pytest.approx(0.1)
    ts_sel = {"candidates": [
        {"id": "good@shop.example", "policy": {"posterior_alpha": 21, "posterior_beta": 1,
                                               "conditional_reward": 0.98}},
        {"id": "bad@shop.example", "policy": {"posterior_alpha": 1, "posterior_beta": 21,
                                              "conditional_reward": 0.5}},
    ]}
    p_ts, method_ts = route_eval.selection_propensity("thompson", "good@shop.example", ts_sel)
    assert method_ts == "monte_carlo_approx" and 0.0 < p_ts <= 1.0
    assert route_eval.selection_propensity("thompson", "unknown", ts_sel) == (None, "unavailable")


def test_append_decision_rotates_and_keeps_valid_jsonl(tmp_path, monkeypatch):
    logp = str(tmp_path / "decisions.jsonl")
    monkeypatch.setattr(route_eval, "MAX_DECISION_LOG_BYTES", 60)
    route_eval.append_decision({"idx": 1, "pad": "x" * 80}, logp)
    route_eval.append_decision({"idx": 2, "pad": "y" * 80}, logp)
    assert tmp_path.joinpath("decisions.jsonl.1").exists()
    lines = tmp_path.joinpath("decisions.jsonl").read_text(encoding="utf-8").strip().splitlines()
    assert len(lines) == 1 and json.loads(lines[0])["idx"] == 2


def _sim_samples(n=48):
    samples = []
    for i in range(n):
        samples.append({
            "intent": "pricecrawl",
            "url": f"https://shop.example/p/{i}",
            "candidates": [
                {"route_id": "good@shop.example", "verified": True, "reward": 0.95,
                 "cost_norm": 0.05, "duration_ms": 1000, "steps": 2},
                {"route_id": "bad@shop.example", "verified": False, "reward": 0.0,
                 "cost_norm": 0.90, "duration_ms": 8000, "steps": 8},
            ],
        })
    return samples


def test_evaluate_simulated_replay_ci_and_significance(tmp_path, monkeypatch):
    _save_routes(tmp_path, monkeypatch)
    samples = _sim_samples(48)
    req = {"samples": samples, "strategies": ["ucb", "greedy", "thompson", "epsilon_greedy", "linucb"],
           "baseline": "ucb", "bootstrap": 120, "seed": 7}
    out = route_eval.evaluate(req)
    assert out["ok"] and out["experimental"] is True and out["stability"] == "experimental"
    assert out["dataset"]["dataset_mode"] == "simulated_replay"
    assert [r["strategy"] for r in out["results"]] == req["strategies"]
    for row in out["results"]:
        assert row["n"] == 48
        assert 0.0 <= row["success_rate"] <= 1.0
        assert row["success_rate_ci95"] is not None and len(row["success_rate_ci95"]) == 2
        assert row["mean_reward_ci95"] is not None and len(row["mean_reward_ci95"]) == 2
        assert 0.0 <= row["mean_reward"] <= 1.0
    comps = {c["strategy"]: c for c in out["comparisons"]}
    assert set(comps) == {"greedy", "thompson", "epsilon_greedy", "linucb"}
    for c in comps.values():
        assert c["baseline"] == "ucb" and c["n_paired"] == 48
        assert 0.0 <= c["p_value"] <= 1.0
        assert c["reward_diff_ci95"] is not None
        assert "significant_bonferroni" in c
        assert c["wins"] + c["ties"] + c["losses"] == 48
    # 同 seed 可复现
    out2 = route_eval.evaluate(req)
    assert out2["results"] == out["results"]
    assert out2["comparisons"] == out["comparisons"]
    assert any("样本量" not in w for w in out2["warnings"])
    # 样本量不足有告警
    small = route_eval.evaluate({"samples": samples[:5], "strategies": ["ucb", "greedy"],
                                 "bootstrap": 30, "seed": 1})
    assert small["ok"] and any("样本量" in w for w in small["warnings"])
    assert small["comparisons"][0]["n_paired"] == 5


def test_evaluate_logged_off_policy_estimators_and_coverage(tmp_path, monkeypatch):
    store, good, bad = _save_routes(tmp_path, monkeypatch)
    rows = []
    for i in range(40):
        missing = (i % 10 == 0)
        rows.append({
            "intent": "pricecrawl", "url": f"https://shop.example/p/{i}",
            "route_id": "good@shop.example", "strategy": "ucb",
            "propensity": None if missing else 1.0,
            "verified": True, "reward": 0.95, "cost_norm": 0.05,
            "duration_ms": 1000, "steps": 2,
        })
    out = route_eval.evaluate({"samples": rows, "strategies": ["ucb", "greedy", "thompson"],
                               "baseline": "ucb", "bootstrap": 80, "seed": 5})
    assert out["ok"] and out["dataset"]["dataset_mode"] == "logged_off_policy"
    assert out["methodology"]["off_policy_estimators"] == ["direct_method", "ips", "snips", "dr"]
    for row in out["results"]:
        assert row["n"] == 40 and row["n_valid_propensity"] == 36
        assert row["propensity_coverage"] == pytest.approx(0.9)
        for est in ("direct_method", "ips", "snips", "dr"):
            assert est in row and "estimate" in row[est]
        assert row["primary_estimator"] == "dr"
        assert row["estimate"] is not None and len(row["estimate_ci95"]) == 2
        assert row["ips"]["n_valid"] == 36 and row["ips"]["n_effective"] <= 36
    assert any("propensity 覆盖率" in w for w in out["warnings"])
    comps = {c["strategy"]: c for c in out["comparisons"]}
    assert set(comps) == {"greedy", "thompson"}
    for c in comps.values():
        assert c["success_rate_diff"] is None
        assert 0.0 <= c["p_value"] <= 1.0
        assert "DR" in c["estimate_note"] and "DM" in c["estimate_note"]
    # 无 propensity 时退回 Direct Method 并告警
    no_p = [{k: v for k, v in r.items() if k != "propensity"} for r in rows]
    out2 = route_eval.evaluate({"samples": no_p, "strategies": ["ucb"], "bootstrap": 0})
    assert out2["results"][0]["primary_estimator"] == "direct_method"
    assert out2["results"][0]["ips"]["estimate"] is None
    assert any("propensity 覆盖率" in w for w in out2["warnings"])
    assert any("bootstrap=0" in w for w in out2["warnings"])


def test_evaluate_errors_and_dataset_validation(tmp_path, monkeypatch):
    _save_routes(tmp_path, monkeypatch)
    with pytest.raises(route.RouteError) as ei:
        route_eval.evaluate({"samples": []})
    assert ei.value.code == "ROUTE_EVAL_EMPTY"
    with pytest.raises(route.RouteError) as ei:
        route_eval.evaluate({"samples": [{"intent": "x", "url": "javascript:alert(1)", "route_id": "a",
                                          "propensity": 1, "reward": 1}]})
    assert ei.value.code == "ROUTE_EVAL_BAD_DATASET"
    with pytest.raises(route.RouteError) as ei:
        route_eval.evaluate({"samples": [{"intent": "x", "url": "https://x.example/", "route_id": "a",
                                          "propensity": 1, "reward": 1}],
                             "strategies": ["nope"]})
    assert ei.value.code == "ROUTE_BAD_STRATEGY"
    with pytest.raises(route.RouteError) as ei:
        route_eval.evaluate({"samples": _sim_samples(2), "bootstrap": 99999})
    assert ei.value.code == "ROUTE_EVAL_BAD_PARAM"
    mixed = _sim_samples(1) + [{"intent": "x", "url": "https://x.example/", "route_id": "a",
                                "propensity": 1, "reward": 1}]
    with pytest.raises(route.RouteError) as ei:
        route_eval.evaluate({"samples": mixed})
    assert ei.value.code == "ROUTE_EVAL_BAD_DATASET"
    bad_file = tmp_path / "bad.jsonl"
    bad_file.write_text("{not json}\n", encoding="utf-8")
    with pytest.raises(route.RouteError) as ei:
        route_eval.evaluate({"dataset": str(bad_file)})
    assert ei.value.code == "ROUTE_EVAL_BAD_DATASET"


def test_execute_request_logs_decision_and_evaluates_default_log(tmp_path, monkeypatch):
    store, good, bad = _save_routes(tmp_path, monkeypatch)

    async def fake_batch(spec):
        return _res(url=spec["vars"]["u"])

    res = asyncio.run(route.execute_request({
        "action": "run", "intent": "pricecrawl",
        "url": "https://shop.example/p/1?token=secret", "profile": "p",
        "strategy": "ucb",
    }, call_batch=fake_batch, path=store))
    assert res["ok"] and res["decision_logged"] is True
    log_path = route_eval.decision_log_path(store)
    rec = json.loads(open(log_path, encoding="utf-8").read().splitlines()[0])
    assert rec["route_id"] == "good@shop.example"
    assert rec["strategy"] == "ucb" and rec["propensity"] == 1.0
    assert rec["propensity_method"] == "deterministic"
    assert rec["url"] == "https://shop.example/p/1"
    assert "secret" not in json.dumps(rec, ensure_ascii=False)
    # 默认读取 decisions.jsonl 做日志离线评估
    ev = asyncio.run(route.execute_request({"action": "evaluate", "strategies": ["ucb", "greedy"],
                                            "bootstrap": 20}, call_batch=fake_batch, path=store))
    assert ev["ok"] and ev["experimental"] is True
    assert ev["dataset"]["source"] == "decision_log"
    assert ev["dataset"]["dataset_mode"] == "logged_off_policy"
    assert ev["results"][0]["n"] == 1
    # evaluate / assign 不调用浏览器
    av = asyncio.run(route.execute_request({"action": "assign", "unit": "shop.example",
                                            "variants": "ucb,greedy"},
                                           call_batch=fake_batch, path=store))
    assert av["ok"] and av["strategy"] in ("ucb", "greedy") and av["experimental"] is True


def test_cli_evaluate_and_assign(tmp_path, monkeypatch, capsys):
    store, good, bad = _save_routes(tmp_path, monkeypatch)
    dpath = tmp_path / "sim.json"
    dpath.write_text(json.dumps({"samples": _sim_samples(32)}), encoding="utf-8")
    cli.main(["route", "evaluate", "--dataset", str(dpath), "--strategies", "ucb,greedy",
              "--bootstrap", "60", "--seed", "3"])
    out = json.loads(capsys.readouterr().out)
    assert out["ok"] and out["experimental"] is True
    assert out["dataset"]["dataset_mode"] == "simulated_replay"
    assert {r["strategy"] for r in out["results"]} == {"ucb", "greedy"}
    cli.main(["route", "assign", "--unit", "site-a", "--variants", "ucb:3,greedy:1", "--salt", "s1"])
    a1 = json.loads(capsys.readouterr().out)
    cli.main(["route", "assign", "--unit", "site-a", "--variants", "ucb:3,greedy:1", "--salt", "s1"])
    a2 = json.loads(capsys.readouterr().out)
    assert a1["ok"] and a1["strategy"] == a2["strategy"] and a1["bucket"] == a2["bucket"]
    assert a1["experimental"] is True and a1["variants"][0]["weight"] == 3.0


def test_assign_variant_deterministic_distribution_and_errors():
    seen = set()
    for i in range(400):
        out = route_eval.assign_variant({"unit": f"host-{i}.example", "variants": "ucb:1,greedy:1",
                                         "salt": "ab"})
        seen.add(out["strategy"])
        assert out["ok"] and out["experimental"] is True
        assert 0 <= out["bucket"] < 10000
        again = route_eval.assign_variant({"unit": f"host-{i}.example", "variants": "ucb:1,greedy:1",
                                           "salt": "ab"})
        assert again["strategy"] == out["strategy"] and again["bucket"] == out["bucket"]
    assert seen == {"ucb", "greedy"}
    with pytest.raises(route.RouteError) as ei:
        route_eval.assign_variant({"variants": "ucb"})
    assert ei.value.code == "ROUTE_BAD_VARIANT"
    with pytest.raises(route.RouteError) as ei:
        route_eval.assign_variant({"unit": "a", "variants": "ucb:0,greedy:1"})
    assert ei.value.code == "ROUTE_BAD_VARIANT"
    with pytest.raises(route.RouteError) as ei:
        route_eval.assign_variant({"unit": "a", "variants": "ucb:nan"})
    assert ei.value.code == "ROUTE_BAD_VARIANT"


def test_daemon_and_mcp_evaluate_assign_schema(tmp_path, monkeypatch):
    store, good, bad = _save_routes(tmp_path, monkeypatch)
    ev = asyncio.run(daemon.handle_route({"action": "evaluate", "samples": _sim_samples(12),
                                          "strategies": ["ucb", "greedy"], "bootstrap": 10, "seed": 2}))
    assert ev["ok"] and ev["experimental"] is True and ev["dataset"]["dataset_mode"] == "simulated_replay"
    av = asyncio.run(daemon.handle_route({"action": "assign", "unit": "x.example", "variants": "ucb"}))
    assert av["ok"] and av["strategy"] == "ucb" and av["experimental"] is True
    tools = {t["name"]: t for t in mcp_server.TOOLS}
    rt = tools["browser_route"]
    props = rt["inputSchema"]["properties"]
    assert "evaluate" in props["action"]["enum"] and "assign" in props["action"]["enum"]
    for k in ("dataset", "strategies", "baseline", "bootstrap", "unit", "variants", "salt"):
        assert k in props
    assert "evaluate" in rt["description"] and "assign" in rt["description"]
    assert len(mcp_server.TOOLS) == 64
    got = {}

    def fake_route(payload, timeout=None):
        got["payload"] = payload
        return {"ok": True}

    monkeypatch.setattr(client, "api_route", fake_route)
    out = mcp_server.call_tool("browser_route", {"action": "evaluate", "strategies": ["ucb", "greedy"],
                                                 "baseline": "ucb", "bootstrap": 10, "seed": 4})
    assert out["ok"]
    assert got["payload"]["action"] == "evaluate" and got["payload"]["strategies"] == ["ucb", "greedy"]
    out2 = mcp_server.call_tool("browser_route", {"action": "assign", "unit": "a.example", "variants": "ucb,greedy"})
    assert out2["ok"] and got["payload"]["action"] == "assign" and got["payload"]["unit"] == "a.example"
