import asyncio
import pytest

from browserkit import daemon


class FakeSession:
    def __init__(self, last_used=0.0, lock=None):
        self.last_used = last_used
        self.lock = lock if lock is not None else asyncio.Lock()
        self.closed = False
        self.close_calls = 0

    async def close(self):
        self.closed = True
        self.close_calls += 1
        return []


def _patch_basic_logs(monkeypatch):
    monkeypatch.setattr(daemon.journal, "record_session_end", lambda *a, **k: None)
    monkeypatch.setattr(daemon.journal, "record_action", lambda *a, **k: None)
    monkeypatch.setattr(daemon.journal, "record_event", lambda *a, **k: None)
    monkeypatch.setattr(daemon.telemetry, "observe_action", lambda *a, **k: None)


def test_memory_info_shape():
    info = daemon._memory_info()
    assert set(("total_mb", "available_mb", "used_pct", "source")) <= set(info)
    assert info["source"] in ("windows", "linux", "unavailable")
    if info["used_pct"] is not None:
        assert 0 <= info["used_pct"] <= 100
        assert info["total_mb"] > 0


def test_health_includes_memory_and_limits(monkeypatch):
    _patch_basic_logs(monkeypatch)
    monkeypatch.setattr(daemon, "SESSIONS", {})
    monkeypatch.setattr(daemon, "_memory_info", lambda: {
        "total_mb": 16384.0, "available_mb": 4000.0, "used_pct": 75.6, "source": "test"})
    r = daemon._health_resources()
    assert r["max_sessions"] == daemon.MAX_SESSIONS
    assert r["memory"]["used_pct"] == 75.6
    assert r["memory"]["level"] in ("warn", "reject", "evict", "normal")
    assert r["limits"]["mem_reject_pct"] == daemon.MEM_REJECT_PCT
    assert r["limits"]["worker_chromium_mb"] == daemon.WORKER_CHROMIUM_MB
    assert r["limits"]["worker_camoufox_mb"] == daemon.WORKER_CAMOUFOX_MB
    assert r["limits"]["close_grace_seconds"] == daemon.CLOSE_GRACE_SECONDS


def test_admission_session_limit(monkeypatch):
    _patch_basic_logs(monkeypatch)
    monkeypatch.setattr(daemon, "MAX_SESSIONS", 2)
    monkeypatch.setattr(daemon, "SESSIONS", {"a": object(), "b": object()})
    err, warnings = asyncio.run(daemon._admission_check("new"))
    assert err and err["code"] == "SESSION_LIMIT"
    assert err["sessions"] == 2 and err["max_sessions"] == 2
    assert warnings == []


def test_admission_memory_reject_without_evict(monkeypatch):
    _patch_basic_logs(monkeypatch)
    monkeypatch.setattr(daemon, "MAX_SESSIONS", 16)
    monkeypatch.setattr(daemon, "SESSIONS", {})
    monkeypatch.setattr(daemon, "MEM_WARN_PCT", 70)
    monkeypatch.setattr(daemon, "MEM_REJECT_PCT", 85)
    monkeypatch.setattr(daemon, "MEM_EVICT_PCT", 90)
    monkeypatch.setattr(daemon, "_memory_info", lambda: {
        "total_mb": 16384.0, "available_mb": 2000.0, "used_pct": 86.0, "source": "test"})

    async def must_not_evict(*a, **k):
        raise AssertionError("used 86% 未到 evict 阈值 90%，不应触发淘汰")

    monkeypatch.setattr(daemon, "_evict_lru_sessions", must_not_evict)
    err, _ = asyncio.run(daemon._admission_check("new"))
    assert err and err["code"] == "MEMORY_PRESSURE"
    assert err["retryable"] is True
    assert err["memory"]["reject_pct"] == 85


