"""v1.19 Lightpanda 外部可选只读抓取后端：完全离线单测（不联网、不下载二进制）。"""
import asyncio
import json
import os
import sys
import types
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from browserkit import adaptive, adaptive_helper, batch, cli, client, daemon, engine_health, lightpanda, mcp_server


def _make_fake_lp(tmp_path):
    fake_py = tmp_path / "fake_lightpanda.py"
    fake_py.write_text(
        "import os, sys, time\n"
        "args = sys.argv[1:]\n"
        "if os.environ.get('BK_LP_TEST_ARGS'):\n"
        "    open(os.environ['BK_LP_TEST_ARGS'], 'w', encoding='utf-8').write('\\n'.join(args))\n"
        "if os.environ.get('BK_LP_TEST_SLEEP'):\n"
        "    time.sleep(float(os.environ['BK_LP_TEST_SLEEP']))\n"
        "if os.environ.get('BK_LP_TEST_EXIT'):\n"
        "    print(os.environ.get('BK_LP_TEST_ERR', 'boom'), file=sys.stderr)\n"
        "    sys.exit(int(os.environ['BK_LP_TEST_EXIT']))\n"
        "if os.environ.get('BK_LP_TEST_EMPTY'):\n"
        "    sys.exit(0)\n"
        "print(os.environ.get('BK_LP_TEST_HTML', "
        "'<html><head><title>Fake LP</title></head><body>Hello Lightpanda</body></html>'))\n",
        encoding="utf-8")
    if os.name == "nt":
        launcher = tmp_path / "lightpanda.cmd"
        launcher.write_text(f'@echo off\r\n"{sys.executable}" "{fake_py}" %*\r\n', encoding="utf-8")
    else:
        launcher = tmp_path / "lightpanda"
        launcher.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{fake_py}" "$@"\n', encoding="utf-8")
        launcher.chmod(0o755)
    return launcher


@pytest.fixture()
def fake_lp(tmp_path, monkeypatch):
    launcher = _make_fake_lp(tmp_path)
    monkeypatch.setenv("BK_LIGHTPANDA_BIN", str(launcher))
    for k in ("BK_LP_TEST_ARGS", "BK_LP_TEST_SLEEP", "BK_LP_TEST_EXIT", "BK_LP_TEST_ERR",
              "BK_LP_TEST_EMPTY", "BK_LP_TEST_HTML"):
        monkeypatch.delenv(k, raising=False)
    return launcher


def test_lightpanda_binary_discovery_and_capabilities(tmp_path, monkeypatch):
    missing = tmp_path / "nope" / "lightpanda"
    monkeypatch.setenv("BK_LIGHTPANDA_BIN", str(missing))
    assert lightpanda.binary() is None
    assert lightpanda.available() is False
    caps = lightpanda.capabilities()
    assert caps["external"] is True and caps["bundled"] is False and caps["auto_download"] is False
    assert caps["license"] == "AGPL-3.0" and caps["read_only_fetch_only"] is True
    assert caps["render"] is False and caps["screenshot"] is False and caps["layout"] is False
    assert caps["interactive"] is False and caps["cookies"] is False and caps["js"] is True
    assert "fetch" in caps["recommended_actions"] and "open" in caps["unsupported_actions"]
    assert "AGPL-3.0" in lightpanda.DISCLAIMER_ZH and "AGPL-3.0" in lightpanda.DISCLAIMER_EN
    assert "不随仓库或绿色包分发" in lightpanda.DISCLAIMER_ZH
    assert "not bundled" in lightpanda.DISCLAIMER_EN


