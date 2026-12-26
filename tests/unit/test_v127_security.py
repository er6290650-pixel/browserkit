"""v1.27.0 安全硬化离线单测：daemon 鉴权/请求体/trace、路径边界、下载目录、构建供应链。"""
from __future__ import annotations

import contextlib
import http.client
import importlib.util
import json
import re
import sys
import threading
import urllib.request
import zipfile
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from browserkit import __version__, cli, client, daemon, downloader  # noqa: E402
from browserkit.ecosystem import common as C, sites  # noqa: E402


@contextlib.contextmanager
def _daemon_server(token: str = "test-token"):
    old = daemon.DAEMON_TOKEN
    daemon.DAEMON_TOKEN = token
    srv = ThreadingHTTPServer(("127.0.0.1", 0), daemon.Handler)
    srv.daemon_threads = True
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    try:
        yield srv.server_address[1]
    finally:
        srv.shutdown()
        srv.server_close()
        daemon.DAEMON_TOKEN = old


def _request(port: int, method: str, path: str, *, headers: dict | None = None,
             body: bytes | None = None):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=8)
    try:
        conn.putrequest(method, path, skip_host=True, skip_accept_encoding=True)
        hdrs = {"Host": f"127.0.0.1:{port}", "Connection": "close"}
        if body is not None:
            hdrs["Content-Length"] = str(len(body))
        hdrs.update(headers or {})
        for k, v in hdrs.items():
            conn.putheader(k, v)
        conn.endheaders(body)
        resp = conn.getresponse()
        raw = resp.read().decode("utf-8", "replace")
        try:
            data = json.loads(raw) if raw else {}
        except Exception:
            data = {"_raw": raw}
        return resp.status, data
    finally:
        conn.close()


def test_token_file_and_client_header(tmp_path, monkeypatch):
    monkeypatch.setattr(daemon.paths, "DATA_DIR", tmp_path)
    monkeypatch.setattr(client.paths, "DATA_DIR", tmp_path)
    daemon.write_token_file("tok-abc")
    assert (tmp_path / "daemon.token").read_text(encoding="utf-8") == "tok-abc"
    assert client._read_token() == "tok-abc"
    with _daemon_server("tok-abc") as port:
        monkeypatch.setattr(client, "BASE", f"http://127.0.0.1:{port}")
        h = client.health()
        assert h and h.get("ok") and h.get("version") == __version__
        assert h.get("sessions") == []
        sessions = client.api_sessions()
        assert sessions.get("ok") is True
        # 无 token 的普通 HTTP 客户端读取 /sessions 必须被拒绝
        with pytest.raises(urllib.error.HTTPError) as ei:
            urllib.request.urlopen(f"http://127.0.0.1:{port}/sessions", timeout=5)
        assert ei.value.code == 401


def test_daemon_auth_origin_and_host_guards():
    with _daemon_server("secret") as port:
        good_headers = {"X-BK-Token": "secret", "Content-Type": "application/json"}
        body = json.dumps({"profile": "default", "action": "info"}).encode("utf-8")

        st, data = _request(port, "POST", "/action", headers={"Content-Type": "application/json"}, body=body)
        assert st == 401 and data.get("code") == "UNAUTHORIZED"

        st, data = _request(port, "POST", "/action", headers={"X-BK-Token": "wrong"}, body=body)
        assert st == 401 and data.get("code") == "UNAUTHORIZED"

        st, data = _request(port, "POST", "/action",
                            headers={"X-BK-Token": "secret", "Origin": "http://evil.example"}, body=body)
        assert st == 403 and data.get("code") == "FORBIDDEN_ORIGIN"

        st, data = _request(port, "POST", "/action",
                            headers={"X-BK-Token": "secret", "Host": "evil.example"}, body=body)
        assert st == 403 and data.get("code") == "FORBIDDEN_HOST"

        st, data = _request(port, "POST", "/nope",
                            headers={**good_headers, "Origin": f"http://127.0.0.1:{port}"}, body=body)
        # 鉴权/来源校验通过后才会进入路由；未知路径证明没有在守卫阶段被拦截
        assert st == 404 and data.get("code") == "NOT_FOUND"

        st, data = _request(port, "GET", "/sessions")
        assert st == 401 and data.get("code") == "UNAUTHORIZED"
        st, data = _request(port, "GET", "/sessions", headers={"X-BK-Token": "secret"})
        assert st == 200 and data.get("ok") is True and data.get("sessions") == []

        st, data = _request(port, "GET", "/health")
        assert st == 200 and data.get("ok") is True and "sessions" not in data
        st, data = _request(port, "GET", "/health", headers={"X-BK-Token": "secret"})
        assert st == 200 and data.get("sessions") == []


