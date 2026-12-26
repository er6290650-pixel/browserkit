import json

import pytest

from browserkit import cli, route


def _read_out(capsys):
    out = capsys.readouterr().out.strip()
    assert out
    return json.loads(out)


def _steps():
    return [
        {"action": "goto", "url": "${u}", "as": "nav"},
        {"action": "text", "max_chars": 100, "when": "${nav.ok}"},
    ]


def _route(rid="pricecrawl@shop.example", host="shop.example", **kw):
    raw = {
        "id": rid,
        "intent": "pricecrawl",
        "name": "price",
        "match": {"host": host},
        "steps": _steps(),
        "verify": {"require_ok": True, "text_contains": ["价格"]},
    }
    raw.update(kw)
    return route.normalize_route(raw)


def _res(ok=True, url="https://shop.example/p/1", text="价格 9 元", duration_ms=1000, executed=2, code=None):
    return {
        "ok": ok,
        "code": code or ("OK" if ok else "PAGE_LOAD_ERROR"),
        "status": "completed" if ok else "failed",
        "duration_ms": duration_ms,
        "executed": executed,
        "total": executed,
        "steps": [
            {"action": "goto", "ok": ok, "url": url, "title": "P"},
            {"action": "text", "ok": True, "url": url, "title": "P", "text": text},
        ],
    }


def test_route_normalize_rejects_lifecycle_and_bad_specs():
    raw = {"id": "r1", "intent": "x", "steps": [{"action": "open", "url": "https://a.example"}]}
    with pytest.raises(route.RouteError) as ei:
        route.normalize_route(raw)
    assert ei.value.code == "ROUTE_STEPS_INVALID"
    raw = {"id": "r1", "intent": "x", "steps": [{"action": "goto", "url": "https://a.example"}],
           "verify": {"text_regex": "["}}
    with pytest.raises(route.RouteError) as ei:
        route.normalize_route(raw)
    assert ei.value.code == "ROUTE_INVALID"
    with pytest.raises(route.RouteError):
        route.normalize_route({"id": "bad id", "intent": "x", "steps": _steps()})
    ok = route.normalize_route({"id": "x@a.example", "intent": "x", "match": {"host": "a.example"},
                                 "steps": _steps()})
    assert ok["intent"] == "x"
    assert route.make_route_id("pricecrawl", "Shop.Example", "/p/") == "pricecrawl@shop.example:p"
    assert len(ok["steps"]) == 2


def test_verify_result_is_independent_and_precise():
    res = _res(text="限时免费 价格 9 元")
    v = {"require_ok": True, "text_contains": ["价格"], "min_text_chars": 5,
         "url_contains": "/p/1", "title_contains": "P"}
    chk = route.verify_result(v, res)
    assert chk["ok"] and chk["reason"] == "all_checks_passed"
    bad = route.verify_result({**v, "text_contains": ["库存"]}, res)
    assert not bad["ok"] and bad["reason"] == "failed: text_contains"
    bad2 = route.verify_result({"require_ok": True, "min_text_chars": 999}, res)
    assert not bad2["ok"] and bad2["checks"][-1]["name"] == "min_text_chars"
    bad3 = route.verify_result({"require_ok": True}, {"ok": False, "code": "PAGE_LOAD_ERROR", "steps": []})
    assert not bad3["ok"] and bad3["batch_code"] == "PAGE_LOAD_ERROR"
    # 页面正文不会回显到校验结果中
    assert "9 元" not in json.dumps(chk, ensure_ascii=False)


def test_verify_defaults_to_require_ok_even_if_empty():
    assert route.verify_result({}, {"ok": True})["ok"] is True
    assert route.verify_result({}, {"ok": False})["ok"] is False


