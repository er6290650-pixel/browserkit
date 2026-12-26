"""v1.26 离线单测：输出契约 / 失败诊断 / 临时 profile / bk spec（不启动浏览器、不访问网络）。"""
import asyncio
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from browserkit import (cli, config, daemon, diagnostics, ephemeral, mcp_server, output, paths, spec)  # noqa: E402
from browserkit.agent import contract  # noqa: E402


def _isolate_paths(monkeypatch, tmp_path):
    root = tmp_path
    monkeypatch.setattr(paths, "ROOT", root)
    monkeypatch.setattr(paths, "CONFIG_DIR", root / "config")
    monkeypatch.setattr(paths, "DATA_DIR", root / "data")
    monkeypatch.setattr(paths, "PROFILES_DIR", root / "data" / "profiles")
    monkeypatch.setattr(paths, "EXPORTS_DIR", root / "data" / "exports")
    monkeypatch.setattr(paths, "SHOTS_DIR", root / "data" / "screenshots")
    monkeypatch.setattr(paths, "DOWNLOADS_DIR", root / "data" / "downloads")
    monkeypatch.setattr(paths, "RESULTS_DIR", root / "data" / "results")
    monkeypatch.setattr(paths, "LOGS_DIR", root / "data" / "logs")
    monkeypatch.setattr(paths, "CONFIG_FILE", root / "config" / "profiles.json")
    monkeypatch.setattr(paths, "RUNTIME_FILE", root / "config" / "runtime.json")
    monkeypatch.setattr(paths, "PID_FILE", root / "data" / "daemon.pid")
    monkeypatch.setattr(paths, "DAEMON_LOG", root / "data" / "logs" / "daemon.log")
    paths.ensure_dirs()


# ---------- 输出契约：--brief / --fields / est_tokens ----------

def test_output_brief_and_fields_and_estimate():
    obj = {"ok": True, "url": "https://example.com", "mode_name": "lite", "mode_features": {"x": 1},
           "trust": {"enabled": False}, "ax": {"nodes": [1, 2]}, "text": "中" * 900,
           "refs": [{"ref": f"e{i}"} for i in range(30)], "page_state": {"url": "https://example.com"}}
    brief = output.shape_output(obj, brief=True, est_tokens=True)
    assert brief["ok"] is True and brief["url"] == "https://example.com"
    for k in ("mode_name", "mode_features", "trust", "ax"):
        assert k not in brief
    assert brief["text_truncated"] is True and len(brief["text"]) <= 600
    assert brief["refs_truncated"] is True and len(brief["refs"]) == 20
    assert brief["_meta"]["view"] == "brief" and brief["_meta"]["est_tokens"] > 0
    raw = output.shape_output(obj, est_tokens=True)
    assert raw["_meta"]["view"] == "full" and raw["_meta"]["est_tokens"] >= brief["_meta"]["est_tokens"]

    sel = output.select_fields(obj, "url,page_state.url")
    assert sel["ok"] is True and sel["url"] == "https://example.com"
    assert sel["page_state"] == {"url": "https://example.com"}

    fail = {"ok": False, "code": "STALE_HANDLE", "error": "stale", "hint": "snap", "retryable": False,
            "next_action": {"action": "observe"}, "diagnostics": {"class": "ELEMENT_STALE"}, "noise": "x"}
    shaped = output.shape_output(fail, fields="url")
    assert shaped["ok"] is False
    for k in ("code", "error", "hint", "next_action", "retryable", "diagnostics"):
        assert k in shaped
    assert "noise" not in shaped
    assert output.parse_fields(" a, b ,a,c.d ") == ["a", "b", "c.d"]


