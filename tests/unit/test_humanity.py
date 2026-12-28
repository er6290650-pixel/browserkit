"""v1.31：拟人度评分（实验性）——三组分数、来源原始标注、日常/站点分、显著变化告警与隐私边界。"""
import asyncio
import json

import pytest

from browserkit import humanity, session


@pytest.fixture
def hl_env(tmp_path, monkeypatch):
    monkeypatch.setenv("BK_HUMANITY_DIR", str(tmp_path / "humanity"))
    monkeypatch.delenv("BK_HUMANITY", raising=False)
    monkeypatch.delenv("BK_JOURNAL_DIR", raising=False)
    return tmp_path


def _observe(profile, host, action, ts, dur=1000.0, ok=True, alert=None, error=None, url=None):
    entry = {
        "ts": ts, "kind": "action", "action": action, "ok": ok, "duration_ms": dur,
        "profile": profile, "url": url if url is not None else f"https://{host}/private/path?token=SECRET",
        "summary": {"captcha_alert": alert} if alert else {},
    }
    if error:
        entry["error"] = error
    return humanity.observe_journal_entry(entry)


def _seed_normal(profile="p1", host="example.com", base=1000000.0):
    acts = [("goto", 2100), ("snap", 3200), ("scroll", 1800), ("click", 2400), ("fill", 5200),
            ("type", 6100), ("press", 900), ("snap", 2600), ("scroll", 1400), ("click", 2800),
            ("snap", 3100), ("goto", 2300)]
    gaps = [3.4, 5.7, 2.1, 4.8, 3.9, 6.2, 2.7, 4.1, 3.1, 5.3, 2.4, 4.6]
    t = base
    for (act, dur), gap in zip(acts, gaps):
        t += gap
        assert _observe(profile, host, act, t, dur=dur)["recorded"] is True
    return t


def test_three_score_tables_and_source_label_are_preserved(hl_env):
    t = _seed_normal(base=1000000.0)
    _observe("p1", "example.com", "goto", t + 1.2, dur=120,
             alert={"detected": True, "kind": "cloudflare", "type": "cloudflare"})
    snap = humanity.snapshot(profile="p1", now=t + 3)
    assert snap["ok"] is True and snap["experimental"] is True and snap["local_only"] is True
    sc = snap["scores"]
    # 三样分数表：strict / sources / daily
    assert set(sc) >= {"strict", "sources", "daily", "labels"}
    assert sc["strict"]["method"] == "local_surrogate"
    assert sc["strict"]["worst_source"] == "cloudflare"
    assert sc["strict"]["score"] < sc["daily"]["score"]
    assert {s["source"] for s in sc["sources"]} >= {
        "cloudflare", "akamai", "datadome", "recaptcha", "hcaptcha", "waf"}
    cf = next(s for s in sc["sources"] if s["source"] == "cloudflare")
    assert cf["observed"] is True and cf["label"] == "cf_low" and "cf_challenge" in cf["evidence"]
    labels = sc["labels"]
    assert any(x["source"] == "cloudflare" and x["label"] == "cf_low" for x in labels)
    # 官方分未提供时明确为本地代理口径
    assert snap["privacy"]["local_only"] is True
    assert all(x["source"] != "cloudflare_official" for x in sc["sources"])


def test_three_scores_are_always_on_from_first_action(hl_env):
    # 不能等遇到风控才开启：第一条普通动作起三组分数就该常驻可评（无证据时也给出 provisional 分）
    assert _observe("p1", "example.com", "goto", 1000000.5, dur=2100.0)["recorded"] is True
    snap = humanity.snapshot(profile="p1", now=1000001.0)
    assert snap["always_on"] is True
    sc = snap["scores"]
    assert sc["daily"]["generic"] is not None and sc["daily"]["generic"] < 100
    assert sc["daily"]["provisional"] is True and "warmup_samples" in sc["daily"]["drivers"]
    assert sc["strict"]["score"] is not None and sc["strict"]["worst_source"]
    for src in sc["sources"]:
        assert src["score"] is not None, f"{src['source']} should be scored from first action"
        assert src["label"] != f"{src['source']}_unknown"
        assert not src["observed"] and src["evidence"] == []
    # 站点特化仍必须等真实历史基线，不能用首条数据硬编站点分
    assert sc["daily"]["site"] is None and sc["daily"]["site_status"] == "insufficient"
    # 无挑战信号、无显著下降时仍保持静默，只更新 last_seen
    assert humanity.check_alert(profile="p1", now=1000002.0) is None
    assert humanity.state_path().exists()
    # 补足 3 条普通动作后预热罚分消失，分数回到稳定口径
    for i in range(2):
        _observe("p1", "example.com", "snap", 1000003.0 + i * 3.4, dur=2500.0)
    snap2 = humanity.snapshot(profile="p1", now=1000011.0)
    assert snap2["scores"]["daily"]["provisional"] is False
    assert "warmup_samples" not in snap2["scores"]["daily"]["drivers"]


