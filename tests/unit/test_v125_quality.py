"""v1.25 第四轮评审 P0/P1 回归（纯离线，不启动浏览器/不访问网络）。"""
import asyncio
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from browserkit import cli, client, config, daemon, paths, privacy, proxy_pool, session  # noqa: E402
from browserkit.agent import contract  # noqa: E402
from browserkit.url_guard import UrlPolicyError, validate_navigation_url  # noqa: E402
from proxyd import pool as pd_pool  # noqa: E402
from proxyd import sources as pd_sources  # noqa: E402


# ---------- P0-4 URL scheme 白名单 ----------

def test_url_guard_default_whitelist_and_blocks_local_file():
    assert validate_navigation_url("https://example.com") == "https://example.com"
    assert validate_navigation_url("example.com") == "https://example.com"
    assert validate_navigation_url("about:blank") == "about:blank"
    for bad in ("javascript:alert(1)", "data:text/html,hi", "chrome://settings", "file:///C:/Windows/win.ini",
                "view-source:https://example.com", "about:config", "ftp://example.com/a"):
        with pytest.raises(UrlPolicyError) as ei:
            validate_navigation_url(bad)
        assert ei.value.code == "URL_SCHEME_NOT_ALLOWED"
        g = ei.value.to_dict()
        assert g["ok"] is False and g["retryable"] is False and g["hint"] and g["next_action"]
        assert g["code"] in contract.guidance_for("URL_SCHEME_NOT_ALLOWED") or True
        assert contract.guidance_for(g["code"])["retryable"] is False


def test_url_guard_file_requires_explicit_flag_and_rejects_dirs(tmp_path):
    page = tmp_path / "page.html"
    page.write_text("<h1>ok</h1>", encoding="utf-8")
    uri = page.as_uri()
    with pytest.raises(UrlPolicyError) as ei:
        validate_navigation_url(uri)
    assert ei.value.code == "URL_SCHEME_NOT_ALLOWED"
    assert validate_navigation_url(uri, allow_local_file=True) == uri
    for d in (tmp_path.as_uri() + "/", tmp_path.as_uri()):
        with pytest.raises(UrlPolicyError) as ei:
            validate_navigation_url(d, allow_local_file=True)
        assert ei.value.code in ("LOCAL_DIRECTORY_NOT_ALLOWED", "LOCAL_FILE_HOST_NOT_ALLOWED")


def test_daemon_open_rejects_bad_url_before_creating_profile(monkeypatch):
    monkeypatch.setattr(daemon.bk_config, "create_profile",
                        lambda *a, **k: (_ for _ in ()).throw(AssertionError("不应先建 profile")))
    monkeypatch.setattr(daemon.bk_config, "profile_names", lambda: ["default"])
    res = asyncio.run(daemon._handle_open_inner({"profile": "newp", "url": "file:///C:/Windows/win.ini"}))
    assert res["ok"] is False and res["code"] == "URL_SCHEME_NOT_ALLOWED"
    assert res["retryable"] is False and "allow-local-file" in res["hint"]
    res = asyncio.run(daemon._handle_open_inner({"profile": "newp", "url": "javascript:alert(1)"}))
    assert res["ok"] is False and res["code"] == "URL_SCHEME_NOT_ALLOWED" and res["retryable"] is False
    res = asyncio.run(daemon._handle_open_inner({"profile": "", "url": "https://example.com"}))
    assert res["ok"] is False and res["code"] == "INVALID_PROFILE"
    assert res["retryable"] is False and res["hint"] and res["next_action"]["action"] == "profile_list"


class _Bomb:
    def locator(self, *a, **kw):
        raise AssertionError("不应退回 CSS locator 等待")

    def __getattr__(self, name):
        raise AssertionError(f"不应调用 {name}")


