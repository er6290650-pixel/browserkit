"""v1.30：dataset 精简运行摘要与每回合自动注入（不暴露隐私原文、预算可控、可关闭）。"""
import asyncio
import json

import pytest

from browserkit import dataset, modes, session


@pytest.fixture
def ds_env(tmp_path, monkeypatch):
    monkeypatch.delenv("BK_DATASET", raising=False)
    monkeypatch.delenv("BK_DATASET_INJECT", raising=False)
    monkeypatch.delenv("BK_DATASET_LLM_URL", raising=False)
    monkeypatch.setenv("BK_DATASET_DIR", str(tmp_path / "dataset"))
    monkeypatch.setenv("BK_JOURNAL_DIR", str(tmp_path / "journal"))
    monkeypatch.setattr(dataset, "_DIGEST_STATE", None)
    return tmp_path


def _write_records(lines):
    p = dataset.records_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    with p.open("w", encoding="utf-8") as fh:
        for line in lines:
            fh.write(line if line.endswith("\n") else line + "\n")


def _public_cmd(code="ELEMENT_NOT_FOUND", ok=False, ms=12.5, **extra):
    rec = {"v": 1, "kind": "command", "action": "fill", "ok": ok, "code": code, "duration_ms": ms, **extra}
    return json.dumps(rec, ensure_ascii=False)


def _probe(ttfb=120.0, total=240.0, mbps=12.3, stage="dns"):
    rec = {"v": 1, "kind": "probe",
           "network": {"ttfb_ms": ttfb, "total_ms": total, "bandwidth_probe": {"mbps": mbps},
                       "error_stage": stage}}
    return json.dumps(rec, ensure_ascii=False)


def test_runtime_digest_aggregates_and_is_incremental(ds_env):
    _write_records([_public_cmd(), _public_cmd(ms=22.5), _probe()])
    d1 = dataset.runtime_digest(max_errors=2, max_bytes=0)
    assert d1["on"] is True
    assert d1["records"] == 3
    assert d1["bytes"] == dataset.records_path().stat().st_size
    assert d1["kinds"] == {"command": 2, "probe": 1}
    assert d1["cmd"] == {"total": 2, "failed": 2, "p50_ms": 12.5}
    assert d1["errors"] == {"ELEMENT_NOT_FOUND": 2}
    assert d1["network"] == {"probes": 1, "ttfb_ms": 120.0, "total_ms": 240.0,
                             "mbps": 12.3, "stages": {"dns": 1}}

    # 追加后第二次调用只读取新增字节，摘要立即更新
    with dataset.records_path().open("a", encoding="utf-8") as fh:
        fh.write(_public_cmd(code="STALE_HANDLE", ms=2.0) + "\n")
    d2 = dataset.runtime_digest(max_errors=2, max_bytes=0)
    assert d2["records"] == 4 and d2["cmd"]["total"] == 3
    assert d2["errors"]["STALE_HANDLE"] == 1

    # 关闭采集开关后仅 on 状态变化，历史计数仍可观察
    dataset.set_enabled(False)
    d3 = dataset.runtime_digest(max_errors=2, max_bytes=0)
    assert d3["on"] is False and d3["records"] == 4
    assert dataset.set_enabled(True)["enabled"] is True


def test_runtime_digest_waits_for_complete_line(ds_env):
    line = _public_cmd()
    p = dataset.records_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    # 手工写入不带换行内容：视为未写完，不消费
    p.write_text(line, encoding="utf-8")
    d1 = dataset.runtime_digest(max_bytes=0)
    assert d1["records"] == 0
    with p.open("a", encoding="utf-8") as fh:
        fh.write("\n")
    d2 = dataset.runtime_digest(max_bytes=0)
    assert d2["records"] == 1


def test_runtime_digest_budgets_and_mode_caps(ds_env):
    lines = [_public_cmd(code="ELEMENT_NOT_FOUND_" + "X" * 20) for _ in range(3)]
    lines.append(_public_cmd(code="STALE_HANDLE"))
    lines += [_probe(ttfb=100 + i, mbps=10 + i) for i in range(3)]
    _write_records(lines)
    eco, lite, heavy = (modes.MODES[m]["inject"] for m in ("eco", "lite", "heavy"))
    assert eco["dataset_bytes"] <= lite["dataset_bytes"] <= heavy["dataset_bytes"]
    assert eco["dataset_errors"] <= lite["dataset_errors"] <= heavy["dataset_errors"]
    for m in ("eco", "lite", "heavy"):
        caps = modes.MODES[m]["inject"]
        d = dataset.runtime_digest(max_errors=caps["dataset_errors"], max_bytes=caps["dataset_bytes"])
        size = len(json.dumps(d, ensure_ascii=False).encode("utf-8"))
        assert size <= caps["dataset_bytes"], (m, size, d)
        assert d["records"] == 7 and d["on"] is True
    eco_d = dataset.runtime_digest(max_errors=1, max_bytes=eco["dataset_bytes"])
    assert "network" not in eco_d and "cmd" in eco_d
    # 极小预算回落为计数核心
    tiny = dataset.runtime_digest(max_errors=2, max_bytes=50)
    assert set(tiny) <= {"on", "records", "bytes"}
    assert len(json.dumps(tiny, ensure_ascii=False).encode("utf-8")) <= 50


