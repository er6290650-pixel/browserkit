"""v1.13 插件生态与本地优先插件市场（plugins）离线单测。"""
import hashlib
import json
import os
import sys
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from browserkit import daemon, mcp_server, paths, plugins  # noqa: E402


@pytest.fixture(autouse=True)
def _isolated_plugin_env(monkeypatch, tmp_path):
    pdir = tmp_path / "plugins"
    cfg = tmp_path / "plugin-config.json"
    data = tmp_path / "data"
    monkeypatch.setenv("BK_PLUGIN_DIR", str(pdir))
    monkeypatch.setenv("BK_PLUGIN_CONFIG", str(cfg))
    monkeypatch.setattr(paths, "DATA_DIR", data)
    monkeypatch.setattr(plugins, "builtin_plugins_dir", lambda: tmp_path / "builtin_empty")
    monkeypatch.delenv("BK_TOOLKIT_ROOT", raising=False)
    plugins.HOOK_CACHE["ts"] = 0.0
    yield {"plugins": pdir, "config": cfg, "data": data, "tmp": tmp_path}


def _make_fake_toolkit(tmp):
    root = tmp / "toolkit"
    (root / "tools" / "echo").mkdir(parents=True)
    if os.name == "nt":
        cli = root / "tools" / "echo" / "echo.cmd"
        cli.write_text("@echo off\r\necho ECHO:%*\r\n", encoding="utf-8")
    else:
        cli = root / "tools" / "echo" / "echo.sh"
        cli.write_text("#!/bin/sh\nprintf 'ECHO:%s\\n' \"$*\"\n", encoding="utf-8")
        cli.chmod(0o755)
    reg = {"schema_version": 1, "tools": [
        {"id": "echo", "name": "Echo Tool", "version": "1.2.3", "status": "active",
         "description": "Echoes arguments for testing existing ecosystem adaptation.",
         "path": "tools/echo", "entry": {"cli": "tools/echo/" + cli.name},
         "tags": ["download", "cli"], "license": "MIT"},
        {"id": "offtool", "name": "Disabled Tool", "version": "0.1", "status": "disabled",
         "description": "should not be adapted", "path": "tools/offtool", "entry": {"cli": "tools/offtool/x.cmd"}},
    ]}
    (root / "registry.json").write_text(json.dumps(reg), encoding="utf-8")
    return root


def test_ecosystem_adapters_prefer_existing_tools(monkeypatch, _isolated_plugin_env):
    root = _make_fake_toolkit(_isolated_plugin_env["tmp"])
    monkeypatch.setenv("BK_TOOLKIT_ROOT", str(root))
    st = plugins.status()
    assert st["ok"] and st["counts"]["ecosystem_adapters"] == 1
    found = plugins.search("echo", limit=5)
    assert found["plugins"][0]["id"] == "echo" and found["plugins"][0]["source"] == "ecosystem"
    assert found["plugins"][0]["adapts"] == "echo"
    inf = plugins.info("echo")
    assert inf["ok"] and inf["installed"] and inf["adapts"] == "echo"
    res = plugins.run_plugin("echo", args=["hello", "world"], timeout=15)
    assert res["ok"] and "ECHO:" in res["stdout"] and "hello world" in res["stdout"]


def test_scaffold_install_enable_run_remove(_isolated_plugin_env):
    tmp = _isolated_plugin_env["tmp"]
    pkg = tmp / "pkg"
    sc = plugins.scaffold("sample-script", kind="script", category="workflow", out=str(pkg), description="test")
    assert sc["ok"] and (pkg / "plugin.json").exists() and (pkg / "main.py").exists()
    val = plugins.validate(pkg)
    assert val["ok"] and val["id"] == "sample-script"

    ins = plugins.install(str(pkg))
    assert ins["ok"] and ins["installed"] and ins["enabled"] is False
    blocked = plugins.run_plugin("sample-script", args=["--x", "1"])
    assert blocked["ok"] is False and blocked["code"] == "PLUGIN_DISABLED"
    en = plugins.enable_plugin("sample-script")
    assert en["ok"] and en["enabled"]
    run = plugins.run_plugin("sample-script", args=["--x", "1"], timeout=15)
    assert run["ok"] and run["parsed"]["plugin"] == "sample-script"
    assert run["parsed"]["echo_args"] == ["--x", "1"]
    assert (plugins.plugin_home() / "runs.jsonl").exists()

    assert plugins.remove_plugin("sample-script", yes=False)["code"] == "CONFIRM_REQUIRED"
    rm = plugins.remove_plugin("sample-script", yes=True)
    assert rm["ok"] and rm["removed"] and not (plugins.plugin_home() / "sample-script").exists()
    assert plugins.info("sample-script")["ok"] is False


