import json
import os

import pytest

from browserkit import data_clean, mcp_server, paths, textml


@pytest.fixture
def tml_env(tmp_path, monkeypatch):
    monkeypatch.delenv("BK_TEXTML_DIR", raising=False)
    monkeypatch.setenv("BK_TEXTML_DIR", str(tmp_path / "textml"))
    return tmp_path


def _write(path, rows, jsonl=True):
    path.parent.mkdir(parents=True, exist_ok=True)
    if jsonl:
        path.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in rows), encoding="utf-8")
    else:
        path.write_text(str(rows), encoding="utf-8")
    return str(path)


@pytest.fixture
def cls_data(tml_env):
    return _write(tml_env / "cls.jsonl", [
        {"text": "登录失败 密码错误", "label": "login"},
        {"text": "账号登录 验证码错误", "label": "login"},
        {"text": "下单支付 订单金额", "label": "order"},
        {"text": "购物车 结算 支付成功", "label": "order"},
        {"text": "页面 404 找不到", "label": "error"},
        {"text": "服务器 500 内部错误", "label": "error"},
    ])


@pytest.fixture
def tab_data(tml_env):
    return _write(tml_env / "tab.jsonl", [
        {"text": "支付订单", "features": {"amount": 100, "channel": "web"}, "label": "order"},
        {"text": "购物车结算", "features": {"amount": 50, "channel": "app"}, "label": "order"},
        {"text": "密码错误", "features": {"amount": 0, "channel": "web"}, "label": "login"},
        {"text": "验证码错误", "features": {"amount": 0, "channel": "app"}, "label": "login"},
    ])


@pytest.fixture
def ner_data(tml_env):
    rows = []
    for _ in range(4):
        rows += [
            {"tokens": list("登录失败"), "labels": ["B-action", "I-action", "I-action", "O"]},
            {"tokens": list("密码错误"), "labels": ["O", "O", "B-error", "I-error"]},
            {"tokens": list("支付失败"), "labels": ["B-action", "I-action", "I-action", "O"]},
            {"tokens": list("订单错误"), "labels": ["O", "O", "B-error", "I-error"]},
        ]
    return _write(tml_env / "ner.jsonl", rows)


@pytest.fixture
def docs_data(tml_env):
    return _write(tml_env / "docs.jsonl", [
        {"id": "d1", "text": "登录失败 密码错误 验证码"},
        {"id": "d2", "text": "支付订单 购物车 结算"},
        {"id": "d3", "text": "服务器 500 内部错误"},
        {"id": "d4", "text": "登录验证码 页面404"},
    ])


def _force_missing(monkeypatch, names=("fasttext", "vowpalwabbit", "sklearn", "jieba", "catboost", "lightgbm")):
    real = textml._has_mod
    monkeypatch.setattr(textml, "_has_mod", lambda n: False if n in names else real(n))


def test_status_contract_and_six_features(tml_env):
    st = textml.status()
    assert st["ok"] is True and st["experimental"] is True and st["stability"] == "experimental"
    assert st["local_only"] is True and st["auto_upload"] is False
    assert st["dir"].endswith("textml")
    ids = {f["id"] for f in st["features"]}
    assert ids == {"tfidf_linear", "fasttext", "tabular", "ner", "bm25", "vw"}
    assert "disclaimer" in st and ("实验性" in st["disclaimer"]["zh"] or "experimental" in st["disclaimer"]["en"].lower())
    assert textml.list_models()["items"] == []


def test_tfidf_train_predict_and_model_persistence(tml_env, cls_data):
    tr = textml.train_tfidf(cls_data, name="tfidf1", epochs=80, test_ratio=0.34)
    assert tr["ok"] and tr["experimental"] is True and tr["backend"] == "builtin"
    assert tr["task"] == "tfidf_linear" and len(tr["classes"]) == 3
    assert os.path.isfile(tr["model"])
    assert tr["metrics"]["train"]["accuracy"] >= 0.8
    pr = textml.predict_tfidf("tfidf1", ["支付订单失败", "404错误"])
    assert pr["ok"] and pr["count"] == 2
    labels = [x["label"] for x in pr["predictions"]]
    assert labels == ["order", "error"]
    assert all(0 <= x["confidence"] <= 1 for x in pr["predictions"])
    # 模型 JSON 可重新加载，且 list 能看见
    listed = {x["name"] for x in textml.list_models()["items"]}
    assert "tfidf1" in listed


