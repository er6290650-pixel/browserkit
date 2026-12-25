"""v1.17 本地策略遥测离线单测：默认关闭、纯本地、白名单、报告与清理。"""
import ast
import json
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from browserkit import telemetry  # noqa: E402


@pytest.fixture
def telem_env(tmp_path, monkeypatch):
    monkeypatch.delenv("BK_TELEMETRY", raising=False)
    monkeypatch.setenv("BK_TELEMETRY_DIR", str(tmp_path / "telemetry"))
    monkeypatch.setenv("BK_HEALTH_DIR", str(tmp_path / "health"))
    monkeypatch.setenv("BK_JOURNAL_DIR", str(tmp_path / "journal"))
    return tmp_path


def test_default_off_and_status_contract(telem_env):
    assert telemetry.enabled() is False
    assert not telemetry.events_path().exists()
    r = telemetry.record_event({"action": "click", "ok": True, "host": "example.com"})
    assert r["recorded"] is False and r["reason"] == "telemetry_disabled"
    assert not telemetry.events_path().exists()
    st = telemetry.status()
    assert st["ok"] and st["enabled"] is False and st["default_enabled"] is False
    assert st["local_only"] is True
    assert st["network"] is False and st["upload"] is False and st["repo_upload"] is False
    pr = st["privacy"]
    assert pr["local_only"] is True and pr["network"] is False and pr["upload"] is False
    assert pr["opt_in"] is True and pr["default_enabled"] is False
    assert "不上传" in st["disclaimer"]["zh"]
    assert "no network" in st["disclaimer"]["en"].lower()
    assert "repository" in st["disclaimer"]["en"].lower()


def test_set_enabled_and_env_override(telem_env, monkeypatch):
    r = telemetry.set_enabled(True)
    assert r["ok"] and r["enabled"] is True and r["changed"] is True
    assert telemetry.config_path().exists()
    cfg = json.loads(telemetry.config_path().read_text(encoding="utf-8"))
    assert cfg["enabled"] is True
    assert cfg["local_only"] is True and cfg["network"] is False and cfg["upload"] is False
    assert telemetry.enabled() is True
    assert telemetry.set_enabled(False)["enabled"] is False
    assert telemetry.enabled() is False
    monkeypatch.setenv("BK_TELEMETRY", "1")
    assert telemetry.enabled() is True
    r = telemetry.status()
    assert r["env_override"] is True and r["enabled"] is True
    monkeypatch.setenv("BK_TELEMETRY", "off")
    assert telemetry.enabled() is False
    assert telemetry.status()["env_override"] is False


def test_corrupt_config_defaults_safe_off(telem_env):
    p = telemetry.config_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("{not-json", encoding="utf-8")
    assert telemetry.enabled() is False
    p.write_text(json.dumps({"enabled": "maybe", "network": True, "upload": True}), encoding="utf-8")
    assert telemetry.enabled() is False
    st = telemetry.status()
    assert st["network"] is False and st["upload"] is False


def test_observe_action_whitelist_only(telem_env):
    telemetry.set_enabled(True)
    raw_url = "https://www.Example.com/private/path?token=SECRET_TOKEN#frag"
    res = {
        "ok": True,
        "code": "OK",
        "url": raw_url,
        "title": "SECRET_PAGE_TITLE",
        "text": "SECRET_PAGE_TEXT",
        "site_rule": {"id": "example-rule", "applied": True},
        "next_action": {"action": "click", "params": {"target": "SECRET_SELECTOR"}},
        "engine": "chromium",
        "runtime_mode": "lite",
        "receipt": {"cookies": "SECRET_COOKIE"},
    }
    r = telemetry.observe_action("secret-profile", "click", {"value": "SECRET_INPUT", "url": raw_url}, res,
                                 123.456, run_id="r-20261225-secret-profile-abcd")
    assert r["ok"] and r["recorded"] is True
    raw = telemetry.events_path().read_text(encoding="utf-8")
    for forbidden in ("SECRET_TOKEN", "SECRET_PAGE_TITLE", "SECRET_PAGE_TEXT", "SECRET_SELECTOR",
                      "SECRET_INPUT", "SECRET_COOKIE", "private/path", "token=", "secret-profile",
                      "r-20261225-secret-profile-abcd"):
        assert forbidden not in raw
    ev = telemetry.load_events()[0]
    assert ev["action"] == "click"
    assert ev["host"] == "example.com"
    assert ev["rule_id"] == "example-rule" and ev["rule_applied"] is True
    assert ev["engine"] == "chromium" and ev["mode"] == "lite"
    assert ev["duration_ms"] == 123.5
    assert ev["receipt_bytes"] > 0
    assert len(ev["run"]) == 12 and all(c in "0123456789abcdef" for c in ev["run"])
    assert ev["has_next_action"] is True
    assert "profile" not in ev and "url" not in ev and "title" not in ev


