"""v1.18 离线单测：批量模式 & 声明式脚本工作流 & 显式 opt-in 本地 Python 脚本。"""
import ast
import asyncio
import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from browserkit import batch, cli, client, daemon, journal, mcp_server, script  # noqa: E402


def run(coro):
    return asyncio.run(coro)


async def _basic_fake(profile, action, params):
    if action == "goto":
        return {"ok": True, "url": "https://example.com/demo?a=1", "title": "Demo",
                "refs": [{"ref": "e1", "role": "link", "name": "Go"}], "text": "hello",
                "page_state": {"heavy": True}, "run_id": "run-raw-123", "trust": {"on": False}}
    if action == "click":
        if params.get("target") == "pay":
            return {"ok": False, "code": "CONFIRMATION_REQUIRED", "confirmation_required": True,
                    "confirm_id": "cf-1", "expires_in": 300, "risk": "irreversible",
                    "hint": "需要独立确认", "next_action": {"action": "confirm",
                                                          "params": {"confirm_id": "cf-1", "yes": True}}}
        return {"ok": True, "url": "https://example.com/demo", "adaptive": {"css": "a"},
                "heavy_auto": {"drop": True}}
    if action == "note":
        return {"ok": True, "noted": True, "text": params.get("text"), "url": "https://example.com/demo"}
    if action == "eval":
        return {"ok": True, "result": params.get("script")}
    if action == "snapshot":
        return {"ok": True, "url": "https://example.com/final", "title": "Final",
                "refs": [{"ref": "e1"}], "text": "final text", "page_state": {"heavy": True},
                "run_id": "run-final"}
    if action == "open":
        return {"ok": True, "profile": profile, "url": params.get("url"), "refs": [], "text": "ok",
                "page_state": {"heavy": True}}
    if action == "close":
        return {"ok": True, "closed": True, "profile": profile}
    return {"ok": True, "result": params}


def _collect_exec():
    calls = []

    async def fake(profile, action, params):
        calls.append({"profile": profile, "action": action, "params": json.loads(json.dumps(params))})
        return await _basic_fake(profile, action, params)

    return calls, fake


# ---- validation / dry-run ---------------------------------------------------

def test_validate_batch_spec_and_plan_has_no_params_or_secrets():
    spec = {"version": 1, "name": "demo", "profile": "p1",
            "steps": [
                {"action": "open", "url": "https://example.com/?token=SECRET_VALUE"},
                {"action": "click", "target": "e1", "id": "go"},
                {"action": "eval", "script": "() => document.title"},
            ],
            "final_snapshot": {"max_refs": 20, "include_text": False}}
    v = batch.validate_spec(spec)
    assert v["ok"] and v["errors"] == []
    norm = v["spec"]
    assert norm["mode"] == "batch" and norm["profile"] == "p1"
    assert norm["compact"] is True and norm["on_error"] == "stop"
    assert norm["final_snapshot"] == {"max_refs": 20, "include_text": False}
    plan = v["plan"]
    assert plan["dry_run"] is True and plan["static_actions"] == 4
    assert plan["actions"] == ["open", "click", "eval", "snapshot"]
    assert plan["steps"][-1]["id"] == "final_snapshot"
    blob = json.dumps(plan, ensure_ascii=False)
    assert "SECRET_VALUE" not in blob and "https://example.com" not in blob
    # batch 模式数组形态也接受
    v2 = batch.validate_spec([{"action": "note", "text": "hi"}])
    assert v2["ok"] and v2["plan"]["actions"] == ["note"]
    # 选项覆盖
    v3 = batch.validate_spec(spec, profile="cli-override", compact=False, on_error="continue",
                             max_seconds=30, max_steps=8)
    assert v3["ok"] and v3["spec"]["profile"] == "cli-override"
    assert v3["spec"]["compact"] is False and v3["spec"]["on_error"] == "continue"
    assert v3["spec"]["max_seconds"] == 30.0 and v3["spec"]["max_steps"] == 8


def test_validate_batch_rejects_unsafe_or_malformed_specs_without_echoing_values():
    cases = [
        ({"steps": []}, "steps"),
        ({"steps": [{"action": "definitely_not_an_action", "secret": "TOP_SECRET_VALUE"}]}, "不支持的动作"),
        ({"steps": [{"action": "confirm", "confirm_id": "cf-1"}]}, "不允许"),
        ({"steps": [{"action": "confirm_list"}]}, "不允许"),
        ({"steps": [{"action": "batch", "steps": []}]}, "不允许"),
        ({"steps": [{"action": "goto"}]}, "缺少必填参数"),
        ({"steps": [{"action": "open", "url": "https://x", "when": "${x}"}]}, "when"),
        ({"vars": {"x": 1}, "steps": [{"action": "note", "text": "${x}"}]}, "vars"),
        ({"steps": [{"action": "if", "then": []}]}, "不能同时包含"),
        ({"steps": [{"action": "note", "text": "x", "if": "${x}"}]}, "不能同时包含"),
        ({"steps": [{"action": "note", "text": "x", "profile": "other"}]}, "步骤级 profile"),
        ({"steps": [{"action": "note", "text": "x"}, {"if": "true", "then": []}]}, "batch 模式"),
        ({"steps": [{"action": "note", "text": "x"}], "unknown": 1}, "未知字段"),
        ({"steps": [{"action": "note", "text": "x"}], "max_seconds": 0}, "max_seconds"),
        ({"steps": [{"action": "note", "text": "x"}], "max_seconds": 999}, "max_seconds"),
        ({"steps": [{"action": "note", "text": "x"}], "max_steps": 0}, "max_steps"),
        ({"max_steps": 2, "steps": [{"action": "note", "text": "a"}, {"action": "note", "text": "b"},
                                    {"action": "note", "text": "c"}]}, "超过 max_steps"),
        ({"steps": [{"action": "note", "text": "x"}], "on_error": "explode"}, "on_error"),
        ({"steps": [{"action": "note", "text": "x", "on_error": "explode"}]}, "on_error"),
        ({"steps": [{"action": "note", "text": "x"}], "final_snapshot": {"max_refs": 0}}, "max_refs"),
        ("not-a-spec", "JSON 对象"),
    ]
    for raw, expect in cases:
        v = batch.validate_spec(raw)
        assert not v["ok"], f"should reject: {raw!r}"
        joined = " | ".join(v["errors"])
        assert expect in joined, f"{expect!r} not in {joined!r}"
        assert "TOP_SECRET_VALUE" not in joined
        # 校验失败时 run_raw 不得执行任何步骤
        called = []

        async def never(profile, action, params):
            called.append(action)
            return {"ok": True}

        r = run(batch.run_raw(never, raw))
        assert r["ok"] is False and r["code"] == "BATCH_INVALID" and called == []
    # 显式 mode 不一致
    v = batch.validate_spec({"mode": "script", "steps": [{"action": "note", "text": "x"}]}, mode="batch")
    assert not v["ok"] and "不一致" in " ".join(v["errors"])
    # 脚本控制字段缺失
    v = batch.validate_spec({"mode": "script", "steps": [
        {"action": "note", "text": "x", "then": []}]}, mode="script")
    assert not v["ok"] and "不能同时包含" in " ".join(v["errors"])


