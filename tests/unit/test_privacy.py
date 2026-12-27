"""v1.10 信任模式 / 隐私过滤 / 自动注入摘要 离线单测（不启动浏览器）。"""
import copy
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from browserkit import downloader, modes, privacy, session  # noqa: E402


def _mock_runtime(monkeypatch, store):
    monkeypatch.setattr(privacy.config, "load_runtime", lambda: copy.deepcopy(store))
    monkeypatch.setattr(privacy.config, "save_runtime", lambda doc: store.update(copy.deepcopy(doc)) or doc)
    monkeypatch.delenv("BK_TRUST", raising=False)
    monkeypatch.delenv("BK_TRUST_HIDE", raising=False)


def test_trust_default_is_untrusted_and_hides_all(monkeypatch):
    store = {}
    _mock_runtime(monkeypatch, store)
    p = privacy.load_policy()
    assert p["enabled"] is False and p["source"] == "default"
    assert p["hide"] == list(privacy.CATEGORY_ORDER)
    d = privacy.describe()
    assert d["ok"] and not d["trusted"] and d["visible"] == []
    assert all(c["hidden"] for c in d["categories"])
    assert privacy.blocks_export() is True
    out = privacy.apply_action_result({"ok": True, "token": "sk-abc", "cookie": "sid=1"})
    assert out["token"] == "***" and out["cookie"] == "***"
    assert out["privacy"]["redacted"] is True and out["privacy"]["trusted"] is False


def test_trust_on_off_and_custom_hide(monkeypatch):
    store = {}
    _mock_runtime(monkeypatch, store)
    r = privacy.set_trust(enabled=True, hide=[])
    assert r["saved"] == {"enabled": True, "hide": []}
    assert privacy.load_policy()["hide"] == [] and privacy.blocks_export() is False
    r = privacy.set_trust(enabled=True, hide="personal,payment")
    assert r["saved"]["hide"] == ["personal", "payment"]
    assert privacy.load_policy()["hide"] == ["personal", "payment"]
    # 关闭后即使保存了自定义 hide，实际生效仍是全部隐藏
    r = privacy.set_trust(enabled=False)
    assert r["saved"]["enabled"] is False
    assert privacy.load_policy()["hide"] == list(privacy.CATEGORY_ORDER)
    # 非法类别报错
    try:
        privacy.set_trust(enabled=True, hide="nope")
        assert False, "should raise"
    except ValueError as e:
        assert "nope" in str(e)
    # 环境变量覆盖
    monkeypatch.setenv("BK_TRUST", "1")
    monkeypatch.setenv("BK_TRUST_HIDE", "secrets")
    p = privacy.load_policy()
    assert p["enabled"] is True and p["hide"] == ["secrets"] and "env" in p["source"]


def test_untrusted_masks_secrets_pii_forms_urls(monkeypatch):
    _mock_runtime(monkeypatch, {})
    res = {
        "ok": True,
        "url": "https://example.com/search?q=hello&token=abc&id=1#frag",
        "cookies": [
            {"name": "sid", "value": "s3cr3t", "domain": "example.com", "path": "/", "httpOnly": True},
        ],
        "refs": [
            {"ref": "e1", "role": "textbox", "type": "email", "name": "邮箱", "value": "alice@example.com"},
            {"ref": "e2", "role": "textbox", "type": "password", "name": "密码", "value": "p@ssw0rd"},
        ],
        "text": "联系 alice@example.com / 13812345678 / 110105199001011234，卡号 4111 1111 1111 1111",
        "headers": {"Authorization": "Bearer " + "sk-" + "abcdefghijklmnopqrstuvwxyz", "X-Api-Key": "k-123"},
        "localStorage": {"theme": "dark", "token": "ls-secret"},
        "note": "Cookie: sid=abc; theme=dark",
    }
    out = privacy.apply_action_result(res, action="snapshot")
    assert out["url"] == "https://example.com/search?q=%2A%2A%2A&token=%2A%2A%2A&id=%2A%2A%2A"
    assert out["cookies"][0]["name"] == "sid" and out["cookies"][0]["value"] == "***"
    assert out["cookies"][0]["domain"] == "example.com"
    assert out["refs"][0]["value"] == "***" and out["refs"][1]["value"] == "***"
    assert "alice@example.com" not in out["text"] and "13812345678" not in out["text"]
    assert "110105199001011234" not in out["text"] and "4111 1111 1111 1111" not in out["text"]
    assert out["headers"]["Authorization"] == "***" and out["headers"]["X-Api-Key"] == "***"
    assert out["localStorage"] == "***" or (isinstance(out["localStorage"], dict) and all(v == "***" for v in out["localStorage"].values()))
    assert "sid=abc" not in out["note"] and "***" in out["note"]
    assert out["privacy"]["redacted"] is True


