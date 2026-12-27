"""Geodesic Route 学习策略（实验性）：ucb / thompson / epsilon_greedy / linucb / greedy。"""
import asyncio
import json

import pytest

from browserkit import cli, client, daemon, mcp_server, pipeline, route


def _steps():
    return [
        {"action": "goto", "url": "${u}", "as": "nav"},
        {"action": "text", "max_chars": 100, "when": "${nav.ok}"},
    ]


def _route(rid="pricecrawl@shop.example", host="shop.example", **kw):
    raw = {
        "id": rid,
        "intent": "pricecrawl",
        "name": rid,
        "match": {"host": host},
        "steps": _steps(),
        "verify": {"require_ok": True, "text_contains": ["价格"]},
    }
    raw.update(kw)
    return route.normalize_route(raw)


def _res(url="https://shop.example/p/1", text="价格 9 元"):
    return {
        "ok": True, "code": "OK", "status": "completed", "duration_ms": 1000,
        "executed": 2, "total": 2,
        "steps": [
            {"action": "goto", "ok": True, "url": url, "title": "P"},
            {"action": "text", "ok": True, "url": url, "title": "P", "text": text},
        ],
    }


def _cost(ok=True):
    return {"duration_ms": 1000, "steps": 2, "cost_norm": 0.05,
            "success_reward": 0.95 if ok else 0.0}


def _stats_for(r, *, successes=0, failures=0):
    for _ in range(successes):
        route.update_stats(r, verified=True, cost=_cost(True))
    for _ in range(failures):
        route.update_stats(r, verified=False, cost=_cost(False), error="verify_failed")
    return r["stats"]


def _two_routes(tmp_path):
    good = _route(rid="good@shop.example", host="shop.example")
    bad = _route(rid="bad@shop.example", host="shop.example")
    _stats_for(good, successes=20)
    _stats_for(bad, failures=20)
    doc = route.load_store(str(tmp_path / "routes.json"))
    doc["routes"][good["id"]] = good
    doc["routes"][bad["id"]] = bad
    return doc, good, bad


def test_strategy_registry_and_normalize(monkeypatch):
    info = route.strategies_info()
    assert info["ok"] and info["experimental"] is True
    assert info["stability"] == "experimental" and "实验性" in info["experimental_note"]
    assert info["recommended"] == "ucb" and info["default_strategy"] == "ucb"
    names = [s["id"] for s in info["strategies"]]
    assert names == ["ucb", "thompson", "epsilon_greedy", "linucb", "greedy"]
    assert all(s["experimental"] is True for s in info["strategies"])
    assert [s["id"] for s in info["strategies"] if s["recommended"]] == ["ucb"]
    assert len(info["learning_paths"]) == 3
    assert {p["id"] for p in info["learning_paths"]} == {"explore", "distill", "replay"}
    assert route.normalize_strategy("TS") == "thompson"
    assert route.normalize_strategy("epsilon-greedy") == "epsilon_greedy"
    assert route.normalize_strategy("lin_ucb") == "linucb"
    monkeypatch.setenv("BK_ROUTE_STRATEGY", "greedy")
    assert route.normalize_strategy(None) == "greedy"
    with pytest.raises(route.RouteError) as ei:
        route.normalize_strategy("does_not_exist")
    assert ei.value.code == "ROUTE_BAD_STRATEGY"
    assert "ucb" in ei.value.hint