def test_lightpanda_fetch_args_result_and_validation(fake_lp, tmp_path, monkeypatch):
    args_file = tmp_path / "args.txt"
    monkeypatch.setenv("BK_LP_TEST_ARGS", str(args_file))
    monkeypatch.setenv("BK_LP_TEST_HTML", "<html><head><title>Fake LP</title></head><body>123</body></html>")
    r = lightpanda.fetch(
        "https://example.com/page?x=1", proxy="http://127.0.0.1:8888", timeout=5,
        wait_until="networkidle", wait_ms=1234, obey_robots=True)
    assert r["ok"] is True
    assert r["renderer"] == "lightpanda" and r["engine"] == "lightpanda(external)"
    assert r["license"] == "AGPL-3.0" and r["external"] is True and r["js_executed"] is True
    assert r["render"] is False and r["screenshot"] is False
    assert r["wait_until"] == "networkidle" and r["wait_ms"] == 1234 and r["obey_robots"] is True
    assert r["html_len"] == len(r["html"])
    assert "Fake LP" in r["html"]
    args = args_file.read_text(encoding="utf-8").splitlines()
    assert args[0] == "fetch"
    assert args[args.index("--dump") + 1] == "html"
    assert args[args.index("--wait-until") + 1] == "networkidle"
    assert args[args.index("--wait-ms") + 1] == "1234"
    assert args[args.index("--http-proxy") + 1] == "http://127.0.0.1:8888"
    assert "--obey-robots" in args and args[-1] == "https://example.com/page?x=1"
    # wait_ms 被钳制到范围
    r2 = lightpanda.fetch("https://example.com", wait_ms=1)
    assert r2["ok"] is True and r2["wait_ms"] == lightpanda.MIN_WAIT_MS
    # URL / 选项校验
    assert lightpanda.fetch("")["code"] == "MISSING_URL"
    assert lightpanda.fetch("file:///etc/passwd")["code"] == "LIGHTPANDA_BAD_URL"
    assert lightpanda.fetch("https://example.com", wait_until="bogus")["code"] == "LIGHTPANDA_BAD_OPTION"
    assert lightpanda.fetch("https://example.com", wait_ms="abc")["code"] == "LIGHTPANDA_BAD_OPTION"


def test_lightpanda_missing_timeout_failed_and_empty(tmp_path, monkeypatch):
    monkeypatch.setenv("BK_LIGHTPANDA_BIN", str(tmp_path / "missing-lightpanda"))
    r = lightpanda.fetch("https://example.com")
    assert r["ok"] is False and r["code"] == "LIGHTPANDA_MISSING"
    assert "不自动下载" in r["error"] or "不自动下载" in r.get("hint", "")

    launcher = _make_fake_lp(tmp_path)
    monkeypatch.setenv("BK_LIGHTPANDA_BIN", str(launcher))
    monkeypatch.setenv("BK_LP_TEST_SLEEP", "1")
    r = lightpanda.fetch("https://example.com", subprocess_timeout=0.2)
    assert r["ok"] is False and r["code"] == "LIGHTPANDA_TIMEOUT"
    monkeypatch.delenv("BK_LP_TEST_SLEEP")

    monkeypatch.setenv("BK_LP_TEST_EXIT", "3")
    monkeypatch.setenv("BK_LP_TEST_ERR", "network unreachable")
    r = lightpanda.fetch("https://example.com")
    assert r["ok"] is False and r["code"] == "LIGHTPANDA_FAILED"
    assert "network unreachable" in r["error"] or "network unreachable" in r.get("stderr_tail", "")
    monkeypatch.delenv("BK_LP_TEST_EXIT")

    monkeypatch.setenv("BK_LP_TEST_EMPTY", "1")
    r = lightpanda.fetch("https://example.com")
    assert r["ok"] is False and r["code"] == "LIGHTPANDA_EMPTY"


def test_adaptive_fetch_lightpanda_basic_and_unsupported(fake_lp, tmp_path, monkeypatch):
    monkeypatch.setattr(adaptive, "available", lambda: False)
    out_file = tmp_path / "page.html"
    r = adaptive.fetch(
        "https://example.com/search", engine="lightpanda", params={"q": "豆包"},
        out=str(out_file), show_html=True, max_chars=1000,
        queries=[{"css": "h1"}], wait_until="load", wait_ms=800, obey_robots=True)
    assert r["ok"] is True
    assert r["mode"] == "fetch" and r["status"] is None and r["method"] == "GET"
    assert r["url"] == "https://example.com/search?q=%E8%B1%86%E5%8C%85"
    assert r["renderer"] == "lightpanda" and r["engine"] == "lightpanda(external)"
    assert r["license"] == "AGPL-3.0" and r["external"] is True
    assert r["js_executed"] is True and r["render"] is False and r["screenshot"] is False
    assert r["html_formatter"] == "basic"
    assert r["title"] == "Fake LP"
    assert out_file.read_text(encoding="utf-8").startswith("<html>")
    assert r["out"] == str(out_file.resolve())
    assert "Hello Lightpanda" in r["html"] and len(r["html"]) <= 1000
    assert r["extracts"] == [] and "SCRAPLING_MISSING" in r["warning"]
    assert r["wait_until"] == "load" and r["wait_ms"] == 800 and r["obey_robots"] is True
    # 仅 GET 只读：拒绝方法/请求体/自定义头，不静默忽略
    assert adaptive.fetch("https://example.com", engine="lightpanda", method="POST")["code"] == "LIGHTPANDA_UNSUPPORTED"
    assert adaptive.fetch("https://example.com", engine="lightpanda", data="a=1")["code"] == "LIGHTPANDA_UNSUPPORTED"
    assert adaptive.fetch("https://example.com", engine="lightpanda", json_body={"a": 1})["code"] == "LIGHTPANDA_UNSUPPORTED"
    assert adaptive.fetch("https://example.com", engine="lightpanda", headers={"X-Test": "1"})["code"] == "LIGHTPANDA_UNSUPPORTED"
    assert adaptive.fetch("https://example.com", engine="bogus")["code"] == "BAD_ENGINE"
    # alias
    alias = adaptive.fetch("https://example.com", engine="lp")
    assert alias["ok"] and alias["renderer"] == "lightpanda"