def test_cost_reward_monotonic_and_bounded():
    fast = route.compute_cost({"duration_ms": 500, "executed": 2})
    slow = route.compute_cost({"duration_ms": 30000, "executed": 2})
    many = route.compute_cost({"duration_ms": 500, "executed": 20})
    assert 0 <= fast["cost_norm"] < slow["cost_norm"] <= 1
    assert fast["cost_norm"] < many["cost_norm"] <= 1
    assert 0 < slow["success_reward"] < fast["success_reward"] <= 1
    empty = route.compute_cost({})
    assert empty["cost_norm"] == 0 and empty["steps"] == 0


def test_ucb_selects_successful_fast_route_and_explores_new_one():
    doc = {"routes": {}}
    good = _route("good")
    slow = _route("slow")
    bad = _route("bad")
    for r in (good, slow, bad):
        doc["routes"][r["id"]] = r
    g_cost = {"duration_ms": 800, "steps": 2, "cost_norm": 0.1, "success_reward": 0.955}
    s_cost = {"duration_ms": 20000, "steps": 8, "cost_norm": 0.8, "success_reward": 0.64}
    for _ in range(6):
        route.update_stats(good, verified=True, cost=g_cost)
        route.update_stats(slow, verified=True, cost=s_cost)
        route.update_stats(bad, verified=False, cost={"duration_ms": 9000, "steps": 4, "cost_norm": 0.5})
    sel = route.select_route(doc, "pricecrawl", "https://shop.example/p/1")
    assert sel["selected"] == "good"
    ranking = {c["id"]: c["policy"]["score"] for c in sel["candidates"]}
    assert ranking["good"] > ranking["slow"] > ranking["bad"]
    # 新路线（无统计）带探索奖励，长期看优于持续失败的路线
    new = _route("new")
    doc["routes"]["new"] = new
    scores = {r["id"]: route.policy_explain(r, route._domain_trials(doc, "pricecrawl"))["score"]
              for r in doc["routes"].values()}
    assert scores["new"] > scores["bad"]
    assert scores["good"] >= scores["new"]
    # 分数与探索项可完整解释
    exp = route.policy_explain(new, 20)
    for k in ("score", "mean_reward", "explore_bonus", "mean_cost_norm", "smoothed_success_rate"):
        assert k in exp and isinstance(exp[k], (int, float))
    assert exp["explore_bonus"] > 0


def test_matching_host_wildcard_path_and_regex():
    r = _route("wild", match={"host": "*.example.com", "path_prefix": "/pricing"})
    assert route.match_url(r, "https://shop.example.com/pricing/a")
    assert not route.match_url(r, "https://shop.example.com/other")
    assert not route.match_url(r, "https://example.com/pricing")
    r2 = _route("rx", match={"url_regex": r"/product/\d+"})
    assert route.match_url(r2, "https://shop.example/product/42")
    assert not route.match_url(r2, "https://shop.example/about")


def test_store_roundtrip_and_corruption(tmp_path, monkeypatch):
    p = tmp_path / "routes.json"
    monkeypatch.setenv("BK_ROUTES_PATH", str(p))
    doc = route.load_store()
    assert doc["routes"] == {}
    r = _route()
    route.update_stats(r, verified=True, cost=route.compute_cost(_res()))
    doc["routes"][r["id"]] = r
    route.save_store(doc)
    doc2 = route.load_store()
    assert doc2["routes"][r["id"]]["stats"]["successes"] == 1
    assert doc2["routes"][r["id"]]["steps"][0]["url"] == "${u}"
    p.write_text("{bad", encoding="utf-8")
    with pytest.raises(route.RouteError) as ei:
        route.load_store()
    assert ei.value.code == "ROUTE_STORE_CORRUPT"


