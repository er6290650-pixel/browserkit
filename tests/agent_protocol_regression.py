#!/usr/bin/env python3
"""browserkit Agent Protocol v1 固定回归测试（本地 fixture 站点，不依赖外网/模型/付费验证码）。

覆盖：
1. fill_many 批量填表 + secret 字段脱敏 + value_len 读回
2. 点击触发表单提交（整页导航）后的 verified 与 url/text 变化
3. SPA 仅文本变化（text_changed）能被识别为有效动作
4. target=_blank 新标签页打开后自动切换并观察新页
5. expect 校验（通过 / 失败）
6. aliyun 类不支持验证码：返回 blocked + captcha_auto.skipped，不调用付费接口
"""
from __future__ import annotations

import argparse
import json
import sys
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

FORM_HTML = """<!doctype html><html><head><title>Fixture Form</title></head><body>
<h1>Fixture Signup</h1>
<form action="/done" method="post">
  <label>邮箱 <input name="email" type="email" placeholder="邮箱"></label>
  <label>密码 <input name="password" type="password" placeholder="密码"></label>
  <label>令牌 <input name="token" type="text" placeholder="令牌" data-bk-secret="1"></label>
  <button type="submit">提交注册</button>
</form></body></html>"""

DONE_HTML = """<!doctype html><html><head><title>Done</title></head><body>
<h1>注册成功</h1><p id="msg">欢迎加入 fixture</p></body></html>"""

SPA_HTML = """<!doctype html><html><head><title>SPA Fixture</title></head><body>
<h1>SPA 页面</h1><p id="status">尚未保存</p>
<button id="save" onclick="document.getElementById('status').textContent='已保存成功'">保存设置</button>
</body></html>"""

NEWTAB_HTML = """<!doctype html><html><head><title>New Tab Source</title></head><body>
<h1>新标签页测试</h1><a href="/newtab_target" target="_blank">打开新窗口</a></body></html>"""

NEWTAB_TARGET = """<!doctype html><html><head><title>New Tab Target</title></head><body>
<h1>新标签页目标页</h1><p>NEWTAB-OK</p></body></html>"""

BLOCKED_HTML = """<!doctype html><html><head><title>Blocked Fixture</title></head><body>
<h1>安全验证</h1><div id="aliyuncaptcha">请完成人机验证</div></body></html>"""

WIDGETS_HTML = """<!doctype html><html><head><title>Widgets Fixture</title></head><body>
<h1>通用控件</h1>
<div id="combo" role="combobox" aria-label="国家" aria-expanded="false" tabindex="0"
     style="display:inline-block;padding:8px 14px;border:1px solid #333;min-width:100px;cursor:pointer">请选择</div>
<div id="menu" role="listbox" hidden style="margin-top:6px;border:1px solid #999;width:160px">
  <div role="option" data-value="cn" style="padding:6px">中国</div>
  <div role="option" data-value="us" style="padding:6px">美国</div>
</div>
<p id="picked">NONE</p>
<script>
const combo = document.getElementById('combo');
const menu = document.getElementById('menu');
combo.addEventListener('click', () => { menu.hidden = false; combo.setAttribute('aria-expanded', 'true'); });
menu.querySelectorAll('[role="option"]').forEach(o => o.addEventListener('click', () => {
  combo.textContent = o.textContent;
  combo.dataset.value = o.dataset.value;
  menu.hidden = true;
  combo.setAttribute('aria-expanded', 'false');
  document.getElementById('picked').textContent = 'PICKED:' + o.dataset.value;
}));
</script></body></html>"""

HOLD_HTML = """<!doctype html><html><head><title>Hold Fixture</title></head><body>
<h1>长按验证夹具</h1>
<button id="holdbtn" style="padding:18px 28px;font-size:16px">Press and Hold Human Challenge</button>
<p id="status">WAITING</p>
<script>
const btn = document.getElementById('holdbtn');
let downAt = 0;
btn.addEventListener('pointerdown', () => { downAt = Date.now(); });
btn.addEventListener('pointerup', () => {
  const held = Date.now() - downAt;
  document.getElementById('status').textContent = held >= 700 ? 'HOLD-OK' : 'HOLD-FAIL';
  if (held >= 700) btn.textContent = 'Verified';
});
</script></body></html>"""

