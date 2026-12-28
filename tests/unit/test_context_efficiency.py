# ---- v1.23: context efficiency / pagination / guard scan caps / MCP slim ----
import asyncio
import json
import os

import pytest

from browserkit import batch, mcp_server, paths, prompt_guard as pg, result_store, session


def test_batch_compact_keeps_guard_and_pagination_fields():
    raw = {
        "ok": True, "url": "https://a.test/", "title": "A",
        "refs": [{"ref": "e1"}], "refs_count": 1, "text": "body",
        "text_offset": 100, "text_total": 500, "next_text_offset": 200, "truncated": True,
        "content_trust": "untrusted",
        "prompt_guard": {"mode": "warn", "risk": "high", "tainted": True, "hidden_count": 2},
        "prompt_guard_spotlight": True, "raw_text_len": 4,
        "result_id": "res-abc123", "result_path": "data/results/res-abc123.json",
        "page_state": {"heavy": True},
    }
    out = batch.compact_receipt(raw, action="snapshot")
    for k in ("prompt_guard", "content_trust", "prompt_guard_spotlight", "raw_text_len",
              "text_offset", "text_total", "next_text_offset", "truncated",
              "result_id", "result_path"):
        assert out.get(k) == raw[k], k
    assert "page_state" not in out

    txt = batch.compact_receipt({
        "ok": True, "text": "part", "truncated": True, "max_chars": 4, "offset": 4,
        "total_chars": 20, "next_offset": 8, "has_more": True,
        "result_id": "res-abc123", "content_trust": "untrusted",
    }, action="text")
    for k in ("offset", "total_chars", "next_offset", "has_more", "result_id", "content_trust"):
        assert txt.get(k) is not None, k

    rg = batch.compact_receipt({
        "ok": True, "action": "text", "offset": 0, "max_chars": 5, "total_chars": 10,
        "text": "hello", "truncated": True, "next_offset": 5, "result_id": "res-abc123",
        "profile": "p",
    }, action="result_get")
    assert rg["text"] == "hello" and rg["next_offset"] == 5 and rg["result_id"] == "res-abc123"


def test_batch_allows_result_get_and_requires_id():
    assert "result_get" in batch.ALLOWED_ACTIONS and "result_list" in batch.ALLOWED_ACTIONS
    assert not batch.validate_spec({"steps": [{"action": "result_get"}]})["ok"]
    ok = batch.validate_spec({"steps": [{"action": "result_get", "result_id": "res-abc123"}]})
    assert ok["ok"], ok


class _FakeFrame:
    def __init__(self, data):
        self.data = data
        self.calls = []

    def is_detached(self):
        return False

    async def evaluate(self, script, args=None):
        self.calls.append(args)
        return self.data


def test_guard_scan_respects_mode_max_text_and_frame_cap():
    frames = [_FakeFrame({"url": "https://a.test/", "title": "A", "visible_text": "hello world",
                          "hidden": [], "comments": [], "attrs": []}) for _ in range(3)]

    class S:
        profile = "scan-test"
        mode_cfg = {"snapshot": {"max_text": 1500, "max_frames": 1}}

        def _frames(self):
            return frames

    s = S()
    res = asyncio.run(pg.inspect_page(s, force=True))
    assert res["risk"] == "none"
    assert frames[0].calls and frames[0].calls[0] == {"max_text": 1500}
    assert frames[1].calls == [] and frames[2].calls == []

    # 显式 max_text 可覆盖模式默认值，并允许扫描更多 frame（仍最多 3 个）
    asyncio.run(pg.inspect_page(s, force=True, max_text=3000, max_frames=3))
    assert frames[0].calls[-1] == {"max_text": 3000}
    assert frames[1].calls and frames[2].calls


def test_enrich_result_uses_compact_guard_meta(monkeypatch):
    monkeypatch.delenv("BK_PROMPT_GUARD", raising=False)
    monkeypatch.setattr(pg.config, "load_runtime", lambda: {})
    monkeypatch.setattr(pg.config, "get_profile", lambda name: {})

    class Page:
        url = "https://a.test/"

    class S:
        profile = "pg-compact"
        page = Page()

    async def fake_inspect(s, force=False, max_text=None, max_frames=None):
        return {"url": "https://a.test/", "risk": "none", "findings": [], "hidden_count": 0}

    monkeypatch.setattr(pg, "inspect_page", fake_inspect)
    s = S()
    res = {"ok": True, "url": "https://a.test/", "text": "Hello"}
    out = asyncio.run(pg.enrich_result(s, "snapshot", res, {}))
    meta = out["prompt_guard"]
    assert meta["risk"] == "none" and meta["tainted"] is False and meta["source"] == "snapshot"
    for heavy in ("note", "note_en", "current_url", "scan_count"):
        assert heavy not in meta, heavy
    assert len(json.dumps(meta, ensure_ascii=False)) < 260
    assert out["text"].startswith("<<UNTRUSTED_WEB_CONTENT nonce=")


