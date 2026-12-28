import json
import time
from pathlib import Path

import pytest

from browserkit import cli, humanity, mcp_server, route, route_policy, textml


@pytest.fixture
def exp_env(tmp_path, monkeypatch):
    monkeypatch.delenv("BK_ROUTE_STRATEGY", raising=False)
    monkeypatch.delenv("BK_ROUTE_POLICY_PATH", raising=False)
    monkeypatch.delenv("BK_ROUTE_DECISION_LOG", raising=False)
    monkeypatch.delenv("BK_HUMANITY", raising=False)
    monkeypatch.setenv("BK_ROUTES_PATH", str(tmp_path / "routes" / "routes.json"))
    monkeypatch.setenv("BK_TEXTML_DIR", str(tmp_path / "textml"))
    monkeypatch.setenv("BK_HUMANITY_DIR", str(tmp_path / "humanity"))
    return tmp_path


def test_route_policy_promote_rollback_resolution_and_confirmation(exp_env):
    show = route_policy.show_policy()
    assert show["ok"] and show["active_strategy"] == "ucb"
    assert route.normalize_strategy(None) == "ucb"
    denied = route_policy.handle_action("policy_promote", {"strategy": "greedy"})
    assert denied["ok"] is False and denied["code"] == "CONFIRM_REQUIRED"
    prom = route_policy.handle_action("policy_promote", {"strategy": "greedy", "reason": "test", "yes": True})
    assert prom["ok"] and prom["changed"] is True and prom["active_strategy"] == "greedy"
    assert prom["previous_strategy"] == "ucb"
    assert route.normalize_strategy(None) == "greedy"
    assert route.normalize_strategy("linucb") == "linucb"
    import os
    os.environ["BK_ROUTE_STRATEGY"] = "thompson"
    try:
        assert route.normalize_strategy(None) == "thompson"
    finally:
        os.environ.pop("BK_ROUTE_STRATEGY", None)
    sb = route.strategies_info()
    assert sb["active_strategy"] == "greedy" and sb["effective_strategy"] == "greedy"
    assert sb["guardrails"]["min_samples"] == 30
    rb_denied = route_policy.handle_action("policy_rollback", {})
    assert rb_denied["ok"] is False and rb_denied["code"] == "CONFIRM_REQUIRED"
    rb = route_policy.handle_action("policy_rollback", {"yes": True})
    assert rb["ok"] and rb["changed"] and rb["active_strategy"] == "ucb"
    hist = route_policy.show_policy()["history"]
    assert [h["action"] for h in hist] == ["promote", "rollback"]


def test_route_policy_guardrails_apply_blocks_and_confirmation(exp_env, monkeypatch):
    fake_eval = {
        "ok": True, "baseline": "ucb",
        "strategies": ["greedy", "thompson", "ucb"],
        "dataset": {"n_used": 48, "dataset_mode": "simulated_replay"},
        "results": [], "warnings": [], "stability_check": None,
        "comparisons": [
            {"strategy": "greedy", "baseline": "ucb", "reward_diff": 0.05,
             "p_value": 0.001, "significant_0_05": True, "significant_bonferroni": True,
             "success_rate_diff": 0.02},
            {"strategy": "thompson", "baseline": "ucb", "reward_diff": 0.08,
             "p_value": 0.20, "significant_0_05": False, "significant_bonferroni": False,
             "success_rate_diff": -0.20},
        ],
    }
    monkeypatch.setattr(route, "evaluate_routes", lambda req, path=None: {"ok": True, **json.loads(json.dumps(fake_eval))})
    no_yes = route_policy.evaluate_guardrails({"apply": True, "bootstrap": 10})
    assert no_yes["ok"] and no_yes["recommended_strategy"] == "greedy"
    assert no_yes["eligible"] == ["greedy"]
    assert no_yes["applied"] is False and no_yes["confirmation_required"] is True
    assert route_policy.show_policy()["active_strategy"] == "ucb"
    applied = route_policy.evaluate_guardrails({"apply": True, "yes": True, "bootstrap": 10})
    assert applied["applied"] is True and applied["recommended_strategy"] == "greedy"
    assert route_policy.show_policy()["active_strategy"] == "greedy"
    assert route_policy.show_policy()["history"][-1]["by"] == "guardrail_auto"
    results = {x["strategy"]: x for x in applied["guardrail_results"]}
    th = {c["name"]: c for c in results["thompson"]["checks"]}
    assert th["significance"]["passed"] is False
    assert th["success_guard"]["passed"] is False
    assert results["greedy"]["eligible"] is True
    # 样本不足/阻塞警告时不允许切换
    monkeypatch.setattr(route, "evaluate_routes", lambda req, path=None: {
        **json.loads(json.dumps(fake_eval)),
        "baseline": "greedy",
        "dataset": {"n_used": 2},
        "warnings": ["样本量 2 < 30，置信区间与显著性检验可能不可靠。"],
    })
    blocked = route_policy.evaluate_guardrails({"apply": True, "yes": True, "bootstrap": 10})
    assert blocked["recommended_action"] == "keep" and blocked["applied"] is False
    assert blocked["recommended_strategy"] == "greedy"