def test_cli_extract_output_opts_and_out(capsys, monkeypatch):
    rest = cli._extract_output_opts(["snap", "--brief", "--fields", "url,refs", "--est-tokens", "-p", "chrome"])
    assert rest == ["snap", "-p", "chrome"]
    assert cli._OUT_OPTS == {"brief": True, "fields": "url,refs", "est_tokens": True}
    cli._extract_output_opts(["snap", "--fields=ok,url"])
    assert cli._OUT_OPTS["fields"] == "ok,url" and cli._OUT_OPTS["brief"] is False
    monkeypatch.setattr(cli, "_log_cli_result", lambda obj: None)
    monkeypatch.setattr(cli, "_OUT_OPTS", {"brief": True, "fields": None, "est_tokens": True})
    cli.out({"ok": True, "url": "https://example.com", "trust": {"x": 1}, "text": "x" * 800,
             "next_action": {"action": "observe"}})
    got = json.loads(capsys.readouterr().out)
    assert got["_meta"]["view"] == "brief" and "trust" not in got
    assert got["next_action"]["command"] == "bk snap -p default"
    cli._extract_output_opts([])


# ---------- next_action.command / failure_class ----------

def test_next_action_command_mapping():
    assert contract.command_for_next_action("open", {"ephemeral": True}, "default") == "bk open --ephemeral"
    assert contract.command_for_next_action("open", {"profile": "p1", "url": "https://a.com"}, "p1") == \
        "bk open p1 --url https://a.com"
    assert contract.command_for_next_action("observe", {}, "chrome") == "bk snap -p chrome"
    assert contract.command_for_next_action("close", {"force": True}, "chrome") == "bk close -p chrome --force"
    assert contract.command_for_next_action("inject", {"inject_action": "list"}, "x") == "bk inject -p x list"
    assert contract.command_for_next_action("adapt", {"adapt_action": "relocate", "selector": "#btn"}, "x") == \
        "bk adapt -p x relocate #btn"
    assert contract.command_for_next_action("logs", {"logs_cmd": "tail"}, "x") == "bk logs tail -p x"
    assert contract.command_for_next_action("shell", {"command": "bk doctor"}) == "bk doctor"
    assert contract.command_for_next_action("provide_file", {}) is None
    res = {"ok": False, "profile": "p1", "next_action": {"action": "observe", "params": {}}}
    contract.attach_next_command(res)
    assert res["next_action"]["command"] == "bk snap -p p1"
    existing = {"next_action": {"action": "observe", "command": "custom"}}
    contract.attach_next_command(existing)
    assert existing["next_action"]["command"] == "custom"
    no_prof = {"next_action": {"action": "observe", "params": {}}}
    contract.attach_next_command(no_prof, "v126reg")
    assert no_prof["next_action"]["command"] == "bk snap -p v126reg"


def test_failure_class_and_enrich_failure():
    for code, cls in (("STALE_HANDLE", "ELEMENT_STALE"), ("TARGET_REQUIRED", "INVALID_ARGS"),
                      ("PROXY_UNREACHABLE", "NETWORK"), ("NOT_OPEN", "SESSION"),
                      ("OPEN_FAILED", "ENVIRONMENT")):
        fc, env = diagnostics.classify_failure(code, "")
        assert fc == cls
    res = contract.enrich_failure({"ok": False, "code": "STALE_HANDLE", "error": "stale",
                                   "next_action": {"action": "observe", "params": {}}})
    assert res["failure_class"] == "ELEMENT_STALE" and res["env_related"] is False
    assert res["next_action"]["command"].startswith("bk snap")
    assert contract.guidance_for("EPHEMERAL_PROFILE_EXISTS")["next_action"]["params"] == {"ephemeral": True}


# ---------- 失败诊断包 ----------

class _FakeFirst:
    def __init__(self):
        self.path = None

    async def evaluate(self, script):
        return '<button id="submit" class="primary">提交订单</button>'

    async def inner_text(self, timeout=1000):
        return "提交订单"

    async def bounding_box(self):
        return {"x": 1.23, "y": 4.56, "width": 80, "height": 30}

    async def screenshot(self, path=None, timeout=3000):
        Path(path).write_bytes(b"\x89PNG-fake")


class _FakeLoc:
    def __init__(self):
        self.first = _FakeFirst()

    async def count(self):
        return 1


