"""v1.14 第三方浏览器生态适配（Chromium extensions / Userscripts）离线单测。"""
import json
import sys
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from browserkit import config, mcp_server, paths, plugins  # noqa: E402


@pytest.fixture(autouse=True)
def _isolated_env(monkeypatch, tmp_path):
    pdir = tmp_path / "plugins"
    cfg = tmp_path / "plugin-config.json"
    data = tmp_path / "data"
    data.mkdir(parents=True, exist_ok=True)
    profiles = tmp_path / "config" / "profiles.json"
    profiles.parent.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("BK_PLUGIN_DIR", str(pdir))
    monkeypatch.setenv("BK_PLUGIN_CONFIG", str(cfg))
    monkeypatch.setattr(paths, "DATA_DIR", data)
    monkeypatch.setattr(paths, "CONFIG_DIR", profiles.parent)
    monkeypatch.setattr(paths, "CONFIG_FILE", profiles)
    monkeypatch.setattr(plugins, "builtin_plugins_dir", lambda: tmp_path / "builtin_empty")
    monkeypatch.delenv("BK_TOOLKIT_ROOT", raising=False)
    monkeypatch.setattr(plugins, "_browser_data_roots", lambda: [])
    plugins.HOOK_CACHE["ts"] = 0.0
    yield tmp_path


def _make_extension(root, name="示例扩展", version="1.2.3", mv=3):
    ext = Path(root) / "sample-ext"
    (ext / "_locales" / "zh_CN").mkdir(parents=True)
    (ext / "_locales" / "zh_CN" / "messages.json").write_text(
        json.dumps({"extName": {"message": name}, "extDesc": {"message": "用于测试的扩展"}}, ensure_ascii=False),
        encoding="utf-8")
    (ext / "manifest.json").write_text(json.dumps({
        "manifest_version": mv, "name": "__MSG_extName__", "description": "__MSG_extDesc__",
        "default_locale": "zh_CN", "version": version,
        "permissions": ["storage", "tabs", "*://*/*"],
        "host_permissions": ["<all_urls>"],
        "content_scripts": [{"matches": ["https://example.com/*"], "js": ["content.js"]}],
        "action": {"default_popup": "popup.html"},
    }, ensure_ascii=False), encoding="utf-8")
    (ext / "content.js").write_text("console.log('hello extension');\n", encoding="utf-8")
    return ext


def _userscript_text():
    return """// ==UserScript==
// @name         Example Enhancer
// @namespace    local.test
// @version      1.4.0
// @description  Adds a marker to example pages
// @match        https://example.com/*
// @exclude      https://example.com/private*
// @run-at       document-start
// @grant        GM_addStyle
// @grant        GM_getValue
// @author       tester
// ==/UserScript==
document.documentElement.setAttribute('data-bk-userscript', '1');
"""


def test_inspect_extension_resolves_locale_and_permissions(_isolated_env):
    ext = _make_extension(_isolated_env)
    meta = plugins.inspect_extension(ext)
    assert meta["ok"] is True
    assert meta["name"] == "示例扩展"
    assert meta["description"] == "用于测试的扩展"
    assert meta["manifest_version"] == 3 and meta["version"] == "1.2.3"
    assert "storage" in meta["permissions"] and "tabs" in meta["permissions"]
    assert "<all_urls>" in meta["host_permissions"]
    assert meta["content_scripts"] == 1 and meta["content_matches"] == ["https://example.com/*"]
    assert any("全站访问权限" in w for w in meta["warnings"])
    bad = _isolated_env / "not-ext"
    bad.mkdir()
    (bad / "manifest.json").write_text(json.dumps({"name": "x", "version": "1"}), encoding="utf-8")
    assert plugins.inspect_extension(bad)["code"] == "EXTENSION_MANIFEST_INVALID"


def test_extension_install_enable_attach_resolve_detach(_isolated_env):
    ext = _make_extension(_isolated_env)
    res = plugins.extension_install(ext, pid="demo-ext")
    assert res["ok"] is True and res["type"] == "extension" and res["enabled"] is False
    assert plugins.extension_install(ext, pid="demo-ext")["code"] == "PLUGIN_EXISTS"
    # 未启用不能 attach
    assert plugins.extension_attach("demo-ext", "chrome")["code"] == "PLUGIN_DISABLED"
    assert plugins.enable_plugin("demo-ext")["ok"] is True
    att = plugins.extension_attach("demo-ext", "chrome")
    assert att["ok"] is True and "demo-ext" in att["extensions"]
    assert config.get_profile("chrome")["extensions"] == ["demo-ext"]
    cfg = dict(config.get_profile("chrome")); cfg["engine"] = "chromium"
    resolved = plugins.resolve_extensions(cfg)
    assert resolved["ids"] == ["demo-ext"] and len(resolved["dirs"]) == 1
    assert (Path(resolved["dirs"][0]) / "manifest.json").is_file()
    args = plugins.extension_launch_args(resolved["dirs"])
    assert any(a.startswith("--load-extension=") for a in args)
    assert any(a.startswith("--disable-extensions-except=") for a in args)
    # camoufox profile 给出告警且不加载
    cam_att = plugins.extension_attach("demo-ext", "default")
    assert cam_att["ok"] is True and any("chromium" in w for w in cam_att["warnings"])
    cam_cfg = dict(config.get_profile("default")); cam_cfg["engine"] = "camoufox"
    cam_res = plugins.resolve_extensions(cam_cfg)
    assert cam_res["dirs"] == [] and any("不支持 Chromium 扩展" in w for w in cam_res["warnings"])
    det = plugins.extension_attach("demo-ext", "chrome", detach=True)
    assert det["attached"] is False and config.get_profile("chrome")["extensions"] == []
    lst = plugins.extension_list(include_browser=False)
    assert lst["installed"][0]["id"] == "demo-ext" and lst["installed"][0]["extension_dir_ok"] is True
    assert plugins.run_plugin("demo-ext")["code"] == "PLUGIN_NOT_EXECUTABLE"