def test_adaptive_fetch_lightpanda_scrapling_fetch_html(monkeypatch):
    calls = []

    def fake_call(payload, timeout=60):
        calls.append((payload, timeout))
        if payload.get("mode") == "fetch_html":
            return {"ok": True, "title": "Scrapling Title", "out": "/tmp/p.html",
                    "extracts": [{"query": {"css": "h1"}, "items": [{"text": "Hello"}]}],
                    "html": "<html>preview</html>"}
        return {"ok": False, "code": "SHOULD_NOT_HAPPEN"}

    monkeypatch.setattr(adaptive, "available", lambda: True)
    monkeypatch.setattr(adaptive, "_call", fake_call)
    monkeypatch.setattr(adaptive.lightpanda, "fetch", lambda *a, **k: {
        "ok": True, "html": "<html><title>x</title></html>", "elapsed_ms": 12.5,
        "wait_until": "done", "wait_ms": 5000, "obey_robots": False})
    r = adaptive.fetch("https://example.com", engine="lightpanda",
                       out="/tmp/p.html", queries=[{"css": "h1"}], show_html=True)
    assert r["ok"] is True and r["html_formatter"] == "scrapling"
    assert r["title"] == "Scrapling Title" and r["out"] == "/tmp/p.html"
    assert r["extracts"][0]["items"][0]["text"] == "Hello"
    assert r["html"] == "<html>preview</html>"
    assert calls[0][0]["mode"] == "fetch_html" and calls[0][0]["html"].startswith("<html>")

    # helper 失败 -> 回退基础解析，不丢已抓到的 HTML
    monkeypatch.setattr(adaptive, "_call", lambda payload, timeout=60: {"ok": False, "code": "BOOM"})
    r2 = adaptive.fetch("https://example.com", engine="lightpanda", show_html=True)
    assert r2["ok"] is True and r2["html_formatter"] == "basic"
    assert "SCRAPLING_EXTRACT_FAILED" in r2["warning"] and r2["title"] == "x"


def test_adaptive_helper_mode_fetch_html_with_fake_scrapling(monkeypatch, tmp_path):
    class FakeSelector:
        def __init__(self, html, url="", adaptive=False):
            self.html = html
            self.url = url

        def css(self, sel):
            return ["Fake LP Title"] if sel == "title::text" else []

    fake_mod = types.SimpleNamespace(Selector=FakeSelector)
    monkeypatch.setitem(sys.modules, "scrapling", fake_mod)
    out_file = tmp_path / "out.html"
    r = adaptive_helper.mode_fetch_html({
        "html": "<html><head><title>Fake LP Title</title></head><body>x</body></html>",
        "url": "https://example.com", "out": str(out_file), "queries": [], "show_html": True})
    assert r["ok"] is True and r["mode"] == "fetch"
    assert r["title"] == "Fake LP Title"
    assert r["out"] == str(out_file.resolve())
    assert "Fake LP Title" in r["html"]
    assert out_file.read_text(encoding="utf-8").startswith("<html>")


