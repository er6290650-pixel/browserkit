"""v1.15 ecosystem (unified management + site rules + local feedback loop) offline tests.

所有测试均使用隔离的临时目录，不联网、不接触真实 profile / 凭据 / 日志。
"""
import asyncio
import hashlib
import json
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from browserkit import cli, config, journal, mcp_server, paths, plugins  # noqa: E402
from browserkit.ecosystem import common as C  # noqa: E402
from browserkit.ecosystem import feedback, manager, sites  # noqa: E402


@pytest.fixture(autouse=True)
def _isolated_eco_env(monkeypatch, tmp_path):
    eco = tmp_path / "eco"
    monkeypatch.setenv("BK_ECO_HOME", str(eco))
    monkeypatch.delenv("BK_SITE_RULES_DIR", raising=False)
    monkeypatch.delenv("BK_BUILTIN_SITE_RULES", raising=False)
    monkeypatch.setenv("BK_PLUGIN_DIR", str(tmp_path / "plugins"))
    monkeypatch.setenv("BK_PLUGIN_CONFIG", str(tmp_path / "plugins.json"))
    monkeypatch.setenv("BK_JOURNAL_DIR", str(tmp_path / "journal_root"))
    monkeypatch.setattr(paths, "DATA_DIR", tmp_path / "data")
    monkeypatch.setattr(paths, "LOGS_DIR", tmp_path / "logs")
    monkeypatch.setattr(paths, "CONFIG_DIR", tmp_path / "config")
    monkeypatch.setattr(paths, "CONFIG_FILE", tmp_path / "config" / "config.json")
    monkeypatch.setattr(plugins, "builtin_plugins_dir", lambda: tmp_path / "builtin_empty")
    monkeypatch.delenv("BK_TOOLKIT_ROOT", raising=False)
    plugins.HOOK_CACHE["ts"] = 0.0
    yield {"tmp": tmp_path, "eco": eco}


def _rule(rid, domain, **extra):
    r = {
        "schema": C.SCHEMA_VERSION, "id": rid, "name": rid, "version": "1.0.0",
        "updated_at": "2026-12-25", "author": "unit-test",
        "license": "declarative metadata; see disclaimer", "domains": [domain],
        "category": "custom", "description": "test rule",
        "workflow": {"steps": ["open the page"]},
        "guidance": {"notes": "test guidance"},
    }
    r.update(extra)
    return r