def test_record_event_drops_unknown_and_disabled_no_write(telem_env):
    r = telemetry.record_event({"action": "click", "host": "example.com", "ok": True,
                                "url": "https://example.com/secret", "title": "SECRET",
                                "params": {"value": "SECRET"}, "cookie": "SECRET_COOKIE"})
    assert r["recorded"] is False and not telemetry.events_path().exists()
    telemetry.set_enabled(True)
    telemetry.record_event({"action": "fill", "host": "https://www.example.org:8443/a?x=1", "ok": False,
                            "code": "ELEMENT_NOT_FOUND", "url": "https://example.org/a?x=SECRET",
                            "title": "SECRET", "params": {"value": "SECRET"}, "cookie": "SECRET_COOKIE"})
    raw = telemetry.events_path().read_text(encoding="utf-8")
    assert "SECRET" not in raw and "cookie" not in raw and "params" not in raw
    ev = telemetry.load_events()[0]
    assert ev["host"] == "example.org" and ev["action"] == "fill" and ev["ok"] is False
    assert ev["code"] == "ELEMENT_NOT_FOUND"


def test_load_events_filters_days_and_skips_corrupt(telem_env):
    telemetry.set_enabled(True)
    now = time.time()
    telemetry.record_event({"ts": now - 10 * 86400, "action": "old", "ok": True})
    telemetry.record_event({"ts": now, "action": "new", "ok": True})
    with telemetry.events_path().open("a", encoding="utf-8") as f:
        f.write("{broken json\n")
        f.write("[]\n")
    evs = telemetry.load_events(days=2, now=now + 1)
    assert [e["action"] for e in evs] == ["new"]
    assert len(telemetry.load_events(days=30, now=now + 1)) == 2


def _seed_events(now):
    events = [
        # host a.example / rule a-rule：2 次失败 + 1 次成功 -> 规则失效候选
        {"ts": now - 300, "kind": "action", "action": "click", "ok": False, "code": "ELEMENT_NOT_FOUND",
         "duration_ms": 100, "receipt_bytes": 1000, "step": 1, "run": "aaaaaaaaaaaa",
         "engine": "camoufox", "mode": "lite", "host": "a.example", "rule_id": "a-rule", "rule_applied": True},
        {"ts": now - 200, "kind": "action", "action": "click", "ok": False, "code": "ADAPTIVE_LOW_CONFIDENCE",
         "duration_ms": 200, "receipt_bytes": 2000, "step": 2, "run": "aaaaaaaaaaaa",
         "engine": "camoufox", "mode": "lite", "host": "a.example", "rule_id": "a-rule", "rule_applied": True},
        {"ts": now - 100, "kind": "action", "action": "snap", "ok": True,
         "duration_ms": 300, "receipt_bytes": 3000, "step": 3, "run": "aaaaaaaaaaaa",
         "engine": "camoufox", "mode": "lite", "host": "a.example", "rule_id": "a-rule", "rule_applied": True},
        # host b.example / rule b-rule：全部成功，不应成为 stale
        {"ts": now - 50, "kind": "action", "action": "click", "ok": True,
         "duration_ms": 400, "receipt_bytes": 4000, "step": 1, "run": "bbbbbbbbbbbb",
         "engine": "chromium", "mode": "eco", "host": "b.example", "rule_id": "b-rule", "rule_applied": True},
        {"ts": now - 40, "kind": "open", "action": "open", "ok": True, "duration_ms": 500,
         "receipt_bytes": 5000, "engine": "camoufox", "mode": "lite", "host": "a.example"},
    ]
    for e in events:
        r = telemetry.record_event(e)
        assert r["recorded"] is True