def test_validate_script_controls_and_plan_is_redacted():
    spec = {"mode": "script", "profile": "p2", "name": "flow",
            "vars": {"q": "SECRET_VAR_VALUE", "n": 2, "items": ["a", "b"]},
            "steps": [
                {"set": {"flag": True}},
                {"action": "note", "text": "${q}", "as": "first", "when": "true"},
                {"if": "${n} >= 2", "then": [{"action": "note", "text": "big"}],
                 "else": [{"action": "note", "text": "small"}]},
                {"repeat": 2, "steps": [{"action": "note", "text": "r"}]},
                {"foreach": "${items}", "var": "it", "steps": [{"action": "note", "text": "i-${it}"}]},
                {"action": "close", "force": True},
            ]}
    v = batch.validate_spec(spec)  # mode 由 spec.mode 推导
    assert v["ok"] and v["spec"]["mode"] == "script"
    plan = v["plan"]
    assert plan["mode"] == "script" and plan["controls"] == {
        "if": 1, "repeat": 1, "foreach": 1, "set": 1, "dynamic": True}
    assert plan["static_actions"] == 6 and plan["dry_run"] is True
    blob = json.dumps(plan, ensure_ascii=False)
    assert "SECRET_VAR_VALUE" not in blob
    # 错误用例
    bad = [
        ({"mode": "script", "steps": [{"if": "true", "then": "not-list"}]}, "then"),
        ({"mode": "script", "steps": [{"repeat": 51, "steps": [{"action": "note", "text": "x"}]}]}, "repeat"),
        ({"mode": "script", "steps": [{"foreach": "${x}", "var": "1bad", "steps": [{"action": "note", "text": "x"}]}]}, "var"),
        ({"mode": "script", "steps": [{"set": {}}]}, "set"),
        ({"mode": "script", "steps": [{"if": "true", "then": [], "extra": 1}]}, "未知字段"),
        ({"mode": "script", "vars": {"1bad": 1}, "steps": [{"action": "note", "text": "x"}]}, "vars"),
        ({"mode": "script", "vars": {"x": 1}, "steps": [{"action": "note", "text": "x", "as": "1bad"}]}, "as"),
        ({"mode": "script", "steps": [{"set": {"x": 1}, "extra": 2}]}, "未知字段"),
    ]
    for raw, expect in bad:
        v = batch.validate_spec(raw)
        assert not v["ok"], raw
        assert expect in " ".join(v["errors"])
    # 嵌套深度 > 5
    deep = {"mode": "script", "steps": [{"repeat": 1, "steps": [{"repeat": 1, "steps": [{"repeat": 1, "steps": [
        {"repeat": 1, "steps": [{"repeat": 1, "steps": [{"repeat": 1, "steps": [
            {"action": "note", "text": "x"}]}]}]}]}]}]}]}
    v = batch.validate_spec(deep)
    assert not v["ok"] and "嵌套" in " ".join(v["errors"])


# ---- compact / execution ----------------------------------------------------

def test_compact_receipt_whitelist_drops_heavy_fields():
    raw = {"ok": True, "url": "https://example.com/a", "title": "T", "refs": [{"ref": "e1"}],
           "text": "hello", "adaptive": {"css": "a"}, "page_state": {"heavy": 1},
           "run_id": "raw-run", "media_sniff": [1, 2], "heavy_auto": "x", "site_rule": {"id": "r1"}}
    out = batch.compact_receipt(raw, action="goto", step=2, step_id="s2", duration_ms=12.34)
    assert out["step"] == 2 and out["id"] == "s2" and out["action"] == "goto"
    assert out["ok"] is True and out["duration_ms"] == 12.3
    assert out["refs"] == [{"ref": "e1"}] and out["text"] == "hello"
    assert out["adaptive"] == {"css": "a"} and out["site_rule"] == {"id": "r1"}
    for dropped in ("page_state", "run_id", "media_sniff", "heavy_auto"):
        assert dropped not in out
    # 未知动作兜底：保留非重型字段，仍剔除重型自动字段
    out2 = batch.compact_receipt({"ok": False, "code": "X", "custom": {"k": 1},
                                  "page_state": {"big": True}, "run_id": "r"}, action="unknown_act")
    assert out2["ok"] is False and out2["code"] == "X" and out2["custom"] == {"k": 1}
    assert "page_state" not in out2 and "run_id" not in out2
    # 通用失败/确认字段保留
    conf = {"ok": False, "code": "CONFIRMATION_REQUIRED", "confirmation_required": True,
            "confirm_id": "cf-1", "expires_in": 300, "risk": "irreversible", "hint": "confirm",
            "next_action": {"action": "confirm"}, "page_state": {"big": True}}
    out3 = batch.compact_receipt(conf, action="click")
    for k in ("confirmation_required", "confirm_id", "expires_in", "risk", "hint", "next_action"):
        assert out3[k] == conf[k]
    assert "page_state" not in out3