def test_admission_memory_evicts_lru_then_allows(monkeypatch):
    _patch_basic_logs(monkeypatch)
    monkeypatch.setattr(daemon, "MAX_SESSIONS", 16)
    monkeypatch.setattr(daemon, "MEM_WARN_PCT", 70)
    monkeypatch.setattr(daemon, "MEM_REJECT_PCT", 85)
    monkeypatch.setattr(daemon, "MEM_EVICT_PCT", 90)
    monkeypatch.setattr(daemon, "EVICT_MAX_PER_OPEN", 2)

    async def run():
        old = FakeSession(last_used=1)
        busy = FakeSession(last_used=2)
        new = FakeSession(last_used=3)
        await busy.lock.acquire()
        monkeypatch.setattr(daemon, "SESSIONS", {"old": old, "busy": busy, "new": new})

        async def fake_close_safe(s, timeout=None):
            s.closed = True
            return []

        monkeypatch.setattr(daemon, "_close_session_safe", fake_close_safe)
        monkeypatch.setattr(daemon.ephemeral, "is_ephemeral", lambda name: False)
        seq = iter([
            {"total_mb": 16384.0, "available_mb": 1400.0, "used_pct": 92.0, "source": "test"},
            {"total_mb": 16384.0, "available_mb": 6200.0, "used_pct": 62.0, "source": "test"},
        ])
        monkeypatch.setattr(daemon, "_memory_info", lambda: next(seq))
        err, warnings = await daemon._admission_check("target")
        assert err is None
        assert any("memory_pressure_evicted=old,new" in w for w in warnings)
        assert old.closed and new.closed and not busy.closed
        assert list(daemon.SESSIONS.keys()) == ["busy"]
        busy.lock.release()

    asyncio.run(run())


def test_admission_evict_still_high_rejected(monkeypatch):
    _patch_basic_logs(monkeypatch)
    monkeypatch.setattr(daemon, "MAX_SESSIONS", 16)
    monkeypatch.setattr(daemon, "MEM_WARN_PCT", 70)
    monkeypatch.setattr(daemon, "MEM_REJECT_PCT", 85)
    monkeypatch.setattr(daemon, "MEM_EVICT_PCT", 90)

    async def fake_evict(max_count=3, exclude=()):
        return ["old"]

    monkeypatch.setattr(daemon, "_evict_lru_sessions", fake_evict)
    seq = iter([
        {"total_mb": 16384.0, "available_mb": 1200.0, "used_pct": 92.0, "source": "test"},
        {"total_mb": 16384.0, "available_mb": 1800.0, "used_pct": 88.0, "source": "test"},
    ])
    monkeypatch.setattr(daemon, "_memory_info", lambda: next(seq))
    err, warnings = asyncio.run(daemon._admission_check("new"))
    assert err and err["code"] == "MEMORY_PRESSURE"
    assert err["evicted"] == ["old"]
    assert any("old" in w for w in warnings)


def test_admission_warn_only(monkeypatch):
    _patch_basic_logs(monkeypatch)
    monkeypatch.setattr(daemon, "MAX_SESSIONS", 16)
    monkeypatch.setattr(daemon, "SESSIONS", {})
    monkeypatch.setattr(daemon, "MEM_WARN_PCT", 70)
    monkeypatch.setattr(daemon, "MEM_REJECT_PCT", 85)
    monkeypatch.setattr(daemon, "MEM_EVICT_PCT", 90)
    monkeypatch.setattr(daemon, "_memory_info", lambda: {
        "total_mb": 16384.0, "available_mb": 4300.0, "used_pct": 74.0, "source": "test"})
    err, warnings = asyncio.run(daemon._admission_check("new"))
    assert err is None and len(warnings) == 1 and "74.0" in warnings[0]


def test_open_admission_rejects_before_launch(monkeypatch):
    _patch_basic_logs(monkeypatch)
    monkeypatch.setattr(daemon, "MAX_SESSIONS", 1)
    monkeypatch.setattr(daemon, "_alive", lambda s: True)
    monkeypatch.setattr(daemon, "_ensure_open_profile", lambda *a, **k: False)
    monkeypatch.setattr(daemon.ephemeral, "is_ephemeral", lambda name: False)
    monkeypatch.setattr(daemon, "OPEN_IN_PROGRESS", 0)
    monkeypatch.setattr(daemon, "PIPELINE_RUNS_ACTIVE", 0)

    async def no_open(*a, **k):
        raise AssertionError("admission 拒绝时不应调用 open_session")

    monkeypatch.setattr(daemon, "open_session", no_open)

    async def run():
        existing = FakeSession()
        existing.ensure_live_page = lambda: (_ for _ in ()).throw(RuntimeError("REUSE_BRANCH"))
        monkeypatch.setattr(daemon, "SESSIONS", {"existing": existing})
        monkeypatch.setattr(daemon, "CTRL_LOCK", asyncio.Lock())
        res = await daemon._handle_open_inner({"profile": "newp"})
        assert res["ok"] is False and res["code"] == "SESSION_LIMIT"
        # 复用已存在会话不应被 MAX_SESSIONS 拒绝（走 already_open 分支，不调用 open_session）
        with pytest.raises(RuntimeError, match="REUSE_BRANCH"):
            await daemon._handle_open_inner({"profile": "existing"})

    asyncio.run(run())