def test_cli_route_explore_replay_learn_and_no_secret_persist(monkeypatch, capsys, tmp_path):
    store = tmp_path / "routes.json"
    monkeypatch.setenv("BK_ROUTES_PATH", str(store))
    steps = tmp_path / "steps.json"
    steps.write_text(json.dumps(_steps(), ensure_ascii=False), encoding="utf-8")
    calls = []

    def fake_batch(spec, timeout=None):
        calls.append(spec)
        return _res(url=spec["vars"]["u"], text=f"价格 {spec['vars'].get('sku', '')} 9 元")

    monkeypatch.setattr(cli.client, "api_batch", fake_batch)
    cli.main(["route", "run", "--intent", "pricecrawl", "--url", "https://shop.example/p/1",
              "--steps-file", str(steps), "--verify", '{"require_ok": true, "text_contains": ["价格"]}',
              "--var", "sku=SECRET_SKU"])
    res = _read_out(capsys)
    assert res["ok"] and res["learned"] is True and res["stats_updated"] is True
    assert res["route"]["id"] == "pricecrawl@shop.example"
    assert res["verification"]["ok"] and res["reward"] > 0
    assert res["route"]["stats"]["trials"] == 1 and res["route"]["stats"]["successes"] == 1
    saved = json.loads(store.read_text(encoding="utf-8"))
    assert "SECRET_SKU" not in store.read_text(encoding="utf-8")
    assert saved["routes"]["pricecrawl@shop.example"]["steps"][0]["url"] == "${u}"
    assert calls[0]["vars"]["sku"] == "SECRET_SKU" and calls[0]["vars"]["u"] == "https://shop.example/p/1"

    # 第二次不带步骤文件：自动复用路线（含同 host 的不同 path），并记录新 trial
    cli.main(["route", "run", "--intent", "pricecrawl", "--url", "https://shop.example/p/2"])
    res2 = _read_out(capsys)
    assert res2["ok"] and res2["learned"] is False and res2["stats_updated"] is True
    assert len(calls) == 2 and calls[1]["vars"]["u"] == "https://shop.example/p/2"
    assert res2["route"]["stats"]["trials"] == 2 and res2["route"]["stats"]["successes"] == 2
    # list / show / explain
    cli.main(["route", "list", "--intent", "pricecrawl"])
    lst = _read_out(capsys)
    assert lst["ok"] and lst["count"] == 1 and lst["routes"][0]["policy"]["score"] > 0
    cli.main(["route", "show", "pricecrawl@shop.example"])
    shown = _read_out(capsys)
    assert shown["ok"] and shown["steps"] and shown["stats"]["trials"] == 2
    cli.main(["route", "explain", "--intent", "pricecrawl", "--url", "https://shop.example/p/3"])
    exp = _read_out(capsys)
    assert exp["ok"] and exp["selected"] == "pricecrawl@shop.example"