def test_daemon_handle_fetch_lightpanda_marks_and_errors(monkeypatch):
    calls = []

    def fake_fetch(url, **kwargs):
        calls.append((url, kwargs))
        return {"ok": True, "url": url, "html_len": 3, "renderer": "lightpanda"}

    monkeypatch.setattr(daemon.adaptive, "fetch", fake_fetch)
    r = asyncio.run(daemon._handle_fetch({
        "url": "https://example.com", "engine": "lightpanda", "wait_until": "networkidle",
        "wait_ms": 900, "obey_robots": True, "queries": [{"css": "h1"}]}))
    assert r["ok"] is True
    assert r["engine"] == "lightpanda(external)" and r["external"] is True
    assert r["render"] is False and r["screenshot"] is False and r["license"] == "AGPL-3.0"
    assert "不随 browserkit 分发" in r["hint"]
    assert calls[0][1]["engine"] == "lightpanda" and calls[0][1]["wait_until"] == "networkidle"
    assert calls[0][1]["wait_ms"] == 900 and calls[0][1]["obey_robots"] is True

    # 默认 http 引擎标记保持 Scrapling Fetcher
    calls.clear()
    r_http = asyncio.run(daemon._handle_fetch({"url": "https://example.com"}))
    assert r_http["ok"] is True and r_http["engine"] == "scrapling-fetcher(curl_cffi)"
    assert calls[0][1]["engine"] == "http" and calls[0][1]["wait_ms"] == 5000

    # 错误码给出可操作 hint / next_action
    for code in ("LIGHTPANDA_MISSING", "LIGHTPANDA_TIMEOUT", "LIGHTPANDA_FAILED", "LIGHTPANDA_EMPTY"):
        monkeypatch.setattr(daemon.adaptive, "fetch", lambda url, code=code, **k: {
            "ok": False, "code": code, "error": "x"})
        e = asyncio.run(daemon._handle_fetch({"url": "https://example.com", "engine": "lightpanda"}))
        assert e["code"] == code
        assert "Lightpanda" in e["hint"] and e["next_action"]["action"] == "open"
    for code in ("BAD_ENGINE", "LIGHTPANDA_UNSUPPORTED", "LIGHTPANDA_BAD_OPTION"):
        monkeypatch.setattr(daemon.adaptive, "fetch", lambda url, code=code, **k: {
            "ok": False, "code": code, "error": "x"})
        e = asyncio.run(daemon._handle_fetch({"url": "https://example.com", "engine": "lightpanda"}))
        assert e["code"] == code and "--engine http" in e["hint"]


def test_cli_fetch_engine_parser_and_forwarding(monkeypatch, capsys):
    parser = cli.build_parser()
    a = parser.parse_args(["fetch", "https://example.com"])
    assert a.cmd == "fetch" and a.engine == "http" and a.wait_until is None and a.wait_ms is None
    assert a.obey_robots is False
    a = parser.parse_args(["fetch", "https://example.com", "--engine", "lightpanda",
                           "--wait-until", "networkidle", "--wait-ms", "1500", "--obey-robots",
                           "--proxy", "http://127.0.0.1:8888", "--timeout", "10"])
    assert a.engine == "lightpanda" and a.wait_until == "networkidle"
    assert a.wait_ms == 1500 and a.obey_robots is True and a.proxy == "http://127.0.0.1:8888"
    with pytest.raises(SystemExit):
        parser.parse_args(["fetch", "https://example.com", "--engine", "bogus"])

    seen = []

    def fake_api(profile, action, **kw):
        seen.append({"profile": profile, "action": action, "kw": kw})
        return {"ok": True, "engine": "lightpanda(external)", "renderer": "lightpanda"}

    monkeypatch.setattr(client, "api_action", fake_api)
    monkeypatch.setattr(cli, "_cli_log", lambda *a, **k: None, raising=False)
    cli.main(["fetch", "https://example.com", "--engine", "lightpanda", "--wait-until", "load",
              "--wait-ms", "700", "--obey-robots", "--show-html"])
    res = json.loads(capsys.readouterr().out)
    assert res["ok"] is True and len(seen) == 1
    sent = seen[0]
    assert sent["action"] == "fetch"
    kw = sent["kw"]
    assert kw["url"] == "https://example.com" and kw["engine"] == "lightpanda"
    assert kw["wait_until"] == "load" and kw["wait_ms"] == 700 and kw["obey_robots"] is True
    assert kw["show_html"] is True
    assert "q" not in kw  # 默认参数未污染


