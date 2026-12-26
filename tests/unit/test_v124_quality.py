"""v1.24 第二轮评审确定性缺陷回归（纯离线，不启动浏览器）。"""
import asyncio
import json
import sys
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from browserkit import cli, daemon, engine_health, fingerprint, session  # noqa: E402
from browserkit.agent import contract  # noqa: E402


class _Bomb:
    def locator(self, *a, **kw):
        raise AssertionError("未知 ref 不应再回退到 CSS locator 等待")


def test_stale_ref_fails_immediately_without_css_fallback():
    sess = session.Session.__new__(session.Session)
    sess._ref_map = {}
    sess.page = _Bomb()
    try:
        sess._resolve("ref=e999")
    except session.StaleRefError as e:
        assert e.code == "STALE_HANDLE"
        g = contract.exception_guidance(e)
        assert g["ok"] is False and g["code"] == "STALE_HANDLE"
        assert g["next_action"]["action"] == "observe"
        assert g["retryable"] is False
    else:
        raise AssertionError("未知 ref 应抛 StaleRefError")

    class _Detached:
        def is_detached(self):
            return True

    sess._ref_map = {"e1": _Detached()}
    try:
        sess._resolve("e1")
    except session.StaleRefError:
        pass
    else:
        raise AssertionError("已脱离的 ref 应抛 StaleRefError")


async def _run_dispatch(action, payload):
    return await daemon._dispatch(_Bomb(), action, payload)


def test_missing_target_and_url_return_non_retryable_invalid_params():
    r = asyncio.run(_run_dispatch("click", {}))
    assert r["ok"] is False and r["code"] == "TARGET_REQUIRED"
    r = asyncio.run(_run_dispatch("fill", {"target": "   ", "value": "x"}))
    assert r["ok"] is False and r["code"] == "TARGET_REQUIRED"
    r2 = asyncio.run(_run_dispatch("goto", {}))
    assert r2["ok"] is False and r2["code"] == "URL_REQUIRED"
    for raw in (asyncio.run(_run_dispatch("click", {})),
                asyncio.run(_run_dispatch("goto", {}))):
        out = contract.enrich_failure(raw, context="/action")
        assert out["ok"] is False
        assert out["retryable"] is False
        assert out["next_action"]["action"] == "observe"


def test_open_auto_creates_missing_profile(monkeypatch):
    created = {}
    monkeypatch.setattr(daemon.bk_config, "profile_names", lambda: ["default"])

    def _create(name, **kw):
        created[name] = kw

    monkeypatch.setattr(daemon.bk_config, "create_profile", _create)
    assert daemon._ensure_open_profile("cf1", {"engine": "camoufox", "headless": True}) is True
    assert created == {"cf1": {"engine": "camoufox", "headless": True}}
    monkeypatch.setattr(daemon.bk_config, "profile_names", lambda: ["default", "cf1"])
    assert daemon._ensure_open_profile("cf1", {}) is False


def test_cli_argparse_error_is_structured_json(capsys):
    parser = cli.build_parser()
    try:
        parser.parse_args(["click", "-p", "chrome"])
    except SystemExit as e:
        assert e.code == 2
    else:
        raise AssertionError("缺少 target 应触发参数错误")
    out = json.loads(capsys.readouterr().err)
    assert out["ok"] is False and out["code"] == "INVALID_ARGS"
    assert out["retryable"] is False and out["next_action"]["action"] == "observe"


def test_fingerprint_failed_checks_include_expected_actual_detail():
    checks = [
        fingerprint._check("webdriver", "fail", False, True, "navigator.webdriver 应为 false"),
        fingerprint._check("timezone", "warn", "Asia/Shanghai", "UTC", "时区不一致"),
        fingerprint._check("canvas", "pass", "可读", True, ""),
    ]
    failed = fingerprint._summarize_checks([c for c in checks if c["level"] == "fail"])
    assert failed == [{
        "key": "webdriver", "level": "fail", "expected": False, "actual": True,
        "hint": "navigator.webdriver 应为 false",
        "detail": "expected=False; actual=True",
    }]
    warned = fingerprint._summarize_checks([c for c in checks if c["level"] == "warn"])
    assert warned[0]["key"] == "timezone" and "UTC" in warned[0]["detail"]


