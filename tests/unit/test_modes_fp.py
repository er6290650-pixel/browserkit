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
# ---- v1.20.1: 真机对齐 / 宿主屏幕基线 / Worker/iframe/UA-CH/窗口 检查 ----
from browserkit import hostinfo  # noqa: E402


def test_hostinfo_env_override(monkeypatch):
    monkeypatch.setenv("BK_HOST_SCREEN", "1707x1067@1.5")
    m = hostinfo.screen_metrics()
    assert m == {"width": 1707, "height": 1067, "availWidth": 1707, "availHeight": 1067,
                 "dpr": 1.5, "source": "env"}
    monkeypatch.setenv("BK_HOST_SCREEN", "bad")
    monkeypatch.setattr(hostinfo.sys, "platform", "linux")
    assert hostinfo.screen_metrics() is None


def test_fingerprint_host_screen_baseline_compare():
    cfg = {"os": "windows", "locale": "zh-CN", "timezone": "Asia/Shanghai"}
    host = {"width": 1707, "height": 1067, "availWidth": 1707, "availHeight": 1027, "dpr": 1.5}
    sig = _chrome_signals(screen={"width": 1707, "height": 1067, "availWidth": 1707, "availHeight": 1027,
                                  "colorDepth": 24, "pixelDepth": 24, "dpr": 1.5})
    rep = fingerprint.analyze(sig, cfg, "chromium", host_screen=host)
    hs = next(c for c in rep["checks"] if c["key"] == "host_screen")
    assert hs["level"] == "pass" and rep["ok"] is True

    bad = _chrome_signals(screen={"width": 800, "height": 600, "availWidth": 800, "availHeight": 600,
                                  "colorDepth": 24, "pixelDepth": 24, "dpr": 1})
    rep2 = fingerprint.analyze(bad, cfg, "chromium", host_screen=host)
    hs2 = next(c for c in rep2["checks"] if c["key"] == "host_screen")
    assert hs2["level"] == "fail" and rep2["ok"] is False


def test_fingerprint_worker_and_iframe_consistency():
    cfg = {"os": "windows", "locale": "zh-CN", "timezone": "Asia/Shanghai"}
    ok_worker = {"language": "zh-CN", "languages": ["zh-CN", "zh", "en-US", "en"],
                 "ua": _chrome_signals()["ua"], "platform": "Win32", "hardwareConcurrency": 8}
    ok_iframe = {"language": "zh-CN", "languages": ["zh-CN", "zh", "en-US", "en"],
                 "ua": _chrome_signals()["ua"], "platform": "Win32", "webdriver": False}
    rep = fingerprint.analyze(_chrome_signals(worker=ok_worker, iframe=ok_iframe), cfg, "chromium")
    assert next(c for c in rep["checks"] if c["key"] == "worker_consistency")["level"] == "pass"
    assert next(c for c in rep["checks"] if c["key"] == "iframe_consistency")["level"] == "pass"

    bad_worker = {**ok_worker, "languages": ["en-US"]}
    bad_iframe = {**ok_iframe, "webdriver": True}
    rep2 = fingerprint.analyze(_chrome_signals(worker=bad_worker, iframe=bad_iframe), cfg, "chromium")
    assert next(c for c in rep2["checks"] if c["key"] == "worker_consistency")["level"] == "fail"
    assert next(c for c in rep2["checks"] if c["key"] == "iframe_consistency")["level"] == "fail"


