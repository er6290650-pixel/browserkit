import asyncio
import json
import os
import time
from collections import deque

import pytest

from browserkit import daemon, paths, pipeline, proctree, result_store, route, session


def _norm():
    return {
        "mode": "script",
        "vars": {"u": "https://shop.example/p/1"},
        "steps": [
            {"action": "goto", "url": "${u}"},
            {"action": "text"},
        ],
    }


def _res(**kw):
    out = {
        "ok": True, "code": "OK", "executed": 2, "duration_ms": 10,
        "steps": [
            {"action": "goto", "ok": True, "url": "https://shop.example/p/1"},
            {"action": "text", "ok": True, "text": "价格 9 元"},
        ],
        "text": "价格 9 元", "url": "https://shop.example/p/1", "title": "shop",
    }
    out.update(kw)
    return out


def test_route_trace_ttl_byte_and_total_caps(monkeypatch):
    ring = deque(maxlen=route.TRACE_BUFFER_MAX)
    # 单条超限直接拒收
    monkeypatch.setattr(route, "TRACE_MAX_BYTES", 300)
    huge = _norm()
    huge["steps"].append({"action": "note", "text": "X" * 2000})
    assert route.record_trace(ring, profile="p", norm=huge, res=_res()) is None
    assert len(ring) == 0

    monkeypatch.setattr(route, "TRACE_MAX_BYTES", 256 * 1024)
    tid1 = route.record_trace(ring, profile="p", norm=_norm(), res=_res())
    assert tid1 and len(ring) == 1
    size = route.trace_stats(ring)["bytes"]
    assert size > 0

    # TTL 过期清理
    ring[0]["_ts"] = time.time() - route.TRACE_TTL_SECONDS - 5
    st = route.trace_stats(ring)
    assert st["count"] == 0 and st["expired"] == 1
    pr = route.prune_traces(ring)
    assert pr["dropped"] == 1 and len(ring) == 0

    # 总字节上限：只保留最新一条
    monkeypatch.setattr(route, "TRACE_TOTAL_BYTES", size + 16)
    old_id = route.record_trace(ring, profile="p", norm=_norm(), res=_res())
    new_id = route.record_trace(ring, profile="p", norm=_norm(), res=_res())
    assert old_id and new_id
    assert len(ring) == 1 and ring[0]["trace_id"] == new_id
    assert route.trace_stats(ring)["bytes"] <= route.TRACE_TOTAL_BYTES


def test_daemon_distill_consumes_trace_and_dry_run_keeps(monkeypatch, tmp_path):
    monkeypatch.setattr(daemon, "ROUTE_TRACES", deque(maxlen=route.TRACE_BUFFER_MAX))
    monkeypatch.setattr(daemon.journal, "record_event", lambda *a, **k: None)
    monkeypatch.setenv("BK_ROUTES_PATH", str(tmp_path / "routes.json"))

    async def fake_batch(payload):
        return _res(url=payload["spec"]["vars"]["u"], text="价格 9 元")

    monkeypatch.setattr(daemon, "handle_batch", fake_batch)
    route.record_trace(daemon.ROUTE_TRACES, profile="p", norm=_norm(), res=_res())
    dry = asyncio.run(daemon.handle_route({
        "action": "distill", "intent": "pricecrawl", "profile": "p", "dry_run": True,
        "verify": {"require_ok": True, "text_contains": ["价格"]},
    }))
    assert dry["ok"] and dry.get("dry_run")
    assert len(daemon.ROUTE_TRACES) == 1

    ok = asyncio.run(daemon.handle_route({
        "action": "distill", "intent": "pricecrawl", "profile": "p",
        "verify": {"require_ok": True, "text_contains": ["价格"]},
    }))
    assert ok["ok"] and ok["learned"]
    assert len(daemon.ROUTE_TRACES) == 0


def test_daemon_distill_failure_also_consumes_trace(monkeypatch, tmp_path):
    monkeypatch.setattr(daemon, "ROUTE_TRACES", deque(maxlen=route.TRACE_BUFFER_MAX))
    monkeypatch.setattr(daemon.journal, "record_event", lambda *a, **k: None)
    monkeypatch.setenv("BK_ROUTES_PATH", str(tmp_path / "routes_fail.json"))

    async def fake_batch(payload):
        return _res(url=payload["spec"]["vars"]["u"], text="没有价格词")

    monkeypatch.setattr(daemon, "handle_batch", fake_batch)
    route.record_trace(daemon.ROUTE_TRACES, profile="p", norm=_norm(), res=_res())
    bad = asyncio.run(daemon.handle_route({
        "action": "distill", "intent": "stock", "profile": "p",
        "verify": {"require_ok": True, "text_contains": ["库存"]},
    }))
    assert bad["code"] == "ROUTE_DISTILL_FAILED"
    assert len(daemon.ROUTE_TRACES) == 0