def test_mcp_browser_fetch_schema_and_forwarding(monkeypatch):
    tool = next(t for t in mcp_server.TOOLS if t["name"] == "browser_fetch")
    props = tool["inputSchema"]["properties"]
    assert tool["inputSchema"]["required"] == ["url"]
    assert props["engine"]["enum"] == ["http", "lightpanda"]
    assert props["wait_until"]["enum"] == ["load", "domcontentloaded", "networkidle", "done"]
    for k in ("url", "engine", "method", "proxy", "timeout", "headers", "params", "out", "queries",
              "limit", "show_html", "max_chars", "wait_ms", "obey_robots", "profile"):
        assert k in props, k
    desc = tool["description"]
    assert "Lightpanda" in desc and "AGPL-3.0" in desc and "不自动下载" in desc and "无图形渲染" in desc

    seen = []

    def fake_api(profile, action, **kw):
        seen.append({"profile": profile, "action": action, "kw": kw})
        return {"ok": True, "engine": "lightpanda(external)"}

    monkeypatch.setattr(mcp_server.client, "api_action", fake_api)
    res = mcp_server.call_tool("browser_fetch", {
        "url": "https://example.com", "profile": "p2", "engine": "lightpanda",
        "wait_until": "networkidle", "wait_ms": 1200, "obey_robots": True,
        "show_html": True, "out": "page.html", "method": "GET"})
    assert res["ok"] is True and len(seen) == 1
    assert seen[0]["profile"] == "p2" and seen[0]["action"] == "fetch"
    kw = seen[0]["kw"]
    assert kw["url"] == "https://example.com" and kw["engine"] == "lightpanda"
    assert kw["wait_until"] == "networkidle" and kw["wait_ms"] == 1200 and kw["obey_robots"] is True
    assert kw["out"] == "page.html" and kw["show_html"] is True


def test_engine_health_external_lightpanda_and_batch_fetch(fake_lp):
    inv = engine_health.inventory()
    lp = inv["external_engines"]["lightpanda"]
    assert lp["available"] is True and lp["binary"] == str(fake_lp)
    assert lp["capabilities"]["license"] == "AGPL-3.0"
    assert lp["capabilities"]["external"] is True and lp["capabilities"]["bundled"] is False
    assert "AGPL-3.0" in " ".join(lp["requires"])
    mat = engine_health.matrix()
    assert mat["ok"] is True
    assert mat["external_engines"]["lightpanda"]["available"] is True
    assert "Lightpanda" in mat["compatibility"]["note"]
    assert "Lightpanda" in mat["compatibility"]["note"] and "AGPL-3.0" in mat["compatibility"]["note"]

    # batch fetch 步骤支持 engine=lightpanda 且校验通过
    spec = {"steps": [
        {"action": "fetch", "url": "https://example.com", "engine": "lightpanda",
         "wait_until": "networkidle", "wait_ms": 1500, "obey_robots": True},
        {"action": "fetch", "url": "https://example.com/a", "engine": "lightpanda"},
    ]}
    plan = batch.validate_spec(spec)
    assert plan["ok"] is True and plan["plan"]["static_actions"] == 2
    assert "lightpanda" not in json.dumps(plan["plan"], ensure_ascii=False).lower()  # dry-run 不回显步骤参数
    # 批处理回执压缩白名单保留外部引擎标记
    compact = batch.compact_receipt({"ok": True, "engine": "lightpanda(external)", "renderer": "lightpanda",
                                     "external": True, "render": False, "screenshot": False,
                                     "license": "AGPL-3.0", "html_len": 10, "title": "T",
                                     "html": "<html>big</html>"}, action="fetch")
    assert compact["external"] is True and compact["license"] == "AGPL-3.0"
    assert compact["html_len"] == 10 and compact["title"] == "T" and "html" not in compact


def test_static_boundary_no_network_no_bundled_binary():
    src = (ROOT / "browserkit" / "lightpanda.py").read_text(encoding="utf-8")
    for forbidden in ("import requests", "urllib.request", "http.client", "socket",
                      "pip install", "npm install", "curl ", "wget "):
        assert forbidden not in src
    for mod in ("engines.py", "modes.py", "session.py"):
        text = (ROOT / "browserkit" / mod).read_text(encoding="utf-8")
        assert "import lightpanda" not in text and "from . import lightpanda" not in text
    # 仓库不包含 Lightpanda 二进制（排除 Python 缓存）
    bundled = [p.relative_to(ROOT).as_posix() for p in (ROOT / "browserkit").rglob("*")
               if p.is_file() and "__pycache__" not in p.parts and "lightpanda" in p.name.lower()]
    assert bundled == ["browserkit/lightpanda.py"]