def test_daily_site_specialization_uses_local_history_baseline(hl_env):
    # 基线（>30 分钟前）建立 same-site 的日常节奏
    base = 1000000.0
    t = _seed_normal(profile="p1", host="example.com", base=base)
    now = base + 3600.0
    # 当前窗口：突然变快、间隔和耗时都高度规律、动作单一
    cur = now - 60.0
    for i in range(8):
        cur += 0.6
        assert _observe("p1", "example.com", "click", cur, dur=100.0)["recorded"] is True
    snap = humanity.snapshot(profile="p1", now=now)
    daily = snap["scores"]["daily"]
    assert daily["site_status"] == "ok"
    assert daily["site"] is not None and daily["site_confidence"] > 0
    assert daily["site_samples"] >= humanity.SITE_MIN_EVENTS
    assert "pace_vs_site" in daily["drivers"]
    assert "intervals_regular" in daily["drivers"] or "regular_vs_site" in daily["drivers"]
    assert daily["site"] < 100
    # 没有本站历史基线时，站点分必须诚实返回不足
    fresh = humanity.snapshot(profile="other", host="unknown.example", now=now)
    assert fresh["scores"]["daily"]["site_status"] == "insufficient"
    assert fresh["scores"]["daily"]["site"] is None


def test_alert_only_on_significant_change_and_no_repeat(hl_env):
    t = _seed_normal(base=1000000.0)
    now1 = t + 8.0
    assert humanity.check_alert(profile="p1", now=now1) is None  # 冷启动正常操作静默，只记录 last_seen
    assert humanity.state_path().exists()

    # 拟人度明显下降 + 出现 CF 挑战来源
    t2 = t + 20.0
    _observe("p1", "example.com", "goto", t2, dur=120,
             alert={"detected": True, "kind": "cloudflare", "type": "cloudflare"})
    for i in range(3):
        t2 += 0.65
        _observe("p1", "example.com", "snap", t2, dur=110)
    alert = humanity.check_alert(profile="p1", now=t2 + 2.0)
    assert alert is not None
    assert alert["level"] in ("warn", "critical")
    assert alert["labels"] and alert["labels"][0]["label"] == "cf_low"
    assert alert["strict"]["score"] is not None and alert["daily"]["score"] is not None
    assert any(k.startswith("drop_") or k.startswith("new_") for k in alert["why"])
    # 无新变化时不重复提示
    assert humanity.check_alert(profile="p1", now=t2 + 3.0) is None


def test_privacy_minimized_events_and_untrusted_input_tags(hl_env):
    # 原始 URL 路径/query、title、params、error 原文都不能进本地拟人度事件
    entry = {
        "ts": 1000010.0, "kind": "action", "action": "fill", "ok": False, "duration_ms": 12.0,
        "profile": "p1", "url": "https://user:pass@Example.com/secret/path?token=TOKEN123",
        "title": "SECRET_TITLE", "params": {"target": "#secret", "value": "SECRET_INPUT"},
        "error": "SECRET_ERROR_TEXT", "summary": {"captcha_alert": {"detected": True, "kind": "token_widget", "type": "recaptcha_v2"}},
    }
    r = humanity.observe_journal_entry(entry)
    assert r["recorded"] is True and "recaptcha_challenge" in r["signals"]
    raw = humanity.events_path().read_text(encoding="utf-8")
    for forbidden in ("TOKEN123", "SECRET", "secret/path", "SECRET_TITLE", "SECRET_INPUT", "user:pass", "#secret"):
        assert forbidden not in raw
    # host 归一化公开域名，不保存路径
    ev = json.loads(raw.strip().splitlines()[-1])
    assert ev["host"] == "example.com"
    snap = humanity.snapshot(profile="p1", now=1000012.0)
    assert "TOKEN123" not in json.dumps(snap, ensure_ascii=False)
    # 错误文本里出现厂商名时只落来源信号标签，不落原文
    _observe("p1", "example.com", "goto", 1000015.0, error="blocked by DataDome challenge SECRET_ERR")
    raw2 = humanity.events_path().read_text(encoding="utf-8")
    assert "SECRET_ERR" not in raw2 and "datadome_challenge" in raw2
    snap2 = humanity.snapshot(profile="p1", now=1000016.0)
    assert any(x["source"] == "datadome" and x["observed"] for x in snap2["scores"]["sources"])


