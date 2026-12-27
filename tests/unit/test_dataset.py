import hashlib
import http.server
import json
import socketserver
import threading
from pathlib import Path

import pytest

from browserkit import dataset, journal


@pytest.fixture
def ds_env(tmp_path, monkeypatch):
    monkeypatch.delenv("BK_DATASET", raising=False)
    monkeypatch.delenv("BK_JOURNAL", raising=False)
    monkeypatch.setenv("BK_DATASET_DIR", str(tmp_path / "dataset"))
    monkeypatch.setenv("BK_JOURNAL_DIR", str(tmp_path / "journal"))
    monkeypatch.setenv("BK_DATASET_LLM_URL", "")
    return tmp_path


def test_status_contract_and_toggle(ds_env):
    st = dataset.status()
    assert st["ok"] and st["enabled"] is True and st["default_enabled"] is True
    assert st["local_only"] is True and st["auto_upload"] is False
    pr = st["privacy"]
    assert pr["stores_raw_ip"] is False and pr["stores_raw_url_path_or_query"] is False
    assert pr["share_export_hashes_hosts"] is True
    off = dataset.set_enabled(False)
    assert off["ok"] and off["enabled"] is False
    r = dataset.probe_url("https://example.com/secret?token=SECRET")
    assert r["recorded"] is False
    on = dataset.set_enabled(True)
    assert on["enabled"] is True


def test_command_record_privacy(ds_env):
    res = {
        "ok": False, "code": "ELEMENT_NOT_FOUND", "url": "https://www.Example.com/private/path?token=SECRET#frag",
        "title": "SECRET_TITLE", "text": "SECRET_TEXT", "receipt": {"cookie": "SECRET_COOKIE"},
        "summary": {"blocked": True}, "next_action": {"action": "click"},
    }
    entry = {
        "ts": 1798372900.0, "kind": "action", "action": "fill", "ok": False, "code": "ELEMENT_NOT_FOUND",
        "duration_ms": 123.45, "step": 2, "run_id": "r-20261227-secret-profile-abcd",
        "url": res["url"], "title": res["title"], "error": "SECRET_ERROR_TEXT",
        "params": {"target": "#secret-selector", "value": "SECRET_INPUT", "timeout": 5000},
        "summary": {"blocked": True, "next_action": {"action": "click"}},
        "receipt": {"cookie": "SECRET_COOKIE"},
    }
    out = dataset.observe_journal_entry(entry)
    assert out["ok"] and out["recorded"] is True
    rec = ds_env.joinpath("dataset", "records.jsonl").read_text(encoding="utf-8")
    for forbidden in ("SECRET", "secret-selector", "private/path", "token=", "secret-profile", "SECRET_TITLE",
                      "SECRET_TEXT", "SECRET_COOKIE", "SECRET_ERROR_TEXT"):
        assert forbidden not in rec
    obj = json.loads(rec.splitlines()[0])
    assert obj["kind"] == "command" and obj["action"] == "fill"
    assert obj["host"] == "example.com" and obj["host_kind"] == "public_domain"
    assert obj["param_profile"]["has_selector"] is True and obj["param_profile"]["has_value"] is True
    assert obj["param_profile"]["timeout_ms"] == 5000
    assert obj["flags"]["blocked"] is True and obj["ok"] is False
    assert obj["receipt_bytes"] > 0
    assert "params" not in obj and "receipt" not in obj and "title" not in obj
    assert dataset.audit_record(obj) == []


def test_cli_command_record_no_arg_values(ds_env):
    argv = ["bk", "open", "https://example.com/private?token=SECRET", "-p", "secret-profile", "--cookie", "SECRET_COOKIE"]
    out = dataset.observe_cli(argv, "open", {"ok": False, "code": "PROXY_FAIL"}, 12.3, profile="secret-profile")
    assert out["recorded"] is True
    raw = ds_env.joinpath("dataset", "records.jsonl").read_text(encoding="utf-8")
    for forbidden in ("SECRET", "secret-profile", "private", "token="):
        assert forbidden not in raw
    obj = json.loads(raw.splitlines()[0])
    assert obj["kind"] == "cli" and obj["command"] == "open" and obj["subcommand"] == ""
    assert obj["ok"] is False and obj["code"] == "PROXY_FAIL" and obj["arg_count"] == 7


def _serve(handler_cls):
    srv = socketserver.TCPServer(("127.0.0.1", 0), handler_cls)

    def run():
        srv.serve_forever(poll_interval=0.01)

    threading.Thread(target=run, daemon=True).start()
    return srv