def test_plugin_json_validation_errors(_isolated_plugin_env):
    tmp = _isolated_plugin_env["tmp"]
    bad = tmp / "bad"
    bad.mkdir()
    (bad / "plugin.json").write_text(json.dumps({
        "id": "Bad ID!", "name": "x", "version": "1", "description": "d",
        "permissions": ["root"], "hooks": ["nope"],
        "entry": {"type": "python", "file": "../escape.py"},
    }), encoding="utf-8")
    v = plugins.validate(bad)
    assert v["ok"] is False and v["errors"]
    joined = " ".join(v["errors"])
    assert "id 必须" in joined and "permissions" in joined and "hooks" in joined and "不能跳出" in joined
    assert plugins.install(str(bad))["code"] == "PLUGIN_MANIFEST_INVALID"


def test_zip_install_rejects_traversal_and_accepts_good_zip(_isolated_plugin_env):
    tmp = _isolated_plugin_env["tmp"]
    bad_zip = tmp / "bad.zip"
    with zipfile.ZipFile(bad_zip, "w") as zf:
        zf.writestr("../evil.txt", "x")
        zf.writestr("plugin.json", "{}")
    r = plugins.install(str(bad_zip))
    assert r["ok"] is False and r["code"] == "PLUGIN_BAD_ZIP"
    assert not (tmp / "evil.txt").exists()

    good_zip = tmp / "good.zip"
    with zipfile.ZipFile(good_zip, "w") as zf:
        zf.writestr("good/plugin.json", json.dumps({
            "schema": 1, "id": "zip-plugin", "name": "Zip Plugin", "version": "0.1.0",
            "description": "zip test", "category": "utility", "license": "MIT",
            "permissions": ["local_files"], "type": "script",
            "entry": {"type": "python", "file": "main.py"}}))
        zf.writestr("good/main.py", "import json; print(json.dumps({'ok': True, 'from': 'zip'}))\n")
    ins = plugins.install(str(good_zip), enable=True)
    assert ins["ok"] and ins["enabled"] is True
    run = plugins.run_plugin("zip-plugin", timeout=15)
    assert run["ok"] and run["parsed"]["from"] == "zip"


def test_registry_add_update_search_install_with_checksum(_isolated_plugin_env):
    tmp = _isolated_plugin_env["tmp"]
    zp = tmp / "remote-sample.zip"
    with zipfile.ZipFile(zp, "w") as zf:
        zf.writestr("plugin.json", json.dumps({
            "schema": 1, "id": "remote-sample", "name": "Remote Sample", "version": "1.0.0",
            "description": "community registry sample", "category": "workflow", "license": "MIT",
            "permissions": ["local_files"], "type": "script",
            "entry": {"type": "python", "file": "main.py"}}))
        zf.writestr("main.py", "print('{\"ok\": true, \"remote\": true}')\n")
    sha = hashlib.sha256(zp.read_bytes()).hexdigest()
    reg = tmp / "community-index.json"
    reg.write_text(json.dumps({"schema": 1, "name": "Test Community", "plugins": [{
        "id": "remote-sample", "name": "Remote Sample", "version": "1.0.0",
        "description": "community registry sample", "category": "workflow", "author": "community",
        "license": "MIT", "permissions": ["local_files"], "type": "script",
        "download_url": str(zp), "sha256": sha}]}), encoding="utf-8")
    assert plugins.registry_add(str(reg))["ok"]
    up = plugins.registry_update()
    assert up["ok"] and up["results"][0]["count"] == 1
    # remote install requires explicit --yes
    no = plugins.install("remote-sample")
    assert no["code"] == "CONFIRM_REQUIRED"
    ins = plugins.install("remote-sample", yes=True)
    assert ins["ok"] and ins["installed"] and ins["enabled"] is False
    assert plugins.enable_plugin("remote-sample")["ok"]
    run = plugins.run_plugin("remote-sample", timeout=15)
    assert run["ok"] and run["parsed"]["remote"] is True
    # sha mismatch aborts
    reg2 = tmp / "community-index2.json"
    reg2.write_text(json.dumps({"schema": 1, "name": "Bad Sha", "plugins": [{
        "id": "bad-sha", "name": "Bad Sha", "version": "1.0.0", "description": "x",
        "download_url": str(zp), "sha256": "0" * 64}]}), encoding="utf-8")
    plugins.registry_add(str(reg2))
    plugins.registry_update()
    bad = plugins.install("bad-sha", yes=True)
    assert bad["ok"] is False and bad["code"] == "PLUGIN_CHECKSUM_MISMATCH"
    listr = plugins.registry_list()
    assert listr["count"] == 2
    assert plugins.registry_remove("0")["ok"] or plugins.registry_remove("1")["ok"]


