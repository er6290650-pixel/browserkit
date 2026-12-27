"""Geodesic Route v2: daemon /route, trace distillation, MCP tools, parallel route pipeline."""
import asyncio
import json
from collections import deque
from concurrent.futures import ThreadPoolExecutor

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
        "name": "price",
        "match": {"host": host},
        "steps": _steps(),
        "verify": {"require_ok": True, "text_contains": ["价格"]},
    }
    raw.update(kw)
    return route.normalize_route(raw)


def _res(url="https://shop.example/p/1", text="价格 9 元", duration_ms=1000, executed=2, ok=True, code=None):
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


def _trace_norm(secret="SECRET_QUERY"):
    return {
        "mode": "script",
        "name": "buy flow",
        "vars": {"u": "https://shop.example/p/1"},
        "steps": [
            {"action": "open", "url": "https://shop.example/p/1"},
            {"action": "goto", "url": "https://shop.example/p/1"},
            {"action": "fill", "target": "#q", "value": secret},
            {"action": "click", "target": "text=搜索"},
            {"action": "goto", "url": "https://shop.example/result?token=SECRET_TOKEN"},
            {"action": "text"},
            {"action": "close"},
        ],
    }


def test_store_lock_serializes_concurrent_read_modify_write(tmp_path):
    store = str(tmp_path / "routes.json")
    doc = route.load_store(store)
    r = _route()
    doc["routes"][r["id"]] = r
    route.save_store(doc, store)

    def bump(_):
        with route.store_lock(store):
            d = route.load_store(store)
            t = d["routes"][r["id"]]
            route.update_stats(t, verified=True,
                               cost={"duration_ms": 100, "steps": 2, "cost_norm": 0.01, "success_reward": 0.99})
            route.save_store(d, store)

    with ThreadPoolExecutor(max_workers=8) as ex:
        list(ex.map(bump, range(32)))
    final = route.load_store(store)["routes"][r["id"]]["stats"]
    assert final["trials"] == 32 and final["successes"] == 32


def test_execute_request_explore_replay_and_query_actions(tmp_path, monkeypatch):
    monkeypatch.setenv("BK_ROUTES_PATH", str(tmp_path / "routes.json"))
    calls = []

    async def fake_batch(spec):
        calls.append(spec)
        return _res(url=spec["vars"]["u"], text=f"价格 {spec['vars'].get('sku', '')} 9 元")

    res = asyncio.run(route.execute_request({
        "action": "run", "intent": "pricecrawl", "url": "https://shop.example/p/1",
        "profile": "p", "steps": _steps(), "verify": {"text_contains": ["价格"]},
        "vars": {"sku": "SECRET_SKU"},
    }, call_batch=fake_batch))
    assert res["ok"] and res["learned"] and res["stats_updated"]
    assert res["route"]["id"] == "pricecrawl@shop.example"
    saved_text = (tmp_path / "routes.json").read_text(encoding="utf-8")
    assert "SECRET_SKU" not in saved_text

    res2 = asyncio.run(route.execute_request({
        "action": "run", "intent": "pricecrawl", "url": "https://shop.example/p/2", "profile": "p",
    }, call_batch=fake_batch))
    assert res2["ok"] and res2["stats_updated"] is True
    assert res2["route"]["stats"]["trials"] == 2
    for action in ("list", "show", "explain"):
        req = {"action": action, "intent": "pricecrawl", "url": "https://shop.example/p/3"} if action == "explain" \
            else ({"action": action, "route_id": "pricecrawl@shop.example"} if action == "show" else {"action": action})
        out = asyncio.run(route.execute_request(req, call_batch=fake_batch))
        assert out["ok"]
    assert asyncio.run(route.execute_request({"action": "remove", "route_id": "pricecrawl@shop.example"},
                                             call_batch=fake_batch))["code"] == "CONFIRM_REQUIRED"
    assert asyncio.run(route.execute_request({"action": "remove", "route_id": "pricecrawl@shop.example", "yes": True},
                                             call_batch=fake_batch))["ok"]
    assert len(calls) == 2


