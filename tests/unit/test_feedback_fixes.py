# ---- v1.27.1: real-usage feedback fixes (guard / navigation / crawl) ----
import argparse  # noqa: E402
import asyncio  # noqa: E402
from pathlib import Path  # noqa: E402

from browserkit import batch, cli, config, session  # noqa: E402


class _Page:
    def __init__(self, url="https://a.example/", title="Example", body="Hello"):
        self.url = url
        self._title = title
        self.body = body

    async def title(self):
        return self._title

    async def evaluate(self, script, arg=None):
        return self.body


class _SeqPage(_Page):
    def __init__(self, seq):
        super().__init__()
        self.seq = list(seq)
        self.calls = 0

    async def evaluate(self, script, arg=None):
        self.calls += 1
        return self.seq[min(self.calls - 1, len(self.seq) - 1)]


def _session_with(page):
    s = object.__new__(session.Session)
    s.page = page
    s.profile = "crawl"
    s._ref_map = {}
    s._snapshot_url = None
    return s


def test_goto_error_page_becomes_ok_false_with_page_error():
    page = _Page(url="about:neterror?e=neterror", title="Problem loading page",
                 body="Unable to connect\nERR_CONNECTION_REFUSED")
    s = _session_with(page)
    res = {"ok": True, "url": page.url, "title": page._title, "status": None}
    assert asyncio.run(s._apply_page_error(res)) is True
    assert res["ok"] is False and res["code"] == "PAGE_LOAD_ERROR"
    assert res["page_error"]["title"] == "Problem loading page"
    assert res["page_error"]["error_code"] == "ERR_CONNECTION_REFUSED"
    assert res["retryable"] is True and res["error"]

    page2 = _Page(url="https://real.example/", title="Origin is unreachable", body="short")
    res2 = {"ok": True, "url": page2.url, "title": page2._title}
    assert asyncio.run(_session_with(page2)._apply_page_error(res2)) is True
    assert res2["ok"] is False and res2["page_error"]["reason"] == "error_title"

    page3 = _Page(url="https://real.example/", title="Example Domain", body="Hello world")
    res3 = {"ok": True, "url": page3.url, "title": page3._title}
    assert asyncio.run(_session_with(page3)._apply_page_error(res3)) is False
    assert res3["ok"] is True and "page_error" not in res3


def test_spa_hydration_waits_until_body_nonempty(monkeypatch):
    async def _no_sleep(_):
        return None

    monkeypatch.setattr(session.asyncio, "sleep", _no_sleep)
    page = _SeqPage(["", "", "   ", "New API 内容"])
    s = _session_with(page)
    res = {"ok": True, "url": "https://newapi.example/", "title": "New API"}
    asyncio.run(s._apply_hydration(res, hydration_wait=1.0))
    assert res["hydrated"] is True and res["hydration_waited_ms"] >= 0
    assert page.calls >= 2

    page2 = _SeqPage([""])
    s2 = _session_with(page2)
    res2 = {"ok": True, "url": "https://empty.example/", "title": "Empty"}
    asyncio.run(s2._apply_hydration(res2, hydration_wait=0.0))
    assert res2["hydrated"] is True and res2["hydration_waited_ms"] == 0

    page3 = _SeqPage([""])
    s3 = _session_with(page3)
    res3 = {"ok": True, "url": "https://stuck.example/", "title": "Stuck"}
    asyncio.run(s3._apply_hydration(res3, hydration_wait=0.01))
    assert res3["hydrated"] is False and "正文仍为空" in res3["warning"]


def test_text_and_snapshot_share_field_aliases_including_empty_body():
    page = _Page(url="https://empty.example/", title="New API", body="")
    s = _session_with(page)
    out = asyncio.run(session.Session.text(s, max_chars=10, save=False))
    assert out["text"] == "" and out["total_chars"] == 0 and out["text_total"] == 0
    assert out["offset"] == 0 and out["text_offset"] == 0
    assert "next_offset" not in out and "next_text_offset" not in out

    page2 = _Page(url="https://long.example/", title="Long", body="abcdefghijklmnopqrstuvwxyz")
    s2 = _session_with(page2)
    out2 = asyncio.run(session.Session.text(s2, max_chars=10, save=False))
    assert out2["total_chars"] == 26 and out2["text_total"] == 26
    assert out2["next_offset"] == 10 and out2["next_text_offset"] == 10
    assert out2["text_offset"] == 0

    class _Frame:
        def is_detached(self):
            return False

        async def evaluate(self, script, arg):
            return {"url": "https://snap.test/", "title": "Snap", "refs": [], "next_ref": 0,
                    "text": "BCD", "text_total": 10, "next_text_offset": 5}

    sn = object.__new__(session.Session)
    sn.mode_cfg = {"snapshot": {"max_refs": 10, "max_text": 3, "include_frames": True, "max_frames": 2}}
    sn._frames = lambda: [_Frame()]
    sn._ref_map = {}

    async def _none():
        return None

    async def _pass(res):
        return res

    sn.challenge_probe = _none
    sn._attach_captcha_alert = _pass
    snap = asyncio.run(session.Session.snapshot(sn, text_offset=2))
    assert snap["text_total"] == 10 and snap["total_chars"] == 10
    assert snap["next_text_offset"] == 5 and snap["next_offset"] == 5
    no_text = asyncio.run(session.Session.snapshot(sn, text_offset=2, include_text=False))
    assert "total_chars" not in no_text and "next_offset" not in no_text


