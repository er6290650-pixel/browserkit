"""v1.16 引擎健康度/指纹趋势 + 不可逆动作确认刹车 离线单测（不启动浏览器）。"""
import asyncio
import json
import sys
import types
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from browserkit import cli, daemon, engine_health, mcp_server, safety  # noqa: E402


def _inv(ch=False, cf=False, ch_reason="未检测到 Chrome/Edge", cf_reason="camoufox 未安装"):
    return {
        "ok": True, "browserkit": "test", "python": "3.12", "platform": "test",
        "packages": {"camoufox": "0.5.11" if cf else None, "patchright": "1.64.4" if ch else None},
        "browsers": {"chrome_major": 131 if ch else None, "edge_major": None},
        "engines": {
            "chromium": {"available": ch, "requires": [], "reason": None if ch else ch_reason},
            "camoufox": {"available": cf, "requires": [], "reason": None if cf else cf_reason},
        },
        "generated_at": "test",
    }


def _report(score, failed_keys=(), warned_keys=(), ok=None):
    checks = ([{"key": k, "level": "fail"} for k in failed_keys]
              + [{"key": k, "level": "warn"} for k in warned_keys])
    return {
        "ok": (score >= 80 and not failed_keys) if ok is None else ok,
        "score": score, "grade": "A" if score >= 90 else ("B" if score >= 80 else "D"),
        "engine": "chromium", "mode": "lite", "failed": len(failed_keys), "warned": len(warned_keys),
        "checks": checks, "signals": {"ua": "SECRET-UA", "page": {"url": "https://secret.example/x"}},
        "hint": "secret hint",
    }


@pytest.fixture
def health_env(tmp_path, monkeypatch):
    monkeypatch.setenv("BK_HEALTH_DIR", str(tmp_path / "health"))
    monkeypatch.setattr(engine_health.modes, "get_mode",
                        lambda name=None: {"id": name or "lite", "name": "Test", "engine": "chromium",
                                           "recommend": "test", "summary": "test", "source": "test"})
    return tmp_path


def _set_engine(monkeypatch, engine):
    monkeypatch.setattr(engine_health, "_effective_for_mode",
                        lambda profile, mode=None: {"engine": engine})


def test_record_summarize_and_privacy(health_env):
    for score in (90, 85, 75):
        r = engine_health.record_report("p1", _report(score, failed_keys=["webdriver"] if score == 75 else []))
        assert r["ok"]
    raw = (health_env / "health" / "fingerprints.jsonl").read_text(encoding="utf-8")
    for forbidden in ("SECRET-UA", "secret.example", "secret hint", "signals", "https://"):
        assert forbidden not in raw
    hist = engine_health.load_history("p1")
    assert len(hist) == 3
    s = engine_health.summarize("p1")
    assert s["samples"] == 3 and s["trend"] == "declining"
    assert s["latest"]["score"] == 75
    assert s["latest"]["failed_keys"] == ["webdriver"]
    assert s["delta"] == -15.0
    assert engine_health.load_history("other") == []
    # 只存摘要 key，不存 checks/signals
    assert "SECRET-UA" not in json.dumps(hist, ensure_ascii=False)


def test_health_status_transitions_and_suggestions(health_env, monkeypatch):
    _set_engine(monkeypatch, "chromium")
    monkeypatch.setattr(engine_health, "inventory", lambda: _inv(ch=True, cf=True))

    h = engine_health.health("p1")
    assert h["status"] == "unknown" and h["health_score"] is None
    assert h["recommendation"]["action"] == "run_fp_check"

    engine_health.record_report("p1", _report(100))
    engine_health.record_report("p1", _report(98))
    h = engine_health.health("p1")
    assert h["status"] == "healthy" and h["health_score"] == 98 and h["suggested_engine"] is None

    # 分数仍 >80，但窗口内明显下滑（95 -> 86）应提示 degraded 漂移
    engine_health.record_report("p2", _report(95))
    engine_health.record_report("p2", _report(92))
    engine_health.record_report("p2", _report(86))
    h = engine_health.health("p2")
    assert h["status"] == "degraded" and h["trend"] == "declining"
    assert h["suggested_engine"] == "camoufox" and h["suggested_mode"] == "heavy"
    assert h["switch_with"].startswith("bk close -p p2")

    # 最近一次失败：失败项与降级建议
    engine_health.record_report("p3", _report(60, failed_keys=["webdriver", "timezone"]))
    h = engine_health.health("p3")
    assert h["status"] == "degraded" and h["health_score"] <= 59
    assert set(h["failed_keys"]) == {"webdriver", "timezone"}
    assert any("webdriver" in r for r in h["reasons"])
    assert h["recommendation"]["action"] == "inspect_fp_and_consider_switch"
    # brief 更紧凑
    b = engine_health.brief("p3")
    assert "inventory" not in b and b["status"] == "degraded"