class _SiteHandler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path.startswith("/redir"):
            self.send_response(302)
            self.send_header("Location", "/page?from=SECRET_REDIRECT")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        body = (
            b"<!doctype html><html lang='en'><head><meta name='viewport' content='width=device-width'>"
            b"<title>SECRET_TITLE</title><script src='https://cdn.example.com/react.production.min.js'></script>"
            b"<script>window.__NEXT_DATA__={}</script></head><body><div id='root'></div>"
            b"<form method='post'><input type='password' autocomplete='current-password'></form>"
            b"<img src='a.png' loading='lazy'><iframe src='https://ads.example.com/x'></iframe></body></html>"
        )
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Server", "nginx/1.25")
        self.send_header("Strict-Transport-Security", "max-age=100")
        self.send_header("Cache-Control", "private, max-age=60")
        self.send_header("Content-Encoding", "identity")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):
        return


def test_probe_local_site_and_privacy(ds_env):
    srv = _serve(_SiteHandler)
    try:
        port = srv.server_address[1]
        url = f"http://127.0.0.1:{port}/redir?token=SECRET_QUERY#frag"
        r = dataset.probe_url(url, samples=2, max_bytes=4096, bandwidth_bytes=1024, timeout=3)
        assert r["ok"] is True and r["recorded"] is True
        rec = r["record"]
        net = rec["network"]
        assert net["reachable"] and net["status"] == 200 and net["redirects"] == 1
        assert net["redirect_statuses"] == [302]
        assert net["ttfb_ms"] > 0 and net["total_ms"] >= 0
        assert len(net["tcp_connect_ms_samples"]) == 2
        assert net["dns_ok"] and net["dns_families"] == ["ipv4"]
        assert net["bandwidth_probe"]["bytes"] > 0
        site = rec["site"]
        assert site["server"] == "nginx" and site["mime"] == "text/html"
        assert site["security_headers"]["hsts"] is True
        assert site["cache"]["private"] is True
        assert "react" in site["tech"] and "nextjs" in site["tech"]
        assert site["html"]["viewport"] is True and site["html"]["password_inputs"] >= 1
        assert site["html"]["img_lazy"] == 1 and site["html"]["iframe_third_party"] == 1
        assert rec["target"]["host_kind"] == "loopback"
        assert rec["target"]["host"].startswith("h_")
        raw = ds_env.joinpath("dataset", "records.jsonl").read_text(encoding="utf-8")
        for forbidden in ("127.0.0.1", "SECRET_QUERY", "SECRET_REDIRECT", "SECRET_TITLE", "/redir", "/page"):
            assert forbidden not in raw
        assert dataset.audit_record(rec) == []
    finally:
        srv.shutdown()
        srv.server_close()


def test_probe_rejects_bad_urls(ds_env):
    assert dataset.probe_url("file:///C:/secret")["code"] == "INVALID_URL"
    assert dataset.probe_url("https://user:pass@example.com/")["code"] == "URL_USERINFO_REJECTED"


