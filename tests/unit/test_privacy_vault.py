"""v1.11 隐私引用库（privacy_vault）离线单测。"""
import asyncio
import copy
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from browserkit import daemon, mcp_server, privacy, privacy_vault as pv, runtime  # noqa: E402


@pytest.fixture(autouse=True)
def _isolated_vault(monkeypatch, tmp_path):
    store = {}
    monkeypatch.setattr(privacy.config, "load_runtime", lambda: copy.deepcopy(store))
    monkeypatch.setattr(privacy.config, "save_runtime", lambda doc: store.update(copy.deepcopy(doc)) or doc)
    monkeypatch.delenv("BK_TRUST", raising=False)
    monkeypatch.delenv("BK_TRUST_HIDE", raising=False)
    vp = tmp_path / "privacy_vault.json"
    monkeypatch.setattr(pv, "vault_path", lambda: vp)
    pv._CACHE.update({"key": None, "salt": None, "entries": {}, "locked": False, "enc": "none"})
    yield vp
    pv._CACHE.update({"key": None, "salt": None, "entries": {}, "locked": False, "enc": "none"})


def test_add_list_token_format_and_idempotent():
    raw = "sk-" + "test-1234567890abcdef"
    r = pv.add("api_key", raw, label="openai")
    assert r["ok"] and r["count"] == 1
    e = r["entry"]
    assert e["token"].startswith("<bk:api_key:sk-***:h=")
    assert e["h"] in e["token"] and len(e["h"]) == pv.HASH_HEX
    assert raw not in json.dumps(r, ensure_ascii=False)
    # 同 type + 同值 → 同一个引用
    r2 = pv.add("api_key", raw, label="openai2")
    assert r2["entry"]["h"] == e["h"] and r2["count"] == 1
    assert r2["entry"]["label"] == "openai2"
    ls = pv.list_entries()
    assert ls["count"] == 1 and ls["items"][0]["token"] == e["token"]
    assert raw not in json.dumps(ls, ensure_ascii=False)
    assert ls["items"][0]["category"] == "secrets"
    # 默认格式头保留类型前缀
    assert pv.default_format("email", "alice@example.com") == "***@example.com"
    assert pv.default_format("password", "p@ssw0rd") == "***"


def test_expand_and_runtime_resolve():
    raw = "sk-" + "test-1234567890abcdef"
    e = pv.add("api_key", raw)["entry"]
    assert pv.expand(e["token"]) == raw
    assert pv.expand("Bearer " + e["token"]) == "Bearer " + raw
    assert pv.expand_deep({"A": "x " + e["token"], "B": [e["token"]]}) == {"A": "x " + raw, "B": [raw]}
    assert runtime._resolve_value({"value": e["token"]}) == raw
    with pytest.raises(pv.VaultError) as ei:
        pv.expand("<bk:api_key:sk-***:h=deadbeefcafe>")
    assert ei.value.code == "UNKNOWN_REF"


def test_untrusted_receipt_shows_token_not_raw():
    key = "sk-" + "test-1234567890abcdef"
    pwd = "p@ssw0rd-123"
    mail = "alice@example.com"
    t_key = pv.add("api_key", key)["entry"]["token"]
    t_pwd = pv.add("password", pwd)["entry"]["token"]
    t_mail = pv.add("email", mail)["entry"]["token"]
    res = {
        "ok": True,
        "headers": {"Authorization": "Bearer " + key, "X-Api-Key": key},
        "refs": [
            {"ref": "e1", "role": "textbox", "type": "email", "name": "邮箱", "value": mail},
            {"ref": "e2", "role": "textbox", "type": "password", "name": "密码", "value": pwd},
        ],
        "text": f"你好 {mail}，只在这里出现一次。",
        "password": pwd,
        "token": key,
    }
    out = privacy.apply_action_result(res, action="snapshot")
    blob = json.dumps(out, ensure_ascii=False)
    assert key not in blob and pwd not in blob and mail not in blob
    assert out["headers"]["Authorization"] == "Bearer " + t_key
    assert out["headers"]["X-Api-Key"] == t_key
    assert out["refs"][0]["value"] == t_mail and out["refs"][1]["value"] == t_pwd
    assert t_mail in out["text"]
    assert out["privacy"]["vault"] == 3 and out["privacy"]["redacted"] is True