def test_run_batch_happy_path_compact_full_and_final_snapshot():
    calls, fake = _collect_exec()
    r = run(batch.run_raw(fake, {"steps": [
        {"action": "goto", "url": "https://example.com/demo"},
        {"action": "click", "target": "e1", "id": "go"},
        {"action": "eval", "script": "1+1"},
    ], "final_snapshot": True}, profile="p1"))
    assert r["ok"] and r["status"] == "completed" and r["code"] == "OK"
    assert r["profile"] == "p1" and r["mode"] == "batch" and r["dry_run"] is False
    assert r["compact"] is True and r["executed"] == 4 and r["succeeded"] == 4 and r["failed"] == 0
    assert r["stopped_at"] is None and r["summary"]["first_error"] is None
    assert [c["profile"] for c in calls] == ["p1"] * 4
    assert [c["action"] for c in calls] == ["goto", "click", "eval", "snapshot"]
    assert "page_state" not in r["steps"][0] and "run_id" not in r["steps"][0]
    assert "heavy_auto" not in r["steps"][1]
    assert r["steps"][1]["id"] == "go" and r["steps"][1]["adaptive"] == {"css": "a"}
    fs = r["final_snapshot"]
    assert fs["step"] == 4 and fs["final_snapshot"] is True and fs["id"] == "final_snapshot"
    assert fs["refs"] == [{"ref": "e1"}] and "page_state" not in fs
    # full 回执模式保留原字段，但仍逐步骤受既有隐私管线约束（此处仅验证未裁剪）
    r2 = run(batch.run_raw(fake, {"compact": False, "steps": [{"action": "goto", "url": "https://example.com/demo"}]}))
    assert r2["compact"] is False and r2["steps"][0]["page_state"] == {"heavy": True}
    assert r2["steps"][0]["run_id"] == "run-raw-123" and r2["steps"][0]["step"] == 1


def test_on_error_stop_continue_and_step_override():
    calls = []

    async def fake(profile, action, params):
        calls.append(params)
        if action == "click" and params.get("target") == "fail":
            return {"ok": False, "code": "E_CLICK", "error": "boom", "hint": "fix it"}
        return {"ok": True, "noted": True, "text": params.get("text")}

    # 默认 stop
    r = run(batch.run_raw(fake, {"steps": [
        {"action": "note", "text": "1"},
        {"action": "click", "target": "fail", "id": "bad"},
        {"action": "note", "text": "never"}]}))
    assert r["ok"] is False and r["status"] == "failed" and r["code"] == "E_CLICK"
    assert r["executed"] == 2 and r["succeeded"] == 1 and r["failed"] == 1
    assert r["stopped_at"] == 2 and len(r["steps"]) == 2
    assert r["summary"]["first_error"] == {"step": 2, "action": "click", "id": "bad", "code": "E_CLICK"}
    assert r["hint"] == "fix it"
    assert len(calls) == 2
    # 全局 continue
    calls.clear()
    r2 = run(batch.run_raw(fake, {"on_error": "continue", "steps": [
        {"action": "click", "target": "fail"},
        {"action": "note", "text": "after"}]}))
    assert r2["ok"] is False and r2["status"] == "failed" and r2["code"] == "E_CLICK"
    assert r2["executed"] == 2 and r2["succeeded"] == 1 and r2["failed"] == 1
    assert r2["stopped_at"] is None and r2["steps"][1]["ok"] is True
    assert len(calls) == 2
    # 步骤级 continue 覆盖全局 stop
    calls.clear()
    r3 = run(batch.run_raw(fake, {"steps": [
        {"action": "click", "target": "fail", "on_error": "continue"},
        {"action": "note", "text": "after"}]}))
    assert r3["executed"] == 2 and r3["failed"] == 1 and r3["stopped_at"] is None
    # 步骤级 stop 覆盖全局 continue
    calls.clear()
    r4 = run(batch.run_raw(fake, {"on_error": "continue", "steps": [
        {"action": "click", "target": "fail", "on_error": "stop"},
        {"action": "note", "text": "never"}]}))
    assert r4["executed"] == 1 and r4["stopped_at"] == 1 and len(calls) == 1


def test_confirmation_required_always_stops_and_never_auto_confirms():
    calls, fake = _collect_exec()
    r = run(batch.run_raw(fake, {"on_error": "continue", "final_snapshot": True, "steps": [
        {"action": "click", "target": "pay", "id": "pay-now"},
        {"action": "note", "text": "must-not-run"},
    ]}))
    assert r["ok"] is False and r["status"] == "confirmation_required"
    assert r["code"] == "CONFIRMATION_REQUIRED" and r["stopped_at"] == 1
    assert r["executed"] == 1 and r["succeeded"] == 0 and r["failed"] == 1
    assert [c["action"] for c in calls] == ["click"]
    assert "final_snapshot" not in r and len(r["steps"]) == 1
    conf = r["confirmation"]
    assert conf["step"] == 1 and conf["action"] == "click" and conf["id"] == "pay-now"
    assert conf["confirm_id"] == "cf-1" and conf["risk"] == "irreversible"
    assert r["next_action"]["action"] == "confirm"
    assert "bk confirm cf-1 --yes" in r["hint"]
    # 只靠 code 也能触发刹车
    async def code_only(profile, action, params):
        return {"ok": False, "code": "CONFIRMATION_REQUIRED", "confirm_id": "cf-2"}

    r2 = run(batch.run_raw(code_only, {"steps": [{"action": "fill", "target": "e1", "value": "x"},
                                                 {"action": "note", "text": "never"}]}))
    assert r2["status"] == "confirmation_required" and r2["executed"] == 1
    assert r2["next_action"] == {"action": "confirm", "params": {"confirm_id": "cf-2", "yes": True}}