def test_batch_compact_keeps_new_navigation_and_text_fields():
    got = batch.compact_receipt({
        "ok": False, "code": "PAGE_LOAD_ERROR", "url": "https://bad.example/", "title": "Origin is unreachable",
        "page_error": {"type": "navigation_error", "error_code": "ERR_NAME_NOT_RESOLVED"},
        "hydrated": False, "hydration_waited_ms": 3500, "retryable": True,
    }, action="goto")
    assert got["page_error"]["error_code"] == "ERR_NAME_NOT_RESOLVED"
    assert got["hydrated"] is False and got["hydration_waited_ms"] == 3500

    txt = batch.compact_receipt({
        "ok": True, "text": "", "total_chars": 0, "text_total": 0, "offset": 0, "text_offset": 0,
        "truncated": False, "has_more": False,
    }, action="text")
    assert txt["total_chars"] == 0 and txt["text_total"] == 0 and txt["text_offset"] == 0


def test_crawl_dry_run_and_summary_with_out_dir(monkeypatch, tmp_path):
    ns = argparse.Namespace(
        urls=["https://a.example/", "https://b.example/"], urls_file=None, profile="demo",
        max_chars=100, hydration_wait=1.5, out_dir=None, no_text=False, save=False,
        compact=None, on_error="continue", max_seconds=None, dry_run=True, max_steps=None)
    plan = cli._cmd_crawl(ns)
    assert plan["mode"] == "crawl" and plan["urls_count"] == 2
    assert plan["plan"]["actions"] if "plan" in plan else True

    fake = {
        "ok": False, "code": "BATCH_PARTIAL_FAILURE", "status": "failed", "profile": "demo",
        "duration_ms": 12.5,
        "steps": [
            {"action": "goto", "ok": True, "url": "https://a.example/", "title": "A",
             "hydrated": True, "hydration_waited_ms": 0},
            {"action": "text", "ok": True, "url": "https://a.example/", "title": "A",
             "text": "hello A", "total_chars": 7, "truncated": False},
            {"action": "goto", "ok": False, "url": "https://b.example/", "title": "Origin is unreachable",
             "code": "PAGE_LOAD_ERROR", "page_error": {"error_code": "ERR_NAME_NOT_RESOLVED"},
             "hydrated": False, "hydration_waited_ms": 0},
            {"action": "text", "ok": True, "skipped": True, "reason": "when_false"},
        ],
    }
    monkeypatch.setattr(cli.client, "api_batch", lambda spec, timeout=None: fake)
    ns.dry_run = False
    ns.out_dir = str(tmp_path / "out")
    res = cli._cmd_crawl(ns)
    assert res["mode"] == "crawl" and res["count"] == 2 and res["processed"] == 2
    assert res["succeeded"] == 1 and res["failed"] == 1
    assert res["sites"][0]["text_file"].endswith("01_a.example.txt")
    assert Path(res["sites"][0]["text_file"]).read_text(encoding="utf-8") == "hello A"
    assert res["sites"][1]["page_error"]["error_code"] == "ERR_NAME_NOT_RESOLVED"
    assert res["sites"][1]["text_skipped"] is True and "text" not in res["sites"][0]

    ns2 = argparse.Namespace(**{**vars(ns), "urls": ["file:///etc/passwd"], "out_dir": None})
    bad = cli._cmd_crawl(ns2)
    assert bad["ok"] is False and bad["code"] == "CRAWL_INVALID_URL"
    ns3 = argparse.Namespace(**{**vars(ns), "urls": [], "urls_file": "--missing--", "out_dir": None})
    assert cli._cmd_crawl(ns3)["code"] == "FILE_READ_FAILED"


def test_default_profile_has_prompt_guard_key():
    assert "prompt_guard" in config.DEFAULT_PROFILE


def test_finalize_nav_skips_site_rules_on_error_page(monkeypatch):
    page = _Page(url="about:neterror?e=name", title="Problem loading page", body="ERR_NAME_NOT_RESOLVED")
    s = _session_with(page)
    s.ecosystem_warnings = []

    async def _none():
        return None

    async def _pass(res):
        return res

    async def _should_not_run(_url):
        raise AssertionError("错误页不应应用站点规则")

    s.challenge_probe = _none
    s._attach_captcha_alert = _pass
    monkeypatch.setattr(session.site_rules, "apply_after_nav", _should_not_run)
    res = asyncio.run(s._finalize_nav({"ok": True, "url": page.url, "title": page._title},
                                      challenge_wait=0, hydration_wait=1.0))
    assert res["ok"] is False and res["code"] == "PAGE_LOAD_ERROR"
    assert res["page_error"]["error_code"] == "ERR_NAME_NOT_RESOLVED"


def test_cli_parses_crawl_and_profile_guard_mode():
    ap = cli.build_parser()
    a = ap.parse_args(["guard", "mode", "off", "-p", "pricecrawl"])
    assert a.guard_cmd == "mode" and a.value == "off" and a.profile == "pricecrawl"
    a2 = ap.parse_args(["guard", "mode", "warn"])
    assert a2.profile is None
    c = ap.parse_args(["crawl", "https://a.example", "https://b.example", "-p", "p1",
                       "--max-chars", "123", "--out-dir", "out", "--no-text"])
    assert c.cmd == "crawl" and c.urls == ["https://a.example", "https://b.example"]
    assert c.profile == "p1" and c.max_chars == 123 and c.out_dir == "out" and c.no_text is True
    assert c.on_error == "continue" and c.hydration_wait == 3.5