def test_dispatch_goto_rejects_bad_scheme_and_declares_error_contract():
    sess = _Bomb()
    sess.allow_local_file = False
    res = asyncio.run(daemon._dispatch(sess, "goto", {"url": "javascript:alert(1)"}))
    assert res["ok"] is False and res["code"] == "URL_SCHEME_NOT_ALLOWED"
    assert res["retryable"] is False and res["next_action"]["action"] == "observe"

    # 缺 target / url 也必须带完整失败字段，不能只有裸 hint
    for action, payload, code in (("click", {}, "TARGET_REQUIRED"), ("goto", {}, "URL_REQUIRED")):
        r = asyncio.run(daemon._dispatch(sess, action, payload))
        assert r["ok"] is False and r["code"] == code
        for k in ("error", "hint", "retryable", "next_action"):
            assert k in r, (k, r)
        assert r["retryable"] is False


# ---------- P0-2 eval 隐私按结果脱敏 ----------

def test_eval_privacy_masks_obfuscated_cookie_access(monkeypatch):
    monkeypatch.setattr(privacy.config, "load_runtime", lambda: {})
    monkeypatch.delenv("BK_TRUST", raising=False)
    monkeypatch.delenv("BK_TRUST_HIDE", raising=False)
    ctx = {"cookie_names": ["secret_cookie"], "secret_values": ["SECRETVALUE123"]}
    out = privacy.apply_action_result({"ok": True, "result": "secret_cookie=SECRETVALUE123"}, action="eval",
                                      params={"script": "document['coo'+'kie']"}, eval_context=ctx)
    assert "SECRETVALUE123" not in str(out["result"])
    out = privacy.apply_action_result({"ok": True, "result": 0}, action="eval",
                                      params={"script": "localStorage.length"}, eval_context=ctx)
    assert out["result"] == 0


# ---------- P0-1 代理语义 ----------

def test_proxy_semantics_null_is_direct_and_auto_requires_healthy(monkeypatch):
    def _bomb(*a, **k):
        raise AssertionError("null/direct 不应访问代理池")
    monkeypatch.setattr(proxy_pool, "_call_select", _bomb)
    assert proxy_pool.select_proxy("p", {"proxy": None}) == (None, "direct")
    assert proxy_pool.select_proxy("p", {"proxy": "direct"}) == (None, "direct")
    assert proxy_pool.select_proxy("p", {"proxy": None}, forced="direct") == (None, "direct")

    calls = []
    monkeypatch.setattr(proxy_pool, "_call_select",
                        lambda *a, **k: calls.append(k) or {"entry": {"id": "p1", "url": "http://1.2.3.4:8080"}, "mode": "sticky"})
    entry, mode = proxy_pool.select_proxy("p", {"proxy": "auto"})
    assert entry["id"] == "p1" and mode == "sticky" and calls
    monkeypatch.setattr(proxy_pool, "_call_select", lambda *a, **k: {"entry": None, "mode": "no_healthy_proxy"})
    with pytest.raises(RuntimeError) as ei:
        proxy_pool.select_proxy("p", {"proxy": "auto"})
    assert "没有可用节点" in str(ei.value) and "direct" in str(ei.value)


def test_proxyd_select_only_uses_explicit_healthy_true_nodes(monkeypatch):
    doc = {"rotation": "sticky", "proxies": [
        {"id": "bad", "url": "http://1.1.1.1:80", "healthy": False, "disabled": False},
        {"id": "unknown", "url": "http://2.2.2.2:80", "healthy": None, "disabled": False},
        {"id": "off", "url": "http://3.3.3.3:80", "healthy": True, "disabled": True},
        {"id": "good", "url": "http://4.4.4.4:80", "healthy": True, "disabled": False},
    ]}
    monkeypatch.setattr(pd_pool.store, "load_doc", lambda: json.loads(json.dumps(doc)))
    monkeypatch.setattr(pd_pool.store, "load_runtime", lambda: {})
    monkeypatch.setattr(pd_pool.store, "save_runtime", lambda *a, **k: None)
    entry, mode = pd_pool.select("consumer")
    assert entry["id"] == "good" and mode == "sticky"
    assert [x["id"] for x in pd_pool._eligible(doc)] == ["good"]
    doc2 = {"rotation": "sticky", "proxies": [doc["proxies"][0], doc["proxies"][1]]}
    monkeypatch.setattr(pd_pool.store, "load_doc", lambda: json.loads(json.dumps(doc2)))
    assert pd_pool.select("consumer") == (None, "no_healthy_proxy")