# ---- script fixtures / templates / control flow -----------------------------

def test_resolve_templates_and_condition_evaluator():
    scope = {"n": 2, "q": "hello", "user": {"name": "Ada"}, "items": ["a", "b"],
             "nested": {"list": [{"k": 7}]}}
    assert batch.resolve_templates("${n}", scope) == 2
    assert batch.resolve_templates("${user.name}", scope) == "Ada"
    assert batch.resolve_templates("${nested.list.0.k}", scope) == 7
    assert batch.resolve_templates({"a": "x-${n}", "b": ["${q}", 1], "c": "$${n}"}, scope) == \
        {"a": "x-2", "b": ["hello", 1], "c": "${n}"}
    # 变量值内的 ${...} 不再递归展开（防止把页面内容当模板执行）
    s2 = {"x": "${secret}"}
    assert batch.resolve_templates("${x}", s2) == "${secret}"
    with pytest.raises(batch.TemplateError) as ei:
        batch.resolve_templates("${missing}", scope)
    assert ei.value.code == "BATCH_UNDEFINED_VAR"
    with pytest.raises(batch.TemplateError):
        batch.resolve_templates("${user.nope}", scope)
    # 条件
    assert batch.eval_condition("${n} >= 2", scope) is True
    assert batch.eval_condition("${n} > 2", scope) is False
    assert batch.eval_condition("${q} == 'hello'", scope) is True
    assert batch.eval_condition("not ${q} == 'bye'", scope) is True
    assert batch.eval_condition("not ${q}", {"q": ""}) is True
    assert batch.eval_condition("${q} contains 'ell'", scope) is True
    assert batch.eval_condition("'a' in ${items}", scope) is True
    assert batch.eval_condition("'z' not in ${items}", scope) is True
    assert batch.eval_condition("${q} startswith 'he'", scope) is True
    assert batch.eval_condition("${q} endswith 'lo'", scope) is True
    assert batch.eval_condition("${q}", scope) is True
    assert batch.eval_condition("false", scope) is False
    with pytest.raises(batch.TemplateError) as ei:
        batch.eval_condition("${q} > 1", scope)
    assert ei.value.code == "BATCH_CONDITION_ERROR"


def test_script_templates_as_when_set_and_undefined_var_error():
    calls, fake = _collect_exec()
    spec = {"mode": "script", "vars": {"q": "hello", "n": 2, "user": {"name": "Ada"}}, "steps": [
        {"action": "eval", "script": "() => '${q}-${user.name}-$${literal}'", "as": "r1"},
        {"action": "note", "text": "${r1.result}", "when": "${n} >= 2"},
        {"action": "note", "text": "skipped", "when": "${n} < 1"},
        {"set": {"q": "bye", "n": 3}},
        {"action": "note", "text": "${q}-${n}"},
    ]}
    r = run(batch.run_raw(fake, spec))
    assert r["ok"] and r["status"] == "completed"
    assert r["executed"] == 4 and r["succeeded"] == 4 and r["skipped"] == 1 and r["total"] == 5
    assert calls[0]["params"]["script"] == "() => 'hello-Ada-${literal}'"
    assert calls[1]["params"]["text"] == "() => 'hello-Ada-${literal}'"
    assert r["steps"][1]["text"] == "() => 'hello-Ada-${literal}'"
    skipped = r["steps"][2]
    assert skipped["skipped"] is True and skipped["ok"] is True and skipped["reason"] == "when_false"
    assert calls[2]["params"]["text"] == "bye-3"
    assert calls[2]["action"] == "note" and len(calls) == 3
    # 未定义变量：失败并停止，错误信息不回显其他变量值
    r2 = run(batch.run_raw(fake, {"mode": "script", "vars": {"q": "SECRET_VAR_VALUE"}, "steps": [
        {"action": "note", "text": "${missing}"},
        {"action": "note", "text": "${q}"}]}))
    assert r2["ok"] is False and r2["code"] == "BATCH_UNDEFINED_VAR" and r2["executed"] == 1
    assert r2["stopped_at"] == 1 and len(calls) == 3
    assert "SECRET_VAR_VALUE" not in json.dumps(r2, ensure_ascii=False)
    # 条件错误同样是结构化失败
    r3 = run(batch.run_raw(fake, {"mode": "script", "steps": [
        {"action": "note", "text": "x", "when": "${q} > 1"}]}))
    assert r3["ok"] is False and r3["code"] == "BATCH_UNDEFINED_VAR"
    r4 = run(batch.run_raw(fake, {"mode": "script", "vars": {"q": "a"}, "steps": [
        {"action": "note", "text": "x", "when": "${q} > 1"}]}))
    assert r4["ok"] is False and r4["code"] == "BATCH_CONDITION_ERROR"


