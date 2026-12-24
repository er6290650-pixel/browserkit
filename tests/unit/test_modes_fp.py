"""v1.9 运行模式 + 指纹自检离线单测（不启动浏览器）。"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from types import SimpleNamespace

from browserkit import config, fingerprint, journal, modes, runtime  # noqa: E402


def _chrome_signals(**kw):
    s = {
        "ua": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
        "platform": "Win32",
        "language": "zh-CN",
        "languages": ["zh-CN", "zh", "en-US", "en"],
        "webdriver": False,
        "hardwareConcurrency": 8,
        "deviceMemory": 8,
        "timezone": "Asia/Shanghai",
        "timezoneOffsetMin": -480,
        "screen": {"width": 1920, "height": 1080, "availWidth": 1920, "availHeight": 1040,
                   "colorDepth": 24, "pixelDepth": 24, "dpr": 1},
        "uaData": {"brands": [{"brand": "Chromium", "version": "131"}, {"brand": "Google Chrome", "version": "131"}],
                   "mobile": False, "platform": "Windows"},
        "webgl": {"vendor": "Google Inc.", "renderer": "ANGLE (NVIDIA RTX 3060 Direct3D11)"},
        "canvas": "123456",
        "page": {"url": "https://example.com/", "title": "Example"},
    }
    s.update(kw)
    return s


def test_mode_presets_shape_and_order():
    assert modes.MODE_ORDER == ("eco", "lite", "heavy")
    eco, lite, heavy = modes.get_mode("eco"), modes.get_mode("lite"), modes.get_mode("heavy")
    assert eco["engine"] == "chromium" and eco["headless"] is True and eco["humanize"] is False
    assert eco["block_images"] and eco["block_media"] and eco["block_fonts"] and eco["block_webgl"]
    assert lite["engine"] == "chromium" and lite["headless"] is None and not lite["block_images"]
    assert heavy["engine"] is None and heavy["snapshot"]["max_refs"] > lite["snapshot"]["max_refs"] > eco["snapshot"]["max_refs"]
    assert heavy["net_max"] > lite["net_max"] > eco["net_max"]
    assert heavy["journal"]["max_receipt"] > lite["journal"]["max_receipt"] > eco["journal"]["max_receipt"]


def test_apply_to_profile_does_not_mutate_source():
    base = {"engine": "camoufox", "headless": False, "humanize": True,
            "block_images": False, "locale": "zh-CN"}
    out = modes.apply_to_profile(base, modes.get_mode("eco"))
    assert base["engine"] == "camoufox" and base["block_images"] is False
    assert out["engine"] == "chromium" and out["headless"] is True and out["humanize"] is False
    assert out["block_images"] is True and out["block_media"] is True and out["locale"] == "zh-CN"
    assert out["runtime_mode"] == "eco"
    assert any("--disable-gpu" == a for a in out["mode_chromium_args"])


def test_mode_priority_env_over_file_over_default(monkeypatch):
    monkeypatch.setattr(config, "load_runtime", lambda: {"mode": "lite"})
    monkeypatch.delenv("BK_MODE", raising=False)
    m = modes.get_mode()
    assert m["id"] == "lite" and m["source"] == "config/runtime.json"
    monkeypatch.setenv("BK_MODE", "eco")
    m = modes.get_mode()
    assert m["id"] == "eco" and m["source"].startswith("env:")
    monkeypatch.setattr(config, "load_runtime", lambda: {})
    monkeypatch.delenv("BK_MODE", raising=False)
    monkeypatch.setenv("BK_PORTABLE", "1")
    m = modes.get_mode()
    assert m["id"] == "lite" and m["source"] == "portable-default"
    monkeypatch.setattr(config, "load_runtime", lambda: {"mode": "heavy"})
    m = modes.get_mode()
    assert m["id"] == "heavy" and m["source"] == "config/runtime.json"
    monkeypatch.delenv("BK_PORTABLE", raising=False)
    monkeypatch.setattr(config, "load_runtime", lambda: {})
    m = modes.get_mode()
    assert m["id"] == "heavy" and m["source"] == "default"


def test_set_active_mode_writes_runtime(monkeypatch):
    store = {}

    def fake_load():
        return dict(store)

    def fake_save(doc):
        store.clear()
        store.update(doc)
        return doc

    monkeypatch.setattr(config, "load_runtime", fake_load)
    monkeypatch.setattr(config, "save_runtime", fake_save)
    monkeypatch.delenv("BK_MODE", raising=False)
    res = modes.set_active_mode("lite")
    assert res["ok"] and res["saved"] == "lite" and store["mode"] == "lite"
    assert res["mode"]["mode"]["id"] == "lite"
    try:
        modes.set_active_mode("nope")
        assert False, "should raise"
    except ValueError:
        pass


def test_fingerprint_consistent_chromium_passes():
    cfg = {"os": "windows", "locale": "zh-CN", "timezone": "Asia/Shanghai", "runtime_mode": "lite"}
    rep = fingerprint.analyze(_chrome_signals(), cfg, "chromium", mode="lite", proxy=None, profile="p1")
    assert rep["ok"] is True
    assert rep["failed"] == 0
    assert rep["warned"] == 0
    assert rep["score"] == 100
    assert rep["profile"] == "p1" and rep["mode"] == "lite"
    assert all(c["ok"] for c in rep["checks"])


def test_fingerprint_flags_hard_mismatches():
    cfg = {"os": "macos", "locale": "en-US", "timezone": "America/New_York", "runtime_mode": "heavy"}
    sig = _chrome_signals(
        ua="Mozilla/5.0 (X11; Linux x86_64) HeadlessChrome/131.0.0.0 Safari/537.36",
        platform="Linux x86_64", language="zh-CN", languages=["zh-CN"],
        timezone="Asia/Shanghai", webdriver=True,
    )
    rep = fingerprint.analyze(sig, cfg, "chromium", mode="heavy", profile="p2")
    assert rep["ok"] is False
    bad = {c["key"] for c in rep["checks"] if c["level"] == "fail"}
    assert {"webdriver", "ua_not_headless", "platform", "ua_os", "language", "timezone"} <= bad
    assert rep["score"] < 60
    assert rep["hints"]


def test_runtime_mode_journal_limits_follow_active_mode(monkeypatch):
    for env in ("BK_JOURNAL_MAX_STR", "BK_JOURNAL_MAX_LIST", "BK_JOURNAL_MAX_RECEIPT"):
        monkeypatch.delenv(env, raising=False)
    monkeypatch.setenv("BK_MODE", "eco")
    assert (journal._max_str(), journal._max_list(), journal._max_receipt()) == (1500, 30, 6000)
    monkeypatch.setenv("BK_MODE", "lite")
    assert (journal._max_str(), journal._max_list(), journal._max_receipt()) == (3000, 80, 14000)
    monkeypatch.setenv("BK_MODE", "heavy")
    assert (journal._max_str(), journal._max_list(), journal._max_receipt()) == (8000, 200, 32000)
    # 环境变量显式覆盖仍最高优先级
    monkeypatch.setenv("BK_JOURNAL_MAX_STR", "1234")
    assert journal._max_str() == 1234


def test_runtime_complains_mode_change_with_critical_brake(monkeypatch):
    state = {"mode": "eco"}

    def fake_effective(profile_name, mode_name=None):
        m = state["mode"]
        return {"engine": "chromium", "headless": m == "eco", "humanize": m == "heavy",
                "locale": "zh-CN", "timezone": None, "runtime_mode": m}

    monkeypatch.setattr(runtime.modes, "effective_profile", fake_effective)
    sess = SimpleNamespace(profile="p1", engine_kind="chromium", headless=True, proxy=None, fallback_active=False)
    rt = runtime.RuntimeState(sess)
    assert rt.check_env(sess) == []
    state["mode"] = "heavy"
    changes = rt.check_env(sess)
    kinds = {c["kind"] for c in changes}
    assert "identity.mode_changed" in kinds
    assert "identity.humanize_changed" in kinds
    assert rt.paused is not None and rt.paused["reason"] == "identity.mode_changed"
    assert rt.sticky


def test_fingerprint_eco_blocked_webgl_and_camoufox_hints():
    cfg = {"os": "windows", "locale": "zh-CN", "timezone": "Asia/Shanghai",
           "runtime_mode": "eco", "block_webgl": True}
    sig = _chrome_signals(webgl=None, uaData=None)
    rep = fingerprint.analyze(sig, cfg, "chromium", mode="eco", profile="p3")
    webgl = next(c for c in rep["checks"] if c["key"] == "webgl")
    assert webgl["level"] == "pass" and webgl["actual"] is None
    # Camoufox(Firefox) 不应有 Chromium 的 userAgentData
    ff = {**_chrome_signals(), "uaData": {"brands": [], "mobile": False, "platform": "Windows"},
          "ua": "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:133.0) Gecko/20100101 Firefox/133.0"}
    rep2 = fingerprint.analyze(ff, cfg, "camoufox", mode="eco", profile="p4")
    ch = next(c for c in rep2["checks"] if c["key"] == "client_hints")
    assert ch["level"] == "warn"