def test_clean_export_manifest_and_upload_dry_run(ds_env):
    dataset.observe_journal_entry({
        "ts": 1798372900.0, "kind": "open", "action": "open", "ok": True, "duration_ms": 10,
        "url": "https://www.example.com/secret/path?token=SECRET", "params": {"url": "SECRET"},
        "summary": {}, "receipt": {},
    })
    c = dataset.clean_records()
    assert c["ok"] and c["records_out"] == 1 and c["share_safe"] is False
    clean_obj = json.loads((dataset.clean_dir() / "records.jsonl").read_text(encoding="utf-8").splitlines()[0])
    assert clean_obj["host"] == "example.com"
    assert "rid" not in clean_obj and "ts" not in clean_obj and "time" not in clean_obj
    assert clean_obj["time_bucket_utc"].endswith(":00Z")
    ex = dataset.export_bundle()
    assert ex["ok"] and ex["share_safe"] is True and ex["records"] == 1
    bundle_dir = Path(ex["bundle"])
    share_rec = json.loads((bundle_dir / "records.jsonl").read_text(encoding="utf-8").splitlines()[0])
    assert "host" not in share_rec and share_rec["host_hash"].startswith("h_")
    manifest = json.loads((bundle_dir / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["share_safe"] is True and manifest["contains_raw"] is False
    assert manifest["records_sha256"] == hashlib.sha256((bundle_dir / "records.jsonl").read_bytes()).hexdigest()
    dry = dataset.upload_bundle(ex["bundle"], "owner/repo")
    assert dry["ok"] and dry["dry_run"] is True and dry["uploaded"] is False
    local = dataset.export_bundle(share=False)
    bad = dataset.upload_bundle(local["bundle"], "owner/repo")
    assert bad["ok"] is False and bad["code"] == "SHARE_SAFE_REQUIRED"


def test_optional_llm_enrichment_only_scrubbed_features(ds_env, monkeypatch):
    cleaned = [dataset.clean_record(dataset._new_record("probe", {
        "target": {"host": "h_abcdef0123456789", "host_kind": "loopback"},
        "site": {"mime": "text/html", "server": "nginx", "powered_by": "none", "tech": ["react"],
                 "security_headers": {"hsts": True}, "html": {"viewport": True}, "cdn_header_flags": []},
    }), share=True, salt="s")]
    seen = {}

    class LlmHandler(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            n = int(self.headers.get("Content-Length", "0"))
            seen["raw"] = self.rfile.read(n).decode("utf-8", errors="replace")
            resp = {"choices": [{"message": {"content": json.dumps({"labels": ["spa", "not_allowed"], "confidence": 0.9})}}]}
            body = json.dumps(resp).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a):
            return

    srv = _serve(LlmHandler)
    try:
        port = srv.server_address[1]
        endpoint = f"http://127.0.0.1:{port}/v1/chat/completions"
        res = dataset.enrich_with_llm(cleaned, endpoint=endpoint, model="free")
        assert res["ok"] is True and res["enriched"] == 1
        assert res["records"][0]["ai"]["labels"] == ["spa"]
        joined = json.dumps(res["records"], ensure_ascii=False)
        assert "example.com" not in joined and "SECRET" not in joined and "not_allowed" not in joined
        assert "example.com" not in seen["raw"] and "SECRET" not in seen["raw"]
    finally:
        srv.shutdown()
        srv.server_close()

    none = dataset.enrich_with_llm(cleaned, endpoint="")
    assert none["ok"] is False and none["code"] == "LLM_ENDPOINT_NOT_CONFIGURED"


def test_privacy_audit_blocks_common_secret_families(ds_env):
    samples = [
        "sk-" + "abcdefghijklmnop1234",
        "sk_live_" + "abcdefghijklmnop1234",
        "ghp_" + "abcdefghijklmnopqrstuvwxyz123456",
        "AKIA" + "ABCDEFGHIJKLMNOP",
        "AIzaSyD-" + "abcdefghijklmnopqrstuvwxyz123456",
        "xoxb-" + "1234567890-abcdefghij",
        "hf_" + "abcdefghijklmnopqrstuvwxyz123456",
        "glpat-" + "abcdefghijklmnop1234",
        "npm_" + "abcdefghijklmnopqrstuvwxyz123456",
        "pypi-" + "abcdefghijklmnopqrstuvwxyz123456",
        "-----BEGIN " + "OPENSSH PRIVATE KEY-----",
        "Bearer " + "abcdefghijklmnop123456",
        "Basic " + "YWxhZGRpbjpvcGVuc2VzYW1l",
        "api_key" + "=abcdef1234567890",
        "password" + ": super-secret-value",
    ]
    for s in samples:
        assert dataset.audit_record({"x": s}), s
    # 未知 Server 头不保存原文，防止自定义响应头夹带标识/令牌
    assert dataset._norm_header_tech("MyCorp-Secret-Token-123", ("nginx",)) == "other"


def test_privacy_audit_filters_probe_with_hostile_header(ds_env):
    class HostileHandler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            body = b"<html><body>ok</body></html>"
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.send_header("Server", "MyCorp-Secret-Token-123")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a):
            return

    srv = _serve(HostileHandler)
    try:
        port = srv.server_address[1]
        res = dataset.probe_url(f"http://127.0.0.1:{port}/", samples=1, bandwidth_bytes=0)
        assert res["ok"] is True and res["recorded"] is True
        raw = ds_env.joinpath("dataset", "records.jsonl").read_text(encoding="utf-8")
        assert "MyCorp-Secret-Token-123" not in raw
        assert res["record"]["site"]["server"] == "other"
    finally:
        srv.shutdown()
        srv.server_close()


def test_journal_hook_writes_dataset(ds_env):
    journal.record_action("open", "open", "secret-profile", {"url": "https://user:pass@example.com/private?token=SECRET"},
                          {"ok": True, "url": "https://example.com/private?token=SECRET", "title": "SECRET_TITLE",
                           "receipt": {"cookie": "SECRET_COOKIE"}}, 5.0, session=None)
    p = ds_env / "dataset" / "records.jsonl"
    assert p.exists()
    raw = p.read_text(encoding="utf-8")
    for forbidden in ("SECRET", "secret-profile", "private", "token=", "user:pass"):
        assert forbidden not in raw
    obj = json.loads(raw.splitlines()[0])
    assert obj["kind"] == "command" and obj["action"] == "open" and obj["host"] == "example.com"