def _write_feed(feed_dir: Path, version="1.0.0", rules=None, pack_id="test-pack"):
    feed_dir.mkdir(parents=True, exist_ok=True)
    (feed_dir / "packs").mkdir(exist_ok=True)
    pack = {
        "kind": "browserkit-site-pack", "schema": C.SCHEMA_VERSION, "id": pack_id,
        "name": "Test Feed Pack", "version": version, "updated_at": "2026-12-25",
        "description": "offline unit test feed", "disclaimer": C.DISCLAIMER_ZH,
        "rules": rules or [_rule("site-example-test", "example.test")],
    }
    fp = feed_dir / "packs" / f"{pack_id}.json"
    raw = (json.dumps(pack, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    fp.write_bytes(raw)
    idx = {
        "kind": "browserkit-site-index", "schema": C.SCHEMA_VERSION, "version": version,
        "packs": [{"id": pack_id, "name": pack["name"], "version": version,
                   "path": f"packs/{pack_id}.json", "sha256": hashlib.sha256(raw).hexdigest()}],
    }
    ip = feed_dir / "index.json"
    ip.write_text(json.dumps(idx, ensure_ascii=False, indent=2), encoding="utf-8")
    return ip, fp


# --------------------------------------------------------------------------- #
# 1. schema validation + matching / lifecycle
# --------------------------------------------------------------------------- #
def test_site_rule_schema_forbids_executable_fields():
    builtin_idx = json.loads((ROOT / "site_rules" / "index.json").read_text(encoding="utf-8"))
    starter = json.loads((ROOT / "site_rules" / "packs" / "starter.json").read_text(encoding="utf-8"))
    assert "DISCLAIMER" in starter.get("disclaimer", "")
    assert sites.validate_pack(starter, expected_id="starter")["ok"] is True
    assert builtin_idx["packs"][0]["sha256"] == hashlib.sha256(
        (ROOT / "site_rules" / "packs" / "starter.json").read_bytes()).hexdigest()

    ok = sites.validate_site_rule(_rule("site-ok", "ok.example"))
    assert ok["ok"] is True, ok["errors"]

    for bad_key in ("script", "eval", "inject", "command", "init_script", "exec"):
        r = _rule("site-bad", "bad.example")
        r[bad_key] = "alert(1)"
        v = sites.validate_site_rule(r)
        assert v["ok"] is False, bad_key
        assert any("forbidden" in e.lower() for e in v["errors"]), v["errors"]

    r = _rule("site-bad-sel", "bad.example", workflow={"steps": ["x"], "selectors": {"a": "javascript:alert(1)"}})
    v = sites.validate_site_rule(r)
    assert v["ok"] is False

    r = _rule("site-bad-dom", "https://bad domain/")
    assert sites.validate_site_rule(r)["ok"] is False

    r = _rule("site-unknown", "ok.example", unknown_top="x")
    assert sites.validate_site_rule(r)["ok"] is False


def test_matching_specificity_and_enable_disable_remove(_isolated_eco_env):
    st = sites.site_status()
    assert st["rules_total"] == 5 and st["builtin_rules"] == 5 and st["rules_enabled"] == 5
    ids = {r["id"] for r in sites.list_site_rules()["rules"]}
    assert {"generic-web", "generic-docs", "wikipedia-org", "github-com", "example-docs-demo"} <= ids

    m = sites.match_site_rule("https://docs.example.com/docs/intro")
    assert m and m["rule"]["id"] == "example-docs-demo"
    # url_patterns 不匹配时跳过该规则
    assert sites.match_site_rule("https://docs.example.com/other") is None
    # 通配符 generic-web 不自动应用，仅 include_generic 时兜底
    assert sites.match_site_rule("https://unknown.invalid/page") is None
    g = sites.match_site_rule("https://unknown.invalid/page", include_generic=True)
    assert g and g["rule"]["id"] == "generic-web"
    assert sites.match_site_rule("https://github.com/a/b")["rule"]["id"] == "github-com"

    # 本地规则：默认禁用，启用后才参与匹配；精确域名比通配符更具体
    wild = _rule("site-wild-example", "*.example.test", domains=["*.example.test"])
    exact = _rule("site-docs-example", "docs.example.test", domains=["docs.example.test"])
    assert sites.install_site_rule(wild)["ok"] and sites.install_site_rule(exact)["ok"]
    assert sites.match_site_rule("https://docs.example.test/x") is None
    assert sites.enable_rule("site-wild-example")["ok"] and sites.enable_rule("site-docs-example")["ok"]
    m = sites.match_site_rule("https://docs.example.test/x")
    assert m and m["rule"]["id"] == "site-docs-example"
    assert sites.disable_rule("site-docs-example")["ok"]
    m = sites.match_site_rule("https://docs.example.test/x")
    assert m and m["rule"]["id"] == "site-wild-example"

    # 禁用/启用内置规则
    assert sites.disable_rule("wikipedia-org")["ok"]
    assert sites.match_site_rule("https://en.wikipedia.org/wiki/A") is None
    # 移除内置规则的本地覆盖：清掉禁用状态并恢复内置规则为启用
    rm = sites.remove_rule("wikipedia-org", yes=True)
    assert rm["ok"] is True and rm.get("restored_builtin") is True
    assert sites.match_site_rule("https://en.wikipedia.org/wiki/A")["rule"]["id"] == "wikipedia-org"

    assert sites.remove_rule("site-wild-example")["code"] == "CONFIRM_REQUIRED"
    assert sites.remove_rule("site-wild-example", yes=True)["ok"]


# --------------------------------------------------------------------------- #
# 2. runtime application after navigation
# --------------------------------------------------------------------------- #
def test_apply_after_nav_waits_and_probes(_isolated_eco_env):
    rule = _rule(
        "site-example-test", "example.test",
        wait={"ready_selectors": ["main.ready"], "wait_until": "networkidle", "settle_ms": 5, "timeout_ms": 2000},
        workflow={"steps": ["wait main"], "selectors": {"main": "main.ready"}, "pagination": "a.next",
                  "download_hint": "a[download]", "extraction_hint": "article"},
        probes=[{"id": "cookie-banner", "kind": "consent", "selectors": ["#cookie"], "hint": "cookie consent",
                 "severity": "info"}],
        pacing={"min_interval_ms": 800, "scroll_steps": 3},
    )
    assert sites.install_site_rule(rule, enabled=True)["ok"]

    class FakePage:
        def __init__(self):
            self.calls = []
            self.eval_payload = None

        async def wait_for_load_state(self, state, timeout=0):
            self.calls.append(("load_state", state, timeout))

        async def wait_for_selector(self, sel, state="attached", timeout=0):
            self.calls.append(("selector", sel, timeout))
            if sel != "main.ready":
                raise TimeoutError("nope")

        async def evaluate(self, script, payload):
            self.eval_payload = payload
            return [{"id": "cookie-banner", "kind": "consent", "hint": "cookie consent", "severity": "info"}]

    class FakeSession:
        runtime_mode = "heavy"
        page = FakePage()

    fake = FakeSession()
    info = asyncio.run(sites.apply_after_nav(fake, "https://example.test/docs/start"))
    assert info and info["id"] == "site-example-test"
    assert info["wait"]["ok"] is True and info["wait"]["selector"] == "main.ready"
    assert info["wait"]["load_state"]["ok"] is True
    assert info["wait"]["settle_ms"] == 5
    assert any(c[0] == "selector" and c[1] == "main.ready" for c in fake.page.calls)
    assert info["matched_probes"] and info["matched_probes"][0]["id"] == "cookie-banner"
    assert fake.page.eval_payload and fake.page.eval_payload[0]["id"] == "cookie-banner"
    assert info["selectors"] == {"main": "main.ready"}
    assert info["pagination"] == "a.next"
    assert info["extraction_hint"] == "article"
    assert "不绕过" in info["disclaimer"] and "验证码" in info["disclaimer"]

    # context_summary 静态上下文：复用 applied（wait / matched_probes）
    ctx = sites.site_context("https://example.test/another", mode="lite", applied=info)
    assert ctx["id"] == "site-example-test"
    assert "wait" in ctx and ctx["wait"]["ok"] is True
    assert ctx["matched_probes"][0]["id"] == "cookie-banner"
    # 不同站点的 applied 不会被复用
    ctx2 = sites.site_context("https://example.test/x", mode="lite", applied={**info, "id": "other"})
    assert "wait" not in ctx2

    # 规则超时也不抛异常（快速失败，bounded）
    class SlowPage(FakePage):
        async def wait_for_selector(self, sel, state="attached", timeout=0):
            await asyncio.sleep(0.01)
            raise TimeoutError("late")

    class SlowSession:
        runtime_mode = "eco"
        page = SlowPage()

    rule2 = _rule("site-slow-test", "slow.test",
                  wait={"ready_selectors": ["main.never"], "settle_ms": 0, "timeout_ms": 120})
    assert sites.install_site_rule(rule2, enabled=True)["ok"]
    info2 = asyncio.run(sites.apply_after_nav(SlowSession(), "https://slow.test/"))
    assert info2["wait"]["ok"] is False and "error" in info2["wait"]


# --------------------------------------------------------------------------- #
# 3. feed sync / tamper / update / rollback
# --------------------------------------------------------------------------- #
def test_feed_sync_remote_requires_confirmation_without_network(_isolated_eco_env):
    res = sites.sync_feeds(feed_url="https://example.invalid/index.json", yes=False)
    assert res["ok"] is False and res["code"] == "CONFIRM_REQUIRED"
    res2 = sites.pack_import("https://example.invalid/pack.json", yes=False)
    assert res2["ok"] is False and res2["code"] == "CONFIRM_REQUIRED"


def test_feed_add_preview_sync_update_enable_and_rollback(_isolated_eco_env):
    tmp = _isolated_eco_env["tmp"]
    feed_dir = tmp / "feed"
    index, pack_file = _write_feed(feed_dir, version="1.0.0", rules=[
        _rule("site-example-test", "example.test", description="v1 rule"),
    ])
    add = sites.feed_add(str(index), name="local-test")
    assert add["ok"] is True
    feed_list = sites.feed_list()
    assert len(feed_list["feeds"]) == 1 and feed_list["feeds"][0]["name"] == "local-test"

    # 预览（本地 feed）不落地
    prev = sites.sync_feeds(yes=False)
    assert prev["ok"] is True and prev.get("dry_run") is True
    assert site_ids() == set()

    # 同步：新规则默认禁用
    synced = sites.sync_feeds(yes=True, enable=False)
    assert synced["ok"] is True, synced
    assert "site-example-test" in site_ids()
    r = sites.inspect_site_rule("site-example-test")
    assert r["ok"] and r["enabled"] is False and r["rule"]["description"] == "v1 rule"

    # 启用后更新 v2：保留启用状态并刷新内容；新规则仍默认禁用
    assert sites.enable_rule("site-example-test")["ok"]
    index2, pack_file2 = _write_feed(feed_dir, version="1.0.1", rules=[
        _rule("site-example-test", "example.test", version="1.0.1", description="v2 rule",
              wait={"ready_selectors": ["main.v2"], "settle_ms": 20}),
        _rule("site-new-test", "new.test", description="new in v2"),
    ])
    synced2 = sites.sync_feeds(yes=True, enable=False)
    assert synced2["ok"] is True, synced2
    assert sites.inspect_site_rule("site-example-test")["rule"]["description"] == "v2 rule"
    assert sites.inspect_site_rule("site-example-test")["enabled"] is True
    assert sites.inspect_site_rule("site-new-test")["enabled"] is False

    # rollback 回滚到 v1：新规则被移除，旧内容与启用状态恢复
    rb = sites.rollback_last_sync(yes=True)
    assert rb["ok"] is True, rb
    assert sites.inspect_site_rule("site-example-test")["rule"]["description"] == "v1 rule"
    assert sites.inspect_site_rule("site-example-test")["enabled"] is True
    assert "site-new-test" not in site_ids()

    # 篡改 pack（不更新 index sha）：拒绝且旧规则不受影响
    index3, pack_file3 = _write_feed(feed_dir, version="1.0.2", rules=[
        _rule("site-example-test", "example.test", version="1.0.2", description="tampered"),
    ])
    raw = json.loads(pack_file3.read_text(encoding="utf-8"))
    raw["rules"][0]["description"] = "tampered-after-hash"
    pack_file3.write_text(json.dumps(raw, ensure_ascii=False, indent=2), encoding="utf-8")
    tampered = sites.sync_feeds(yes=True, force=True)
    assert tampered["ok"] is False and any("sha256 mismatch" in e for e in tampered["errors"])
    assert sites.inspect_site_rule("site-example-test")["rule"]["description"] == "v1 rule"


def site_ids():
    return {r["id"] for r in sites.list_site_rules()["rules"] if r["source"] != "builtin"}


# --------------------------------------------------------------------------- #
# 4. local non-private feedback -> proposal -> review -> export/import
# --------------------------------------------------------------------------- #
def test_feedback_collect_is_non_private_and_incremental(_isolated_eco_env):
    root = journal.journal_root()
    root.mkdir(parents=True, exist_ok=True)
    day = time.strftime("%Y-%m-%d")
    now = time.time()
    entries = [
        {"ts": now - 5, "url": "https://shop.example.test/products/123?token=SECRET123",
         "action": "adaptive_click", "ok": False, "code": "ADAPTIVE_LOW_CONFIDENCE",
         "error": "low confidence", "summary": {"page_title": "TOP SECRET TITLE"}},
        {"ts": now - 4, "url": "https://shop.example.test/cart?session=SECRET456",
         "action": "wait_clear", "ok": False, "error": "challenge detected"},
        {"ts": now - 3, "url": "https://other.example.test/private?q=SECRET789",
         "action": "snapshot", "ok": True},
        {"ts": now - 2, "action": "no_url"},
    ]
    jf = root / f"{day}.jsonl"
    jf.write_text("\n".join(json.dumps(e, ensure_ascii=False) for e in entries) + "\n", encoding="utf-8")

    dry = feedback.collect_from_journal(days=14, dry_run=True)
    assert dry["ok"] and dry["scanned_entries"] == 3 and dry["hosts"] == 2

    res = feedback.collect_from_journal(days=14)
    assert res["ok"] and res["scanned_entries"] == 3 and res["total_hosts"] == 2
    sig = json.loads(feedback._signals_path().read_text(encoding="utf-8"))
    shop = sig["hosts"]["shop.example.test"]
    assert shop["low_adaptive"] == 1 and shop["challenge_signals"] >= 2
    assert shop["fail_codes"].get("ADAPTIVE_LOW_CONFIDENCE") == 1
    raw = json.dumps(sig, ensure_ascii=False)
    for secret in ("SECRET123", "SECRET456", "SECRET789", "TOP SECRET TITLE", "/products/123"):
        assert secret not in raw

    # 增量：第二次不重复计数
    again = feedback.collect_from_journal(days=14)
    assert again["scanned_entries"] == 0
    sig2 = json.loads(feedback._signals_path().read_text(encoding="utf-8"))
    assert sig2["hosts"]["shop.example.test"]["samples"] == shop["samples"]

    # 人工反馈同样脱敏 URL 与路径
    fb = feedback.feedback_add("shop.example.test", "selector_broken",
                               note="button changed at https://shop.example.test/p?token=SECRET999",
                               details={"selector": "button.buy", "page_url": "https://shop.example.test/a?x=1",
                                        "cookie": "should-be-dropped"})
    assert fb["ok"] is True
    items = feedback.list_feedback(site="shop.example.test")
    assert isinstance(items, list) and len(items) == 1
    fb_raw = json.dumps(items, ensure_ascii=False)
    assert "SECRET999" not in fb_raw and "/a?x=1" not in fb_raw and "should-be-dropped" not in fb_raw


def test_proposal_lifecycle_review_export_import(_isolated_eco_env, monkeypatch):
    tmp = _isolated_eco_env["tmp"]
    feedback.feedback_add("shop.example.test", "selector_broken", note="buy button moved",
                          details={"selector": "button.buy"})
    # 触发一条 low-confidence 本地统计
    root = journal.journal_root()
    root.mkdir(parents=True, exist_ok=True)
    now = time.time()
    (root / f"{time.strftime('%Y-%m-%d')}.jsonl").write_text(
        json.dumps({"ts": now - 1, "url": "https://shop.example.test/x", "action": "adaptive_click",
                    "ok": False, "code": "ADAPTIVE_LOW_CONFIDENCE"}) + "\n", encoding="utf-8")
    feedback.collect_from_journal(days=14)

    prop = feedback.propose(
        "shop.example.test",
        title="shop adaptation draft",
        sets={"wait.settle_ms": 250, "wait.ready_selectors": ["main.ready"],
              "workflow.steps": ["wait for main.ready", "snapshot list"],
              "workflow.selectors": {"buy": "button.buy"},
              "guidance.notes": "local adaptation for own data"},
        note="derived from local non-private signals",
    )
    assert prop["ok"] is True, prop
    pid = prop["proposal"]
    detail = feedback.inspect_proposal(pid)
    assert detail["ok"] and detail["status"] == "draft"
    pr = detail["rule"]
    assert pr["wait"]["settle_ms"] == 250 and pr["workflow"]["selectors"]["buy"] == "button.buy"
    assert detail["evidence"]["signal"]["low_adaptive"] == 1
    assert "免责声明" in detail["disclaimer"]["zh"] and "DISCLAIMER" in detail["disclaimer"]["en"]

    # 未审核通过不可导出
    blocked = feedback.export_proposal(pid)
    assert blocked["ok"] is False and blocked["code"] == "PROPOSAL_NOT_APPROVED"

    # edit 修订
    ed = feedback.edit_proposal(pid, sets={"wait.timeout_ms": 4000}, note="tune timeout")
    assert ed["ok"] is True and ed["rule"]["wait"]["timeout_ms"] == 4000

    # 非法提案（可执行字段）被拒绝并标记 needs_fix；不能审批通过
    bad = feedback.propose("bad.example.test", sets={"script": "alert(1)"})
    assert bad["ok"] is False and bad["code"] == "PROPOSAL_INVALID"
    bad_pid = bad["proposal"]
    assert feedback.inspect_proposal(bad_pid)["status"] == "needs_fix"
    rej_bad = feedback.review_proposal(bad_pid, approve=True)
    assert rej_bad["ok"] is False
    assert feedback.review_proposal(bad_pid, approve=False, note="invalid")["ok"] is True

    # approve -> 安装并启用本地规则
    app = feedback.review_proposal(pid, approve=True, note="looks safe")
    assert app["ok"] is True, app
    inst = sites.inspect_site_rule(prop["rule"])
    assert inst["ok"] and inst["enabled"] is True and inst["source"] == "proposal"
    m = sites.match_site_rule("https://shop.example.test/item")
    assert m and m["rule"]["id"] == prop["rule"]
    # 已批准提案不可再次编辑
    assert feedback.edit_proposal(pid, sets={"wait.settle_ms": 1})["ok"] is False

    # 导出 pack
    exp = feedback.export_proposal(pid, out=str(tmp / "exported-pack.json"))
    assert exp["ok"] is True
    pack = json.loads((tmp / "exported-pack.json").read_text(encoding="utf-8"))
    assert pack["kind"] == "browserkit-site-pack" and pack["rules"][0]["id"] == prop["rule"]
    assert pack.get("disclaimer")
    assert sites.validate_pack(pack)["ok"] is True

    # 导入全新生态目录：默认禁用，启用后匹配；force 覆盖
    other_home = tmp / "other_eco"
    monkeypatch.setenv("BK_ECO_HOME", str(other_home))
    assert sites.match_site_rule("https://shop.example.test/item") is None
    imp = sites.pack_import(str(tmp / "exported-pack.json"), yes=True, enable=False)
    assert imp["ok"] is True, imp
    assert sites.match_site_rule("https://shop.example.test/item") is None
    assert sites.enable_rule(prop["rule"])["ok"]
    assert sites.match_site_rule("https://shop.example.test/item")["rule"]["id"] == prop["rule"]
    # 再导入（force）覆盖后仍保持原启用状态
    imp2 = sites.pack_import(str(tmp / "exported-pack.json"), yes=True, force=True)
    assert imp2["ok"] is True
    assert sites.inspect_site_rule(prop["rule"])["enabled"] is True


def test_eco_status_and_disclaimer(_isolated_eco_env):
    st = feedback.eco_status()
    assert st["ok"] is True
    assert st["site_rules"]["enabled"] == 5
    assert "免责声明" in st["disclaimer"]["zh"] and "DISCLAIMER" in st["disclaimer"]["en"]
    d = C.disclaimer()
    assert "DISCLAIMER" in d["en"] and "免责声明" in d["zh"]
    for must in ("CAPTCHA", "访问控制", "付费墙", "风控", "限流", "凭据"):
        assert must in d["zh"] or must in d["en"], must
    assert d.get("prohibited") and d.get("remote_policy")


# --------------------------------------------------------------------------- #
# 5. unified manager + report + MCP + CLI parser
# --------------------------------------------------------------------------- #
def test_unified_manager_and_report(_isolated_eco_env):
    tmp = _isolated_eco_env["tmp"]
    pkg = tmp / "pkg"
    sc = plugins.scaffold("mgr-sample", kind="script", out=str(pkg), description="test")
    assert sc["ok"] is True
    inst = plugins.install(str(pkg))
    assert inst["ok"] is True and inst.get("installed") is True

    ov = manager.overview()
    assert ov["ok"] is True
    by_type = ov["management"]["by_type"]
    assert by_type["site-rule"] == 5 and by_type["plugin"] == 1

    plist = manager.list_all(kind="plugin")
    assert [r["id"] for r in plist["items"]] == ["mgr-sample"]
    assert plist["items"][0]["type"] == "plugin" and plist["items"][0]["managed_by"] == "plugin"
    assert manager.list_all(kind="site")["items"][0]["type"] == "site-rule"
    show = manager.show("mgr-sample")
    assert show["ok"] is True and show.get("id") == "mgr-sample"
    assert show["type"] == "plugin" and show["managed_by"] == "plugin"

    assert manager.enable("mgr-sample")["ok"] is True
    assert manager.disable("mgr-sample")["ok"] is True

    # 站点规则是全局的，attach/detach 不适用
    att = manager.attach("example-docs-demo", "work")
    assert att["ok"] is False and att["code"] == "SITE_RULE_GLOBAL"
    # 站点规则可通过统一接口禁用/启用（等价于 bk site disable/enable）
    assert manager.disable("example-docs-demo")["ok"] is True
    assert manager.enable("example-docs-demo")["ok"] is True

    # 未知项
    assert manager.show("does-not-exist")["code"] == "NOT_FOUND"
    assert manager.enable("does-not-exist")["ok"] is False

    h = manager.health()
    assert h["ok"] is True and h["score"] == 100 and h["errors"] == []

    rep = manager.render_report(out=str(tmp / "report.html"))
    assert rep["ok"] is True
    html = Path(rep["report"]).read_text(encoding="utf-8")
    assert "<script" not in html.lower() and "http://" not in html and "https://" not in html
    assert "DISCLAIMER" in html and "mgr-sample" in html and "site-rule" in html

    assert manager.remove("mgr-sample")["code"] == "CONFIRM_REQUIRED"
    assert manager.remove("mgr-sample", yes=True)["ok"] is True
    assert manager.list_all(kind="plugin")["items"] == []
    # 站点规则仍受管，不受插件移除影响
    assert manager.show("example-docs-demo")["ok"] is True


def test_mcp_manage_and_ecosystem_tools(_isolated_eco_env):
    def call(name, args):
        return mcp_server.call_tool(name, args)

    res = call("browser_manage", {"action": "overview"})
    assert res["ok"] is True and res["management"]["by_type"]["site-rule"] == 5
    res = call("browser_manage", {"action": "list", "type": "site"})
    assert res["ok"] is True and len(res["items"]) == 5
    res = call("browser_manage", {"action": "health"})
    assert res["ok"] is True and res["score"] == 100
    res = call("browser_manage", {"action": "report"})
    assert res["ok"] is True and Path(res["report"]).exists()
    res = call("browser_manage", {"action": "disclaimer"})
    assert res["ok"] is True and "DISCLAIMER" in res["disclaimer"]["en"] and "免责声明" in res["disclaimer"]["zh"]

    res = call("browser_ecosystem", {"action": "status"})
    assert res["ok"] is True and res["site_rules"]["enabled"] == 5
    res = call("browser_ecosystem", {"action": "site_match", "url": "https://docs.example.com/docs/x"})
    assert res["ok"] is True and res["matches"][0]["id"] == "example-docs-demo"
    res = call("browser_ecosystem", {"action": "site_validate", "rule": _rule("site-mcp-test", "mcp.test")})
    assert res["ok"] is True
    res = call("browser_ecosystem", {"action": "site_install", "rule": _rule("site-mcp-test", "mcp.test")})
    assert res["ok"] is True
    res = call("browser_ecosystem", {"action": "site_enable", "id": "site-mcp-test"})
    assert res["ok"] is True
    res = call("browser_ecosystem", {"action": "site_remove", "id": "site-mcp-test"})
    assert res["ok"] is False and res["code"] == "CONFIRM_REQUIRED"
    res = call("browser_ecosystem", {"action": "site_remove", "id": "site-mcp-test", "yes": True})
    assert res["ok"] is True

    res = call("browser_ecosystem", {"action": "sync", "feed_url": "https://example.invalid/index.json", "yes": False})
    assert res["ok"] is False and res["code"] == "CONFIRM_REQUIRED"
    res = call("browser_ecosystem", {"action": "disclaimer"})
    assert res["ok"] is True and "DISCLAIMER" in res["disclaimer"]["en"] and "免责声明" in res["disclaimer"]["zh"]

    # propose 后通过 MCP approve -> publish
    p = call("browser_ecosystem", {"action": "propose", "site": "mcp.example.test",
                                   "sets": {"wait.settle_ms": 120}})
    assert p["ok"] is True, p
    pid = p["proposal"]
    a = call("browser_ecosystem", {"action": "approve", "id": pid})
    assert a["ok"] is True, a
    pub = call("browser_ecosystem", {"action": "publish", "id": pid})
    assert pub["ok"] is True and Path(pub["pack"]).exists()


def test_cli_parses_manage_eco_site_commands():
    parser = cli.build_parser()
    cases = [
        ["manage", "overview"], ["manage", "list", "--type", "site"], ["manage", "report"],
        ["eco", "status"], ["eco", "sync", "--yes"], ["eco", "propose", "--site", "x.test", "--set", "wait.settle_ms=200"],
        ["eco", "approve", "p1"], ["eco", "publish", "p1"],
        ["site", "list"], ["site", "match", "https://example.com/docs"], ["site", "validate", "r.json"],
        ["site", "install", "r.json", "--enable"], ["site", "remove", "r1", "--yes"],
    ]
    for argv in cases:
        ns = parser.parse_args(argv)
        assert ns.cmd in ("manage", "eco", "site"), argv
    assert parser.parse_args(["eco", "sync", "--yes"]).yes is True
    assert parser.parse_args(["site", "install", "r.json", "--enable"]).enable is True