def test_script_if_repeat_foreach_and_step_budget(monkeypatch):
    notes = []

    async def fake(profile, action, params):
        if action == "note":
            notes.append(params.get("text"))
        return {"ok": True, "noted": True, "text": params.get("text")}

    spec = {"mode": "script", "vars": {"n": 2, "items": ["a", "b"]}, "steps": [
        {"if": "${n} > 1", "then": [{"action": "note", "text": "big"}],
         "else": [{"action": "note", "text": "small"}]},
        {"if": "${n} < 1", "then": [{"action": "note", "text": "bad"}],
         "else": [{"action": "note", "text": "small2"}]},
        {"repeat": 2, "steps": [{"action": "note", "text": "r-${n}"}]},
        {"foreach": "${items}", "var": "it", "steps": [{"action": "note", "text": "i-${it}"}]},
    ]}
    r = run(batch.run_raw(fake, spec))
    assert r["ok"] and r["status"] == "completed" and r["executed"] == 6
    assert notes == ["big", "small2", "r-2", "r-2", "i-a", "i-b"]
    # 运行时步数预算：静态 1 步、动态 repeat 3 次，max_steps=2 时只执行 2 步
    notes.clear()
    r2 = run(batch.run_raw(fake, {"mode": "script", "max_steps": 2, "steps": [
        {"repeat": 3, "steps": [{"action": "note", "text": "x"}]}]}))
    assert r2["ok"] is False and r2["status"] == "failed" and r2["code"] == "BATCH_STEP_LIMIT"
    assert r2["executed"] == 2 and len(notes) == 2 and r2["stopped_at"] == 2
    # 控制流循环总次数上限（避免仅含 skipped/set 的嵌套循环空转）
    monkeypatch.setattr(batch, "MAX_CONTROL_ITERS", 3)
    notes.clear()
    r3 = run(batch.run_raw(fake, {"mode": "script", "steps": [
        {"repeat": 10, "steps": [{"action": "note", "text": "x"}]}]}))
    assert r3["ok"] is False and r3["status"] == "failed" and r3["code"] == "BATCH_CONTROL_LIMIT"
    assert r3["executed"] == 3 and len(notes) == 3
    # foreach 非数组 / repeat 次数非法 → 控制错误停止
    r4 = run(batch.run_raw(fake, {"mode": "script", "vars": {"x": 1}, "steps": [
        {"foreach": "${x}", "var": "it", "steps": [{"action": "note", "text": "x"}]}]}))
    assert r4["ok"] is False and r4["code"] == "BATCH_CONTROL_ERROR"
    r5 = run(batch.run_raw(fake, {"mode": "script", "vars": {"n": 99}, "steps": [
        {"repeat": "${n}", "steps": [{"action": "note", "text": "x"}]}]}))
    assert r5["ok"] is False and r5["code"] == "BATCH_CONTROL_ERROR"


def test_timeout_budget_and_final_snapshot_skipped_when_stopped():
    clock = [0.0]

    def now():
        return clock[0]

    async def slow(profile, action, params):
        clock[0] += 2.0
        return {"ok": True, "noted": True, "text": params.get("text")}

    r = run(batch.run_raw(slow, {"max_seconds": 3, "final_snapshot": True, "steps": [
        {"action": "note", "text": "1"}, {"action": "note", "text": "2"},
        {"action": "note", "text": "3"}]}, clock=now))
    assert r["ok"] is False and r["status"] == "timeout" and r["code"] == "BATCH_TIMEOUT"
    assert r["executed"] == 2 and r["succeeded"] == 2 and r["failed"] == 0
    assert r["stopped_at"] == 2 and "final_snapshot" not in r
    assert "max_seconds=3.0" in r.get("error", "") and "max_seconds" in r.get("hint", "")
    # 失败停止后不执行 final_snapshot
    async def fail(profile, action, params):
        return {"ok": False, "code": "E_FAIL"}

    r2 = run(batch.run_raw(fail, {"final_snapshot": True, "steps": [{"action": "note", "text": "x"}]}))
    assert r2["status"] == "failed" and "final_snapshot" not in r2 and r2["executed"] == 1
    # 仅 final_snapshot（无普通步骤）也允许并执行
    r3 = run(batch.run_raw(_basic_fake, {"steps": [], "final_snapshot": True}))
    assert r3["ok"] and r3["executed"] == 1 and r3["final_snapshot"]["ok"] is True


# ---- daemon / CLI / MCP / Python runner -------------------------------------