def test_health_unsupported_engine_suggests_alternative(health_env, monkeypatch):
    _set_engine(monkeypatch, "chromium")
    monkeypatch.setattr(engine_health, "inventory", lambda: _inv(ch=False, cf=True))
    h = engine_health.health("p1")
    assert h["status"] == "unsupported" and h["health_score"] == 0
    assert h["engine_available"] is False
    assert h["suggested_engine"] == "camoufox" and h["suggested_mode"] == "heavy"
    assert h["recommendation"]["action"] == "switch_mode_or_install"


def test_health_missing_profile_does_not_crash(health_env, monkeypatch):
    monkeypatch.setattr(engine_health, "inventory", lambda: _inv(ch=True, cf=True))
    monkeypatch.setattr(engine_health.config, "DEFAULT_PROFILE", {"engine": "chromium"})
    # don't patch _effective_for_mode: exercise fallback path on nonexistent profile
    h = engine_health.health("__no_such_profile__")
    assert h["ok"] and h["status"] in ("unknown", "healthy", "degraded")


def test_matrix_shape(health_env, monkeypatch):
    monkeypatch.setattr(engine_health, "inventory", lambda: _inv(ch=True, cf=True))
    m = engine_health.matrix()
    assert m["ok"] and len(m["modes"]) == 3
    assert all(r["available"] for r in m["modes"])
    assert m["compatibility"]["policy"] == "no-hard-pin"
    assert "不会静默切换" in m["switch_rule"]


def test_record_report_rejects_bad_input(health_env):
    assert engine_health.record_report("p1", None)["ok"] is False  # type: ignore[arg-type]


def test_classify_explicit_and_heuristics():
    assert safety.classify("hover", {"target": "x"})["irreversible"] is False
    assert safety.classify("click", {"target": "e1", "risk": "irreversible"})["irreversible"] is True
    assert safety.classify("click", {"target": "e1", "irreversible": True})["source"] == "explicit"
    assert safety.classify("click", {"target": "提交订单"})["irreversible"] is True
    assert safety.classify("click", {"target": "立即支付"})["matched"] == "立即支付"
    # 英文词边界：sender 不应命中 send
    assert safety.classify("click", {"target": "sender list"})["irreversible"] is False
    assert safety.classify("click", {"target": "Send email"})["irreversible"] is True
    # 非 enter 的 press 不走启发式；但显式 risk 优先
    assert safety.classify("press", {"key": "Tab"}, "提交订单")["irreversible"] is False
    assert safety.classify("press", {"key": "Enter"}, "提交订单")["irreversible"] is True
    assert safety.classify("press", {"key": "Enter"}, "")["irreversible"] is False
    assert safety.classify("select", {"target": "x"}, "删除")["irreversible"] is False
    assert safety.classify("select", {"target": "x", "risk": "irreversible"})["irreversible"] is True
    assert safety.classify("eval", {"script": "document.forms[0].submit()"})["irreversible"] is True
    assert safety.classify("eval", {"script": "() => document.title"})["irreversible"] is False
    # DOM 上下文命中
    r = safety.classify("click", {"target": "e9"}, "Delete account")
    assert r["irreversible"] and r["matched"] == "delete"


def test_confirmation_state_machine(tmp_path, monkeypatch):
    monkeypatch.setenv("BK_CONFIRM_FILE", str(tmp_path / "confirmations.json"))
    monkeypatch.setenv("BK_CONFIRM_TTL", "60")
    payload = {"target": "提交订单", "click_count": 1}
    risk = safety.classify("click", payload)
    r1 = safety.request_confirmation("p1", "click", payload, risk)
    r2 = safety.request_confirmation("p1", "click", payload, risk)
    assert r1["ok"] and r1["confirm_id"] == r2["confirm_id"]
    cid = r1["confirm_id"]
    pending = safety.list_pending()
    assert pending["count"] == 1 and pending["pending"][0]["confirm_id"] == cid

    no = safety.approve_confirmation(cid, yes=False)
    assert no["ok"] is False and no["code"] == "CONFIRM_YES_REQUIRED"
    assert safety.approve_confirmation("cf-nope", yes=True)["code"] == "CONFIRM_NOT_FOUND"
    ok = safety.approve_confirmation(cid, yes=True)
    assert ok["ok"] and ok["confirm_token"].startswith("ct-")
    token = ok["confirm_token"]
    # 已消费的 pending 不能再次批准
    assert safety.approve_confirmation(cid, yes=True)["code"] == "CONFIRM_NOT_FOUND"
    # token 绑定 profile/action/参数摘要
    assert safety.verify_confirmation("p2", "click", payload, token)["code"] == "CONFIRM_INVALID"
    assert safety.verify_confirmation("p1", "hold", payload, token)["code"] == "CONFIRM_INVALID"
    assert safety.verify_confirmation("p1", "click", {**payload, "click_count": 2}, token)["code"] == "CONFIRM_INVALID"
    # 错误 token 不消费正确 token；校验成功一次性消费
    assert safety.verify_confirmation("p1", "click", payload, "ct-bad")["code"] == "CONFIRM_INVALID"
    v = safety.verify_confirmation("p1", "click", payload, token)
    assert v["ok"] and v["confirm_id"] == cid
    assert safety.verify_confirmation("p1", "click", payload, token)["code"] == "CONFIRM_INVALID"