def test_pipeline_large_job_results_saved_with_result_id(monkeypatch, tmp_path):
    monkeypatch.setattr(paths, "RESULTS_DIR", tmp_path / "results")
    monkeypatch.setattr(pipeline, "JOB_RESULT_BYTES_LIMIT", 800)
    monkeypatch.setattr(pipeline, "TOTAL_RESULTS_BYTES_LIMIT", 3000)
    spec = {
        "version": 1, "workers": 2,
        "jobs": [{"id": "a", "url": "https://a.example/"}, {"id": "b", "url": "https://b.example/"}],
        "steps": [{"action": "goto", "url": "${u}"}, {"action": "text"}],
        "max_seconds": 10, "job_timeout_seconds": 5, "max_steps": 3,
    }
    norm = pipeline.validate_spec(spec)["spec"]

    async def open_worker(i):
        return {"ok": True, "profile": f"geo_t_{i}"}

    async def run_job(i, profile, job):
        return {"ok": True, "code": "OK", "executed": 2,
                "steps": [{"action": "text", "ok": True, "text": "Z" * 6000}]}

    async def close_worker(i, profile):
        return None

    res = asyncio.run(pipeline.run(norm, open_worker=open_worker, run_job=run_job, close_worker=close_worker))
    assert res["ok"] and res["results_compacted"] is True
    assert res["result_id"].startswith("res-")
    for entry in res["results"]:
        assert entry["result_truncated"] is True
        assert "steps" not in entry and entry["steps_omitted"] is True
        rid = entry["result_id"]
        got = result_store.get(rid, offset=0, max_chars=100000)
        assert got["ok"] and "Z" * 6000 in got["text"]
        assert got["meta"]["kind"] == "pipeline_job"
    full = result_store.get(res["result_id"], offset=0, max_chars=100000)
    assert full["ok"] and "Z" * 6000 in full["text"]


def test_pipeline_total_response_budget_stubs_extra_jobs(monkeypatch, tmp_path):
    monkeypatch.setattr(paths, "RESULTS_DIR", tmp_path / "results")
    monkeypatch.setattr(pipeline, "JOB_RESULT_BYTES_LIMIT", 600)
    monkeypatch.setattr(pipeline, "TOTAL_RESULTS_BYTES_LIMIT", 1024)
    jobs = [{"id": f"j{i}", "url": f"https://{i}.example/"} for i in range(6)]
    spec = {"version": 1, "workers": 2, "jobs": jobs,
            "steps": [{"action": "goto", "url": "${u}"}, {"action": "text"}],
            "max_seconds": 10, "job_timeout_seconds": 5, "max_steps": 3}
    norm = pipeline.validate_spec(spec)["spec"]

    async def open_worker(i):
        return {"ok": True, "profile": f"geo_t_{i}"}

    async def run_job(i, profile, job):
        return {"ok": True, "steps": [{"action": "text", "ok": True, "text": "Y" * 2000}]}

    async def close_worker(i, profile):
        return None

    res = asyncio.run(pipeline.run(norm, open_worker=open_worker, run_job=run_job, close_worker=close_worker))
    assert res["results_compacted"] is True
    assert any(r.get("results_omitted") for r in res["results"])
    assert all(r.get("result_id") for r in res["results"])
    assert len(json.dumps(res, ensure_ascii=False)) < 12000


def test_health_resources_contains_required_metrics(monkeypatch, tmp_path):
    monkeypatch.setattr(paths, "RESULTS_DIR", tmp_path / "results")
    monkeypatch.setattr(daemon, "SESSIONS", {"p1": object(), "geo_abc_0": object(), "geo_abc_1": object()})
    ring = deque(maxlen=route.TRACE_BUFFER_MAX)
    route.record_trace(ring, profile="p1", norm=_norm(), res=_res())
    monkeypatch.setattr(daemon, "ROUTE_TRACES", ring)
    r = daemon._health_resources()
    assert r["sessions"] == 3
    assert r["pipeline_worker_sessions"] == 2
    assert r["open_in_progress"] == 0 and r["pipeline_runs_active"] == 0
    assert isinstance(r["gc_objects"], int) and r["gc_objects"] > 0
    assert r["rss_mb"] is None or r["rss_mb"] > 0
    assert r["route_traces"]["count"] == 1 and r["route_traces"]["bytes"] > 0
    assert r["route_traces"]["ttl_seconds"] == route.TRACE_TTL_SECONDS
    assert r["results"]["count"] == 0 and r["results"]["bytes"] == 0


def test_close_session_safe_timeout_forces_process_cleanup(monkeypatch):
    called = {}

    def fake_kill(pids):
        called["pids"] = list(pids)
        return {"requested": list(pids), "killed": list(pids), "failed": []}

    monkeypatch.setattr(daemon.proctree, "kill_pids", fake_kill)

    class HangSession:
        _child_pids = [111, 222]

        async def close(self):
            await asyncio.sleep(10)

    warnings = asyncio.run(daemon._close_session_safe(HangSession(), timeout=0.05))
    assert called["pids"] == [111, 222]
    assert any("timeout" in w for w in warnings)
    assert any("forced process cleanup" in w for w in warnings)


def test_session_close_times_out_and_releases_refs():
    class HangHandle:
        async def close(self):
            await asyncio.sleep(10)

    s = object.__new__(session.Session)
    s.handle = HangHandle()
    s._pending_downloads = set()
    s._tasks = set()
    s.page = object()
    s._media_cache = {"x": 1}
    s._ref_map = {"a": 1}
    s._net_index = {"b": 2}
    s.dialogs = [1]
    s.downloads = [1]
    with pytest.raises(TimeoutError):
        asyncio.run(s.close(timeout=0.05))
    assert s.page is None and s._media_cache is None
    assert s._ref_map == {} and s._net_index == {} and s.dialogs == []


def test_proctree_helpers_are_safe():
    pids = proctree.descendant_pids()
    assert isinstance(pids, set)
    assert os.getpid() not in pids
    # 自身 PID 永远不进入强杀目标
    out = proctree.kill_pids([0, -1, os.getpid()])
    assert out["requested"] == [] and out["killed"] == []