def test_hooks_default_off_then_manual_and_auto(_isolated_plugin_env):
    plugins.scaffold("sample-hook", kind="hook", category="workflow")
    # default off -> auto dispatch skipped
    assert plugins.dispatch("after_action", {"action": "click", "ok": True})["skipped"] is True
    # manual force works even when auto is off
    man = plugins.dispatch("after_action", {"action": "click", "ok": True}, force=True)
    assert man["ok"] and man["count"] == 1 and man["results"][0]["id"] == "sample-hook"
    # enable auto -> dispatch runs after_action
    assert plugins.set_hooks(True)["hooks_auto"] is True
    assert plugins.has_auto_hooks("after_action") is True
    assert plugins.has_auto_hooks("on_open") is False
    auto = plugins.dispatch("after_action", {"event": "after_action", "action": "snap", "ok": True})
    assert auto["ok"] and auto["count"] == 1 and not auto.get("skipped")
    assert (plugins.plugin_home() / "hooks.jsonl").exists()
    assert plugins.set_hooks(False)["hooks_auto"] is False


def test_daemon_fire_hook_attaches_metadata(monkeypatch, _isolated_plugin_env):
    monkeypatch.setattr(plugins, "has_auto_hooks", lambda event: True)
    monkeypatch.setattr(plugins, "dispatch", lambda event, payload=None, timeout=3: {
        "ok": True, "event": event, "count": 1, "results": [{"id": "sample", "ok": True}]})
    res = {"ok": True}
    out = daemon._fire_plugin_hooks(res, "after_action", "demo", 0.0, action="click")
    assert out["plugin_hooks"][0]["id"] == "sample"


def test_mcp_browser_plugin_actions(_isolated_plugin_env):
    _make_fake_toolkit(_isolated_plugin_env["tmp"])
    os.environ["BK_TOOLKIT_ROOT"] = str(_isolated_plugin_env["tmp"] / "toolkit")
    try:
        st = mcp_server.call_tool("browser_plugin", {"action": "status"})
        assert st["ok"] and st["counts"]["curated_marketplace"] >= 20
        idx = mcp_server.call_tool("browser_plugin", {"action": "index", "category": "download"})
        assert idx["ok"] and idx["count"] >= 1 and all(p["category"] == "download" for p in idx["plugins"])
        sr = mcp_server.call_tool("browser_plugin", {"action": "search", "query": "yt-dlp", "limit": 3})
        assert sr["ok"] and sr["count"] >= 1
        nw = mcp_server.call_tool("browser_plugin", {"action": "new", "id": "mcp-plugin", "kind": "script"})
        assert nw["ok"]
        run = mcp_server.call_tool("browser_plugin", {"action": "run", "id": "mcp-plugin", "args": ["a"]})
        assert run["ok"] and run["parsed"]["echo_args"] == ["a"]
        assert mcp_server.call_tool("browser_plugin", {"action": "doctor"})["ok"] is True
        assert mcp_server.call_tool("browser_plugin", {"action": "hooks", "on": True})["hooks_auto"] is True
        assert mcp_server.call_tool("browser_plugin", {"action": "hooks", "on": False})["hooks_auto"] is False
    finally:
        os.environ.pop("BK_TOOLKIT_ROOT", None)