def test_trust_custom_hide_still_tokens_only_hidden_categories(monkeypatch):
    store = {}
    monkeypatch.setattr(privacy.config, "load_runtime", lambda: copy.deepcopy(store))
    monkeypatch.setattr(privacy.config, "save_runtime", lambda doc: store.update(copy.deepcopy(doc)) or doc)
    key = "sk-" + "test-1234567890abcdef"
    mail = "alice@example.com"
    t_key = pv.add("api_key", key)["entry"]["token"]
    t_mail = pv.add("email", mail)["entry"]["token"]
    privacy.set_trust(enabled=True, hide=["personal"])
    out = privacy.apply_action_result({"token": key, "email": mail, "text": f"{key} / {mail}"}, action="snapshot")
    assert out["token"] == key
    assert out["email"] == t_mail
    assert key in out["text"] and t_mail in out["text"] and t_key not in out["token"]


def test_cookie_container_tokens_known_values():
    sid = "s3cr3t-cookie-value-123"
    t = pv.add("cookie", sid)["entry"]["token"]
    out = privacy.apply_action_result(
        {"cookies": [{"name": "sid", "value": sid, "domain": "example.com", "path": "/"}]},
        action="snapshot",
    )
    assert out["cookies"][0]["name"] == "sid"
    assert out["cookies"][0]["value"] == t


def test_fetch_expands_refs_only_at_runtime(monkeypatch):
    key = "sk-" + "test-1234567890abcdef"
    t = pv.add("api_key", key)["entry"]["token"]
    seen = {}

    def fake_fetch(url, **kw):
        seen.update({"url": url, **kw})
        return {"ok": True, "status": 200, "url": url, "headers": {}, "html_len": 0}

    monkeypatch.setattr(daemon.adaptive, "fetch", fake_fetch)
    r = asyncio.run(daemon._handle_fetch({
        "url": "http://example.test/api",
        "headers": {"Authorization": "Bearer " + t},
        "params": {"k": t},
        "json_body": {"k": t},
    }))
    assert r.get("ok") is True
    assert seen["headers"]["Authorization"] == "Bearer " + key
    assert seen["params"]["k"] == key and seen["json_body"]["k"] == key
    assert key not in json.dumps(r, ensure_ascii=False)
    bad = asyncio.run(daemon._handle_fetch({"url": "http://example.test/", "headers": {"X": "<bk:api_key:sk-***:h=deadbeefcafe>"}}))
    assert bad.get("ok") is False and bad.get("code") == "UNKNOWN_REF"


def test_url_query_and_unknown_ref():
    key = "sk-" + "test-1234567890abcdef"
    t = pv.add("api_key", key)["entry"]["token"]
    out = privacy.apply_action_result({"url": "https://example.com/p?token=" + key + "&x=1"}, action="snapshot")
    assert key not in out["url"] and t.replace(":", "%3A").replace("<", "%3C").replace(">", "%3E") in out["url"] or t in out["url"]
    # 未入库的值仍是 ***
    out2 = privacy.apply_action_result({"token": "not-in-vault"}, action="snapshot")
    assert out2["token"] == "***"


def test_antileak_placeholder_and_mcp_tool():
    snap = pv.antileak_snapshot()
    assert snap["enabled"] is False
    assert "origin_binding" in snap["hooks"] and "ttl" in snap["hooks"]
    t = next(x for x in mcp_server.TOOLS if x.get("name") == "browser_privacy")
    props = t["inputSchema"]["properties"]
    assert set(props["action"]["enum"]) == {"list", "status", "add", "remove", "clear", "inject"}
    assert "ref" in props and "target" in props and "value_env" in props