def test_daemon_handle_batch_reuses_pipeline_and_logs_only_safe_summary(monkeypatch, tmp_path):
    monkeypatch.setenv("BK_JOURNAL_DIR", str(tmp_path / "journal"))
    monkeypatch.setenv("BK_TELEMETRY", "0")
    calls = []

    async def fake_open(payload):
        calls.append(("open", dict(payload)))
        return {"ok": True, "profile": payload.get("profile"), "url": payload.get("url"),
                "refs": [], "text": "opened", "page_state": {"heavy": 1}}

    async def fake_action(payload):
        calls.append(("action", dict(payload)))
        action = payload.get("action")
        if action == "click" and payload.get("target") == "pay":
            return {"ok": False, "code": "CONFIRMATION_REQUIRED", "confirmation_required": True,
                    "confirm_id": "cf-daemon", "risk": "irreversible", "hint": "confirm outside batch"}
        if action == "note":
            return {"ok": True, "noted": True, "text": payload.get("text"), "page_state": {"heavy": 1}}
        return {"ok": True, "url": payload.get("url") or "https://example.com/private?token=SECRET_DAEMON",
                "refs": [{"ref": "e1"}], "text": "page text", "page_state": {"heavy": 1}, "run_id": "raw-run"}

    async def fake_close(payload):
        calls.append(("close", dict(payload)))
        return {"ok": True, "closed": True, "profile": payload.get("profile")}

    monkeypatch.setattr(daemon, "handle_open", fake_open)
    monkeypatch.setattr(daemon, "handle_action", fake_action)
    monkeypatch.setattr(daemon, "handle_close", fake_close)

    res = run(daemon.handle_batch({
        "profile": "p-daemon", "compact": True,
        "spec": {"steps": [
            {"action": "open", "url": "https://example.com/private?token=SECRET_DAEMON"},
            {"action": "goto", "url": "https://example.com/private?token=SECRET_DAEMON", "id": "g"},
            {"action": "note", "text": "note text"},
            {"action": "close"},
        ], "final_snapshot": None},
    }))
    assert res["ok"] and res["status"] == "completed" and res["profile"] == "p-daemon"
    assert [c[0] for c in calls] == ["open", "action", "action", "close"]
    assert calls[0][1]["profile"] == "p-daemon" and calls[1][1]["profile"] == "p-daemon"
    assert calls[1][1]["action"] == "goto" and calls[1][1]["url"].endswith("SECRET_DAEMON")
    assert calls[3][1]["profile"] == "p-daemon"
    assert all("page_state" not in s for s in res["steps"])
    assert "run_id" not in res["steps"][1]
    # daemon 日志只有 batch 汇总，且不包含 URL/参数明文
    jroot = tmp_path / "journal"
    raw_logs = ""
    for f in jroot.rglob("*"):
        if f.is_file():
            raw_logs += f.read_text(encoding="utf-8", errors="replace")
    assert "SECRET_DAEMON" not in raw_logs
    assert '"kind": "batch"' in raw_logs or '"kind":"batch"' in raw_logs
    assert '"action": "batch_run"' in raw_logs or '"action":"batch_run"' in raw_logs
    assert '"executed": 4' in raw_logs or '"executed":4' in raw_logs

    # 确认刹车：即使 on_error=continue 也停在此步；后续 note 不执行
    calls.clear()
    res2 = run(daemon.handle_batch({"profile": "p-daemon", "on_error": "continue", "steps": [
        {"action": "click", "target": "pay", "id": "pay"},
        {"action": "note", "text": "must-not-run"}]}))
    assert res2["status"] == "confirmation_required" and res2["confirmation"]["confirm_id"] == "cf-daemon"
    assert [c[1].get("action") for c in calls] == ["click"]
    # confirm 动作在 daemon /batch 也被校验拒绝
    calls.clear()
    res3 = run(daemon.handle_batch({"steps": [{"action": "confirm", "confirm_id": "cf-daemon"}]}))
    assert res3["ok"] is False and res3["code"] == "BATCH_INVALID" and calls == []
    # dry_run 不执行也不写 batch 日志
    calls.clear()
    res4 = run(daemon.handle_batch({"dry_run": True, "spec": {
        "steps": [{"action": "goto", "url": "https://example.com/?token=SECRET_DRY"}]}}))
    assert res4["ok"] and res4["dry_run"] is True and calls == []
    assert "SECRET_DRY" not in json.dumps(res4, ensure_ascii=False)
    # script 模式声明式控制流经 daemon 正常执行（stats 记录 script_run）
    calls.clear()
    res5 = run(daemon.handle_batch({"mode": "script", "spec": {
        "vars": {"q": "hi"}, "steps": [{"action": "note", "text": "${q}"}]}}))
    assert res5["ok"] and res5["mode"] == "script" and calls[0][1]["text"] == "hi"


def _read_out(capsys):
    out = capsys.readouterr().out.strip()
    assert out
    return json.loads(out)


def test_cli_batch_validate_dry_run_and_forwarding(monkeypatch, capsys, tmp_path):
    spec_path = tmp_path / "batch.json"
    spec_path.write_text(json.dumps({"name": "cli-demo", "steps": [
        {"action": "note", "text": "hello"},
        {"action": "click", "target": "e1", "id": "go"},
    ]}, ensure_ascii=False), encoding="utf-8")
    # validate 本地校验，不启动 daemon
    cli.main(["batch", "validate", str(spec_path)])
    plan = _read_out(capsys)
    assert plan["ok"] and plan["dry_run"] and plan["static_actions"] == 2
    assert plan["actions"] == ["note", "click"]
    assert "hello" not in json.dumps(plan, ensure_ascii=False)
    # dry-run 不调用 api_batch
    called = []

    def fake_batch(spec, **kwargs):
        called.append({"spec": spec, "kwargs": kwargs})
        return {"ok": True, "status": "completed", "executed": 2, "steps": []}

    monkeypatch.setattr(client, "api_batch", fake_batch)
    cli.main(["batch", "run", str(spec_path), "--dry-run"])
    p2 = _read_out(capsys)
    assert p2["dry_run"] is True and called == []
    assert cli._CLI_LOG_CTX is None  # batch 不写 CLI 命令日志
    # 正常 run 转发归一化 spec 和选项
    cli.main(["batch", "run", str(spec_path), "--full", "-p", "p2", "--on-error", "continue",
              "--max-steps", "5", "--max-seconds", "30"])
    res = _read_out(capsys)
    assert res["ok"] and len(called) == 1
    sent = called[0]
    assert sent["spec"]["profile"] == "p2" and sent["spec"]["compact"] is False
    assert sent["spec"]["on_error"] == "continue" and sent["spec"]["max_steps"] == 5
    assert sent["spec"]["max_seconds"] == 30.0
    assert "timeout" in sent["kwargs"] and sent["kwargs"]["timeout"] >= 240
    # 非法 JSON / 非法动作退出码 1
    bad = tmp_path / "bad.json"
    bad.write_text(json.dumps({"steps": [{"action": "confirm", "confirm_id": "x"}]}), encoding="utf-8")
    with pytest.raises(SystemExit) as ei:
        cli.main(["batch", "run", str(bad)])
    assert ei.value.code == 1
    err = _read_out(capsys)
    assert err["code"] == "BATCH_INVALID" and "不允许" in " ".join(err["errors"])