class _Page:
    def __init__(self, url="https://example.com/x"):
        self.url = url

    async def evaluate(self, script):
        return {"url": self.url, "title": "CTX", "ready": "complete", "frames": 1, "blockers": []}


class _CtxSession(session.Session):
    def __init__(self, profile="hl-ctx"):
        self.profile = profile
        self.runtime_mode = "lite"
        self.page = _Page()
        self._errors = []
        self._error_seq = 0
        self._error_seen = 0
        self._last_context_url = ""
        self._auto_ctx_prev = {}
        self._pending_downloads = []
        self.downloads = []
        self.last_site_rule = None
        self._site_rule_url = ""

    def _inject_caps(self):
        return {"max_bytes": 1024, "blockers": 2, "errors": 2,
                "dataset_bytes": 280, "dataset_errors": 2}

    def media_sniff(self, *a, **k):
        async def _none():
            return None
        return _none()

    def net_digest(self):
        return None

    def errors_digest(self):
        return None

    def downloads_digest(self):
        return None

    def dataset_digest(self):
        return None


def test_session_context_injects_only_significant_humanity_alert(hl_env, monkeypatch):
    monkeypatch.setenv("BK_CONTEXT_MODE", "delta")
    monkeypatch.setattr(session.privacy, "compact", lambda: {"enabled": False})
    monkeypatch.setattr(session.site_rules, "site_context", lambda *a, **k: None)
    import time
    now = time.time()
    # 冷启动即出现 CF 挑战：管家应提示一次
    for i in range(3):
        _observe("hl-ctx", "example.com", "goto" if i == 0 else "snap", now - 2 + i * 0.65, dur=130,
                 alert={"detected": True, "kind": "cloudflare", "type": "cloudflare"} if i == 0 else None)
    s = _CtxSession("hl-ctx")
    out1 = asyncio.run(s.context_summary("snap"))
    assert "humanity" in out1
    hu = out1["humanity"]
    assert hu["experimental"] is True
    assert any(x["label"] == "cf_low" for x in hu["labels"])
    assert "strict" in hu and "daily" in hu and "msg" in hu
    # 分数未再显著变化时，下一回合不再自动出现
    out2 = asyncio.run(s.context_summary("snap"))
    assert "humanity" not in out2
    # 预算裁剪时 humanity 属于高优先级告警，不随普通可选块一起丢弃
    fitted = session._fit_auto_context({
        "page_state": {"url": "https://x.test/"},
        "humanity": hu,
        "dataset_digest": {"on": True, "records": 99, "bytes": 9999},
        "downloads_digest": {"count": 2, "last": {"name": "a" * 80}},
    }, 700)
    assert "humanity" in fitted


def test_disabled_and_clear_requires_yes(hl_env, monkeypatch):
    monkeypatch.setenv("BK_HUMANITY", "0")
    assert humanity.enabled() is False
    assert humanity.observe_journal_entry({"ts": 1, "kind": "action", "action": "goto"})["recorded"] is False
    monkeypatch.delenv("BK_HUMANITY", raising=False)
    _seed_normal(profile="p1", base=1000000.0)
    assert humanity.events_path().exists()
    r = humanity.clear()
    assert r["ok"] is False and r["code"] == "CONFIRM_REQUIRED"
    assert humanity.events_path().exists()
    r2 = humanity.clear(yes=True)
    assert r2["ok"] is True and not humanity.events_path().exists()


def test_cli_humanity_parser_and_score(hl_env, monkeypatch, capsys):
    from browserkit import cli
    _seed_normal(profile="p1", base=1000000.0)
    args = cli.build_parser().parse_args(["humanity", "score", "-p", "p1", "--url", "https://example.com/x?secret=1"])
    assert args.cmd == "humanity"
    res = cli._cmd_humanity(args)
    assert res["ok"] is True and res["experimental"] is True
    assert res["profile"] == "p1" and res["site"] == "example.com"
    assert set(res["scores"]) >= {"strict", "daily", "sources", "labels"}
    assert "secret=1" not in json.dumps(res, ensure_ascii=False)