def test_route_policy_cli_and_mcp_schema(exp_env, monkeypatch, capsys):
    monkeypatch.setattr("sys.argv", ["bk", "route", "policy", "show"])
    cli.main()
    o = json.loads(capsys.readouterr().out)
    assert o["ok"] and o["active_strategy"] == "ucb" and o["experimental"] is True
    monkeypatch.setattr("sys.argv", ["bk", "route", "policy", "promote", "--strategy", "epsilon_greedy", "--yes"])
    cli.main()
    o2 = json.loads(capsys.readouterr().out)
    assert o2["ok"] and o2["active_strategy"] == "epsilon_greedy"
    tools = {t["name"]: t for t in mcp_server.TOOLS}
    enum = tools["browser_route"]["inputSchema"]["properties"]["action"]["enum"]
    for act in ("policy_show", "policy_evaluate", "policy_promote", "policy_rollback"):
        assert act in enum
    props = tools["browser_route"]["inputSchema"]["properties"]
    assert "apply" in props and "guardrails" in props and "reason" in props


def test_textml_eval_confusion_and_ner_holdout(exp_env):
    cls = exp_env / "cls.jsonl"
    rows = [
        {"text": "登录失败 密码错误", "label": "login"},
        {"text": "账号登录 验证码错误", "label": "login"},
        {"text": "下单支付 订单金额", "label": "order"},
        {"text": "购物车 结算 支付成功", "label": "order"},
        {"text": "页面 404 找不到", "label": "error"},
        {"text": "服务器 500 内部错误", "label": "error"},
    ]
    cls.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in rows), encoding="utf-8")
    tr = textml.train_tfidf(str(cls), name="eval_cls", epochs=80, test_ratio=0.34)
    assert tr["ok"]
    assert "confusion" in tr["metrics"]["train"]
    assert "macro_precision" in tr["metrics"]["train"]
    ev = textml.evaluate_task("tfidf", "eval_cls", str(cls))
    assert ev["ok"] and ev["samples"] == 6
    assert ev["metrics"]["accuracy"] >= 0.8
    assert isinstance(ev["metrics"]["confusion"], dict)
    assert "error_examples" in ev
    assert textml.evaluate_task("bm25", "x", str(cls))["code"] == "BAD_TASK"

    ner = exp_env / "ner.jsonl"
    ner_rows = []
    for _ in range(4):
        ner_rows += [
            {"tokens": list("登录失败"), "labels": ["B-action", "I-action", "I-action", "O"]},
            {"tokens": list("密码错误"), "labels": ["O", "O", "B-error", "I-error"]},
        ]
    ner.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in ner_rows), encoding="utf-8")
    ntr = textml.train_ner(str(ner), name="ner_eval", epochs=15, test_ratio=0.25)
    assert ntr["ok"] and "holdout" in ntr["metrics"]
    hold = ntr["metrics"]["holdout"]
    assert {"token_accuracy", "entity_precision", "entity_recall", "entity_f1"} <= set(hold)
    nev = textml.evaluate_task("ner", "ner_eval", str(ner))
    assert nev["ok"] and nev["metrics"]["tokens"] == len(ner_rows) * 4
    assert 0.0 <= nev["metrics"]["entity_f1"] <= 1.0