DRAG_HTML = """<!doctype html><html><head><title>Drag Fixture</title></head><body>
<h1>通用拖拽夹具</h1>
<button id="dragsrc" style="position:relative;width:96px;height:48px;touch-action:none;user-select:none">拖拽源</button>
<div id="dropzone" role="button" aria-label="拖拽目标"
     style="margin-top:120px;margin-left:40px;width:180px;height:80px;border:2px solid #333;display:flex;align-items:center;justify-content:center">拖拽目标</div>
<p id="dragstatus">WAITING</p>
<script>
const src = document.getElementById('dragsrc');
const dz = document.getElementById('dropzone');
let dragging = false, sx = 0, sy = 0, dragCount = 0;
src.addEventListener('pointerdown', e => {
  dragging = true; sx = e.clientX; sy = e.clientY;
  try { src.setPointerCapture(e.pointerId); } catch (err) {}
  e.preventDefault();
});
src.addEventListener('pointermove', e => {
  if (!dragging) return;
  src.style.transform = `translate(${e.clientX - sx}px, ${e.clientY - sy}px)`;
});
src.addEventListener('pointerup', e => {
  if (!dragging) return;
  dragging = false;
  const r = dz.getBoundingClientRect();
  const hit = e.clientX >= r.left && e.clientX <= r.right && e.clientY >= r.top && e.clientY <= r.bottom;
  document.getElementById('dragstatus').textContent = hit ? ('DRAG-OK:' + (++dragCount)) : 'DRAG-FAIL';
  src.style.transform = 'none';
});
</script></body></html>"""

CAPTCHA_HTML = """<!doctype html><html><head><title>Captcha Fixture</title></head><body>
<h1>表单夹具</h1><div id="g-recaptcha" style="width:140px;height:48px;border:1px solid #333">验证码组件</div>
</body></html>"""

BUSY_HTML = """<!doctype html><html><head><title>Busy Fixture</title></head><body>
<h1>提交中夹具</h1>
<div aria-busy="true" style="padding:12px;border:1px solid #333">正在提交中</div>
<p>BUSY-FIXTURE</p></body></html>"""


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):  # noqa: D401
        pass

    def _send(self, body: str, status: int = 200, ctype: str = "text/html; charset=utf-8"):
        data = body.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        path = self.path.split("?", 1)[0]
        pages = {
            "/form": FORM_HTML,
            "/done": DONE_HTML,
            "/spa": SPA_HTML,
            "/newtab": NEWTAB_HTML,
            "/newtab_target": NEWTAB_TARGET,
            "/blocked": BLOCKED_HTML,
            "/widgets": WIDGETS_HTML,
            "/hold": HOLD_HTML,
            "/drag": DRAG_HTML,
            "/captcha": CAPTCHA_HTML,
            "/busy": BUSY_HTML,
        }
        if path in pages:
            return self._send(pages[path])
        self._send("not found", 404, "text/plain")

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        if length:
            self.rfile.read(length)
        self._send(DONE_HTML)