class _FakePage:
    def __init__(self):
        self.url = "https://example.com/checkout"

    async def evaluate(self, script, *args):
        if script == "document.readyState":
            return "complete"
        return [{"selector": f".c{i}", "score": 90 - i} for i in range(6)]

    async def title(self):
        return "Checkout"

    async def screenshot(self, path=None, full_page=False, timeout=3000):
        Path(path).write_bytes(b"\x89PNG-fake-vp")


class _FakeSession:
    profile = "diagp"

    def __init__(self):
        self.page = _FakePage()

    def _resolve(self, target):
        return _FakeLoc()

    async def _safe_title(self):
        return "Checkout"


def test_diagnostics_capture_evidence(monkeypatch, tmp_path):
    _isolate_paths(monkeypatch, tmp_path)
    s = _FakeSession()
    diag = asyncio.run(diagnostics.capture(s, "click", {"target": "#submit"}, error=TimeoutError("timeout"),
                                           code="TIMEOUT"))
    assert diag["class"] == "TIMEOUT" and diag["action"] == "click" and diag["target"] == "#submit"
    assert diag["page"]["url"] == "https://example.com/checkout" and diag["page"]["ready_state"] == "complete"
    assert diag["element"]["outer_html"].startswith('<button id="submit"')
    assert diag["element"]["text"] == "提交订单" and diag["element"]["matches"] == 1
    assert len(diag["candidates"]) == 3
    shots = diag["screenshots"]
    assert Path(shots["viewport"]).exists() and Path(shots["element"]).exists()
    assert str(tmp_path / "data" / "diagnostics" / "diagp") in shots["viewport"]

    # 无 page 时也返回基础分类，不抛异常
    class _NoPage:
        profile = "x"
        page = None
    base = asyncio.run(diagnostics.capture(_NoPage(), "click", {"target": "#a"}, error=RuntimeError("not open"),
                                           code="NOT_OPEN"))
    assert base["class"] == "SESSION"


# ---------- 临时 profile ----------

def test_ephemeral_register_cleanup_and_clean(monkeypatch, tmp_path):
    _isolate_paths(monkeypatch, tmp_path)
    assert ephemeral.new_name().startswith("eph_")
    assert ephemeral.names() == []

    e1 = ephemeral.new_name()
    config.create_profile(e1)
    ephemeral.register(e1)
    d1 = paths.PROFILES_DIR / e1
    dl1 = paths.DOWNLOADS_DIR / e1
    d1.mkdir(parents=True); dl1.mkdir(parents=True)
    (d1 / "Cookie").write_text("x", encoding="utf-8")
    assert ephemeral.is_ephemeral(e1)

    res = ephemeral.cleanup_profile(e1)
    assert res["removed_config"] and res["removed_registry"] and res["purged_profile"] and res["purged_downloads"]
    assert e1 not in config.profile_names() and e1 not in ephemeral.names()
    assert not d1.exists() and not dl1.exists()

    # dry-run 不删除；--yes 删除 ephemeral + orphan，active 保持不动
    e2 = "eph_test02"
    config.create_profile(e2); ephemeral.register(e2)
    (paths.PROFILES_DIR / e2).mkdir(parents=True)
    orphan = paths.PROFILES_DIR / "leftover_x"
    orphan.mkdir(parents=True)
    keep = "eph_active"
    config.create_profile(keep); ephemeral.register(keep)

    dry = ephemeral.clean(dry_run=True, orphan=True)
    assert dry["dry_run"] is True and e2 in dry["ephemeral_remaining"] and "leftover_x" in dry["orphan_dirs"]
    assert (paths.PROFILES_DIR / e2).exists() and orphan.exists() and keep in config.profile_names()
    assert "removed" in dry and dry["removed"] == []

    done = ephemeral.clean(dry_run=False, orphan=True, active_names=[keep])
    assert done["dry_run"] is False
    assert (paths.PROFILES_DIR / e2).exists() is False and orphan.exists() is False
    assert e2 not in config.profile_names() and e2 not in ephemeral.names()
    assert keep in config.profile_names() and ephemeral.is_ephemeral(keep)


