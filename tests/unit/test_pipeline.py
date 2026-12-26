import asyncio
import json

import pytest

from browserkit import cli, client, daemon, pipeline


def _pipeline_spec(**kw):
    spec = {
        "version": 1,
        "name": "demo",
        "workers": 2,
        "jobs": [
            {"id": "a", "url": "https://a.example/", "vars": {"k": 1}},
            {"id": "b", "url": "https://b.example/"},
            {"id": "c", "url": "https://c.example/"},
        ],
        "steps": [
            {"action": "goto", "url": "${u}", "as": "nav"},
            {"action": "text", "when": "${nav.ok}"},
        ],
        "max_seconds": 20,
        "job_timeout_seconds": 5,
        "max_steps": 5,
    }
    spec.update(kw)
    return spec


def _run_pipeline(doc, spec, workers=2, delay=0.0, fail_ids=(), clock=None):
    opened, closed, ran = [], [], []

    async def open_worker(i):
        opened.append(i)
        if i in fail_ids:
            return {"ok": False, "code": "WORKER_BOOM", "error": "no browser"}
        return {"ok": True, "profile": f"geo_test_{i}"}

    async def run_job(i, profile, job):
        ran.append((i, profile, job["id"]))
        if delay:
            await asyncio.sleep(delay)
        if job["id"] == "boom":
            return {"ok": False, "code": "PAGE_LOAD_ERROR", "steps": [
                {"action": "goto", "ok": False, "url": job.get("url")}]}
        return {"ok": True, "executed": 2, "succeeded": 2, "failed": 0,
                "steps": [{"action": "goto", "ok": True, "url": job.get("url")},
                          {"action": "text", "ok": True, "text": f"text-{job['id']}"}]}

    async def close_worker(i, profile):
        closed.append((i, profile))

    res = asyncio.run(pipeline.run(doc, open_worker=open_worker, run_job=run_job,
                                   close_worker=close_worker, clock=clock))
    return res, opened, closed, ran


def test_validate_spec_job_vars_and_boundaries():
    spec = _pipeline_spec()
    v = pipeline.validate_spec(spec)
    assert v["ok"] and v["spec"]["workers"] == 2 and len(v["spec"]["jobs"]) == 3
    # 归一化结果再次校验必须幂等（CLI 先校验，daemon 收到 norm 后再校验一次）
    v_again = pipeline.validate_spec(v["spec"])
    assert v_again["ok"], v_again["errors"]
    j0 = pipeline.job_vars(v["spec"]["jobs"][0])
    assert j0["u"] == "https://a.example/" and j0["id"] == "a" and j0["k"] == 1 and j0["index"] == 0
    # 用户 vars 不能覆盖保留变量
    bad = _pipeline_spec(jobs=[{"id": "a", "url": "https://a.example/", "vars": {"url": "https://evil.example"}}])
    ev = pipeline.validate_spec(bad)
    assert not ev["ok"] and any("保留变量" in e for e in ev["errors"])
    # 禁止 open/close（生命周期由 pipeline 管理）
    bad2 = _pipeline_spec(steps=[{"action": "open", "url": "https://a.example/"},
                                 {"action": "close"}])
    ev2 = pipeline.validate_spec(bad2)
    assert not ev2["ok"] and any("open" in e for e in ev2["errors"])
    # workers 上限、jobs 上限
    assert not pipeline.validate_spec(_pipeline_spec(workers=99))["ok"]
    assert not pipeline.validate_spec(_pipeline_spec(jobs=[]))["ok"]
    # dry-run 计划不泄露 URL / 参数值
    assert "a.example" not in json.dumps(v["plan"], ensure_ascii=False)


def test_pipeline_concurrent_workers_isolated_and_ordered():
    norm = pipeline.validate_spec(_pipeline_spec())["spec"]
    res, opened, closed, ran = _run_pipeline(norm, None, delay=0.02)
    assert res["ok"] and res["status"] == "completed" and res["code"] == "OK"
    assert res["workers_opened"] == 2 and len(opened) == 2 and len(closed) == 2
    # worker 各自只关自己的 profile
    assert sorted(c[1] for c in closed) == ["geo_test_0", "geo_test_1"]
    # 结果按 jobs 输入顺序排列，而不是完成顺序
    assert [r["id"] for r in res["results"]] == ["a", "b", "c"]
    assert all(r["ok"] for r in res["results"])
    assert res["roundtrips"] == 1 and res["metrics"]["roundtrips"] == 1
    assert res["processed"] == 3 and res["succeeded"] == 3 and res["failed"] == 0
    assert res["steps_executed"] == 6 and res["observations"] == 3
    assert res["metrics"]["avg_concurrency"] > 1.0
    assert all(r["closed"] for r in res["workers_detail"])
    # 每个 profile 只做自己 worker 的 job
    by_profile = {}
    for i, prof, jid in ran:
        by_profile.setdefault(prof, []).append(jid)
    assert set(by_profile["geo_test_0"]).isdisjoint(set(by_profile["geo_test_1"]))
    # 源 job 未被修改（隔离副本）
    assert norm["jobs"][0]["url"] == "https://a.example/"


def test_pipeline_on_error_stop_marks_not_run():
    spec = _pipeline_spec(workers=1, jobs=[
        {"id": "boom", "url": "https://a.example/"},
        {"id": "later", "url": "https://b.example/"},
    ], on_error="stop")
    norm = pipeline.validate_spec(spec)["spec"]
    res, opened, closed, ran = _run_pipeline(norm, None)
    assert res["ok"] is False and res["code"] == "PIPELINE_STOPPED_ON_ERROR" and res["status"] == "stopped"
    assert res["processed"] == 1 and res["unprocessed"] == 1
    assert [r["id"] for r in res["results"]] == ["boom", "later"]
    assert res["results"][1]["code"] == "PIPELINE_STOPPED_ON_ERROR" and res["results"][1]["ran"] is False
    assert [j for _, _, j in ran] == ["boom"]
    assert len(closed) == 1