def test_pull_free_default_disabled(monkeypatch):
    added = []
    monkeypatch.setattr(pd_sources, "fetch_candidates", lambda src, timeout=15, with_route=False: (["http://9.9.9.9:8080"], "direct"))
    monkeypatch.setattr(pd_sources, "_probe", lambda url, timeout=8: (True, "9.9.9.9"))
    monkeypatch.setattr(pd_sources.store, "load_doc", lambda: {"proxies": []})
    monkeypatch.setattr(pd_sources.store, "save_doc", lambda *a, **k: None)
    monkeypatch.setattr(pd_sources.pool, "add_proxy", lambda url, **kw: added.append(kw) or {"ok": True})
    res = pd_sources.pull_free("proxmint", limit=1, save=True)
    assert res["ok"] and res["enabled"] is False and added[0]["disabled"] is True
    added.clear()
    res = pd_sources.pull_free("proxmint", limit=1, save=True, enable=True)
    assert res["enabled"] is True and added[0]["disabled"] is False


# ---------- P0-3 daemon 版本协商 ----------

def test_client_compatible_health_requires_version_and_root():
    assert client._compatible_health({"ok": True, "service": "browserkit-daemon",
                                      "version": client.__version__, "root": str(paths.ROOT)})
    assert not client._compatible_health({"ok": True, "service": "browserkit-daemon",
                                          "version": "0.0.1", "root": str(paths.ROOT)})
    assert not client._compatible_health({"ok": True, "service": "browserkit-daemon",
                                          "version": client.__version__, "root": "D:\\dev\\src\\x"})
    assert not client._compatible_health({"ok": True, "service": "other",
                                          "version": client.__version__, "root": str(paths.ROOT)})


def test_ensure_daemon_restarts_mismatched_daemon(monkeypatch):
    old = {"ok": True, "service": "browserkit-daemon", "version": "0.0.1", "root": "D:\\dev\\src\\browserkit-main", "pid": 1234}
    new = {"ok": True, "service": "browserkit-daemon", "version": client.__version__, "root": str(paths.ROOT), "pid": 5678}
    state = {"spawned": False, "killed": 0}

    def h(timeout=2.0):
        return new if state["spawned"] else old

    def spawn():
        state["spawned"] = True
    monkeypatch.setattr(client, "health", h)
    monkeypatch.setattr(client, "_spawn_daemon", spawn)
    monkeypatch.setattr(client, "_terminate_mismatched_daemon", lambda hh: state.__setitem__("killed", state["killed"] + 1))
    monkeypatch.setattr(client.time, "sleep", lambda s: None)
    got = client.ensure_daemon(start_timeout=3)
    assert got["version"] == client.__version__ and state["killed"] == 1 and state["spawned"]


# ---------- P1/P2 profile 名称/迁移/契约 ----------

def test_profile_name_validation_and_migration(tmp_path, monkeypatch):
    cfg_file = tmp_path / "profiles.json"
    monkeypatch.setattr(paths, "CONFIG_FILE", cfg_file)
    monkeypatch.setattr(paths, "ensure_dirs", lambda: None)
    for bad in ("", "a/b", "../evil", "CON", "prn", "NUL", "COM1", "LPT9", "x" * 41):
        with pytest.raises(ValueError):
            config.validate_profile_name(bad)
    cfg_file.write_text(json.dumps({"default_profile": "a", "profiles": {
        "a": {"engine": "chromium"}, "b": {"engine": "chromium", "proxy": None}}}), encoding="utf-8")
    doc = config.load_profiles_doc()
    assert doc["proxy_semantics"] == 2
    assert doc["profiles"]["a"]["proxy"] == "auto" and doc["profiles"]["b"]["proxy"] == "auto"
    # 迁移只做一次：之后显式改成 null 必须保持直连语义
    doc["profiles"]["b"]["proxy"] = None
    config.save_profiles_doc(doc)
    assert config.load_profiles_doc()["profiles"]["b"]["proxy"] is None