def test_runtime_digest_has_no_private_raw_fields(ds_env):
    entry = {
        "ts": 1798372900.0, "kind": "action", "action": "fill", "ok": False, "code": "ELEMENT_NOT_FOUND",
        "duration_ms": 12.0, "url": "https://user:pass@Example.com/private/path?token=SECRET",
        "title": "SECRET_TITLE", "error": "SECRET_ERROR_TEXT",
        "params": {"target": "#secret-selector", "value": "SECRET_INPUT"},
        "summary": {"blocked": True},
    }
    assert dataset.observe_journal_entry(entry)["recorded"] is True
    raw = json.dumps(dataset.runtime_digest(max_bytes=0), ensure_ascii=False)
    for forbidden in ("SECRET", "secret", "example.com", "user:pass", "private/path", "token=", "selector"):
        assert forbidden not in raw
    # 注入摘要仅含白名单聚合字段
    d = dataset.runtime_digest(max_bytes=0)
    assert set(d) <= {"on", "records", "bytes", "kinds", "cmd", "errors", "network"}


class _Page:
    url = "https://ctx.invalid/page"

    async def evaluate(self, script):
        return {"url": self.url, "title": "CTX", "ready": "complete", "frames": 1, "blockers": []}


class _CtxSession(session.Session):
    def __init__(self):
        self.profile = "ctx-dataset"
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


def test_context_summary_auto_injects_dataset_digest_with_delta(ds_env, monkeypatch):
    monkeypatch.setenv("BK_CONTEXT_MODE", "delta")
    monkeypatch.setattr(session.privacy, "compact", lambda: {"enabled": False})
    monkeypatch.setattr(session.site_rules, "site_context", lambda *a, **k: None)
    s = _CtxSession()

    out1 = asyncio.run(s.context_summary("open"))
    assert out1["dataset_digest"]["on"] is True
    assert out1["dataset_digest"]["records"] == 0
    assert "dataset_digest" in out1["auto_delta"]["changed"]

    # 新增一条命令记录 → 下一次自动注入以 delta 形式带出更新
    dataset._append_record({"v": 1, "kind": "command", "action": "click", "ok": True, "duration_ms": 5.0})
    out2 = asyncio.run(s.context_summary("click"))
    assert out2["dataset_digest"]["records"] == 1
    assert out2["dataset_digest"]["cmd"] == {"total": 1, "failed": 0, "p50_ms": 5.0}
    assert out2["auto_delta"]["changed"] == ["dataset_digest"]
    size = len(json.dumps(out2["dataset_digest"], ensure_ascii=False).encode("utf-8"))
    assert size <= 280

    # 没有新记录时 delta 不重发
    out3 = asyncio.run(s.context_summary("snapshot"))
    assert "dataset_digest" not in out3
    assert out3["auto_delta"]["changed"] == []


def test_dataset_digest_can_be_disabled_by_env(ds_env, monkeypatch):
    monkeypatch.setenv("BK_CONTEXT_MODE", "full")
    monkeypatch.setenv("BK_DATASET_INJECT", "0")
    monkeypatch.setattr(session.privacy, "compact", lambda: {"enabled": False})
    monkeypatch.setattr(session.site_rules, "site_context", lambda *a, **k: None)
    s = _CtxSession()
    assert s.dataset_digest() is None
    out = asyncio.run(s.context_summary("open"))
    assert "dataset_digest" not in out
    st = dataset.status()
    assert st["auto_inject_enabled"] is False and st["auto_inject_env_override"] is False

    monkeypatch.delenv("BK_DATASET_INJECT", raising=False)
    assert dataset.inject_enabled() is True
    assert "dataset_digest" in asyncio.run(s.context_summary("snapshot"))


def test_fit_auto_context_keeps_small_dataset_digest_over_optional_blocks():
    out = {
        "page_state": {"url": "https://x.test/"},
        "trust": {"enabled": False},
        "dataset_digest": {"on": True, "records": 3, "bytes": 120, "cmd": {"total": 3, "failed": 0}},
        "downloads_digest": {"pending": 0, "count": 1, "last": {"name": "a" * 80}},
        "blockers": [{"type": "cookie_consent", "text": "x" * 120}],
    }
    fitted = session._fit_auto_context(dict(out), 300)
    assert "dataset_digest" in fitted
    assert session._json_size(fitted) <= 300