def test_distill_trace_parameterizes_and_does_not_leak_secrets():
    ring = []
    tid = route.record_trace(ring, profile="p", norm=_trace_norm(), res=_res(executed=5))
    assert tid and len(ring) == 1
    cand = route.distill_trace(ring[0], {
        "intent": "pricecrawl",
        "verify": {"require_ok": True, "text_contains": ["价格"]},
    })
    steps = cand["steps"]
    assert [s["action"] for s in steps] == ["goto", "fill", "click", "goto", "text"]
    assert steps[0]["url"] == "${u}"
    assert steps[1]["value"].startswith("${input")
    assert steps[3]["url"].startswith("${link")
    assert "SECRET_QUERY" not in json.dumps(steps, ensure_ascii=False)
    assert "SECRET_TOKEN" not in json.dumps(steps, ensure_ascii=False)
    info_txt = json.dumps(cand["info"], ensure_ascii=False)
    assert "SECRET_QUERY" not in info_txt and "SECRET_TOKEN" not in info_txt
    assert cand["info"]["verify_auto"] is False
    assert set(cand["info"]["required_vars"]) == {p["var"] for p in cand["info"]["placeholders"]}
    # 原始值只供本次重放校验
    ph_vars = {p["var"] for p in cand["info"]["placeholders"]}
    assert "SECRET_QUERY" in cand["runtime_vars"].values()
    assert all(v in cand["runtime_vars"] for v in ph_vars)

    # 未显式 verify：自动生成弱校验并明确标注
    auto = route.distill_trace(ring[0], {"intent": "pricecrawl"})
    assert auto["info"]["verify_auto"] is True
    assert auto["verify"]["require_ok"] is True
    assert auto["verify"].get("min_text_chars") == len("价格 9 元")
    assert any("verify" in w for w in auto["info"]["warnings"])

    # 轨迹原有 ${var} 引用保留；vars 不落盘，只列 required_vars
    norm2 = {"mode": "script", "vars": {"u": "https://shop.example/p/1", "query": "SECRET2"},
             "steps": [{"action": "goto", "url": "${u}"},
                       {"action": "fill", "target": "#q", "value": "${query}"},
                       {"action": "text"}]}
    ring2 = []
    route.record_trace(ring2, profile="p", norm=norm2, res=_res())
    c2 = route.distill_trace(ring2[0], {"intent": "search", "verify": {"text_contains": ["价格"]}})
    assert c2["steps"][1]["value"] == "${query}"
    assert c2["info"]["required_vars"] == ["query"]
    assert "SECRET2" not in json.dumps(c2["info"], ensure_ascii=False)


def test_distill_rejects_upload_and_empty():
    bad = {"mode": "script", "vars": {}, "steps": [
        {"action": "goto", "url": "https://shop.example/"},
        {"action": "upload", "target": "#f", "files": ["/home/me/secret.pdf"]},
    ]}
    ring = []
    route.record_trace(ring, profile="p", norm=bad, res=_res(url="https://shop.example/"))
    with pytest.raises(route.RouteError) as ei:
        route.distill_trace(ring[0], {"intent": "upload-file"})
    assert ei.value.code == "ROUTE_DISTILL_UNSAFE"
    assert "/home/me/secret.pdf" not in ei.value.message


def test_daemon_handle_route_distill_traces_and_run(tmp_path, monkeypatch):
    store = str(tmp_path / "routes.json")
    monkeypatch.setenv("BK_ROUTES_PATH", store)
    monkeypatch.setattr(daemon, "ROUTE_TRACES", deque(maxlen=route.TRACE_BUFFER_MAX))
    monkeypatch.setattr(daemon.journal, "record_event", lambda *a, **k: None)
    calls = []

    async def fake_batch(payload):
        spec = payload["spec"]
        calls.append(spec)
        return _res(url=spec["vars"]["u"], text="价格 9 元")

    monkeypatch.setattr(daemon, "handle_batch", fake_batch)
    route.record_trace(daemon.ROUTE_TRACES, profile="p", norm=_trace_norm(), res=_res(executed=5))

    tr = asyncio.run(daemon.handle_route({"action": "traces", "profile": "p"}))
    assert tr["ok"] and tr["count"] == 1
    ttxt = json.dumps(tr, ensure_ascii=False)
    assert "SECRET_QUERY" not in ttxt and "steps" not in tr["traces"][0]

    res = asyncio.run(daemon.handle_route({
        "action": "distill", "intent": "pricecrawl", "profile": "p",
        "verify": {"require_ok": True, "text_contains": ["价格"]},
    }))
    assert res["ok"] and res["learned"] and res["route"]["source"] == "distilled"
    assert res["distill"]["trace_id"] and res["distill"]["verify_auto"] is False
    saved = (tmp_path / "routes.json").read_text(encoding="utf-8")
    assert "SECRET_QUERY" not in saved and "SECRET_TOKEN" not in saved
    assert "${input" in saved and '"${u}"' in saved
    assert calls and calls[0]["vars"]["input1"] == "SECRET_QUERY"  # 本次重放仍用内存原始值（只在 vars 中，步骤保持占位符）
    assert calls[0]["steps"][1]["value"] == "${input1}"

    # 通过 daemon /route 复用：不再需要 steps
    res2 = asyncio.run(daemon.handle_route({
        "action": "run", "intent": "pricecrawl", "url": "https://shop.example/p/2", "profile": "p",
        "vars": {"input1": "耳机", "link2": "https://shop.example/result?q=耳机"},
    }))
    assert res2["ok"] and res2["stats_updated"] and res2["route"]["stats"]["trials"] == 2
    assert calls[-1]["vars"]["input1"] == "耳机" and calls[-1]["vars"]["u"] == "https://shop.example/p/2"

    # 无匹配轨迹 / 重放校验失败不固化
    route.record_trace(daemon.ROUTE_TRACES, profile="q", norm=_trace_norm(), res=_res())
    monkeypatch.setattr(daemon, "handle_batch",
                        lambda payload: asyncio.sleep(0, result=_res(text="没有价格词")))
    bad = asyncio.run(daemon.handle_route({
        "action": "distill", "intent": "stock", "trace_id": "last", "profile": "q",
        "verify": {"text_contains": ["库存"]},
    }))
    assert bad["ok"] is False and bad["code"] == "ROUTE_DISTILL_FAILED" and bad["learned"] is False
    none = asyncio.run(daemon.handle_route({"action": "distill", "intent": "x", "trace_id": "tr_nope"}))
    assert none["code"] == "ROUTE_TRACE_NOT_FOUND"