def test_policy_explain_all_strategies_and_default_ucb():
    good = _route(rid="good@shop.example")
    new = _route(rid="new@shop.example")
    bad = _route(rid="bad@shop.example")
    _stats_for(good, successes=20)
    _stats_for(bad, failures=20)
    total = 40
    ctx = {"intent": "pricecrawl", "url": "https://shop.example/p/1"}
    ucb = route.policy_explain(good, total, strategy="ucb", context=ctx)
    default = route.policy_explain(good, total)
    assert default["strategy"] == "ucb" and default["experimental"] is True
    assert ucb["score"] == default["score"] and ucb["explore_bonus"] > 0
    assert ucb["score"] == pytest.approx(ucb["mean_reward"] + ucb["explore_bonus"], abs=1e-5)
    # 新路线/失败路线在 UCB 下探索分更高；成功路线仍排前
    s_good = route.select_route({"routes": {good["id"]: good, new["id"]: new, bad["id"]: bad}},
                                "pricecrawl", "https://shop.example/p/1",
                                strategy="ucb")["candidates"]
    scores = {c["id"]: c["policy"]["score"] for c in s_good}
    assert scores["good@shop.example"] > scores["new@shop.example"] > scores["bad@shop.example"]

    greedy = route.policy_explain(new, total, strategy="greedy", context=ctx)
    assert greedy["score"] == greedy["mean_reward"] and greedy["explore_bonus"] == 0.0
    assert route.policy_explain(new, total, strategy="ucb")["score"] > greedy["score"]

    eg = route.policy_explain(good, total, strategy="epsilon_greedy", context=ctx)
    assert eg["epsilon"] == route.EPSILON_EXPLORE and eg["explore_bonus"] == 0.0

    ts = route.policy_explain(good, total, strategy="thompson", context=ctx,
                              rng=__import__("random").Random(7))
    assert ts["posterior_alpha"] == 21.0 and ts["posterior_beta"] == 1.0
    assert 0.0 <= ts["sampled_success_rate"] <= 1.0 and ts["explore_bonus"] == 0.0

    lu = route.policy_explain(good, total, strategy="linucb", context=ctx)
    assert lu["linucb_dim"] == route.LINUCB_DIM
    assert len(lu["linucb_features"]) == route.LINUCB_DIM
    assert lu["score"] == pytest.approx(lu["linucb_mean"] + lu["explore_bonus"], abs=1e-5)


def test_greedy_and_epsilon_greedy_selection(tmp_path, monkeypatch):
    doc, good, bad = _two_routes(tmp_path)
    assert route.select_route(doc, "pricecrawl", "https://shop.example/p/1",
                              strategy="greedy")["selected"] == "good@shop.example"
    monkeypatch.setattr(route, "EPSILON_EXPLORE", 0.0)
    sel = route.select_route(doc, "pricecrawl", "https://shop.example/p/1",
                             strategy="epsilon_greedy", seed=3)
    assert sel["selected"] == "good@shop.example" and sel["explore_choice"] is False
    assert sel["policy"]["explore_choice"] is False

    monkeypatch.setattr(route, "EPSILON_EXPLORE", 1.0)
    sel2 = route.select_route(doc, "pricecrawl", "https://shop.example/p/1",
                              strategy="epsilon_greedy", seed=3)
    assert sel2["explore_choice"] is True
    assert sel2["selected"] in ("good@shop.example", "bad@shop.example")
    assert sel2["candidates"][0]["id"] == sel2["selected"]
    assert sel2["candidates"][0]["policy"]["explore_choice"] is True
    assert sel2["experimental"] is True


def test_thompson_selection_reproducible_and_prefers_better_route(tmp_path):
    doc, good, bad = _two_routes(tmp_path)
    a = route.select_route(doc, "pricecrawl", "https://shop.example/p/1",
                           strategy="thompson", seed=42)
    b = route.select_route(doc, "pricecrawl", "https://shop.example/p/1",
                           strategy="thompson", seed=42)
    assert a["selected"] == b["selected"]
    assert a["policy"]["sampled_success_rate"] == b["policy"]["sampled_success_rate"]
    wins = 0
    for seed in range(40):
        sel = route.select_route(doc, "pricecrawl", "https://shop.example/p/1",
                                 strategy="thompson", seed=seed)
        wins += int(sel["selected"] == "good@shop.example")
    assert wins >= 38


