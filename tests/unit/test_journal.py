"""v1.7.2 journal 日志脱敏 / 统计 / 导出离线单测（不启动浏览器、不落真实日志）。"""
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from browserkit import journal  # noqa: E402


def test_redact_sanitize():
    src = {
        "password": "p@ss",
        "token": "tok-123",
        "Authorization": "Bearer abc",
        "cookies": {"sid": "cookie-secret"},
        "cookie": "a=b",
        "url": "https://user:pass@example.com/path?token=xyz&q=1",
        "headers": {"Authorization": "Bearer abc", "X-Api-Key": "key-1", "Accept": "*/*"},
        "list": [{"name": "sid", "value": "v1", "domain": ".x.com", "path": "/"}],
        "proxy": "http://u:p@1.2.3.4:8080",
        "data": "user=alice&password=secret",
        "normal": "ok",
    }
    out = journal.sanitize(src)
    assert out["password"] == "***"
    assert out["token"] == "***"
    assert out["Authorization"] == "***"
    assert out["cookies"] == "***"
    assert out["cookie"] == "***"
    assert "pass" not in out["url"] and "xyz" not in out["url"] and "q=1" in out["url"]
    assert out["headers"]["Authorization"] == "***"
    assert out["headers"]["X-Api-Key"] == "***"
    assert out["headers"]["Accept"] == "*/*"
    assert out["list"][0]["value"] == "***"
    assert "u:p" not in out["proxy"]
    assert "secret" not in out["data"]
    assert out["normal"] == "ok"


def test_redact_argv_password_fill_and_headers():
    argv = ["fill", "-p", "acc", "#old-pass", "p@ssw0rd-SECRET"]
    out = journal.redact_argv(argv)
    assert "p@ssw0rd-SECRET" not in " ".join(out) and out[-1] == "***"
    argv2 = ["fetch", "http://x/", "--header", "Authorization: Bearer sk-1", "--cookie", "sid=abc", "--param", "token=t1"]
    out2 = " ".join(journal.redact_argv(argv2))
    assert "sk-1" not in out2 and "sid=abc" not in out2 and "t1" not in out2


def test_compact_receipt_truncates_heavy():
    big = {"ok": True, "url": "http://x/", "refs": [{"ref": f"e{i}", "name": "x" * 50} for i in range(300)],
           "text": "t" * 50000}
    rec, truncated = journal.compact_receipt(big)
    assert truncated is True
    s = json.dumps(rec, ensure_ascii=False)
    assert len(s) <= journal._max_receipt() + 1000
    assert rec["ok"] is True and rec["url"] == "http://x/"


def test_record_stats_export(tmp_path, monkeypatch):
    monkeypatch.setenv("BK_JOURNAL_DIR", str(tmp_path))
    monkeypatch.setenv("BK_JOURNAL", "1")
    run_id = "r-test-1"
    journal.record_action("open", "open", "p1", {"url": "http://x/"}, {"ok": True, "run_id": run_id}, 10, session=None,
                          extra={"run_id": run_id, "step": 1})
    journal.record_action("action", "click", "p1", {"target": "#a"}, {"ok": True, "url": "http://x/"}, 20,
                          extra={"run_id": run_id, "step": 2})
    journal.record_action("action", "click", "p1", {"target": "#b"},
                          {"ok": False, "code": "ADAPTIVE_LOW_CONFIDENCE", "blocked": True, "score": 40}, 30,
                          extra={"run_id": run_id, "step": 3})
    journal.record_cli(["profile", "list"], None, {"ok": True, "count": 2}, 5, cmd="profile")
    entries = journal.load_entries()
    assert len(entries) == 4
    st = journal.stats(entries, run_id=run_id)
    assert st["actions"] == 2 and st["fail_count"] == 1 and st["ok_rate"] == 50.0
    assert st["adaptive"]["low_blocked"] == 1 and st["codes"].get("ADAPTIVE_LOW_CONFIDENCE") == 1
    md = journal.export_markdown(entries, meta={"run_id": run_id})
    assert "自动洞察" in md and run_id in md and "CLI 本地命令" in md
    # clear 仅删旧文件；--all 全删
    res = journal.clear(all_=True)
    assert res["removed"] >= 1
    assert journal.load_entries() == []