def test_daemon_body_limit_and_bad_json():
    with _daemon_server("secret") as port:
        big_headers = {"X-BK-Token": "secret", "Content-Length": str(daemon.MAX_BODY_BYTES + 1)}
        st, data = _request(port, "POST", "/action", headers=big_headers, body=None)
        assert st == 413 and data.get("code") == "PAYLOAD_TOO_LARGE"

        st, data = _request(port, "POST", "/action",
                            headers={"X-BK-Token": "secret", "Content-Type": "application/json"},
                            body=b"{not-json")
        assert st == 400 and data.get("code") == "BAD_REQUEST"

        st, data = _request(port, "POST", "/action",
                            headers={"X-BK-Token": "secret", "Content-Type": "application/json"},
                            body=b"[1,2,3]")
        assert st == 400 and data.get("code") == "BAD_REQUEST"


def test_daemon_trace_only_in_debug(monkeypatch):
    def _boom(_payload):
        raise RuntimeError("kaboom-v127")

    monkeypatch.setattr(daemon, "handle_action", _boom)
    with _daemon_server("secret") as port:
        hdrs = {"X-BK-Token": "secret", "Content-Type": "application/json"}
        body = json.dumps({"profile": "p", "action": "click"}).encode("utf-8")
        monkeypatch.delenv("BK_DEBUG", raising=False)
        st, data = _request(port, "POST", "/action", headers=hdrs, body=body)
        assert st == 200 and data.get("ok") is False
        assert "trace" not in data and "kaboom-v127" in str(data.get("error") or data)
        monkeypatch.setenv("BK_DEBUG", "1")
        st, data = _request(port, "POST", "/action", headers=hdrs, body=body)
        assert st == 200 and "trace" in data and "RuntimeError" in data["trace"]


def test_daemon_singleton_checks_version_and_root(monkeypatch):
    import browserkit.paths as bk_paths
    monkeypatch.setattr(daemon, "_probe_health",
                        lambda port: {"ok": True, "service": "browserkit-daemon",
                                      "version": "0.0.1", "root": str(bk_paths.ROOT)})
    assert daemon._already_running(8765) is False
    monkeypatch.setattr(daemon, "_probe_health",
                        lambda port: {"ok": True, "service": "browserkit-daemon",
                                      "version": __version__, "root": str(bk_paths.ROOT)})
    assert daemon._already_running(8765) is True


def test_remote_feed_rejects_local_and_escaping_paths(tmp_path):
    good = {"kind": "browserkit-site-index", "schema": C.SCHEMA_VERSION, "version": "1.0.0",
            "packs": [{"id": "p1", "name": "p1", "version": "1.0.0", "path": "packs/p1.json"}]}
    ok, errs, _ = sites._validate_index(good)
    assert ok and not errs
    for bad_path in ["file:///C:/Windows/win.ini", "C:\\Windows\\win.ini", "C:/Windows/win.ini",
                     "/etc/passwd", "../escape.json", "packs/../../x.json", "packs\\x.json", "//evil.example/x.json"]:
        bad = {"kind": "browserkit-site-index", "schema": C.SCHEMA_VERSION, "version": "1.0.0",
               "packs": [{"id": "p1", "name": "p1", "version": "1.0.0", "path": bad_path}]}
        ok, errs, _ = sites._validate_index(bad)
        assert not ok, bad_path
        with pytest.raises(C.EcoFetchError):
            C.resolve_relative("https://feed.example/index.json", bad_path)
    assert C.resolve_relative("https://feed.example/index.json", "packs/p1.json") == \
        "https://feed.example/packs/p1.json"
    # 即使绕过 _validate_index，_fetch_pack 也不允许 file:// 本地文件
    pack, err, _ = sites._fetch_pack("https://feed.example/index.json",
                                     {"id": "p1", "name": "p1", "version": "1.0.0",
                                      "path": "file:///C:/Windows/win.ini"}, timeout=2)
    assert pack is None and "fetch pack failed" in str(err)