def test_linucb_update_context_and_execute_request(tmp_path, monkeypatch):
    store = str(tmp_path / "routes.json")
    monkeypatch.setenv("BK_ROUTES_PATH", store)
    r = _route(rid="lin@shop.example", match={"host": "shop.example", "path_prefix": "/p"})
    ctx = {"intent": "pricecrawl", "url": "https://shop.example/p/1"}
    s = _stats_for(r, successes=1)
    route.update_stats(r, verified=True, cost=_cost(True), context=ctx)
    assert r["stats"]["trials"] == 2
    # A 先验 λI 加 x x^T：x0=1 -> A[0][0] 从 1 增加到 2；b0 从 0.5 增加一个成功奖励
    assert r["stats"]["linucb"]["A"][0][0] == 2.0
    assert r["stats"]["linucb"]["b"][0] > 0.5
    pol = route.policy_explain(r, 2, strategy="linucb", context=ctx)
    assert pol["linucb_mean"] > 0.5
    fresh = _route(rid="fresh@shop.example", match={"host": "shop.example", "path_prefix": "/p"})
    assert route.policy_explain(fresh, 2, strategy="linucb", context=ctx)["linucb_mean"] == 0.5
    # 不带 context 不会更新 LinUCB 状态
    r2 = _route(rid="lin2@shop.example")
    route.update_stats(r2, verified=True, cost=_cost(True))
    assert r2["stats"]["linucb"]["A"][0][0] == 1.0
    # reset 归零 LinUCB 状态
    route.reset_stats(r)
    assert r["stats"]["linucb"]["A"][0][0] == 1.0

    # execute_request 复用 + strategy/seed 透传 + context 更新
    good = _route(rid="good@shop.example")
    _stats_for(good, successes=20)
    doc = route.load_store(store)
    doc["routes"][good["id"]] = good
    route.save_store(doc, store)
    calls = []

    async def fake_batch(spec):
        calls.append(spec)
        return _res(url=spec["vars"]["u"])

    res = asyncio.run(route.execute_request({
        "action": "run", "intent": "pricecrawl", "url": "https://shop.example/p/2",
        "profile": "p", "strategy": "linucb", "seed": 11,
    }, call_batch=fake_batch, path=store))
    assert res["ok"] and res["strategy"] == "linucb" and res["experimental"] is True
    assert res["stats_updated"] is True
    assert res["selection"]["strategy"] == "linucb" and res["selection"]["explore_choice"] is None
    saved = route.load_store(store)["routes"]["good@shop.example"]["stats"]
    assert saved["trials"] == 21 and saved["linucb"]["A"][0][0] == 2.0
    assert len(calls) == 1


def test_execute_request_strategies_action_and_bad_strategy(tmp_path, monkeypatch):
    store = str(tmp_path / "routes.json")
    monkeypatch.setenv("BK_ROUTES_PATH", store)

    async def fake_batch(spec):  # pragma: no cover - strategies/explain 不应调用
        raise AssertionError("should not execute browser")

    out = asyncio.run(route.execute_request({"action": "strategies"}, call_batch=fake_batch, path=store))
    assert out["ok"] and out["recommended"] == "ucb" and out["experimental"] is True
    assert len(out["strategies"]) == 5 and len(out["learning_paths"]) == 3
    with pytest.raises(route.RouteError) as ei:
        asyncio.run(route.execute_request({"action": "explain", "intent": "pricecrawl",
                                           "url": "https://shop.example/p/1", "strategy": "nope"},
                                          call_batch=fake_batch, path=store))
    assert ei.value.code == "ROUTE_BAD_STRATEGY"
    res = asyncio.run(route.execute_request({"action": "list", "strategy": "greedy"},
                                            call_batch=fake_batch, path=store))
    assert res["ok"] and res["experimental"] is True and res["learning_strategy"] == "greedy"


def _save_two_routes(tmp_path):
    store = str(tmp_path / "routes.json")
    good = _route(rid="good@shop.example")
    bad = _route(rid="bad@shop.example")
    _stats_for(good, successes=20)
    _stats_for(bad, failures=20)
    doc = route.load_store(store)
    doc["routes"][good["id"]] = good
    doc["routes"][bad["id"]] = bad
    route.save_store(doc, store)
    return store