def test_trusted_custom_hide_keeps_secrets_but_masks_personal(monkeypatch):
    store = {}
    _mock_runtime(monkeypatch, store)
    privacy.set_trust(enabled=True, hide=["personal", "payment"])
    res = {
        "url": "https://example.com/p?q=hello",
        "cookies": [{"name": "sid", "value": "s3cr3t", "domain": "example.com"}],
        "email": "alice@example.com",
        "text": "mail alice@example.com card 4111 1111 1111 1111",
        "token": "tok-123",
    }
    out = privacy.apply_action_result(res, action="snapshot")
    assert "q=hello" in out["url"]
    assert out["cookies"][0]["value"] == "s3cr3t"
    assert out["token"] == "tok-123"
    assert out["email"] == "***"
    assert "alice@example.com" not in out["text"] and "4111 1111 1111 1111" not in out["text"]


def test_trusted_all_visible_no_redaction(monkeypatch):
    store = {}
    _mock_runtime(monkeypatch, store)
    privacy.set_trust(enabled=True, hide=[])
    res = {"url": "https://example.com/?q=1&token=t", "cookies": [{"name": "sid", "value": "x", "domain": "e"}],
           "password": "pw", "text": "a@b.com"}
    out = privacy.apply_action_result(res, action="snapshot")
    assert out == res and "privacy" not in out


def test_export_blocked_untrusted_and_allowed_trusted(monkeypatch):
    store = {}
    _mock_runtime(monkeypatch, store)
    res = privacy.apply_action_result({"ok": True, "path": "x"}, action="export_state", profile="p")
    assert res["ok"] is False and res["code"] == "TRUST_REQUIRED" and res["next_action"]["action"] == "trust"
    res = privacy.apply_action_result({"ok": True, "path": "x"}, action="export_cookies", profile="p")
    assert res["code"] == "TRUST_REQUIRED"
    privacy.set_trust(enabled=True, hide=[])
    out = privacy.apply_action_result({"ok": True, "path": "x"}, action="export_state", profile="p")
    assert out == {"ok": True, "path": "x"}


def test_eval_cookie_storage_result_hidden(monkeypatch):
    _mock_runtime(monkeypatch, {})
    # v1.25：按结果内容脱敏（Cookie 名/值对只替换值），不匹配 JS 源码关键字
    out = privacy.apply_action_result({"ok": True, "result": "sid=abc; theme=dark"}, action="eval",
                                      params={"script": "() => document.cookie"})
    assert out["result"] == "sid=***; theme=dark" and out["privacy"]["redacted"] is True
    # 同回执其他字段仍需脱敏，不能因 result 被隐藏就跳过
    out = privacy.apply_action_result(
        {"ok": True, "result": "s", "blockers": [{"text": "go alice@example.com"}]},
        action="eval", params={"script": "() => localStorage.getItem('s')"},
        eval_context={"cookie_names": [], "secret_values": ["s"]})
    assert out["result"] == "***" and "alice@example.com" not in out["blockers"][0]["text"]
    assert "***" in out["blockers"][0]["text"]
    # 普通 eval 不整段隐藏，但字符串里的密钥/邮箱仍按模式脱敏
    out = privacy.apply_action_result({"ok": True, "result": {"email": "a@b.com", "token": "sk-" + "1234567890abcdef"}},
                                      action="eval", params={"script": "() => ({email: 1})"})
    assert out["result"]["email"] == "***" and out["result"]["token"] == "***"


