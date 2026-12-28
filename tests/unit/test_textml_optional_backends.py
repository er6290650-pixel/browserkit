"""Optional TextML backend regression (installed in the dedicated CI job; skipped locally if absent)."""
import json

import pytest

from browserkit import textml


def test_optional_backend_status_reports_real_packages(tmp_path, monkeypatch):
    pytest.importorskip("sklearn")
    pytest.importorskip("jieba")
    pytest.importorskip("rank_bm25")
    monkeypatch.setenv("BK_TEXTML_DIR", str(tmp_path))
    st = textml.status()
    assert st["ok"] is True
    assert st["backends"]["sklearn"] is True
    assert st["backends"]["jieba"] is True
    assert st["backends"]["rank_bm25"] is True


def test_tfidf_uses_real_jieba_when_installed(tmp_path, monkeypatch):
    jieba = pytest.importorskip("jieba")
    assert getattr(jieba, "lcut", None)
    monkeypatch.setenv("BK_TEXTML_DIR", str(tmp_path))
    data = tmp_path / "cls.jsonl"
    rows = [
        {"text": "支付订单失败需要退款", "label": "refund"},
        {"text": "退款什么时候到账", "label": "refund"},
        {"text": "物流配送进度查询", "label": "logistics"},
        {"text": "快递配送到了没有", "label": "logistics"},
    ]
    data.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n", encoding="utf-8")
    res = textml.train_tfidf(str(data), name="jieba_demo", epochs=60, use_jieba=True)
    assert res["ok"] is True
    assert res.get("warning") is None
    model = json.loads((tmp_path / "models" / "jieba_demo.json").read_text(encoding="utf-8"))
    assert model["config"]["jieba_used"] is True
    pred = textml.predict_task("tfidf", "jieba_demo", ["快递配送查询"])
    assert pred["ok"] is True and pred["predictions"][0]["label"] == "logistics"