class _CtxPage:
    def __init__(self, blockers=None):
        self.url = "https://ctx.invalid/page"
        self.ctx = {"url": self.url, "title": "CTX", "ready": "complete", "frames": 1,
                    "blockers": blockers or []}

    async def evaluate(self, script):
        return dict(self.ctx)


class _CtxSession(session.Session):
    def __init__(self, page):
        self.profile = "ctx-test"
        self.runtime_mode = "lite"
        self.page = page
        self._errors = []
        self._error_seq = 0
        self._error_seen = 0
        self._last_context_url = ""
        self._auto_ctx_prev = {}
        self._pending_downloads = []
        self.downloads = []
        self.last_site_rule = None
        self._site_rule_url = ""

    def _inject_caps(self):
        return {"max_bytes": 1024, "blockers": 2, "errors": 2}

    def media_sniff(self, *a, **k):
        async def _none():
            return None
        return _none()

    def net_digest(self):
        return None

    def errors_digest(self):
        return None

    def downloads_digest(self):
        return None

    def dataset_digest(self):
        return None


def test_context_delta_mode_only_emits_changed_blocks(monkeypatch):
    monkeypatch.delenv("BK_CONTEXT_MODE", raising=False)
    monkeypatch.setattr(session.config, "load_runtime", lambda: {"context_mode": "delta"})
    monkeypatch.setattr(session.privacy, "compact", lambda: {"enabled": False, "categories": ["x" * 400]})
    monkeypatch.setattr(session.site_rules, "site_context", lambda *a, **k: None)
    page = _CtxPage()
    s = _CtxSession(page)

    out1 = asyncio.run(s.context_summary("open"))
    assert out1["page_state"]["url"] == page.url
    assert "trust" in out1 and "blockers" not in out1
    assert out1["auto_delta"]["changed"] == ["trust"]
    assert out1["auto_meta"]["context_mode"] == "delta"
    assert out1["auto_meta"]["bytes"] >= out1["auto_meta"]["full_bytes"]  # 首次全量 + delta 标记

    # 同 URL、同内容：只保留 page_state + auto_delta
    out2 = asyncio.run(s.context_summary("snapshot"))
    assert "page_state" in out2 and "trust" not in out2
    assert out2["auto_delta"]["changed"] == [] and out2["auto_delta"]["removed"] == []
    assert out2["auto_meta"]["bytes"] < out2["auto_meta"]["full_bytes"]

    # 出现 cookie 阻挡 → 只增量回传 blockers
    page.ctx["blockers"] = [{"type": "cookie_consent", "text": "cookie banner"}]
    out3 = asyncio.run(s.context_summary("click"))
    assert "blockers" in out3 and "trust" not in out3
    assert out3["auto_delta"]["changed"] == ["blockers"]

    # 阻挡消失 → 明确通知 removed
    page.ctx["blockers"] = []
    out4 = asyncio.run(s.context_summary("click"))
    assert "blockers" not in out4
    assert out4["auto_delta"]["removed"] == ["blockers"]


def test_context_mode_full_and_off(monkeypatch):
    monkeypatch.setattr(session.privacy, "compact", lambda: {"enabled": False})
    monkeypatch.setattr(session.site_rules, "site_context", lambda *a, **k: None)
    page = _CtxPage()
    s = _CtxSession(page)

    monkeypatch.setenv("BK_CONTEXT_MODE", "full")
    monkeypatch.setattr(session.config, "load_runtime", lambda: {"context_mode": "delta"})
    out1 = asyncio.run(s.context_summary("open"))
    out2 = asyncio.run(s.context_summary("snapshot"))
    assert "trust" in out1 and "trust" in out2
    assert out2["auto_meta"]["context_mode"] == "full"
    assert "auto_delta" not in out2

    monkeypatch.setenv("BK_CONTEXT_MODE", "off")
    assert asyncio.run(s.context_summary("snapshot")) == {}


def test_context_mode_priority_and_setter(monkeypatch):
    rt = {"context_mode": "full"}
    monkeypatch.setattr(session.config, "load_runtime", lambda: dict(rt))
    monkeypatch.setattr(session.config, "save_runtime", lambda doc: rt.update(doc))
    monkeypatch.delenv("BK_CONTEXT_MODE", raising=False)
    assert session.get_context_mode() == "full"
    monkeypatch.setenv("BK_CONTEXT_MODE", "delta")
    assert session.get_context_mode() == "delta"
    bad = session.set_context_mode("nope")
    assert bad["ok"] is False and bad["code"] == "BAD_CONTEXT_MODE"
    good = session.set_context_mode("off")
    assert good["ok"] is True and rt["context_mode"] == "off" and good["warning"]
    st = session.context_mode_status()
    assert st["context_mode"] == "delta" and st["env"] == "delta" and st["runtime"] == "off"