def test_cli_script_json_workflow_and_python_opt_in(monkeypatch, capsys, tmp_path):
    flow = tmp_path / "flow.json"
    flow.write_text(json.dumps({"mode": "script", "vars": {"q": "hello", "n": 1}, "steps": [
        {"if": "${n} > 1", "then": [{"action": "note", "text": "big"}],
         "else": [{"action": "note", "text": "small-${q}"}]},
        {"repeat": 2, "steps": [{"action": "note", "text": "r-${n}"}]},
    ]}, ensure_ascii=False), encoding="utf-8")
    # dry-run 本地校验；--arg 覆盖 vars（JSON 解析为数字）且计划不泄露值
    cli.main(["script", "run", str(flow), "--dry-run", "--arg", "n=3", "--arg", "q=SECRET_ARG"])
    plan = _read_out(capsys)
    assert plan["ok"] and plan["mode"] == "script" and plan["controls"]["dynamic"] is True
    assert "SECRET_ARG" not in json.dumps(plan, ensure_ascii=False)
    called = []

    def fake_batch(spec, **kwargs):
        called.append({"spec": spec, "kwargs": kwargs})
        return {"ok": True, "status": "completed", "mode": "script"}

    monkeypatch.setattr(client, "api_batch", fake_batch)
    cli.main(["script", "run", str(flow), "--arg", "n=3", "--arg", "q=SECRET_ARG"])
    res = _read_out(capsys)
    assert res["ok"] and len(called) == 1
    sent = called[0]["spec"]
    assert sent["mode"] == "script" and sent["profile"] == "default"
    assert sent["vars"]["n"] == 3 and sent["vars"]["q"] == "SECRET_ARG"
    # Python 脚本：无 --allow-code 一律拒绝且不执行
    marker = tmp_path / "marker.txt"
    py = tmp_path / "simple.py"
    py.write_text(
        "from pathlib import Path\n"
        f"Path({str(marker)!r}).write_text('EXECUTED', encoding='utf-8')\n"
        "result = {'name': args.get('name'), 'sum': sum(range(5))}\n"
        "print('hello from script')\n", encoding="utf-8")
    with pytest.raises(SystemExit) as ei:
        cli.main(["script", "run", str(py)])
    assert ei.value.code == 1
    denied = _read_out(capsys)
    assert denied["code"] == "CODE_EXECUTION_NOT_ALLOWED" and denied["executed"] is False
    assert not marker.exists()
    # --dry-run + --allow-code 只做语法检查
    cli.main(["script", "run", str(py), "--allow-code", "--dry-run"])
    dry = _read_out(capsys)
    assert dry["ok"] and dry["syntax_ok"] is True and dry["sandbox"] is False
    assert not marker.exists()
    # 语法错误 dry-run/validate
    badpy = tmp_path / "bad.py"
    badpy.write_text("if True\n  pass\n", encoding="utf-8")
    with pytest.raises(SystemExit) as ei:
        cli.main(["script", "validate", str(badpy), "--allow-code"])
    assert ei.value.code == 1
    assert _read_out(capsys)["code"] == "SCRIPT_SYNTAX_ERROR"
    # .json 与 --allow-code 冲突
    with pytest.raises(SystemExit) as ei:
        cli.main(["script", "run", str(flow), "--allow-code"])
    assert ei.value.code == 1
    assert _read_out(capsys)["code"] == "SCRIPT_FLAG_CONFLICT"
    # 真正执行显式 opt-in 的脚本：子进程跑通，无浏览器动作，JSON 仍可解析
    cli.main(["script", "run", str(py), "--allow-code", "--arg", "name=world", "--timeout", "30"])
    executed = _read_out(capsys)
    assert executed["ok"] and executed["code"] == "SCRIPT_OK"
    assert executed["result"] == {"name": "world", "sum": 10}
    assert "hello from script" in executed["stdout"]
    assert executed["sandbox"] is False and executed["allow_code"] is True
    assert executed["calls"] == []
    assert marker.read_text(encoding="utf-8") == "EXECUTED"
    # Python 错误脚本无 --allow-code 不执行；.json 流程带 --allow-code 冲突；
    # 非 .py 的普通文本没有 --allow-code 走 JSON 解析失败
    txt = tmp_path / "plain.txt"
    txt.write_text("print('x')", encoding="utf-8")
    with pytest.raises(SystemExit) as ei:
        cli.main(["script", "run", str(txt)])
    assert ei.value.code == 1
    assert _read_out(capsys)["code"] == "INVALID_JSON"