def test_fingerprint_ua_high_and_window_metrics():
    cfg = {"os": "windows", "locale": "zh-CN", "timezone": "Asia/Shanghai"}
    base = _chrome_signals()
    good_high = {"platform": "Windows", "platformVersion": "12.0.0", "mobile": False,
                 "fullVersionList": [{"brand": "Google Chrome", "version": "131.0.6778.86"}]}
    rep = fingerprint.analyze({**base, "uaHigh": good_high, "secureContext": True,
                               "window": {"innerWidth": 1200, "innerHeight": 800,
                                          "outerWidth": 1220, "outerHeight": 900}}, cfg, "chromium")
    assert next(c for c in rep["checks"] if c["key"] == "client_hints_high")["level"] == "pass"
    assert next(c for c in rep["checks"] if c["key"] == "window_metrics")["level"] == "pass"

    bad_high = {**good_high, "platformVersion": "", "fullVersionList": [{"brand": "Google Chrome", "version": "120.0.0.0"}]}
    flat_win = {"innerWidth": 800, "innerHeight": 600, "outerWidth": 800, "outerHeight": 600}
    rep2 = fingerprint.analyze({**base, "uaHigh": bad_high, "secureContext": True, "window": flat_win}, cfg, "chromium")
    assert next(c for c in rep2["checks"] if c["key"] == "client_hints_high")["level"] == "fail"
    assert next(c for c in rep2["checks"] if c["key"] == "window_metrics")["level"] == "warn"


def test_fingerprint_basic_render_driver_is_not_warned():
    cfg = {"os": "windows", "locale": "zh-CN", "timezone": "Asia/Shanghai"}
    sig = _chrome_signals(webgl={"vendor": "Google Inc. (Microsoft)",
                                 "renderer": "ANGLE (Microsoft, Microsoft Basic Render Driver (0x0000008C) Direct3D11 vs_5_0 ps_5_0, D3D11)"})
    rep = fingerprint.analyze(sig, cfg, "chromium")
    assert next(c for c in rep["checks"] if c["key"] == "webgl")["level"] == "pass"
    sig2 = _chrome_signals(webgl={"vendor": "Google Inc.", "renderer": "ANGLE (Google, SwiftShader Device (Subzero))"})
    rep2 = fingerprint.analyze(sig2, cfg, "chromium")
    assert next(c for c in rep2["checks"] if c["key"] == "webgl")["level"] == "warn"

# ---- v1.21: CDP 泄漏探针 / WebRTC+代理时区 / 外部基准审计（离线纯函数） ----
from browserkit import fp_audit  # noqa: E402


def _v121_signals(**kw):
    base = _chrome_signals(
        cdp={"runtimeEnableLeak": False, "automationGlobals": [], "webdriverGetterNative": True, "error": None},
        webrtc={"available": True, "blocked": False, "candidates": ["candidate:1 udp 2113 abc.local 5000 typ host"],
                "privateIps": [], "publicIps": [], "mdns": ["abc.local"], "error": None},
    )
    base.update(kw)
    return base


def test_fingerprint_cdp_probe_leak_and_globals():
    cfg = {"os": "windows", "locale": "zh-CN", "timezone": "Asia/Shanghai"}
    rep = fingerprint.analyze(_v121_signals(), cfg, "chromium")
    assert next(c for c in rep["checks"] if c["key"] == "cdp_runtime_leak")["level"] == "pass"
    assert next(c for c in rep["checks"] if c["key"] == "automation_globals")["level"] == "pass"
    assert next(c for c in rep["checks"] if c["key"] == "webdriver_native")["level"] == "pass"
    assert rep["ok"] is True and rep["score"] == 100

    leak = _v121_signals(cdp={"runtimeEnableLeak": True, "automationGlobals": ["__playwright__binding__"],
                              "webdriverGetterNative": False, "error": None})
    rep2 = fingerprint.analyze(leak, cfg, "chromium")
    levels = {c["key"]: c["level"] for c in rep2["checks"]}
    assert levels["cdp_runtime_leak"] == "fail"
    assert levels["automation_globals"] == "fail"
    assert levels["webdriver_native"] == "warn"
    assert rep2["ok"] is False