def test_open_memory_reject_before_launch(monkeypatch):
    _patch_basic_logs(monkeypatch)
    monkeypatch.setattr(daemon, "MAX_SESSIONS", 0)
    monkeypatch.setattr(daemon, "MEM_WARN_PCT", 70)
    monkeypatch.setattr(daemon, "MEM_REJECT_PCT", 85)
    monkeypatch.setattr(daemon, "MEM_EVICT_PCT", 90)
    monkeypatch.setattr(daemon, "_memory_info", lambda: {
        "total_mb": 16384.0, "available_mb": 1500.0, "used_pct": 91.0, "source": "test"})
    monkeypatch.setattr(daemon, "_ensure_open_profile", lambda *a, **k: False)
    monkeypatch.setattr(daemon.ephemeral, "is_ephemeral", lambda name: False)
    monkeypatch.setattr(daemon, "OPEN_IN_PROGRESS", 0)
    monkeypatch.setattr(daemon, "PIPELINE_RUNS_ACTIVE", 0)

    async def no_open(*a, **k):
        raise AssertionError("内存高压拒绝时不应调用 open_session")

    async def fake_evict(*a, **k):
        return []

    monkeypatch.setattr(daemon, "_evict_lru_sessions", fake_evict)
    monkeypatch.setattr(daemon, "open_session", no_open)

    async def run():
        monkeypatch.setattr(daemon, "SESSIONS", {})
        monkeypatch.setattr(daemon, "CTRL_LOCK", asyncio.Lock())
        res = await daemon._handle_open_inner({"profile": "newp2"})
        assert res["ok"] is False and res["code"] == "MEMORY_PRESSURE"

    asyncio.run(run())


def test_worker_budget_trims_by_memory_cpu_and_jobs(monkeypatch):
    monkeypatch.setattr(daemon, "MEM_RESERVE_MB", 1024)
    monkeypatch.setattr(daemon, "WORKER_CAMOUFOX_MB", 550)
    monkeypatch.setattr(daemon, "WORKER_CHROMIUM_MB", 350)
    monkeypatch.setattr(daemon.os, "cpu_count", lambda: 8)
    monkeypatch.setattr(daemon, "_memory_info", lambda: {
        "total_mb": 16384.0, "available_mb": 2600.0, "used_pct": 84.0, "source": "test"})
    norm = {"workers": 4, "workers_requested": 4, "engine": "camoufox",
            "jobs": [{"id": "a"}, {"id": "b"}, {"id": "c"}, {"id": "d"}]}
    eff, budget = daemon._worker_budget(norm)
    assert eff == 2  # (2600 - 1024) // 550 = 2
    assert budget["memory_slots"] == 2 and budget["trimmed"] is True
    assert budget["per_worker_mb"] == 550 and budget["reserve_mb"] == 1024

    # chromium 单 worker 估算更小，但受 CPU / MAX_WORKERS / 任务数硬上限
    monkeypatch.setattr(daemon, "_memory_info", lambda: {
        "total_mb": 16384.0, "available_mb": 6000.0, "used_pct": 40.0, "source": "test"})
    norm2 = {"workers": 6, "workers_requested": 8, "engine": "chromium",
             "jobs": [{"id": f"j{i}"} for i in range(8)]}
    eff2, budget2 = daemon._worker_budget(norm2)
    assert eff2 == 6 and budget2["trimmed"] is False
    assert budget2["memory_slots"] >= 8 and budget2["cpu_slots"] == 8

    # 可用内存不足 1 个 worker 时保底 1 个，由 open 准入报 MEMORY_PRESSURE
    monkeypatch.setattr(daemon, "_memory_info", lambda: {
        "total_mb": 16384.0, "available_mb": 1200.0, "used_pct": 92.0, "source": "test"})
    norm3 = {"workers": 4, "workers_requested": 4, "engine": "camoufox",
             "jobs": [{"id": "a"}]}
    eff3, budget3 = daemon._worker_budget(norm3)
    assert eff3 == 1 and budget3["memory_slots"] == 1 and budget3["trimmed"] is True