def test_local_feed_boundary_and_fetch_local_guard(tmp_path):
    feed = tmp_path / "feed"
    feed.mkdir()
    idx = feed / "index.json"
    idx.write_text("{}", encoding="utf-8")
    assert Path(C.resolve_relative(str(idx), "packs/a.json")) == (feed / "packs" / "a.json").resolve()
    with pytest.raises(C.EcoFetchError):
        C.resolve_relative(str(idx), "../secret.json")
    with pytest.raises(C.EcoFetchError):
        C.resolve_relative(str(idx), "file:///C:/Windows/win.ini")

    outside = tmp_path / "secret.json"
    outside.write_text("secret-v127", encoding="utf-8")
    with pytest.raises(C.EcoFetchError):
        C.fetch_bytes(outside.as_uri(), allow_local=False)
    data, hint = C.fetch_bytes(outside.as_uri(), allowed_root=tmp_path)
    assert data == b"secret-v127" and Path(hint) == outside
    with pytest.raises(C.EcoFetchError):
        C.fetch_bytes(str(outside), allowed_root=feed)


def test_downloader_out_boundary_and_bounded_scan(tmp_path, monkeypatch):
    outside = tmp_path / "outside"
    res = downloader.run("video", ["https://www.bilibili.com/video/BV1"], backend="native",
                         dry_run=True, out=str(outside))
    assert res.get("ok") is False and res.get("code") == "OUTSIDE_DOWNLOADS_DIR"
    assert not outside.exists()

    monkeypatch.setattr(downloader, "_run_native",
                        lambda *a, **k: {"ok": True, "dry_run": True})
    res2 = downloader.run("video", ["https://www.bilibili.com/video/BV1"], backend="native",
                          dry_run=True, out=str(tmp_path), allow_outside=True)
    assert res2.get("ok") is True and res2.get("out_dir") == str(tmp_path.resolve())

    for i in range(5):
        (tmp_path / f"f{i}.txt").write_text("x", encoding="utf-8")
    monkeypatch.setattr(downloader, "MAX_SCAN_FILES", 3)
    snap = downloader._snapshot_dir(tmp_path)
    assert len(snap) == 3

    monkeypatch.setattr(downloader, "MAX_ARTIFACT_FILES", 2)
    before = downloader._snapshot_dir(tmp_path)
    for i in range(4):
        (tmp_path / f"new{i}.txt").write_text("new", encoding="utf-8")
    arts = downloader.collect_artifacts(tmp_path, before)
    assert len(arts) <= 2


def test_cli_allow_outside_flag():
    ns = cli.build_parser().parse_args(["download", "--allow-outside"])
    assert ns.allow_outside is True
    ns2 = cli.build_parser().parse_args(["download"])
    assert ns2.allow_outside is False
    from browserkit import mcp_server
    tool = next(t for t in mcp_server.TOOLS if t["name"] == "browser_download")
    assert "allow_outside" in tool["inputSchema"]["properties"]


def test_build_lite_supply_chain_checks(tmp_path):
    spec = importlib.util.spec_from_file_location("build_lite_v127", ROOT / "scripts" / "build_lite.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    assert re.fullmatch(r"[0-9a-f]{64}", mod.EMBED_PY_SHA256)

    for bad_name in ("../evil.txt", "/abs.txt", "C:/Windows/evil.txt", "a/../../evil.txt"):
        p = tmp_path / "bad.zip"
        with zipfile.ZipFile(p, "w") as z:
            z.writestr(bad_name, "evil")
        with zipfile.ZipFile(p) as z:
            with pytest.raises(SystemExit):
                mod._safe_extract_zip(z, tmp_path / "out")
        assert not (tmp_path / "evil.txt").exists()

    good = tmp_path / "good.zip"
    with zipfile.ZipFile(good, "w") as z:
        z.writestr("sub/ok.txt", "ok")
    with zipfile.ZipFile(good) as z:
        mod._safe_extract_zip(z, tmp_path / "out2")
    assert (tmp_path / "out2" / "sub" / "ok.txt").read_text(encoding="utf-8") == "ok"

    cache = tmp_path / "embed.zip"
    cache.write_bytes(b"x" * 1_000_001)
    with pytest.raises(SystemExit):
        mod._download_embed(cache)