def test_pipeline_wrong_open_failed_all_workers():
    norm = pipeline.validate_spec(_pipeline_spec(workers=2))["spec"]
    res, opened, closed, ran = _run_pipeline(norm, None, fail_ids=(0, 1))
    assert res["ok"] is False and res["code"] == "PIPELINE_WORKER_OPEN_FAILED"
    assert res["workers_opened"] == 0 and res["processed"] == 0
    assert all(r["code"] == "PIPELINE_WORKER_OPEN_FAILED" for r in res["results"])
    assert ran == [] and closed == []


def test_pipeline_job_timeout_is_per_job_and_does_not_crash():
    spec = _pipeline_spec(workers=1, jobs=[{"id": "slow", "url": "https://a.example/"}],
                          job_timeout_seconds=0.02, max_seconds=1)
    norm = pipeline.validate_spec(spec)["spec"]
    res, opened, closed, ran = _run_pipeline(norm, None, delay=0.2)
    assert res["processed"] == 1 and res["succeeded"] == 0 and res["failed"] == 1
    assert res["results"][0]["code"] == "JOB_TIMEOUT" and res["results"][0]["ok"] is False
    assert len(closed) == 1


def test_validate_http_timeout_bounds():
    assert pipeline.http_timeout({"max_seconds": 20}) >= 300
    assert pipeline.http_timeout(max_seconds=3600) <= 3720
    assert pipeline.http_timeout(None) >= 300


def test_cli_crawl_workers_dry_run_and_pipeline_validate(monkeypatch, capsys, tmp_path):
    cli.main(["crawl", "https://a.example/", "https://b.example/", "https://c.example/",
              "--workers", "3", "--dry-run"])
    plan = json.loads(capsys.readouterr().out)
    assert plan["ok"] and plan["mode"] == "crawl" and plan["workers"] == 3
    assert plan["jobs"] == 3
    # 单 worker 仍然走旧的 batch 计划
    cli.main(["crawl", "https://a.example/", "--dry-run"])
    plan1 = json.loads(capsys.readouterr().out)
    assert plan1["ok"] and plan1["mode"] == "crawl" and "workers" not in plan1

    # crawl 多 worker 转发 /pipeline 并摊平 steps
    called = []

    def fake_pipeline(spec, timeout=None):
        called.append(spec)
        return {
            "ok": True, "code": "OK", "status": "completed", "roundtrips": 1,
            "metrics": {"roundtrips": 1, "wall_ms": 50, "avg_concurrency": 2.0},
            "workers": 2, "workers_opened": 2,
            "results": [
                {"id": "site-1", "ok": True, "steps": [
                    {"action": "goto", "ok": True, "url": "https://a.example/", "title": "A"},
                    {"action": "text", "ok": True, "text": "hello", "total_chars": 5}]},
                {"id": "site-2", "ok": False, "code": "PAGE_LOAD_ERROR",
                 "steps": [
                     {"action": "goto", "ok": False, "url": "https://b.example/",
                      "title": "Problem loading page", "code": "PAGE_LOAD_ERROR"},
                     {"action": "text", "ok": True, "skipped": True}]},
            ],
        }

    monkeypatch.setattr(client, "api_pipeline", fake_pipeline)
    cli.main(["crawl", "https://a.example/", "https://b.example/", "--workers", "2"])
    res = json.loads(capsys.readouterr().out)
    assert res["ok"] is True and res["count"] == 2 and res["succeeded"] == 1 and res["failed"] == 1
    assert res["sites"][0]["text"] == "hello" and res["sites"][1]["code"] == "PAGE_LOAD_ERROR"
    assert called[0]["workers"] == 2 and len(called[0]["jobs"]) == 2
    assert "roundtrips" in res and res["workers"] == 2

    spec_path = tmp_path / "p.json"
    spec_path.write_text(json.dumps(_pipeline_spec()), encoding="utf-8")
    cli.main(["pipeline", "validate", str(spec_path)])
    vp = json.loads(capsys.readouterr().out)
    assert vp["ok"] and vp["mode"] == "pipeline" and vp["jobs"] == 3 and "a.example" not in json.dumps(vp)


def test_client_api_batch_preserves_spec_mode(monkeypatch):
    captured = []

    def fake_http(method, path, payload, **kwargs):
        captured.append({"method": method, "path": path, "payload": payload, "kwargs": kwargs})
        return {"ok": True}

    monkeypatch.setattr(client, "ensure_daemon", lambda: None)
    monkeypatch.setattr(client, "_http", fake_http)
    client.api_batch({"mode": "script", "steps": [{"action": "note", "text": "x"}]})
    assert captured[-1]["payload"]["mode"] == "script"
    client.api_batch({"steps": [{"action": "note", "text": "x"}]})
    assert captured[-1]["payload"]["mode"] == "batch"
    client.api_batch({"mode": "script", "steps": [{"action": "note", "text": "x"}]}, mode="batch")
    assert captured[-1]["payload"]["mode"] == "batch"


def test_daemon_handle_pipeline_dry_run_no_worker_and_invalid():
    p = asyncio.run(daemon.handle_pipeline({"spec": _pipeline_spec(), "dry_run": True}))
    assert p["ok"] and p["dry_run"] and p["mode"] == "pipeline" and p["workers"] == 2
    bad = asyncio.run(daemon.handle_pipeline({"spec": {"jobs": [], "steps": []}}))
    assert bad["ok"] is False and bad["code"] == "PIPELINE_INVALID"