def test_extension_crx_and_zip_unpack(_isolated_env):
    ext = _make_extension(_isolated_env)
    zp = _isolated_env / "sample.zip"
    with zipfile.ZipFile(zp, "w") as zf:
        for f in ext.rglob("*"):
            if f.is_file():
                zf.write(f, f.relative_to(ext))
    inspect_zip = plugins.inspect_extension(zp)
    assert inspect_zip["ok"] is True and inspect_zip["format"] == "zip"
    crx = _isolated_env / "sample.crx"
    crx.write_bytes(b"Cr24" + b"\x00" * 16 + zp.read_bytes())
    meta = plugins.inspect_extension(crx)
    assert meta["ok"] is True and meta["signature_verified"] is False
    assert any("签名" in w for w in meta["warnings"])
    res = plugins.extension_install(crx, pid="demo-crx")
    assert res["ok"] is True and res["format"] == "crx" and any("签名" in w for w in res["warnings"])
    assert plugins.extension_install("https://example.com/e.crx")["code"] == "CONFIRM_REQUIRED"


def test_userscript_parse_match_and_install_attach(_isolated_env):
    js = _isolated_env / "example.user.js"
    js.write_text(_userscript_text(), encoding="utf-8")
    meta = plugins.inspect_userscript(js)
    assert meta["ok"] is True and meta["name"] == "Example Enhancer" and meta["run_at"] == "document-start"
    assert meta["matches"] == ["https://example.com/*"]
    assert any("GM_getValue" in w for w in meta["warnings"])
    assert plugins.userscript_matches(meta, "https://example.com/a?b=1") is True
    assert plugins.userscript_matches(meta, "https://example.com/private/x") is False
    assert plugins.userscript_matches(meta, "https://other.test/a") is False
    res = plugins.userscript_install(js, pid="us-example")
    assert res["ok"] is True and res["type"] == "userscript" and res["enabled"] is False
    assert plugins.userscript_attach("us-example", "default")["code"] == "PLUGIN_DISABLED"
    assert plugins.enable_plugin("us-example")["ok"] is True
    att = plugins.userscript_attach("us-example", "default")
    assert att["ok"] is True and att["userscripts"] == ["us-example"]
    cfg = config.get_profile("default")
    out = plugins.resolve_userscripts(cfg)
    assert out["ids"] == ["us-example"] and len(out["scripts"]) == 1
    code = out["scripts"][0]["code"]
    assert "__bkRe" in code and "GM_addStyle" in code and "document-start" in code
    assert "data-bk-userscript" in code
    assert plugins.userscript_attach("us-example", "default", detach=True)["attached"] is False
    bad = _isolated_env / "bad.user.js"
    bad.write_text("console.log('no meta');", encoding="utf-8")
    assert plugins.inspect_userscript(bad)["code"] == "USERSCRIPT_META_INVALID"
    assert plugins.userscript_install("https://example.com/x.user.js")["code"] == "CONFIRM_REQUIRED"


def test_mcp_ecosystem_actions(_isolated_env):
    ext = _make_extension(_isolated_env)
    js = _isolated_env / "example.user.js"
    js.write_text(_userscript_text(), encoding="utf-8")
    assert mcp_server.call_tool("browser_plugin", {"action": "ecosystem"})["ok"] is True
    r = mcp_server.call_tool("browser_plugin", {"action": "extension_inspect", "source": str(ext)})
    assert r["ok"] is True and r["name"] == "示例扩展"
    r = mcp_server.call_tool("browser_plugin", {"action": "extension_install", "source": str(ext), "id": "mcp-ext", "enable": True})
    assert r["ok"] is True and r["plugin"] == "mcp-ext"
    r = mcp_server.call_tool("browser_plugin", {"action": "extension_attach", "id": "mcp-ext", "profile": "chrome"})
    assert r["ok"] is True
    r = mcp_server.call_tool("browser_plugin", {"action": "userscript_inspect", "source": str(js)})
    assert r["ok"] is True and r["name"] == "Example Enhancer"
    r = mcp_server.call_tool("browser_plugin", {"action": "userscript_install", "source": str(js), "id": "mcp-us", "enable": True})
    assert r["ok"] is True
    r = mcp_server.call_tool("browser_plugin", {"action": "userscript_attach", "id": "mcp-us", "profile": "default"})
    assert r["ok"] is True