def test_cli_route_exploration_failure_not_persisted_and_replay_failure_penalized(monkeypatch, capsys, tmp_path):
    store = tmp_path / "routes.json"
    monkeypatch.setenv("BK_ROUTES_PATH", str(store))
    steps = tmp_path / "steps.json"
    steps.write_text(json.dumps(_steps(), ensure_ascii=False), encoding="utf-8")
    calls = []

    def fake_batch(spec, timeout=None):
        calls.append(spec)
        mode = fake_batch.mode
        if mode == "fail_batch":
            return _res(ok=False, code="PAGE_LOAD_ERROR")
        if mode == "bad_text":
            return _res(ok=True, text="没有命中校验词")
        return _res(ok=True, text="价格 9 元")

    fake_batch.mode = "fail_batch"
    monkeypatch.setattr(cli.client, "api_batch", fake_batch)
    with pytest.raises(SystemExit) as ei:
        cli.main(["route", "run", "--intent", "pricecrawl", "--url", "https://shop.example/p/1",
                  "--steps-file", str(steps)])
    assert ei.value.code == 1
    res = _read_out(capsys)
    assert res["code"] == "ROUTE_LEARN_FAILED" and res["learned"] is False
    assert not store.exists()

    fake_batch.mode = "ok"
    cli.main(["route", "run", "--intent", "pricecrawl", "--url", "https://shop.example/p/1",
              "--steps-file", str(steps), "--verify", '{"text_contains": ["价格"]}'])
    first = _read_out(capsys)
    assert first["ok"] and first["learned"]

    fake_batch.mode = "bad_text"
    with pytest.raises(SystemExit) as ei:
        cli.main(["route", "run", "--intent", "pricecrawl", "--url", "https://shop.example/p/2"])
    assert ei.value.code == 1
    failed = _read_out(capsys)
    assert failed["code"] == "ROUTE_VERIFY_FAILED" and failed["stats_updated"] is True
    assert failed["route"]["stats"]["trials"] == 2 and failed["route"]["stats"]["failures"] == 1
    assert failed["route"]["stats"]["consecutive_failures"] == 1

    fake_batch.mode = "ok"
    cli.main(["route", "run", "--intent", "pricecrawl", "--url", "https://shop.example/p/3"])
    ok = _read_out(capsys)
    assert ok["ok"] and ok["route"]["stats"]["trials"] == 3 and ok["route"]["stats"]["successes"] == 2
    assert ok["route"]["stats"]["consecutive_failures"] == 0

    # 会话未打开：不是路线失败，不计学习统计
    def not_open(spec, timeout=None):
        return {"ok": False, "code": "NOT_OPEN", "duration_ms": 1, "executed": 0, "steps": [],
                "error": "profile not open"}

    monkeypatch.setattr(cli.client, "api_batch", not_open)
    with pytest.raises(SystemExit) as ei:
        cli.main(["route", "run", "--intent", "pricecrawl", "--url", "https://shop.example/p/4"])
    assert ei.value.code == 1
    no = _read_out(capsys)
    assert no["code"] == "NOT_OPEN" and no["stats_updated"] is False
    assert no["route"]["stats"]["trials"] == 3 and no["route"]["stats"]["failures"] == 1
    assert "bk open" in no["hint"]


def test_cli_route_dry_run_remove_reset_and_not_found(monkeypatch, capsys, tmp_path):
    store = tmp_path / "routes.json"
    monkeypatch.setenv("BK_ROUTES_PATH", str(store))
    steps = tmp_path / "steps.json"
    steps.write_text(json.dumps({"steps": _steps()}, ensure_ascii=False), encoding="utf-8")
    called = []
    monkeypatch.setattr(cli.client, "api_batch", lambda *a, **k: called.append(1) or {})
    cli.main(["route", "run", "--intent", "pricecrawl", "--url", "https://shop.example/p/1",
              "--steps-file", str(steps), "--dry-run"])
    plan = _read_out(capsys)
    assert plan["ok"] and plan["dry_run"] and plan["learn"] is True and called == []
    assert "shop.example" not in json.dumps(plan, ensure_ascii=False) or plan["route"]["id"] == "pricecrawl@shop.example"

    # 无匹配路线且没有 steps-file
    with pytest.raises(SystemExit) as ei:
        cli.main(["route", "run", "--intent", "pricecrawl", "--url", "https://shop.example/p/1"])
    assert ei.value.code == 1
    assert _read_out(capsys)["code"] == "ROUTE_NOT_FOUND"

    # 手动写入一条路线，测试 reset / remove 确认门
    doc = route.load_store()
    r = _route()
    route.update_stats(r, verified=True, cost=route.compute_cost(_res()))
    doc["routes"][r["id"]] = r
    route.save_store(doc)
    with pytest.raises(SystemExit):
        cli.main(["route", "reset", r["id"]])
    assert _read_out(capsys)["code"] == "CONFIRM_REQUIRED"
    cli.main(["route", "reset", r["id"], "--yes"])
    assert _read_out(capsys)["route"]["stats"]["trials"] == 0
    with pytest.raises(SystemExit):
        cli.main(["route", "remove", r["id"]])
    assert _read_out(capsys)["code"] == "CONFIRM_REQUIRED"
    cli.main(["route", "remove", r["id"], "--yes"])
    assert _read_out(capsys)["ok"] is True
    assert route.load_store()["routes"] == {}