def test_textml_vw_incremental_update_and_cli_mcp(exp_env, monkeypatch, capsys):
    cls = exp_env / "vw.jsonl"
    rows = [
        {"text": "登录失败 密码错误", "label": "login"},
        {"text": "账号登录 验证码错误", "label": "login"},
        {"text": "下单支付 订单金额", "label": "order"},
        {"text": "购物车 结算 支付成功", "label": "order"},
    ]
    cls.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in rows), encoding="utf-8")
    tr = textml.train_vw(str(cls), name="vw_inc", epochs=40, backend="builtin")
    assert tr["ok"] and tr["backend"] == "builtin_hash_online"
    upd = textml.update_vw("vw_inc", str(cls), epochs=2, lr=0.1, seed=7)
    assert upd["ok"] and upd["updated_samples"] == 4
    assert upd["total_samples"] == 8
    assert upd["before"]["samples"] == 4 and upd["after"]["samples"] == 4
    assert "confusion" in upd["after"]
    bad_rows = exp_env / "vw_bad.jsonl"
    bad_rows.write_text(json.dumps({"text": "x", "label": "unknown"}, ensure_ascii=False), encoding="utf-8")
    bad = textml.update_vw("vw_inc", str(bad_rows))
    assert bad["ok"] is False and bad["code"] == "UPDATE_FAILED"
    assert textml.predict_vw("vw_inc", ["404错误", "购物车结算"])["ok"] is True

    monkeypatch.setattr("sys.argv", ["bk", "textml", "eval", "--task", "tfidf", "--name", "nope", "--data", str(cls)])
    with pytest.raises(SystemExit):
        cli.main()
    out = json.loads(capsys.readouterr().out)
    assert out["ok"] is False
    ev = mcp_server.call_tool("browser_textml", {"action": "eval", "task": "vw", "name": "vw_inc", "dataset": str(cls)})
    assert ev["ok"] and ev["metrics"]["samples"] == 4
    mup = mcp_server.call_tool("browser_textml", {"action": "vw_update", "name": "vw_inc", "dataset": str(cls), "epochs": 1})
    assert mup["ok"] and mup["total_samples"] == 12
    enum = {t["name"]: t for t in mcp_server.TOOLS}["browser_textml"]["inputSchema"]["properties"]["action"]["enum"]
    assert "eval" in enum and "vw_update" in enum


def test_humanity_history_trend_and_cli(exp_env, monkeypatch, capsys):
    t = 1_000_000.0
    acts = [("goto", 2100), ("snap", 3200), ("scroll", 1800), ("click", 2400), ("fill", 5200),
            ("type", 6100), ("press", 900), ("snap", 2600), ("scroll", 1400), ("click", 2800),
            ("snap", 3100), ("goto", 2300)]
    gaps = [3.4, 5.7, 2.1, 4.8, 3.9, 6.2, 2.7, 4.1, 3.1, 5.3, 2.4, 4.6]
    for (act, dur), gap in zip(acts, gaps):
        t += gap
        entry = {"ts": t, "kind": "action", "action": act, "ok": True, "duration_ms": dur,
                 "profile": "p1", "url": "https://example.com/a?token=SECRET", "summary": {}}
        assert humanity.observe_journal_entry(entry)["recorded"] is True
    assert humanity.check_alert(profile="p1", url="https://example.com/a?token=SECRET", now=t + 1.0) is None
    evil = {"ts": t + 5.0, "kind": "action", "action": "goto", "ok": False,
            "duration_ms": 120.0, "profile": "p1", "url": "https://example.com/secret/path?token=SECRET",
            "summary": {"captcha_alert": {"detected": True, "kind": "cloudflare", "type": "cloudflare"}}}
    assert humanity.observe_journal_entry(evil)["recorded"] is True
    alert = humanity.check_alert(profile="p1", url="https://example.com/secret/path?token=SECRET", now=t + 8.0)
    assert alert is not None
    hist = humanity.history(profile="p1", limit=10)
    assert hist["ok"] and hist["total"] >= 2 and hist["returned"] >= 2
    assert hist["summary"]["points"] >= 2
    assert hist["summary"]["trend"] in ("improving", "declining", "stable")
    assert hist["summary"]["strict"]["latest"] is not None
    assert hist["summary"]["daily"]["latest"] is not None
    blob = json.dumps(hist, ensure_ascii=False)
    assert "SECRET" not in blob and "secret/path" not in blob
    assert all("url" not in item for item in hist["items"])
    assert humanity.status()["history_count"] >= 2
    monkeypatch.setattr("sys.argv", ["bk", "humanity", "history", "-p", "p1", "--limit", "5"])
    cli.main()
    out = json.loads(capsys.readouterr().out)
    assert out["ok"] and out["total"] >= 2 and out["experimental"] is True
    assert "SECRET" not in json.dumps(out, ensure_ascii=False)