def test_cli_strategies_explain_run_and_distill_forward(tmp_path, monkeypatch, capsys):
    store = _save_two_routes(tmp_path)
    monkeypatch.setenv("BK_ROUTES_PATH", store)
    cli.main(["route", "strategies"])
    out = json.loads(capsys.readouterr().out)
    assert out["ok"] and out["recommended"] == "ucb" and out["experimental"] is True

    cli.main(["route", "explain", "--intent", "pricecrawl", "--url", "https://shop.example/p/1",
              "--strategy", "greedy"])
    out = json.loads(capsys.readouterr().out)
    assert out["ok"] and out["selected"] == "good@shop.example"
    assert out["strategy"] == "greedy" and out["experimental"] is True

    cli.main(["route", "run", "--intent", "pricecrawl", "--url", "https://shop.example/p/1",
              "--strategy", "greedy", "--dry-run"])
    out = json.loads(capsys.readouterr().out)
    assert out["ok"] and out["dry_run"] is True and out["strategy"] == "greedy"
    assert out["selection"]["strategy"] == "greedy" and out["experimental"] is True

    with pytest.raises(SystemExit) as ei:
        cli.main(["route", "explain", "--intent", "pricecrawl", "--url", "https://shop.example/p/1",
                  "--strategy", "bad-strategy"])
    assert ei.value.code == 1
    out = json.loads(capsys.readouterr().out)
    assert out["ok"] is False and out["code"] == "ROUTE_BAD_STRATEGY" and out["experimental"] is True

    sent = []

    def fake_route(payload, timeout=None):
        sent.append(payload)
        return {"ok": True}

    monkeypatch.setattr(client, "api_route", fake_route)
    cli.main(["route", "distill", "--intent", "pricecrawl", "--profile", "p",
              "--strategy", "thompson", "--seed", "7"])
    out = json.loads(capsys.readouterr().out)
    assert out["ok"] and sent[-1]["strategy"] == "thompson" and sent[-1]["seed"] == 7
    assert out["experimental"] is True


def test_daemon_handle_route_experimental_and_strategy(tmp_path, monkeypatch):
    store = _save_two_routes(tmp_path)
    monkeypatch.setenv("BK_ROUTES_PATH", store)
    res = asyncio.run(daemon.handle_route({"action": "strategies"}))
    assert res["ok"] and res["recommended"] == "ucb" and res["experimental"] is True
    lst = asyncio.run(daemon.handle_route({"action": "list", "strategy": "greedy"}))
    assert lst["ok"] and lst["experimental"] is True and lst["strategy"] == "greedy"
    exp = asyncio.run(daemon.handle_route({"action": "explain", "intent": "pricecrawl",
                                           "url": "https://shop.example/p/1", "strategy": "greedy"}))
    assert exp["ok"] and exp["selected"] == "good@shop.example" and exp["experimental"] is True
    bad = asyncio.run(daemon.handle_route({"action": "list", "strategy": "bogus"}))
    assert bad["ok"] is False and bad["code"] == "ROUTE_BAD_STRATEGY" and bad["experimental"] is True


def test_mcp_route_strategy_schema_and_forward(monkeypatch):
    tools = {t["name"]: t for t in mcp_server.TOOLS}
    rt = tools["browser_route"]
    props = rt["inputSchema"]["properties"]
    assert "strategies" in props["action"]["enum"]
    assert props["strategy"]["enum"] == ["ucb", "thompson", "epsilon_greedy", "linucb", "greedy"]
    assert props["seed"]["type"] == "integer"
    assert "实验性" in rt["description"] and "ucb" in rt["description"]
    assert "strategy" in tools["browser_pipeline"]["inputSchema"]["properties"]["spec"]["description"]
    got = {}

    def fake_route(payload, timeout=None):
        got["payload"] = payload
        return {"ok": True}

    monkeypatch.setattr(client, "api_route", fake_route)
    assert mcp_server.call_tool("browser_route", {"action": "explain", "intent": "pricecrawl",
                                                  "url": "https://shop.example/p/1",
                                                  "strategy": "linucb", "seed": 5})["ok"]
    assert got["payload"]["strategy"] == "linucb" and got["payload"]["seed"] == 5


def test_pipeline_route_strategy_validation():
    base = {
        "version": 1, "mode": "route", "intent": "pricecrawl",
        "jobs": [{"id": "a", "url": "https://a.example/p/1"}],
    }
    v = pipeline.validate_spec({**base, "strategy": "thompson", "seed": 7})
    assert v["ok"], v["errors"]
    assert v["spec"]["strategy"] == "thompson" and v["spec"]["seed"] == 7
    assert v["plan"]["strategy"] == "thompson" and v["plan"]["experimental"] is True
    assert pipeline.validate_spec(v["spec"])["ok"]
    bad = pipeline.validate_spec({**base, "strategy": "bogus"})
    assert bad["ok"] is False and any("strategy" in e for e in bad["errors"])
    assert pipeline.validate_spec({**base, "seed": "x"})["ok"] is False