def test_report_events_efficiency_and_stale_candidates(telem_env):
    telemetry.set_enabled(True)
    now = time.time()
    _seed_events(now)
    rep = telemetry.report(days=7, now=now + 1)
    assert rep["ok"] and rep["source"] == "telemetry_events"
    assert rep["telemetry_enabled"] is True and rep["events_file_total"] == 5
    assert rep["sample_counts"]["actions"] == 4 and rep["sample_counts"]["opens"] == 1
    assert rep["sample_counts"]["runs"] == 2
    assert rep["totals"]["actions"] == 4 and rep["totals"]["ok"] == 2 and rep["totals"]["fail"] == 2
    assert rep["totals"]["ok_rate"] == 50.0
    assert rep["efficiency"]["runs"] == 2
    assert rep["efficiency"]["avg_steps_per_run"] == 2.0
    assert rep["efficiency"]["max_steps_per_run"] == 3
    assert rep["efficiency"]["avg_duration_ms"] == 250.0
    assert rep["efficiency"]["avg_receipt_bytes"] == 2500
    assert rep["failure_codes"]["ELEMENT_NOT_FOUND"] == 1
    assert rep["by_engine"]["camoufox"]["count"] == 3
    assert rep["by_engine"]["chromium"]["ok_rate"] == 100.0
    assert rep["by_host"][0]["host"] == "a.example"
    stale_ids = [s["rule_id"] for s in rep["stale_candidates"]]
    assert "a-rule" in stale_ids and "b-rule" not in stale_ids
    a = next(s for s in rep["stale_candidates"] if s["rule_id"] == "a-rule")
    assert a["fail"] == 2 and a["fail_rate"] == 66.7
    assert any(c.startswith("bk site show a-rule") for c in a["commands"])
    rec_ids = [r["id"] for r in rep["recommendations"]]
    assert "site_rule_stale_candidate" in rec_ids and "failure_review" in rec_ids
    # 指纹历史为空 -> 不伪造建议
    assert rep["fingerprint_health"]["samples"] == 0
    assert "fingerprint_degraded" not in rec_ids
    assert rep["privacy"]["local_only"] is True and rep["network"] is False and rep["upload"] is False
    assert rep["repo_upload"] is False
    text = json.dumps(rep, ensure_ascii=False)
    assert "SECRET" not in text


def test_report_fingerprint_degraded_suggestion(telem_env):
    telemetry.set_enabled(True)
    now = time.time()
    _seed_events(now)
    hp = telem_env / "health" / "fingerprints.jsonl"
    hp.parent.mkdir(parents=True, exist_ok=True)
    hp.write_text("\n".join(json.dumps(x) for x in [
        {"ts": now - 2000, "time": "t1", "profile": "p", "engine": "chromium", "mode": "lite",
         "score": 92, "grade": "A", "ok": True, "failed": 0},
        {"ts": now - 1000, "time": "t2", "profile": "p", "engine": "chromium", "mode": "lite",
         "score": 55, "grade": "D", "ok": False, "failed": 2},
    ]) + "\n", encoding="utf-8")
    rep = telemetry.report(days=7, now=now + 1)
    fp = rep["fingerprint_health"]
    assert fp["samples"] == 2 and fp["trend"] == "declining"
    assert fp["latest"]["score"] == 55
    assert any(r["id"] == "fingerprint_degraded" for r in rep["recommendations"])
    assert any("bk engine health --check" in r["commands"] for r in rep["recommendations"]
               if r["id"] == "fingerprint_degraded")