def test_daemon_ephemeral_open_guards_and_close_cleanup(monkeypatch, tmp_path):
    _isolate_paths(monkeypatch, tmp_path)

    # 非法 URL：不创建临时 profile
    r = asyncio.run(daemon._handle_open_inner({"ephemeral": True, "url": "file:///C:/Windows/win.ini"}))
    assert r["ok"] is False and r["code"] == "URL_SCHEME_NOT_ALLOWED"
    assert ephemeral.names() == [] and config.profile_names() == ["default", "chrome"]

    # 显式持久 profile：拒绝覆盖
    config.create_profile("t1")
    r = asyncio.run(daemon._handle_open_inner({"ephemeral": True, "profile": "t1", "url": "https://example.com"}))
    assert r["ok"] is False and r["code"] == "EPHEMERAL_PROFILE_EXISTS"
    assert r["next_action"]["command"] == "bk open --ephemeral"
    assert "t1" in config.profile_names() and ephemeral.names() == []

    # close 时清理临时 profile
    name = ephemeral.new_name()
    config.create_profile(name); ephemeral.register(name)
    (paths.PROFILES_DIR / name).mkdir(parents=True)

    class _S:
        def __init__(self):
            self.lock = asyncio.Lock()
            self.closed = False

        async def close(self):
            self.closed = True
            return []
    s = _S()
    monkeypatch.setattr(daemon, "CTRL_LOCK", asyncio.Lock())
    monkeypatch.setitem(daemon.SESSIONS, name, s)
    out = asyncio.run(daemon._handle_close_inner({"profile": name, "force": True}))
    assert out["closed"] is True and out["ephemeral_purged"] is True and s.closed
    assert name not in config.profile_names() and name not in ephemeral.names()
    assert not (paths.PROFILES_DIR / name).exists()


def test_mcp_browser_open_ephemeral_passthrough(monkeypatch):
    calls = []
    monkeypatch.setattr(mcp_server.client, "api_open", lambda **kw: calls.append(kw) or {"ok": True})
    mcp_server.call_tool("browser_open", {"ephemeral": True, "url": "https://example.com"})
    assert calls[-1]["ephemeral"] is True and calls[-1]["profile"] is None
    mcp_server.call_tool("browser_open", {"ephemeral": True, "profile": "p1"})
    assert calls[-1]["profile"] == "p1" and calls[-1]["ephemeral"] is True
    mcp_server.call_tool("browser_open", {"url": "https://example.com"})
    assert calls[-1]["profile"] == "default" and calls[-1]["ephemeral"] is False
    open_schema = next(t for t in mcp_server.TOOLS if t["name"] == "browser_open")["inputSchema"]
    assert "ephemeral" in open_schema["properties"]


# ---------- bk spec --json ----------

def test_spec_build_from_parser():
    parser = cli.build_parser()
    d = spec.build_spec(parser)
    assert d["ok"] is True and d["schema_version"] == "browserkit-spec/v1" and d["version"]
    cmds = {c["command"]: c for c in d["commands"]}
    assert len(cmds) == len(d["commands"])  # 无重复节点
    assert "open" in cmds and "profile create" in cmds and "doctor" in cmds and "spec" in cmds
    assert {tuple(a["flags"]) for a in cmds["open"]["args"]} >= {("--url",), ("--ephemeral",)}
    assert "--clean" in [a["flags"][0] for a in cmds["doctor"]["args"] if a.get("flags")]
    assert "profile" in cmds and "list" in cmds["profile"]["subcommands"]
    errs = {e["code"]: e for e in d["errors"]}
    assert "STALE_HANDLE" in errs and errs["STALE_HANDLE"]["failure_class"] == "ELEMENT_STALE"
    assert errs["EPHEMERAL_PROFILE_EXISTS"]["next_action"]["command"] == "bk open --ephemeral"
    assert all("command" in e["next_action"] for e in d["errors"] if e["code"] == "TARGET_REQUIRED")
    assert d["mcp_tool_count"] >= 10 and "browser_open" in d["mcp_tools"]
    assert "brief" in d["output_contract"]["views"] and d["diagnostics_contract"]["candidates_limit"] == 3

    only = spec.build_spec(parser, command_filter="open")
    assert [c["command"] for c in only["commands"]] == ["open"]