def test_confirmation_expiry_and_clear(tmp_path, monkeypatch):
    monkeypatch.setenv("BK_CONFIRM_FILE", str(tmp_path / "confirmations.json"))
    monkeypatch.setenv("BK_CONFIRM_TTL", "10")
    clock = {"t": 1000.0}
    monkeypatch.setattr(safety, "time", types.SimpleNamespace(time=lambda: clock["t"]))
    payload = {"target": "删除"}
    r = safety.request_confirmation("p1", "click", payload, {"irreversible": True})
    clock["t"] = 1005.0
    tok = safety.approve_confirmation(r["confirm_id"], yes=True)
    assert tok["ok"]
    clock["t"] = 1016.0
    assert safety.verify_confirmation("p1", "click", payload, tok["confirm_token"])["code"] == "CONFIRM_INVALID"
    r2 = safety.request_confirmation("p1", "click", payload, {"irreversible": True})
    clock["t"] = 1027.0
    assert safety.approve_confirmation(r2["confirm_id"], yes=True)["code"] == "CONFIRM_NOT_FOUND"
    # clear 清空待确认与未使用 token
    r3 = safety.request_confirmation("p1", "click", {"target": "发送"}, {"irreversible": True})
    assert r3["ok"]
    c = safety.clear()
    assert c["ok"] and safety.list_pending()["count"] == 0


def test_inspect_action_reads_dom_context(monkeypatch):
    class FakeLoc:
        async def inner_text(self, timeout=None):
            return "立即支付"
        async def get_attribute(self, name, timeout=None):
            return "确认支付" if name == "aria-label" else None

    class FakeSession:
        page = object()
        def _resolve(self, target):
            return FakeLoc()

    r = asyncio.run(safety.inspect_action(FakeSession(), "click", {"target": "e1"}))
    assert r["irreversible"] and r["matched"] == "立即支付"
    # 无 DOM 上下文时只按显式 risk 判定，不抛异常
    class DeadSession:
        page = None
        def _resolve(self, target):
            raise RuntimeError("no page")
    r2 = asyncio.run(safety.inspect_action(DeadSession(), "click", {"target": "e2"}))
    assert r2["irreversible"] is False
    r3 = asyncio.run(safety.inspect_action(DeadSession(), "click", {"target": "e2", "risk": "irreversible"}))
    assert r3["irreversible"] is True


def test_cli_parser_engine_confirm_and_risk_opts():
    parser = cli.build_parser()
    a = parser.parse_args(["click", "e1", "--risk", "irreversible", "--confirm-token", "ct-x"])
    assert a.risk == "irreversible" and a.confirm_token == "ct-x"
    a = parser.parse_args(["engine", "health", "-p", "demo", "--check", "--no-record"])
    assert a.cmd == "engine" and a.engine_cmd == "health" and a.profile == "demo" and a.check and a.no_record
    a = parser.parse_args(["engine", "matrix"])
    assert a.engine_cmd == "matrix"
    a = parser.parse_args(["confirm", "cf-1234", "--yes"])
    assert a.cmd == "confirm" and a.confirm_id == "cf-1234" and a.yes
    a = parser.parse_args(["fp", "check", "--no-record"])
    assert a.no_record
    # 日志脱敏不泄露一次性 token
    red = cli._redact_argv(["click", "e1", "--confirm-token", "ct-secret", "--risk", "irreversible"])
    assert "ct-secret" not in red and "***" in red