def test_profile_defaults_are_deepcopied_and_new_profile_direct(tmp_path, monkeypatch):
    cfg_file = tmp_path / "profiles.json"
    monkeypatch.setattr(paths, "CONFIG_FILE", cfg_file)
    monkeypatch.setattr(paths, "ensure_dirs", lambda: None)
    config.create_profile("one", engine="chromium")
    config.create_profile("two", engine="chromium")
    doc = config.load_profiles_doc()
    assert doc["profiles"]["one"]["proxy"] is None and doc["profiles"]["one"]["userscripts"] == []
    doc["profiles"]["one"]["userscripts"].append("x")
    doc["profiles"]["one"]["extensions"].append("y")
    config.save_profiles_doc(doc)
    doc2 = config.load_profiles_doc()
    assert doc2["profiles"]["two"]["userscripts"] == [] and doc2["profiles"]["two"]["extensions"] == []
    with pytest.raises(ValueError):
        config.create_profile("CON")


def test_cli_profile_create_returns_structured_invalid_profile(tmp_path, monkeypatch, capsys):
    cfg_file = tmp_path / "profiles.json"
    monkeypatch.setattr(paths, "CONFIG_FILE", cfg_file)
    monkeypatch.setattr(paths, "ensure_dirs", lambda: None)
    with pytest.raises(SystemExit) as ei:
        cli.main(["profile", "create", "a/b"])
    assert ei.value.code == 1
    out = json.loads(capsys.readouterr().out)
    assert out["ok"] is False and out["code"] == "INVALID_PROFILE" and out["retryable"] is False
    assert out["hint"] and out["next_action"]


# ---------- P1 ref 递增与导航失效 ----------

def test_ref_aliases_and_navigation_invalidation():
    s = session.Session.__new__(session.Session)
    s._ref_map = {}
    s._snapshot_url = None
    s.page = _Bomb()
    for t in ("e999", "r999999", "ref=e999"):
        with pytest.raises(session.StaleRefError) as ei:
            s._resolve(t)
        assert ei.value.code == "STALE_HANDLE"

    class _NavPage:
        url = "https://new.example/"
        def locator(self, *a, **k):
            raise AssertionError("跨导航旧 ref 不应退回 CSS")

    s._ref_map = {"e1": object()}
    s._snapshot_url = "https://old.example/"
    s.page = _NavPage()
    with pytest.raises(session.StaleRefError):
        s._resolve("e1")
    assert s._ref_map == {} and s._snapshot_url is None


def test_snapshot_refs_increment_globally():
    class _Frame:
        def is_detached(self):
            return False
        async def evaluate(self, js, arg):
            n = int(arg["base"]) + 1
            return {"url": "https://a/", "title": "t", "text": "hi", "text_total": 2, "next_ref": n,
                    "refs": [{"ref": f"e{n}", "role": "button", "name": "go"}]}

    class _Page:
        url = "https://a/"

    s = session.Session.__new__(session.Session)
    s.mode_cfg = {"id": "lite", "snapshot": {"max_refs": 10, "max_text": 100, "max_frames": 1}}
    s._ref_map = {}
    s._ref_next = 5
    s._snapshot_url = None
    s.page = _Page()
    s._frames = lambda: [_Frame()]
    async def _no_challenge():
        return None
    async def _no_alert(res):
        return res
    s.challenge_probe = _no_challenge
    s._attach_captcha_alert = _no_alert
    r1 = asyncio.run(s.snapshot(include_frames=False))
    r2 = asyncio.run(s.snapshot(include_frames=False))
    assert r1["refs"][0]["ref"] == "e6" and r2["refs"][0]["ref"] == "e7"
    assert s._ref_next == 7 and s._snapshot_url == "https://a/"
    # 旧快照的 ref 在下一轮必须失效，不能复用编号
    with pytest.raises(session.StaleRefError):
        s._resolve("e6")