class Client:
    def __init__(self, base: str):
        self.base = base.rstrip("/")

    def get(self, path: str, timeout: float = 20):
        with urllib.request.urlopen(self.base + path, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8"))

    def post(self, path: str, payload: dict, timeout: float = 90):
        req = urllib.request.Request(
            self.base + path,
            data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8"))


def find_el(obs: dict, *, role: str | None = None, name_has: str | None = None,
            type_: str | None = None, affordance: str | None = None) -> dict:
    for e in obs.get("elements") or []:
        if role and e.get("role") != role:
            continue
        if type_ and (e.get("type") or "").lower() != type_.lower():
            continue
        if affordance and affordance not in (e.get("affordance") or []):
            continue
        if name_has:
            hay = f"{e.get('name') or ''} {e.get('placeholder') or ''}".lower()
            if name_has.lower() not in hay:
                continue
        return e
    raise AssertionError(f"找不到元素 role={role} type={type_} name~={name_has} "
                         f"affordance={affordance}; elements={json.dumps(obs.get('elements'), ensure_ascii=False)[:800]}")


def run_suite(profile: str, base_url: str, port: int) -> list[dict]:
    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    th = threading.Thread(target=server.serve_forever, daemon=True)
    th.start()
    root = f"http://127.0.0.1:{port}"
    c = Client(base_url)
    results: list[dict] = []

    def check(name: str, cond: bool, detail: str = ""):
        results.append({"name": name, "ok": bool(cond), "detail": detail})
        print(f"[{'PASS' if cond else 'FAIL'}] {name} {detail}", flush=True)
        if not cond:
            raise AssertionError(f"{name} failed: {detail}")

    try:
        # 打开 fixture 表单页
        opened = c.post("/open", {"profile": profile, "url": f"{root}/form", "proxy": "direct"})
        check("open_form", bool(opened.get("ok", True)), str(opened)[:200])
        time.sleep(0.3)
        obs = c.post("/v1/observe", {"profile": profile, "mode": "viewport", "max_elements": 120, "max_text": 3000})
        check("observe_form_snapshot", bool(obs.get("snapshot_id")), str(obs.get("url")))
        email = find_el(obs, role="textbox", type_="email")
        pwd = find_el(obs, role="textbox", type_="password")
        token = find_el(obs, role="textbox", type_="text", name_has="令牌")

        # 1) fill_many + secret + 脱敏
        fill_res = c.post("/v1/act", {
            "profile": profile, "snapshot_id": obs["snapshot_id"], "action": "fill_many",
            "fields": [
                {"target": email["handle"], "text": "regression@example.com"},
                {"target": pwd["handle"], "text": "Sup3rSecretPwd!", "secret": True},
                {"target": token["handle"], "text": "tok_secret_123", "secret": True},
            ],
            "observe_after": True,
        })
        check("fill_many_status_verified", fill_res.get("status") == "verified",
              f"status={fill_res.get('status')} err={fill_res.get('error')}")
        check("fill_many_three_fields", fill_res.get("filled_count") == 3,
              str(fill_res.get("fields")))
        secret_flags = [f.get("secret") for f in fill_res.get("fields") or []]
        check("fill_many_secret_flags", secret_flags == [False, True, True], str(secret_flags))
        raw_fill = json.dumps(fill_res, ensure_ascii=False)
        check("fill_many_no_secret_leak", "Sup3rSecretPwd!" not in raw_fill and "tok_secret_123" not in raw_fill,
              "响应中不应出现明文密码/令牌")
        post_obs = fill_res.get("observation") or {}
        pwd_obs = find_el(post_obs, role="textbox", type_="password")
        token_obs = find_el(post_obs, role="textbox", type_="text", name_has="令牌")
        check("observe_masks_password", pwd_obs.get("secret") is True and "value" not in pwd_obs
              and pwd_obs.get("value_len") == len("Sup3rSecretPwd!"), str(pwd_obs))
        check("observe_masks_data_bk_secret", token_obs.get("secret") is True and "value" not in token_obs
              and token_obs.get("value_len") == len("tok_secret_123"), str(token_obs))
        raw_obs = json.dumps(post_obs, ensure_ascii=False)
        check("observe_no_secret_leak", "Sup3rSecretPwd!" not in raw_obs and "tok_secret_123" not in raw_obs, "")

        # 1b) expect 成功：单字段 fill + value_equals
        obs = post_obs
        email2 = find_el(obs, role="textbox", type_="email")
        exp_ok = c.post("/v1/act", {
            "profile": profile, "snapshot_id": obs["snapshot_id"], "action": "fill",
            "target": email2["handle"], "text": "regression2@example.com",
            "expect": {"value_equals": "regression2@example.com"}, "observe_after": True,
        })
        check("expect_value_equals_ok", exp_ok.get("status") == "verified",
              f"status={exp_ok.get('status')} err={exp_ok.get('error')}")
        obs = exp_ok.get("observation") or obs

        # 1c) expect 失败：点击提交后预期错误 URL -> not_verified
        obs = c.post("/v1/observe", {"profile": profile, "mode": "viewport", "max_elements": 120, "max_text": 3000})
        submit = find_el(obs, role="button", name_has="提交")
        exp_fail = c.post("/v1/act", {
            "profile": profile, "snapshot_id": obs["snapshot_id"], "action": "click",
            "target": submit["handle"], "expect": {"url_contains": "/definitely-not-here"},
            "observe_after": True,
        })
        check("expect_url_fail_detected", exp_fail.get("status") == "not_verified",
              f"status={exp_fail.get('status')} err={exp_fail.get('error')}")
        check("click_full_navigation_url", "/done" in (exp_fail.get("observation") or {}).get("url", ""),
              str((exp_fail.get("observation") or {}).get("url")))

        # 2) 整页导航点击（正确 expect）
        c.post("/v1/act", {"profile": profile, "snapshot_id": exp_fail.get("snapshot_id"),
                           "action": "navigate", "url": f"{root}/form", "observe_after": True})
        time.sleep(0.2)
        obs = c.post("/v1/observe", {"profile": profile, "mode": "viewport", "max_elements": 120, "max_text": 3000})
        submit = find_el(obs, role="button", name_has="提交")
        nav_res = c.post("/v1/act", {
            "profile": profile, "snapshot_id": obs["snapshot_id"], "action": "click",
            "target": submit["handle"], "expect": {"url_contains": "/done", "text_contains": "注册成功"},
            "observe_after": True,
        })
        check("click_navigation_verified", nav_res.get("status") == "verified"
              and nav_res.get("observed_change", {}).get("url_changed") is True,
              f"status={nav_res.get('status')} change={nav_res.get('observed_change')}")
        check("navigation_observation_ok", "/done" in (nav_res.get("observation") or {}).get("url", ""),
              str((nav_res.get("observation") or {}).get("url")))

        # 3) SPA 文本变化（验证 text_changed 判定）
        c.post("/v1/act", {"profile": profile, "snapshot_id": nav_res.get("snapshot_id"),
                           "action": "navigate", "url": f"{root}/spa", "observe_after": True})
        time.sleep(0.2)
        obs = c.post("/v1/observe", {"profile": profile, "mode": "viewport", "max_elements": 120, "max_text": 3000})
        btn = find_el(obs, role="button", name_has="保存设置")
        spa_res = c.post("/v1/act", {
            "profile": profile, "snapshot_id": obs["snapshot_id"], "action": "click",
            "target": btn["handle"], "expect": {"text_contains": "已保存成功"}, "observe_after": True,
        })
        check("spa_text_changed_verified", spa_res.get("status") == "verified"
              and spa_res.get("observed_change", {}).get("text_changed") is True,
              f"status={spa_res.get('status')} change={spa_res.get('observed_change')}")

        # 4) 新标签页自动切换
        c.post("/v1/act", {"profile": profile, "snapshot_id": spa_res.get("snapshot_id"),
                           "action": "navigate", "url": f"{root}/newtab", "observe_after": True})
        time.sleep(0.2)
        obs = c.post("/v1/observe", {"profile": profile, "mode": "viewport", "max_elements": 120, "max_text": 3000})
        link = find_el(obs, role="link", name_has="打开新窗口")
        tab_res = c.post("/v1/act", {
            "profile": profile, "snapshot_id": obs["snapshot_id"], "action": "click",
            "target": link["handle"], "expect": {"new_tab": True, "url_contains": "/newtab_target"},
            "observe_after": True,
        })
        check("new_tab_switched", tab_res.get("status") == "verified" and tab_res.get("new_tab") is True
              and "/newtab_target" in (tab_res.get("observation") or {}).get("url", ""),
              f"status={tab_res.get('status')} new_tab={tab_res.get('new_tab')} url={(tab_res.get('observation') or {}).get('url')}")

        # 5) 不支持的验证码：blocked + auto_captcha.skipped（不调用付费接口）
        c.post("/v1/act", {"profile": profile, "snapshot_id": tab_res.get("snapshot_id"),
                           "action": "navigate", "url": f"{root}/blocked", "observe_after": True})
        time.sleep(0.3)
        obs = c.post("/v1/observe", {"profile": profile, "mode": "viewport", "max_elements": 120,
                                     "max_text": 3000, "auto_captcha": True})
        check("blocked_detected", bool(obs.get("blocked")), str(obs.get("blocked")))
        ca = obs.get("captcha_auto") or {}
        check("unsupported_captcha_skipped",
              ca.get("attempted") is False and ca.get("skipped") is True
              and ca.get("reason") == "unsupported_captcha_family",
              str(ca))

        # 6) 网络诊断字段
        net = obs.get("network") or {}
        check("network_diag_present", bool(net.get("last_nav")) or "proxy_mode" in net, str(net))

        # 7) 通用 ARIA combobox 选择（非原生 select）
        c.post("/v1/act", {"profile": profile, "snapshot_id": obs.get("snapshot_id"),
                           "action": "navigate", "url": f"{root}/widgets", "observe_after": True})
        time.sleep(0.25)
        obs = c.post("/v1/observe", {"profile": profile, "mode": "viewport", "max_elements": 120, "max_text": 3000})
        combo = find_el(obs, role="combobox", name_has="国家")
        combo_res = c.post("/v1/act", {
            "profile": profile, "snapshot_id": obs["snapshot_id"], "action": "select",
            "target": combo["handle"], "values": ["us"],
            "expect": {"text_contains": "PICKED:us"}, "observe_after": True,
        })
        check("aria_combobox_select_verified", combo_res.get("status") == "verified"
              and (combo_res.get("select") or {}).get("mode") == "aria_combobox"
              and (combo_res.get("observation") or {}).get("text", {}).get("content", "").find("PICKED:us") >= 0,
              f"status={combo_res.get('status')} select={combo_res.get('select')} err={combo_res.get('error')}")

        # 8) 通用长按动作 + 长按类挑战识别
        nav_hold = c.post("/v1/act", {"profile": profile, "snapshot_id": combo_res.get("snapshot_id"),
                                      "action": "navigate", "url": f"{root}/hold", "observe_after": True})
        time.sleep(0.25)
        obs = c.post("/v1/observe", {"profile": profile, "mode": "viewport", "max_elements": 120, "max_text": 3000})
        blk = obs.get("blocked") or {}
        check("press_hold_challenge_detected",
              blk.get("widget_family") == "press_and_hold"
              and (blk.get("suggested_action") or {}).get("action") == "hold",
              str(blk))
        hold_btn = find_el(obs, role="button", name_has="Press")
        hold_res = c.post("/v1/act", {
            "profile": profile, "snapshot_id": obs["snapshot_id"], "action": "hold",
            "target": hold_btn["handle"], "hold_ms": 1100,
            "expect": {"text_contains": "HOLD-OK"}, "observe_after": True,
        })
        check("hold_action_verified", hold_res.get("status") == "verified"
              and (hold_res.get("observation") or {}).get("text", {}).get("content", "").find("HOLD-OK") >= 0
              and not (hold_res.get("observation") or {}).get("blocked"),
              f"status={hold_res.get('status')} blocked={hold_res.get('blocked')} err={hold_res.get('error')}")

        # 9) 通用 drag：元素 → 元素（drag / drag_to 语义）
        nav_drag = c.post("/v1/act", {"profile": profile, "snapshot_id": hold_res.get("snapshot_id"),
                                      "action": "navigate", "url": f"{root}/drag", "observe_after": True})
        time.sleep(0.25)
        obs = c.post("/v1/observe", {"profile": profile, "mode": "viewport", "max_elements": 120, "max_text": 3000})
        drag_src = find_el(obs, role="button", name_has="拖拽源")
        drag_dst = find_el(obs, role="button", name_has="拖拽目标")
        drag_res = c.post("/v1/act", {
            "profile": profile, "snapshot_id": obs["snapshot_id"], "action": "drag",
            "target": drag_src["handle"], "to_target": drag_dst["handle"],
            "expect": {"text_contains": "DRAG-OK"}, "observe_after": True,
        })
        check("generic_drag_verified", drag_res.get("status") == "verified"
              and (drag_res.get("observation") or {}).get("text", {}).get("content", "").find("DRAG-OK") >= 0
              and bool(drag_res.get("drag")),
              f"status={drag_res.get('status')} drag={drag_res.get('drag')} err={drag_res.get('error')}")
        # drag_to 别名也接受同一语义
        obs2 = drag_res.get("observation") or c.post("/v1/observe", {"profile": profile})
        src2 = find_el(obs2, role="button", name_has="拖拽源")
        dst2 = find_el(obs2, role="button", name_has="拖拽目标")
        drag_to_res = c.post("/v1/act", {
            "profile": profile, "snapshot_id": obs2["snapshot_id"], "action": "drag_to",
            "target": src2["handle"], "to_target": dst2["handle"], "observe_after": True,
        })
        check("drag_to_alias_verified", drag_to_res.get("status") == "verified",
              f"status={drag_to_res.get('status')} err={drag_to_res.get('error')}")

        # 10) 失败结构化提示：stale snapshot → next_action=observe + hint
        stale_res = c.post("/v1/act", {
            "profile": profile, "snapshot_id": "expired-snapshot", "action": "click", "target": "h_invalid",
        })
        check("stale_failure_has_next_action",
              stale_res.get("status") == "stale"
              and (stale_res.get("next_action") or {}).get("action") == "observe"
              and bool(stale_res.get("hint")),
              f"status={stale_res.get('status')} next_action={stale_res.get('next_action')} hint={stale_res.get('hint')}")
        unknown = c.post("/action", {"profile": profile, "action": "no_such_action"})
        check("unknown_action_structured_failure",
              unknown.get("ok") is False and unknown.get("code") == "INVALID_ACTION"
              and bool(unknown.get("next_action")) and bool(unknown.get("hint")),
              str(unknown)[:300])

        # 11) 会话/阶段保护：验证码页 close 被拒；busy 页 close 被拒；force 关闭成功
        c.post("/action", {"profile": profile, "action": "goto", "url": f"{root}/captcha"})
        time.sleep(0.25)
        cap_close = c.post("/close", {"profile": profile})
        check("close_guard_challenge",
              cap_close.get("ok") is False and cap_close.get("code") == "SESSION_PENDING"
              and cap_close.get("closed") is False and cap_close.get("phase") == "challenge"
              and (cap_close.get("phase_state") or {}).get("active") is True
              and bool(cap_close.get("next_action")) and bool(cap_close.get("hint")),
              str(cap_close)[:400])
        still_open = c.post("/action", {"profile": profile, "action": "info"})
        check("guarded_close_keeps_session", still_open.get("ok") is True, str(still_open)[:200])

        c.post("/action", {"profile": profile, "action": "goto", "url": f"{root}/busy"})
        time.sleep(0.25)
        busy_close = c.post("/close", {"profile": profile})
        check("close_guard_submitting",
              busy_close.get("ok") is False and busy_close.get("code") == "SESSION_PENDING"
              and busy_close.get("phase") == "submitting" and bool(busy_close.get("hint")),
              str(busy_close)[:400])

        force_close = c.post("/close", {"profile": profile, "force": True})
        check("force_close_succeeds", force_close.get("ok") is True and force_close.get("closed") is True,
              str(force_close)[:200])

    finally:
        try:
            c.post("/close", {"profile": profile})
        except Exception:
            pass
        server.shutdown()
        server.server_close()

    return results


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--profile", default="agent_regression")
    ap.add_argument("--base", default="http://127.0.0.1:8765")
    ap.add_argument("--port", type=int, default=0)
    args = ap.parse_args(argv)
    port = args.port
    if not port:
        import socket
        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
        s.close()
    results = run_suite(args.profile, args.base, port)
    ok = all(r["ok"] for r in results)
    print(f"\nSUMMARY total={len(results)} passed={sum(1 for r in results if r['ok'])} ok={ok}")
    out = {"ts": time.strftime("%Y-%m-%d %H:%M:%S"), "profile": args.profile,
           "passed": sum(1 for r in results if r["ok"]), "total": len(results), "results": results}
    from pathlib import Path
    p = Path(__file__).resolve().parent / "agent_protocol_regression_result.json"
    p.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())