def test_cli_route_distill_traces_forward_to_daemon(monkeypatch, capsys):
    sent = []

    def fake_route(payload, timeout=None):
        sent.append(payload)
        return {"ok": True, "echo": payload.get("action")}

    monkeypatch.setattr(client, "api_route", fake_route)
    cli.main(["route", "traces", "--profile", "p", "--limit", "5"])
    out = json.loads(capsys.readouterr().out)
    assert out["ok"] and sent[-1] == {"action": "traces", "profile": "p", "limit": 5}
    cli.main(["route", "distill", "--intent", "pricecrawl", "--profile", "p", "--trace-id", "last",
              "--verify", '{"text_contains":["价格"]}', "--var", "sku=A1", "--max-seconds", "30",
              "--no-learn"])
    out = json.loads(capsys.readouterr().out)
    assert out["ok"]
    p = sent[-1]
    assert p["action"] == "distill" and p["intent"] == "pricecrawl" and p["verify"] == {"text_contains": ["价格"]}
    assert p["vars"] == {"sku": "A1"} and p["no_learn"] is True and p["max_seconds"] == 30.0


def test_mcp_route_and_pipeline_tools(monkeypatch):
    tools = {t["name"]: t for t in mcp_server.TOOLS}
    assert "browser_route" in tools and "browser_pipeline" in tools
    enum = tools["browser_route"]["inputSchema"]["properties"]["action"]["enum"]
    assert {"run", "distill", "traces", "explain"} <= set(enum)
    assert len(mcp_server.TOOLS) == 64
    got = {}

    def fake_route(payload, timeout=None):
        got["route"] = payload
        return {"ok": True}

    def fake_pipeline(spec, workers=None, dry_run=False, timeout=None):
        got["pipeline"] = {"spec": spec, "workers": workers, "dry_run": dry_run, "timeout": timeout}
        return {"ok": True}

    monkeypatch.setattr(client, "api_route", fake_route)
    monkeypatch.setattr(client, "api_pipeline", fake_pipeline)
    assert mcp_server.call_tool("browser_route", {"action": "distill", "intent": "price", "no_learn": False,
                                                  "profile": "p", "verify": {"text_contains": ["价"]}})["ok"]
    assert got["route"]["action"] == "distill" and got["route"]["profile"] == "p"
    assert got["route"]["no_learn"] is False
    spec = {"mode": "route", "intent": "price", "jobs": ["https://a.example/"]}
    assert mcp_server.call_tool("browser_pipeline", {"spec": spec, "workers": 2, "dry_run": True})["ok"]
    assert got["pipeline"]["spec"] == spec and got["pipeline"]["workers"] == 2 and got["pipeline"]["dry_run"] is True


def _route_pipe(**kw):
    spec = {
        "version": 1,
        "mode": "route",
        "name": "price routes",
        "intent": "pricecrawl",
        "workers": 2,
        "jobs": [
            {"id": "a", "url": "https://a.example/p/1"},
            {"id": "b", "url": "https://b.example/p/2"},
        ],
        "steps": _steps(),
        "verify": {"require_ok": True, "text_contains": ["价格"]},
        "max_seconds": 20,
        "job_timeout_seconds": 5,
        "max_steps": 5,
        "headless": True,
    }
    spec.update(kw)
    return spec