def test_mcp_tools_and_local_handlers(tmp_path, monkeypatch):
    names = {t["name"] for t in mcp_server.TOOLS}
    assert {"browser_engine", "browser_confirm"} <= names
    click_tool = next(t for t in mcp_server.TOOLS if t["name"] == "browser_click")
    assert "confirm_token" in click_tool["inputSchema"]["properties"]
    assert "risk" in click_tool["inputSchema"]["properties"]
    fp_tool = next(t for t in mcp_server.TOOLS if t["name"] == "browser_fingerprint")
    assert "record" in fp_tool["inputSchema"]["properties"]
    monkeypatch.setenv("BK_CONFIRM_FILE", str(tmp_path / "confirmations.json"))
    assert mcp_server.call_tool("browser_confirm", {"action": "pending"})["ok"] is True
    mat = mcp_server.call_tool("browser_engine", {"action": "matrix"})
    assert mat["ok"] is True and "modes" in mat


def test_daemon_confirm_brake_and_fingerprint_history(tmp_path, monkeypatch):
    monkeypatch.setenv("BK_CONFIRM_FILE", str(tmp_path / "confirmations.json"))
    monkeypatch.setenv("BK_HEALTH_DIR", str(tmp_path / "health"))
    monkeypatch.setenv("BK_CONFIRM_TTL", "60")

    class FakeLock:
        async def __aenter__(self):
            return self
        async def __aexit__(self, *a):
            return False

    class FakeSession:
        profile = "p1"
        engine_kind = "chromium"
        runtime_mode = "lite"
        page = None
        last_used = 0.0
        fallback_active = False
        def __init__(self):
            self.lock = FakeLock()
            self.rt = types.SimpleNamespace(
                tick=lambda s, a: 0, note_action=lambda *a, **k: None, drain=lambda: [],
                note_nav=lambda *a, **k: None, paused=None)
            self.closed = False
        def alive(self):
            return True
        def ensure_live_page(self):
            return True
        async def close(self):
            self.closed = True

    fs = FakeSession()
    monkeypatch.setitem(daemon.SESSIONS, "p1", fs)
    calls = []
    orig_prepare = daemon._prepare_action
    orig_dispatch = daemon._dispatch
    orig_attach = daemon._attach_auto
    orig_decorate = daemon._decorate

    async def fake_prepare(s, action, payload):
        return None, None
    async def fake_dispatch(s, action, payload):
        calls.append((action, dict(payload)))
        if action == "fingerprint":
            return _report(96)
        return {"ok": True, "action": action}
    async def fake_attach(s, res, action):
        return res
    monkeypatch.setattr(daemon, "_prepare_action", fake_prepare)
    monkeypatch.setattr(daemon, "_dispatch", fake_dispatch)
    monkeypatch.setattr(daemon, "_attach_auto", fake_attach)
    monkeypatch.setattr(daemon, "_decorate", lambda s, res, ctx: res)
    try:
        payload = {"profile": "p1", "action": "click", "target": "提交订单"}
        r1 = asyncio.run(daemon._handle_action_inner(dict(payload)))
        assert r1["ok"] is False and r1["code"] == "CONFIRMATION_REQUIRED"
        assert r1["blocked"] and r1["confirmation_required"] and r1["confirm_id"]
        assert calls == []  # 未执行
        cid = r1["confirm_id"]
        tok = safety.approve_confirmation(cid, yes=True)
        assert tok["ok"]
        r2 = asyncio.run(daemon._handle_action_inner({**payload, "confirm_token": tok["confirm_token"]}))
        assert r2["ok"] is True and r2.get("confirmed_irreversible") is True
        assert len(calls) == 1 and calls[0][0] == "click"
        assert "confirm_token" not in calls[0][1] and "risk" not in calls[0][1]
        # token 重放被拒绝且不执行
        r3 = asyncio.run(daemon._handle_action_inner({**payload, "confirm_token": tok["confirm_token"]}))
        assert r3["ok"] is False and r3["code"] == "CONFIRM_INVALID"
        assert len(calls) == 1
        # 普通点击不触发刹车
        r4 = asyncio.run(daemon._handle_action_inner({"profile": "p1", "action": "click", "target": "下一页"}))
        assert r4["ok"] is True and len(calls) == 2
        # fingerprint 自动记录本地摘要
        rfp = asyncio.run(daemon._handle_action_inner({"profile": "p1", "action": "fingerprint"}))
        assert rfp["ok"] and rfp["history_recorded"] is True and "engine_health" in rfp
        hist = engine_health.load_history("p1")
        assert len(hist) == 1 and hist[0]["score"] == 96
    finally:
        daemon.SESSIONS.pop("p1", None)
        monkeypatch.setattr(daemon, "_prepare_action", orig_prepare)
        monkeypatch.setattr(daemon, "_dispatch", orig_dispatch)
        monkeypatch.setattr(daemon, "_attach_auto", orig_attach)
        monkeypatch.setattr(daemon, "_decorate", orig_decorate)