def test_tfidf_models_and_errors(tml_env, cls_data, monkeypatch):
    _force_missing(monkeypatch)
    tr = textml.train_tfidf(cls_data, name="tfidf2", epochs=60, use_jieba=True, include_word=False, char_ngrams="2,3")
    assert tr["ok"] and tr["warning"] and "jieba" in tr["warning"]
    assert tr["metrics"]["train"]["accuracy"] >= 0.8
    pr = textml.predict_tfidf("tfidf2", ["登录密码错误"])
    assert pr["ok"] and pr["predictions"][0]["label"] == "login"
    miss = textml.train_tfidf(cls_data, name="tfidf_sk", backend="sklearn")
    assert miss["ok"] is False and miss["code"] == "BACKEND_MISSING"
    assert textml.predict_tfidf("no_such", ["x"])["code"] == "MODEL_NOT_FOUND"
    assert textml.train_tfidf(str(tml_env / "missing.jsonl"), name="x")["code"] == "BAD_INPUT"
    assert textml.train_tfidf(cls_data, name="../evil")["code"] == "BAD_INPUT"
    # 单类样本不能训练
    one = _write(tml_env / "one.jsonl", [{"text": "a", "label": "x"}, {"text": "b", "label": "x"}])
    r = textml.train_tfidf(one, name="one")
    assert r["ok"] is False and r["code"] == "TRAIN_FAILED"
    # TSV / 纯文本行格式
    tsv = _write(tml_env / "tsv.txt", "login\t登录失败\norder\t支付订单\n", jsonl=False)
    ok = textml.train_tfidf(tsv, name="tsv", epochs=20)
    assert ok["ok"] and set(ok["classes"]) == {"login", "order"}


def test_fasttext_builtin_fallback_and_missing(tml_env, cls_data, monkeypatch):
    _force_missing(monkeypatch, ("fasttext",))
    tr = textml.train_fasttext(cls_data, name="ft1", epoch=10)
    assert tr["ok"] and tr["experimental"] is True
    assert tr["backend"] == "builtin_hash_ngram" and tr["warning"]
    pr = textml.predict_fasttext("ft1", ["购物车结算", "密码错误"])
    assert pr["ok"] and pr["backend"] == "builtin_hash_ngram"
    assert [x["label"] for x in pr["predictions"]] == ["order", "login"]
    miss = textml.train_fasttext(cls_data, name="ft2", backend="fasttext")
    assert miss["ok"] is False and miss["code"] == "BACKEND_MISSING"
    assert "fasttext" in miss["hint"]
    assert textml.predict_fasttext("nope", ["x"])["code"] == "MODEL_NOT_FOUND"


def test_tabular_fusion_train_predict(tml_env, tab_data):
    tr = textml.train_tabular(tab_data, name="tab1", epochs=80, test_ratio=0.25)
    assert tr["ok"] and tr["experimental"] is True and tr["backend"] == "builtin_linear_fusion"
    assert tr["metrics"]["train"]["accuracy"] >= 0.8
    assert any(k.endswith(":amount") for k in tr.get("feature_keys") or [])
    pr = textml.predict_tabular("tab1", [{"text": "支付订单", "features": {"amount": 99, "channel": "web"}}])
    assert pr["ok"] and pr["predictions"][0]["label"] == "order"
    # 数值特征有界缩放，logit 不应爆炸到 1e6
    top = pr["predictions"][0]["scores"][0]["score"]
    assert abs(top) < 1000
    pr2 = textml.predict_tabular("tab1", [{"text": "验证码错误", "features": {"amount": 0, "channel": "app"}}])
    assert pr2["predictions"][0]["label"] == "login"
    bad = textml.train_tabular(tab_data, name="tab_cb", backend="catboost")
    assert bad["ok"] is False and bad["code"] == "BACKEND_MISSING"


def test_ner_train_and_tag(tml_env, ner_data):
    tr = textml.train_ner(ner_data, name="ner1", epochs=15)
    assert tr["ok"] and tr["experimental"] is True and tr["backend"] == "builtin"
    assert {"O", "B-action", "I-action", "B-error", "I-error"} <= set(tr["labels"])
    res = textml.tag_ner("ner1", ["支付失败", "订单错误"])
    assert res["ok"] and res["count"] == 2
    first = res["results"][0]
    assert len(first["tokens"]) == len(first["labels"])
    assert first["entities"], "应至少识别出一个实体"
    assert any(e["type"] in ("action", "error") for e in first["entities"])
    miss = textml.train_ner(ner_data, name="ner2", backend="crf")
    assert miss["ok"] is False and miss["code"] == "BACKEND_MISSING"
    bad = _write(tml_env / "badner.jsonl", [{"tokens": ["a", "b"], "labels": ["O"]}])
    assert textml.train_ner(bad, name="x")["code"] == "BAD_INPUT"
    assert textml.tag_ner("missing", ["x"])["code"] == "MODEL_NOT_FOUND"