def test_script_execute_python_with_fake_daemon_and_action_error(monkeypatch):
    calls = []

    def fake_open(profile="default", url=None, **params):
        calls.append(("open", profile, url))
        return {"ok": True, "profile": profile, "url": url, "refs": [], "text": "opened"}

    def fake_action(profile="default", action="snapshot", **params):
        calls.append((action, profile, params))
        if action == "click" and params.get("target") == "pay":
            return {"ok": False, "code": "CONFIRMATION_REQUIRED", "confirmation_required": True,
                    "confirm_id": "cf-9", "risk": "irreversible", "hint": "confirm first",
                    "next_action": {"action": "confirm", "params": {"confirm_id": "cf-9", "yes": True}}}
        if action == "eval":
            return {"ok": True, "result": 40 + 2, "refs": [{"ref": "e1"}],
                    "secret_detail": "should-not-appear-in-compact"}
        return {"ok": True, "url": "https://example.com/", "refs": [{"ref": "e1"}], "text": "hi"}

    def fake_close(profile="default", force=False):
        calls.append(("close", profile, force))
        return {"ok": True, "closed": True}

    monkeypatch.setattr(script.client, "api_open", fake_open)
    monkeypatch.setattr(script.client, "api_action", fake_action)
    monkeypatch.setattr(script.client, "api_close", fake_close)
    code = """
print("working")
r1 = bk.open("https://example.com", engine="chromium")
r2 = bk.eval("1+1")
bk.action("note", text="done")
bk.close()
result = {"value": r2["result"], "refs": len(r2.get("refs") or [])}
"""
    env = script.execute_python(code, file_name="flow.py", args={"k": "v"}, profile="p-script")
    assert env["ok"] and env["code"] == "SCRIPT_OK" and env["sandbox"] is False
    assert env["result"] == {"value": 42, "refs": 1}
    assert env["stdout"] == "working\n"
    assert [c[0] for c in calls] == ["open", "eval", "note", "close"]
    assert calls[0][1] == "p-script" and calls[0][2] == "https://example.com"
    assert calls[3][1] == "p-script"
    # 动作失败：抛出 ScriptActionError 并保留 compact last_receipt，不自动确认
    calls.clear()
    code2 = 'bk.click("pay")\nresult = {"unreachable": True}\n'
    env2 = script.execute_python(code2, profile="p-script")
    assert env2["ok"] is False and env2["code"] == "CONFIRMATION_REQUIRED"
    assert env2["last_receipt"]["confirm_id"] == "cf-9"
    assert env2["last_receipt"]["confirmation_required"] is True
    assert "secret_detail" not in json.dumps(env2, ensure_ascii=False)
    assert [c[0] for c in calls] == ["click"]
    assert env2["result"] is None  # 后续语句未执行
    # 脚本异常：结构化 traceback，不崩溃
    env3 = script.execute_python("raise ValueError('boom')")
    assert env3["ok"] is False and env3["code"] == "SCRIPT_EXCEPTION"
    assert "ValueError: boom" in env3["error"] and "traceback" in env3
    # 返回不可 JSON 化对象时安全降级
    env4 = script.execute_python("result = {'x': {1, 2}}")
    assert env4["ok"] and env4["result"]["x"] is not None
    # 超时路径（不真正等待）
    def fake_run(*a, **k):
        raise subprocess.TimeoutExpired(cmd="child", timeout=1)

    monkeypatch.setattr(script.subprocess, "run", fake_run)
    tout = script.run_python_script("result = 1", timeout=1)
    assert tout["ok"] is False and tout["code"] == "SCRIPT_TIMEOUT" and tout["timeout_s"] == 1.0
    inv = script.run_python_script("result = 1", timeout=0)
    assert inv["ok"] is False and inv["code"] == "SCRIPT_INVALID"


def test_mcp_browser_batch_schema_and_forwarding(monkeypatch):
    tools = {t["name"]: t for t in mcp_server.TOOLS}
    assert "browser_batch" in tools
    batch_tool = tools["browser_batch"]
    props = batch_tool["inputSchema"]["properties"]
    for key in ("steps", "mode", "vars", "profile", "compact", "on_error", "max_seconds",
                "max_steps", "final_snapshot", "dry_run"):
        assert key in props
    assert batch_tool["inputSchema"]["required"] == ["steps"]
    assert props["mode"]["enum"] == ["batch", "script"]
    # 本地任意代码执行不通过 MCP 暴露
    assert "browser_script" not in tools and "browser_code" not in tools
    assert "browser_exec" not in tools
    called = []

    def fake_batch(spec, **kwargs):
        called.append({"spec": spec, "kwargs": kwargs})
        return {"ok": True, "status": "completed", "dry_run": kwargs.get("dry_run")}

    monkeypatch.setattr(client, "api_batch", fake_batch)
    res = mcp_server.call_tool("browser_batch", {
        "profile": "p-mcp", "mode": "script", "steps": [{"action": "note", "text": "hi"}],
        "vars": {"x": 1}, "name": "flow", "compact": False, "on_error": "continue",
        "max_seconds": 15, "max_steps": 4, "final_snapshot": True, "dry_run": True})
    assert res["ok"] and len(called) == 1
    sent = called[0]
    assert sent["spec"]["steps"] == [{"action": "note", "text": "hi"}]
    assert sent["spec"]["vars"] == {"x": 1} and sent["spec"]["name"] == "flow"
    assert sent["spec"]["final_snapshot"] is True
    kw = sent["kwargs"]
    assert kw["profile"] == "p-mcp" and kw["mode"] == "script"
    assert kw["compact"] is False and kw["on_error"] == "continue"
    assert kw["max_seconds"] == 15 and kw["max_steps"] == 4 and kw["dry_run"] is True
    # 默认 mode=batch，不传 profile
    called.clear()
    mcp_server.call_tool("browser_batch", {"steps": [{"action": "note", "text": "x"}]})
    assert called[0]["kwargs"]["mode"] == "batch" and called[0]["kwargs"]["profile"] is None
    # steps 非数组时仍走 daemon 校验（不抛异常）
    called.clear()
    mcp_server.call_tool("browser_batch", {"steps": "bad"})
    assert called[0]["spec"]["steps"] == []


def test_batch_module_static_boundaries():
    src = Path(batch.__file__).read_text(encoding="utf-8")
    tree = ast.parse(src)
    imports = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imports.update(a.name.split(".")[0] for a in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imports.add(node.module.split(".")[0])
    assert imports <= {"__future__", "copy", "json", "re", "time", "typing"}
    assert "subprocess" not in src and "socket" not in src and "urllib" not in src
    assert "confirm" not in batch.ALLOWED_ACTIONS and "confirm_list" not in batch.ALLOWED_ACTIONS
    assert "batch" not in batch.ALLOWED_ACTIONS and "script" not in batch.ALLOWED_ACTIONS
    # 本地代码执行只在 script.py（显式 opt-in），且 MCP 工具表不包含 Python runner
    mcp_src = Path(mcp_server.__file__).read_text(encoding="utf-8")
    assert "run_python_script" not in mcp_src and "execute_python" not in mcp_src