def test_fingerprint_webrtc_proxy_and_timezone():
    cfg = {"os": "windows", "locale": "zh-CN", "timezone": "Asia/Shanghai"}
    proxy = {"url": "http://user:pass@203.0.113.9:8080", "timezone": "Asia/Shanghai"}
    rep = fingerprint.analyze(_v121_signals(), cfg, "chromium", proxy=proxy)
    assert next(c for c in rep["checks"] if c["key"] == "webrtc_leak")["level"] == "pass"
    assert next(c for c in rep["checks"] if c["key"] == "proxy_timezone")["level"] == "pass"

    exposed = _v121_signals(webrtc={"available": True, "blocked": False,
                                    "candidates": ["candidate:1 1 udp 2113 192.168.1.20 5000 typ host"],
                                    "privateIps": ["192.168.1.20"], "publicIps": [], "mdns": [], "error": None})
    rep2 = fingerprint.analyze(exposed, cfg, "chromium", proxy=proxy)
    assert next(c for c in rep2["checks"] if c["key"] == "webrtc_leak")["level"] == "fail"

    guarded = fingerprint.analyze(exposed, {**cfg, "block_webrtc": True}, "chromium", proxy=proxy)
    assert next(c for c in guarded["checks"] if c["key"] == "webrtc_leak")["level"] == "fail"
    mdns_only = fingerprint.analyze(_v121_signals(), {**cfg, "block_webrtc": True}, "chromium", proxy=proxy)
    wl = next(c for c in mdns_only["checks"] if c["key"] == "webrtc_leak")
    assert wl["level"] == "pass" and "mDNS" in wl["expected"]

    bad_tz = fingerprint.analyze(_v121_signals(), cfg, "chromium",
                                 proxy={"url": "http://203.0.113.9:8080", "timezone": "America/New_York"})
    assert next(c for c in bad_tz["checks"] if c["key"] == "proxy_timezone")["level"] == "fail"


def test_fp_audit_select_sites_and_mask_ips():
    assert fp_audit.select_sites(None) == list(fp_audit.DEFAULT_SITES)
    assert fp_audit.select_sites("all") == list(fp_audit.SITES.keys())
    assert fp_audit.select_sites("sannysoft, sannysoft,creepjs") == ["sannysoft", "creepjs"]
    try:
        fp_audit.select_sites("nope")
        assert False, "should raise"
    except ValueError as e:
        assert "未知审计站点" in str(e)
    masked = fp_audit.mask_ips("出口 203.0.113.9 与 192.168.1.2; v6 2001:db8::1")
    assert "203.0.113.9" not in masked and "192.168.1.2" not in masked and "2001:db8::1" not in masked
    assert "<ip>" in masked


def test_fp_audit_summarize_and_offline_report():
    site = fp_audit.SITES["sannysoft"]
    row = fp_audit.summarize_site("sannysoft", site, status=200, elapsed_ms=12.3, extracted={
        "title": "Antibot", "rendered_len": 100,
        "hits": [{"kw": "webdriver", "text": "WebDriver (New) missing (passed) 1.2.3.4"},
                 {"kw": "bot", "text": "bot detected at 203.0.113.9"}],
        "failed_rows": ["HeadlessChrome 10.0.0.1 failed"], "red_hits": ["bot detected 10.0.0.2"],
    })
    assert row["ok"] is True and row["http_status"] == 200
    assert row["positive_hits"] == 1 and row["suspicious_hits"] == 1
    assert all("203.0.113.9" not in str(x) and "1.2.3.4" not in str(x) for x in row["hits"])
    assert "10.0.0.1" not in str(row["failed_rows"]) and "10.0.0.2" not in str(row["red_hits"])
    assert row["keywords"] == ["webdriver", "bot"]

    local = {"ok": True, "profile": "p", "engine": "chromium", "mode": "lite", "score": 100, "grade": "A"}
    rep = fp_audit.build_report(local, online_requested=False)
    assert rep["ok"] is True and rep["online"]["requested"] is False and rep["online"]["visited"] is False
    assert rep["online"]["sites"] == [] and "hint" in rep["online"]
    assert rep["online"]["disclaimer"]["zh"] and rep["online"]["disclaimer"]["en"]

    rep2 = fp_audit.build_report(local, online_requested=True, sites=[row])
    assert rep2["online"]["visited"] is True and rep2["online"]["summary"]["sites"] == 1
    assert rep2["online"]["summary"]["verdict"] == "observed"
    assert rep2["ok"] is True


def test_batch_allows_fingerprint_audit():
    from browserkit import batch
    assert "fingerprint_audit" in batch.ALLOWED_ACTIONS