def test_bm25_index_and_search(tml_env, docs_data):
    idx = textml.index_bm25(docs_data, name="bm1", k1=1.5, b=0.75)
    assert idx["ok"] and idx["experimental"] is True and idx["docs"] == 4
    assert os.path.isfile(idx["index"])
    sr = textml.search_bm25("bm1", "支付结算", top_k=3)
    assert sr["ok"] and sr["count"] >= 1
    assert sr["results"][0]["id"] == "d2"
    assert sr["results"][0]["score"] > 0
    sr2 = textml.search_bm25("bm1", "qqzzxx", top_k=3)
    assert sr2["ok"] and sr2["count"] == 0
    assert textml.search_bm25("missing", "x")["code"] == "INDEX_NOT_FOUND"
    plain = _write(tml_env / "plain.txt", "第一行 登录\n第二行 支付\n", jsonl=False)
    idx2 = textml.index_bm25(plain, name="bm_plain")
    assert idx2["ok"] and idx2["docs"] == 2
    assert textml.search_bm25("bm_plain", "登录")["results"][0]["id"] == "doc-1"


def test_vw_builtin_fallback_and_missing(tml_env, cls_data, monkeypatch):
    _force_missing(monkeypatch, ("vowpalwabbit",))
    tr = textml.train_vw(cls_data, name="vw1", epochs=60)
    assert tr["ok"] and tr["experimental"] is True
    assert tr["backend"] == "builtin_hash_online" and tr["warning"]
    pr = textml.predict_vw("vw1", ["404错误", "购物车结算"])
    assert pr["ok"] and [x["label"] for x in pr["predictions"]] == ["error", "order"]
    miss = textml.train_vw(cls_data, name="vw2", backend="vw")
    assert miss["ok"] is False and miss["code"] == "BACKEND_MISSING"
    assert textml.predict_vw("missing", ["x"])["code"] == "MODEL_NOT_FOUND"


def test_clear_and_list(tml_env, cls_data, docs_data):
    assert textml.train_tfidf(cls_data, name="c1", epochs=20)["ok"]
    assert textml.index_bm25(docs_data, name="c1")["ok"]
    m = textml.list_models()
    assert m["ok"] and m["count"] == 2 and {x["kind"] for x in m["items"]} == {"model", "index"}
    no = textml.clear()
    assert no["ok"] is False and no["code"] == "CONFIRM_REQUIRED"
    yes = textml.clear(yes=True)
    assert yes["ok"] and yes["removed_files"] == 2
    assert not (tml_env / "textml").exists()
    assert textml.status()["counts"]["models"] == 0


def test_cli_textml_json_output(tml_env, cls_data, docs_data, monkeypatch, capsys):
    from browserkit.cli import main

    def run(argv):
        monkeypatch.setattr("sys.argv", ["bk"] + argv)
        try:
            main()
            rc = 0
        except SystemExit as e:
            rc = int(e.code or 0)
        out = capsys.readouterr().out
        return rc, json.loads(out)

    rc, st = run(["textml", "status"])
    assert rc == 0 and st["ok"] and st["experimental"] is True
    rc, tr = run(["textml", "tfidf", "train", "--data", cls_data, "--name", "cli_tf", "--epochs", "60"])
    assert rc == 0 and tr["ok"] and tr["experimental"] is True
    rc, pr = run(["textml", "tfidf", "predict", "--name", "cli_tf", "--text", "404错误"])
    assert rc == 0 and pr["ok"] and pr["predictions"][0]["label"] == "error"
    rc, bi = run(["textml", "bm25", "index", "--data", docs_data, "--name", "cli_bm"])
    assert rc == 0 and bi["ok"]
    rc, bs = run(["textml", "bm25", "search", "--name", "cli_bm", "--query", "支付结算"])
    assert rc == 0 and bs["ok"] and bs["results"][0]["id"] == "d2"
    rc, ls = run(["bk", "textml", "list"] if False else ["textml", "list"])
    assert rc == 0 and ls["count"] == 2
    rc, bad = run(["textml", "tfidf", "predict", "--name", "cli_tf"])
    assert rc == 1 and bad["ok"] is False and bad["code"] == "MISSING_TEXT"
    rc, clr = run(["textml", "clear", "--yes"])
    assert rc == 0 and clr["ok"]