def test_pipeline_route_validate_dry_run_and_idempotent():
    v = pipeline.validate_spec(_route_pipe())
    assert v["ok"], v["errors"]
    norm = v["spec"]
    assert norm["mode"] == "route" and norm["intent"] == "pricecrawl"
    assert norm["workers"] == 2 and len(norm["jobs"]) == 2
    again = pipeline.validate_spec(norm)
    assert again["ok"], again["errors"]
    plan = v["plan"]
    assert plan["mode"] == "route" and plan["explore"] is True and plan["jobs"] == 2
    ptxt = json.dumps(plan, ensure_ascii=False)
    assert "a.example" not in ptxt and "价格" not in ptxt
    # replay（省略 steps）合法；verify/path_prefix/no_learn 仅探索可用
    rep = {k: val for k, val in _route_pipe().items() if k not in ("steps", "verify")}
    rv = pipeline.validate_spec(rep)
    assert rv["ok"] and rv["plan"]["explore"] is False
    assert pipeline.validate_spec({**rep, "verify": {"require_ok": True}})["ok"] is False
    assert pipeline.validate_spec({**rep, "no_learn": True})["ok"] is False
    # 多 job 不能固定 route_id；open/close 禁止；未知字段报错
    assert pipeline.validate_spec(_route_pipe(route_id="r1"))["ok"] is False
    assert pipeline.validate_spec(_route_pipe(steps=[{"action": "open"}]))["ok"] is False
    assert pipeline.validate_spec({**_route_pipe(), "bogus": 1})["ok"] is False
    assert pipeline.validate_spec(_route_pipe(intent=""))["ok"] is False
    single = _route_pipe(jobs=[{"id": "a", "url": "https://a.example/p/1"}], route_id="pricecrawl@a.example")
    assert pipeline.validate_spec(single)["ok"]


def test_daemon_pipeline_route_explore_then_replay_parallel(tmp_path, monkeypatch):
    store = tmp_path / "routes.json"
    monkeypatch.setenv("BK_ROUTES_PATH", str(store))
    opened, closed = [], []

    async def fake_open(payload):
        opened.append(payload["profile"])
        return {"ok": True, "profile": payload["profile"]}

    async def fake_close(payload):
        closed.append(payload["profile"])
        return {"ok": True}

    async def fake_batch(payload):
        spec = payload["spec"]
        u = spec["vars"]["u"]
        await asyncio.sleep(0.02)
        return {"ok": True, "code": "OK", "duration_ms": 50, "executed": 2, "total": 2,
                "steps": [{"action": "goto", "ok": True, "url": u, "title": "Shop"},
                          {"action": "text", "ok": True, "url": u, "title": "Shop", "text": "价格 9 元"}]}

    monkeypatch.setattr(daemon, "handle_open", fake_open)
    monkeypatch.setattr(daemon, "handle_close", fake_close)
    monkeypatch.setattr(daemon, "handle_batch", fake_batch)
    monkeypatch.setattr(daemon.journal, "record_event", lambda *a, **k: None)
    monkeypatch.setattr(daemon.telemetry, "observe_action", lambda *a, **k: None)

    res = asyncio.run(daemon.handle_pipeline({"spec": _route_pipe(), "workers": 2}))
    assert res["ok"] and res["mode"] == "route" and res["explore"] is True
    assert res["succeeded"] == 2 and res["roundtrips"] == 1 and res["workers_opened"] == 2
    assert [r["id"] for r in res["results"]] == ["a", "b"]
    for r in res["results"]:
        assert r["ok"] and r["learned"] and r["route"]["source"] == "learned"
        assert r["verification"]["ok"] and r["reward"] > 0 and "steps" in r
    assert len(opened) == 2 and sorted(opened) == sorted(closed)
    doc = route.load_store(str(store))
    assert set(doc["routes"]) == {"pricecrawl@a.example", "pricecrawl@b.example"}
    assert all(r["stats"]["trials"] == 1 for r in doc["routes"].values())

    # 省略 steps：并行复用已学路线（UBC 匹配 host），每条路线再记 1 次成功
    rep = {k: v for k, v in _route_pipe(jobs=[
        {"id": "a2", "url": "https://a.example/p/3"},
        {"id": "b2", "url": "https://b.example/p/4"},
    ]).items() if k not in ("steps", "verify")}
    res2 = asyncio.run(daemon.handle_pipeline({"spec": rep, "workers": 2}))
    assert res2["ok"] and res2["explore"] is False and res2["succeeded"] == 2
    for r in res2["results"]:
        assert r["stats_updated"] is True and r["route"]["stats"]["trials"] == 2
    doc2 = route.load_store(str(store))
    assert all(r["stats"]["trials"] == 2 for r in doc2["routes"].values())

    # 无匹配路线：job 明确失败，不创建路线
    missing = {**rep, "jobs": [{"id": "c", "url": "https://c.example/"}]}
    res3 = asyncio.run(daemon.handle_pipeline({"spec": missing, "workers": 1}))
    assert res3["ok"] is False and res3["failed"] == 1
    assert res3["results"][0]["code"] == "ROUTE_NOT_FOUND"
    assert "c.example" not in {k.split("@")[-1] for k in route.load_store(str(store))["routes"]}