def test_fpgen_model_present_supports_zst(tmp_path, monkeypatch):
    pkg = tmp_path / "fpgen"
    data = pkg / "data"
    data.mkdir(parents=True)
    (pkg / "__init__.py").write_text("", encoding="utf-8")
    monkeypatch.setitem(sys.modules, "camoucore", None)
    monkeypatch.setitem(sys.modules, "camoucore.fpgen_model", None)
    orig_find_spec = engine_health.importlib.util.find_spec

    def fake_find_spec(name):
        if name == "fpgen":
            return types.SimpleNamespace(origin=str(pkg / "__init__.py"))
        if name == "camoucore":
            return None
        return orig_find_spec(name)

    monkeypatch.setattr(engine_health.importlib.util, "find_spec", fake_find_spec)
    assert engine_health._fpgen_model_present() is False
    (data / "values.dat.zst").write_bytes(b"compressed")
    assert engine_health._fpgen_model_present() is True
    (data / "values.dat.zst").unlink()
    (data / "values.dat").write_bytes(b"plain")
    assert engine_health._fpgen_model_present() is True


def test_doctor_reuses_engine_health_probes(tmp_path, monkeypatch):
    chrome = tmp_path / "chrome.exe"
    chrome.write_bytes(b"x")
    mode = {"id": "heavy", "name": "Heavy", "source": "test", "engine": "camoufox"}
    monkeypatch.setattr(cli.modes, "get_mode", lambda: mode)
    monkeypatch.setattr(engine_health, "_camoufox_browser_present", lambda: True)
    monkeypatch.setattr(engine_health, "_fpgen_model_present", lambda: True)
    monkeypatch.setattr(cli, "CHROME_CANDIDATES", [str(chrome)])
    monkeypatch.setattr(cli, "EDGE_CANDIDATES", [])
    monkeypatch.setattr(cli, "_pkg_ver", lambda name: "1.2.3" if name in ("camoufox", "patchright") else None)
    monkeypatch.setattr(cli.client, "health", lambda: {"ok": True, "pid": 1, "sessions": []})
    monkeypatch.setattr(cli.config, "load_profiles_doc", lambda: {"profiles": {"default": {}}})
    monkeypatch.setattr(cli.proxy_pool, "load_doc", lambda: {"proxies": [], "rotation": "sticky"})
    monkeypatch.setattr(cli.downloader, "tbx_cli", lambda: None)
    monkeypatch.setattr(cli.downloader, "tools_dir", lambda: None)
    monkeypatch.setattr(cli.downloader, "ENGINE_LAYOUT", [])
    monkeypatch.setattr(cli.downloader, "find_engine", lambda e: None)
    res = cli._doctor()
    assert res["ok"] is True
    assert res["checks"]["camoufox_browser_installed"] is True
    assert res["checks"]["fpgen_model_ok"] is True


def test_smoke_trusted_export_restores_runtime(monkeypatch):
    tests_dir = str(ROOT / "tests")
    if tests_dir not in sys.path:
        sys.path.append(tests_dir)
    import smoke_test as st

    rt = {"trust": {"enabled": False, "hide": ["cookies"]}}
    monkeypatch.setattr(st.config, "load_runtime", lambda: rt)
    monkeypatch.setattr(st.config, "save_runtime", lambda doc: None)
    monkeypatch.setattr(st.privacy, "set_trust",
                        lambda enabled=None, hide=None: rt.__setitem__("trust", {"enabled": True, "hide": []}))
    with st.trusted_export():
        assert rt["trust"] == {"enabled": True, "hide": []}
    assert rt["trust"] == {"enabled": False, "hide": ["cookies"]}


def test_smoke_fixture_files_exist():
    site = ROOT / "tests" / "site"
    for name in ("index.html", "app.js", "lab.html", "lab.js", "frame.html", "frame.js", "report.txt"):
        assert (site / name).is_file(), f"missing tests/site/{name}"
    assert "browserkit download ok" in (site / "report.txt").read_text(encoding="utf-8")