class _TextPage:
    url = "https://text.test/"

    def __init__(self, body):
        self.body = body

    async def evaluate(self, script):
        return self.body


class _TextSession:
    profile = "text-test"

    def __init__(self, body):
        self.page = _TextPage(body)

    async def _safe_title(self):
        return "Text Page"


def test_text_pagination_and_result_store(monkeypatch, tmp_path):
    monkeypatch.setattr(paths, "RESULTS_DIR", tmp_path / "results")
    body = "abcdefghijklmnopqrstuvwxyz"
    s = _TextSession(body)
    out = asyncio.run(session.Session.text(s, max_chars=10, offset=0))
    assert out["text"] == "abcdefghij" and out["total_chars"] == 26
    assert out["offset"] == 0 and out["next_offset"] == 10 and out["truncated"] is True
    rid = out["result_id"]
    assert rid.startswith("res-") and out["result_path"].endswith(".json")

    second = asyncio.run(session.Session.text(s, max_chars=10, offset=10))
    assert second["text"] == "klmnopqrst" and second["next_offset"] == 20
    last = asyncio.run(session.Session.text(s, max_chars=10, offset=20))
    assert last["text"] == "uvwxyz" and last["truncated"] is False and "next_offset" not in last
    nosave = asyncio.run(session.Session.text(s, max_chars=10, offset=0, save=False))
    assert "result_id" not in nosave

    r1 = result_store.get(rid, offset=0, max_chars=5)
    assert r1["ok"] and r1["text"] == "abcde" and r1["next_offset"] == 5 and r1["total_chars"] == 26
    r2 = result_store.get(rid, offset=20, max_chars=10)
    assert r2["text"] == "uvwxyz" and r2["truncated"] is False and "next_offset" not in r2
    assert result_store.get("../etc/passwd")["code"] == "RESULT_BAD_ID"
    assert result_store.get("res-notfound1")["code"] == "RESULT_NOT_FOUND"
    ls = result_store.list_results()
    assert ls["ok"] and ls["count"] == 1 and ls["results"][0]["result_id"] == rid


def test_snapshot_text_pagination_forwards_offset_and_fields():
    frame = _FakeFrame({"url": "https://snap.test/", "title": "Snap", "refs": [], "next_ref": 0,
                        "text": "BCD", "text_total": 10, "next_text_offset": 5})
    s = object.__new__(session.Session)
    s.mode_cfg = {"snapshot": {"max_refs": 10, "max_text": 3, "include_frames": True, "max_frames": 2}}
    s._frames = lambda: [frame]
    s._ref_map = {}

    async def _none():
        return None

    s.challenge_probe = _none

    async def _pass(res):
        return res

    s._attach_captcha_alert = _pass
    out = asyncio.run(session.Session.snapshot(s, text_offset=2))
    assert frame.calls and frame.calls[0]["text_offset"] == 2 and frame.calls[0]["max_text"] == 3
    assert out["text"] == "BCD" and out["text_offset"] == 2 and out["text_total"] == 10
    assert out["next_text_offset"] == 5 and out["truncated"] is True

    no_text = asyncio.run(session.Session.snapshot(s, text_offset=2, include_text=False))
    assert "text" not in no_text and "next_text_offset" not in no_text


def test_external_result_uses_profile_guard_mode(monkeypatch):
    monkeypatch.delenv("BK_PROMPT_GUARD", raising=False)
    monkeypatch.setattr(pg.config, "load_runtime", lambda: {})
    monkeypatch.setattr(pg.config, "get_profile",
                        lambda name: {"profile": {"prompt_guard": "off"}})
    r = pg.attach_external_result({"ok": True, "title": "x"}, action="fetch", profile="p1")
    assert "prompt_guard" not in r and "content_trust" not in r


def test_mcp_slim_toolset_and_pagination_schemas(monkeypatch):
    full = mcp_server.select_tools("full")
    core = mcp_server.select_tools("core")
    assert len(full) == len(mcp_server.TOOLS) == 65
    assert 10 <= len(core) <= 20
    names = {t["name"] for t in core}
    assert {"browser_open", "browser_snapshot", "browser_click", "browser_batch",
            "browser_confirm", "browser_guard", "browser_text"} <= names
    assert "browser_plugin" not in names and "profile_create" not in names
    size_full = len(json.dumps(full, ensure_ascii=False, default=str))
    size_core = len(json.dumps(core, ensure_ascii=False, default=str))
    assert size_core < size_full * 0.45
    monkeypatch.setenv("BK_MCP_TOOLS", "core")
    assert len(mcp_server.select_tools()) == len(core)

    snap = next(t for t in mcp_server.TOOLS if t["name"] == "browser_snapshot")
    txt = next(t for t in mcp_server.TOOLS if t["name"] == "browser_text")
    assert "text_offset" in snap["inputSchema"]["properties"]
    assert "offset" in txt["inputSchema"]["properties"]