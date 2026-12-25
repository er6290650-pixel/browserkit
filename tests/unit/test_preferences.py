"""v1.12 本地偏好画像（preferences）离线单测。

覆盖：白名单抽取、不泄露隐私字段、frecency 衰减、CLI 信号、dry-run/apply、MCP 与清理。
"""
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from browserkit import mcp_server, preferences, privacy  # noqa: E402


@pytest.fixture(autouse=True)
def _isolated_pref(monkeypatch, tmp_path):
    pf = tmp_path / "preferences.json"
    monkeypatch.setenv("BK_PREF_PATH", str(pf))
    monkeypatch.setattr(preferences, "pref_path", lambda: pf)
    yield pf


def _entry(ts, action="click", ok=True, **kw):
    e = {"ts": ts, "kind": "action", "action": action, "ok": ok}
    e.update(kw)
    return e


def test_learn_allowlist_never_persists_private_fields(_isolated_pref):
    now = 1_800_000_000.0
    entries = [
        _entry(now - 10, action="click", ok=True, params={"url": "https://secret.example/a?token=TOPSECRET",
                                                           "script": "document.cookie"},
               receipt={"engine": "chromium", "runtime_mode": "lite", "url": "https://secret.example/x",
                        "title": "PRIVATE PAGE TITLE", "text": "PRIVATE BODY"},
               summary={"hint": "SECRET HINT"}, error="SECRET ERROR"),
        _entry(now - 20, action="snap", ok=False, params={"url": "https://secret.example/b"}),
        {"ts": now - 5, "kind": "cli", "action": "profile", "ok": True,
         "argv": ["profile", "create", "PRIVATE_PROFILE_NAME", "--engine", "camoufox"]},
    ]
    doc = preferences.learn(entries=entries, now=now, window_days=30)
    blob = json.dumps(doc, ensure_ascii=False)
    for secret in ("TOPSECRET", "secret.example", "PRIVATE PAGE TITLE", "PRIVATE BODY", "SECRET HINT",
                   "SECRET ERROR", "PRIVATE_PROFILE_NAME", "document.cookie"):
        assert secret not in blob
    assert doc["preferences"]["engine"]["value"] == "chromium"
    assert doc["preferences"]["runtime_mode"]["value"] == "lite"
    assert doc["privacy"]["network"] is False
    assert doc["privacy"]["telemetry"] is False
    assert _isolated_pref.exists()


def test_frecency_prefers_recent_behavior(_isolated_pref):
    now = 1_800_000_000.0
    entries = [
        # three old eval actions (40 days old), half-life 7 days -> heavily decayed
        _entry(now - 40 * 86400, action="eval"),
        _entry(now - 41 * 86400, action="eval"),
        _entry(now - 42 * 86400, action="eval"),
        # one recent click -> should outrank old evals
        _entry(now - 60, action="click"),
    ]
    doc = preferences.learn(entries=entries, now=now, window_days=90, half_life_days=7)
    top = doc["preferences"]["top_actions"][0]["value"]
    assert top == "click"


def test_download_and_mode_cli_signals_without_url_leak(_isolated_pref):
    now = 1_800_000_000.0
    entries = [
        {"ts": now - 30, "kind": "cli", "action": "mode", "ok": True, "argv": ["mode", "set", "eco"]},
        {"ts": now - 20, "kind": "cli", "action": "download", "ok": True,
         "argv": ["download", "sniff", "https://private.example/video?key=LEAKME", "--format", "mp4"]},
        {"ts": now - 10, "kind": "action", "action": "download_video", "ok": True,
         "receipt": {"engine": "chromium"}},
    ]
    doc = preferences.learn(entries=entries, now=now, window_days=30)
    blob = json.dumps(doc, ensure_ascii=False)
    assert "LEAKME" not in blob and "private.example" not in blob
    assert doc["preferences"]["runtime_mode"]["value"] == "eco"
    assert doc["preferences"]["download_mode"]["value"] in ("sniff", "video")
    assert doc["preferences"]["format"]["value"] == "mp4"
    modes = {s["id"] for s in doc["suggestions"]}
    assert "mode" in modes or "download" in modes


def test_apply_requires_yes_and_only_changes_mode(_isolated_pref, monkeypatch):
    now = 1_800_000_000.0
    entries = [{"ts": now - i, "kind": "cli", "action": "mode", "ok": True, "argv": ["mode", "set", "lite"]}
               for i in range(1, 6)]
    preferences.learn(entries=entries, now=now, window_days=30)
    monkeypatch.setattr(preferences.modes, "active_mode_name", lambda: "heavy")
    called = {}
    monkeypatch.setattr(preferences.modes, "set_active_mode",
                        lambda m: called.setdefault("mode", m) and {"ok": True, "id": m} or {"ok": True, "id": m})

    dry = preferences.apply()
    assert dry["ok"] and dry["dry_run"] and dry["would_set_mode"] == "lite"
    assert not called

    res = preferences.apply(yes=True)
    assert res["ok"] and called["mode"] == "lite"


def test_export_and_reset(_isolated_pref, tmp_path, monkeypatch):
    now = 1_800_000_000.0
    preferences.learn(entries=[_entry(now - 5, action="snap")], now=now, window_days=30)
    out = tmp_path / "pref-export.json"
    r = preferences.export(str(out))
    assert r["ok"] and out.exists()
    data = json.loads(out.read_text(encoding="utf-8"))
    assert data["privacy"]["stores_raw_values"] is False

    assert preferences.reset(yes=False)["ok"] is False
    assert _isolated_pref.exists()
    assert preferences.reset(yes=True)["ok"] is True
    assert not _isolated_pref.exists()


def test_mcp_browser_preferences_status_and_privacy_filter(_isolated_pref, monkeypatch):
    now = 1_800_000_000.0
    preferences.learn(entries=[_entry(now - 3, action="open", ok=True,
                                      receipt={"engine": "chromium", "url": "https://secret.example"})], now=now)
    r = mcp_server.call_tool("browser_preferences", {"action": "status"})
    assert r["ok"] and r["local_only"] is True
    assert "disclaimer" in r and r["privacy"]["network"] is False
    # MCP serve() skips privacy post-processing for browser_preferences; direct call result also has no secrets.
    assert "secret.example" not in json.dumps(r, ensure_ascii=False)
    assert mcp_server.call_tool("browser_preferences", {"action": "reset"})["ok"] is False
    assert mcp_server.call_tool("browser_preferences", {"action": "reset", "yes": True})["ok"] is True