def test_report_journal_fallback_privacy(telem_env, monkeypatch):
    now = time.time()
    entry = {
        "v": 1, "ts": now - 100, "time": "t", "source": "daemon", "kind": "action",
        "action": "click", "profile": "secret-profile", "run_id": "r-20261225-secret-profile-abcd",
        "step": 1, "duration_ms": 77.7, "ok": False, "code": "ELEMENT_NOT_FOUND",
        "url": "https://www.foo.example/private/path?token=SECRET",
        "title": "SECRET_TITLE",
        "receipt": {"site_rule": {"id": "foo-rule", "applied": True}, "engine": "camoufox",
                    "runtime_mode": "lite", "receipt": {"cookie": "SECRET_COOKIE"}},
        "summary": {"blocked": True, "captcha_alert": None},
    }
    monkeypatch.setattr(telemetry.journal, "load_entries",
                        lambda since=None, until=None, include_cli=True: [entry])
    rep = telemetry.report(days=7, now=now + 1)
    assert rep["ok"] and rep["source"] == "journal_fallback"
    assert rep["events_file_total"] == 0
    assert not telemetry.events_path().exists()
    assert rep["totals"]["actions"] == 1 and rep["totals"]["fail"] == 1
    assert rep["totals"]["blocked"] == 1
    assert rep["by_host"][0]["host"] == "foo.example"
    assert rep["stale_candidates"] == []  # 单次失败不满足 >=2 次失败阈值
    assert rep["by_rule"][0]["rule_id"] == "foo-rule"
    text = json.dumps(rep, ensure_ascii=False)
    for forbidden in ("SECRET", "private/path", "token=", "secret-profile", "r-20261225"):
        assert forbidden not in text


def test_clear_requires_yes(telem_env):
    telemetry.set_enabled(True)
    telemetry.record_event({"action": "click", "ok": True})
    r = telemetry.clear_events(yes=False)
    assert r["ok"] is False and r["code"] == "CONFIRM_REQUIRED"
    assert telemetry.events_path().exists()
    r = telemetry.clear_events(yes=True)
    assert r["ok"] and r["cleared"] is True and r["events_removed"] == 1
    assert not telemetry.events_path().exists()
    r2 = telemetry.clear_events(yes=True)
    assert r2["ok"] and r2["events_removed"] == 0


def test_cli_telemetry_commands_json(telem_env, capsys):
    from browserkit import cli
    assert cli.main(["telemetry", "status"]) is None
    st = json.loads(capsys.readouterr().out)
    assert st["ok"] and st["enabled"] is False and st["local_only"] is True
    assert cli.main(["telemetry", "on"]) is None
    on = json.loads(capsys.readouterr().out)
    assert on["ok"] and on["enabled"] is True
    telemetry.record_event({"action": "snap", "ok": True, "host": "example.com", "duration_ms": 12,
                            "receipt_bytes": 34, "engine": "camoufox", "mode": "lite"})
    assert cli.main(["telemetry", "report", "--days", "7"]) is None
    rep = json.loads(capsys.readouterr().out)
    assert rep["ok"] and rep["source"] == "telemetry_events" and rep["totals"]["actions"] == 1
    with pytest.raises(SystemExit) as ei:
        cli.main(["telemetry", "clear"])
    assert ei.value.code == 1
    bad = json.loads(capsys.readouterr().out)
    assert bad["ok"] is False and bad["code"] == "CONFIRM_REQUIRED"
    assert cli.main(["telemetry", "clear", "--yes"]) is None
    cleared = json.loads(capsys.readouterr().out)
    assert cleared["ok"] and cleared["events_removed"] == 1
    assert cli.main(["telemetry", "off"]) is None
    off = json.loads(capsys.readouterr().out)
    assert off["ok"] and off["enabled"] is False


def test_telemetry_module_has_no_network_imports():
    src = Path(telemetry.__file__).read_text(encoding="utf-8")
    tree = ast.parse(src)
    mods = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            mods.extend(a.name for a in node.names)
        elif isinstance(node, ast.ImportFrom):
            mods.append(node.module or "")
    forbidden_prefixes = ("urllib", "requests", "httpx", "aiohttp", "socket", "http", "ftplib", "smtplib")
    bad = [m for m in mods if m.startswith(forbidden_prefixes)]
    assert bad == [], f"unexpected network-capable imports: {bad}"
    for needle in ("urlopen", "fetch(", "requests.", "socket.socket"):
        assert needle not in src
    assert "network\": False" in src and "upload\": False" in src