def test_eval_redaction_is_content_based_not_source_keyword(monkeypatch):
    _mock_runtime(monkeypatch, {})
    ctx = {"cookie_names": ["secret_cookie"], "secret_values": ["SECRETVALUE123"]}
    # 绕过源码关键字（document['coo'+'kie']）仍按结果值脱敏
    out = privacy.apply_action_result({"ok": True, "result": "secret_cookie=SECRETVALUE123"}, action="eval",
                                      params={"script": "document['coo'+'kie']"}, eval_context=ctx)
    assert "SECRETVALUE123" not in out["result"] and "secret_cookie=***" == out["result"]
    # 正常 document.cookie 同样不回显明文
    out = privacy.apply_action_result({"ok": True, "result": "secret_cookie=SECRETVALUE123"}, action="eval",
                                      params={"script": "document.cookie"}, eval_context=ctx)
    assert "SECRETVALUE123" not in out["result"]
    # 不误伤：长度/切片等普通结果保持原样
    out = privacy.apply_action_result({"ok": True, "result": 0}, action="eval",
                                      params={"script": "localStorage.length"}, eval_context=ctx)
    assert out["result"] == 0
    out = privacy.apply_action_result({"ok": True, "result": "sec"}, action="eval",
                                      params={"script": "document.cookie.slice(0,3)"}, eval_context=ctx)
    assert out["result"] == "sec"


def test_sniff_summary_preserves_place_metadata():
    dom = {
        "url": "https://example.com/watch",
        "title": "示例",
        "media": [{"url": "https://cdn.example.com/clip.mp4?token=x", "tag": "video",
                   "place": {"area": "main", "selector": "video:nth-of-type(1)", "playing": True,
                             "duration_s": 93.2, "width": 1920, "height": 1080}}],
        "links": [], "images": [], "resources": [],
    }
    s = downloader.summarize_resources([], dom, max_top=1)
    top = s["top"][0]
    assert top["format"] == "mp4" and top["kind"] == "video"
    assert top["place"]["selector"] == "video:nth-of-type(1)" and top["place"]["playing"] is True
    assert top["place"]["duration_s"] == 93.2 and top["place"]["width"] == 1920


def test_mcp_exposes_browser_trust():
    from browserkit import mcp_server
    t = next(x for x in mcp_server.TOOLS if x.get("name") == "browser_trust")
    props = t["inputSchema"]["properties"]
    assert set(props["action"]["enum"]) == {"show", "list", "on", "off", "set"}
    assert set(props["hide"]["items"]["enum"]) == set(privacy.CATEGORY_ORDER)


def test_modes_have_inject_budgets_and_fit_context():
    eco, lite, heavy = modes.get_mode("eco"), modes.get_mode("lite"), modes.get_mode("heavy")
    assert eco["inject"]["max_bytes"] <= lite["inject"]["max_bytes"] <= heavy["inject"]["max_bytes"]
    assert eco["media_sniff"]["max_frames"] == 0 and lite["media_sniff"]["max_frames"] == 1
    big = {"page_state": {"url": "https://x.test/"}, "trust": {"enabled": False},
           "net_digest": {"requests": 10, "failed": 1, "apis": [{"m": "GET", "path": "/api/" + "x" * 200}] * 5},
           "media_sniff": {"total": 9, "top": [{"id": f"id{i}", "url": "https://x.test/" + "a" * 300,
                                                "label": "label" * 20} for i in range(6)]},
           "blockers": [{"type": "cookie_consent", "text": "long" * 60}] * 4}
    out = session._fit_auto_context(dict(big), 1024)
    size = session._json_size(out)
    assert size <= 1024 or "top" not in (out.get("media_sniff") or {})
    assert "apis" not in (out.get("net_digest") or {}) or size <= 1024