def test_pipeline_handler_applies_worker_trim(monkeypatch):
    _patch_basic_logs(monkeypatch)
    monkeypatch.setattr(daemon, "SESSIONS", {})
    monkeypatch.setattr(daemon, "MEM_RESERVE_MB", 1024)
    monkeypatch.setattr(daemon, "WORKER_CAMOUFOX_MB", 550)
    monkeypatch.setattr(daemon.os, "cpu_count", lambda: 8)
    monkeypatch.setattr(daemon, "_memory_info", lambda: {
        "total_mb": 16384.0, "available_mb": 2600.0, "used_pct": 84.0, "source": "test"})
    captured = {}

    async def fake_run(norm, open_worker, run_job, close_worker):
        captured["workers"] = norm["workers"]
        captured["workers_requested"] = norm.get("workers_requested")
        return {"ok": True, "status": "ok", "workers": norm["workers"],
                "workers_requested": norm.get("workers_requested"), "jobs": 3,
                "processed": 3, "succeeded": 3, "failed": 0, "unprocessed": 0,
                "steps_executed": 6, "results": []}

    monkeypatch.setattr(daemon.pipeline, "run", fake_run)
    spec = {"version": 1, "workers": 4,
            "jobs": [{"id": "a", "url": "https://a.example/"},
                     {"id": "b", "url": "https://b.example/"},
                     {"id": "c", "url": "https://c.example/"}],
            "steps": [{"action": "goto", "url": "${u}"}, {"action": "text"}],
            "max_seconds": 10, "job_timeout_seconds": 5, "max_steps": 3}
    res = asyncio.run(daemon.handle_pipeline({"spec": spec}))
    assert res["ok"] is True
    assert captured["workers"] == 2 and captured["workers_requested"] == 4
    assert res["workers"] == 2
    assert res["workers_trimmed"] is True
    assert res["workers_budget"]["effective"] == 2
    assert res["workers_requested"] == 4

    dry = asyncio.run(daemon.handle_pipeline({"spec": spec, "dry_run": True}))
    assert dry["ok"] and dry["dry_run"] is True
    assert dry["workers_budget"]["effective"] == 2


def test_profile_busy_fast_fail_for_action_and_v1(monkeypatch):
    _patch_basic_logs(monkeypatch)

    async def run():
        s = FakeSession()
        await s.lock.acquire()
        monkeypatch.setattr(daemon, "SESSIONS", {"p": s})
        try:
            res = await daemon.handle_action({"profile": "p", "action": "info"})
            assert res["ok"] is False and res["code"] == "PROFILE_BUSY"
            assert res["retryable"] is True
            v1 = await daemon.handle_v1("observe", {"profile": "p"})
            assert v1["ok"] is False and v1["code"] == "PROFILE_BUSY"
            assert v1["status"] == "busy"
        finally:
            s.lock.release()

    asyncio.run(run())


def test_close_session_safe_waits_grace_before_kill(monkeypatch):
    _patch_basic_logs(monkeypatch)
    monkeypatch.setattr(daemon, "CLOSE_GRACE_SECONDS", 0.5)
    seq = iter([True, True, False])
    sleeps = []
    real_sleep = daemon.asyncio.sleep

    async def fake_sleep(delay):
        sleeps.append(delay)
        await real_sleep(0)

    monkeypatch.setattr(daemon.asyncio, "sleep", fake_sleep)
    monkeypatch.setattr(daemon.proctree, "pid_alive", lambda pid: next(seq, False))
    killed = {}

    def fake_kill(pids):
        killed["pids"] = list(pids)
        return {"requested": list(pids), "killed": [], "failed": []}

    monkeypatch.setattr(daemon.proctree, "kill_pids", fake_kill)

    class GraceSession:
        _child_pids = [333]

        async def close(self):
            return []

    warnings = asyncio.run(daemon._close_session_safe(GraceSession(), timeout=1.0))
    assert len(sleeps) == 2 and all(x == 0.05 for x in sleeps)
    assert killed["pids"] == [333]
    assert not any("timeout" in w for w in warnings)