def test_mcp_browser_textml_tool(tml_env, cls_data, tab_data, ner_data, docs_data, monkeypatch):
    names = {t["name"] for t in mcp_server.TOOLS}
    assert "browser_textml" in names
    tool = next(t for t in mcp_server.TOOLS if t["name"] == "browser_textml")
    assert "experimental" in tool["description"].lower() or "实验性" in tool["description"]
    assert "textml" in json.dumps(mcp_server.TOOLS, ensure_ascii=False)
    st = mcp_server.call_tool("browser_textml", {"action": "status"})
    assert st["ok"] and st["experimental"] is True
    tr = mcp_server.call_tool("browser_textml", {
        "action": "train", "task": "tfidf", "dataset": cls_data, "name": "mcp_tf", "epochs": 60})
    assert tr["ok"] and tr["experimental"] is True
    pr = mcp_server.call_tool("browser_textml", {
        "action": "predict", "task": "tfidf", "name": "mcp_tf", "texts": ["支付订单"]})
    assert pr["ok"] and pr["predictions"][0]["label"] == "order"
    tab = mcp_server.call_tool("browser_textml", {
        "action": "train", "task": "tabular", "dataset": tab_data, "name": "mcp_tab", "epochs": 60})
    assert tab["ok"]
    tp = mcp_server.call_tool("browser_textml", {
        "action": "predict", "task": "tabular", "name": "mcp_tab",
        "rows": [{"text": "支付订单", "features": {"amount": 10, "channel": "web"}}]})
    assert tp["ok"] and tp["predictions"][0]["label"] == "order"
    ner = mcp_server.call_tool("browser_textml", {
        "action": "train", "task": "ner", "dataset": ner_data, "name": "mcp_ner", "epochs": 10})
    assert ner["ok"]
    tag = mcp_server.call_tool("browser_textml", {"action": "ner_tag", "name": "mcp_ner", "texts": ["支付失败"]})
    assert tag["ok"] and tag["results"][0]["entities"]
    bi = mcp_server.call_tool("browser_textml", {"action": "bm25_index", "dataset": docs_data, "name": "mcp_bm"})
    assert bi["ok"]
    bs = mcp_server.call_tool("browser_textml", {"action": "bm25_search", "name": "mcp_bm", "query": "404错误"})
    assert bs["ok"] and bs["results"][0]["id"] in ("d3", "d4")
    bad = mcp_server.call_tool("browser_textml", {"action": "train", "task": "tfidf"})
    assert bad["ok"] is False and bad["code"] == "BAD_ARGS"
    bad2 = mcp_server.call_tool("browser_textml", {"action": "wat"})
    assert bad2["ok"] is False and bad2["code"] == "BAD_ACTION"
    ls = mcp_server.call_tool("browser_textml", {"action": "list"})
    assert ls["ok"] and ls["count"] >= 4
    no = mcp_server.call_tool("browser_textml", {"action": "clear"})
    assert no["ok"] is False and no["code"] == "CONFIRM_REQUIRED"
    yes = mcp_server.call_tool("browser_textml", {"action": "clear", "yes": True})
    assert yes["ok"] and yes["removed_files"] >= 4


def test_data_clean_textml_category(tml_env, cls_data, monkeypatch):
    data_root = tml_env / "data_root"
    monkeypatch.setattr(paths, "DATA_DIR", data_root)
    monkeypatch.setenv("BK_TEXTML_DIR", str(data_root / "textml"))
    assert textml.train_tfidf(cls_data, name="dc1", epochs=30)["ok"]
    st = data_clean.status()
    cat = next(c for c in st["categories"] if c["name"] == "textml")
    assert cat["cleanable"] is True and cat["files"] >= 1 and cat["bytes"] > 0
    assert "textml" in st["policies"]["never_touch"] or "data/textml" not in st["policies"]["never_touch"]
    dry = data_clean.clean(what="textml", older_than_days=0, dry_run=True)
    assert dry["ok"] and dry["matched_files"] == 1 and dry["deleted_files"] == 0
    no = data_clean.clean(what="textml", older_than_days=0, dry_run=False, yes=False)
    assert no["ok"] is False and no["code"] == "CONFIRM_REQUIRED"
    done = data_clean.clean(what="textml", older_than_days=0, dry_run=False, yes=True)
    assert done["ok"] and done["deleted_files"] == 1
    assert "textml" in ",".join(data_clean.CLEANABLE)
    # 未知类别不受支持
    bad = data_clean.clean(what="textml_vault", older_than_days=0, dry_run=True)
    assert bad["ok"] is False and bad["code"] == "BAD_CATEGORY"