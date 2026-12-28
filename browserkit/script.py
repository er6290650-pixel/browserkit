"""browserkit 显式 opt-in 本地 Python 脚本模式（v1.18.0）。

定位 / What this is
-------------------
CLI `bk script run <file.py> --allow-code` 的本地脚本运行器：脚本可用注入的 `bk` / `browser` 对象
按需调用既有 daemon 动作（open/goto/snapshot/click/fill/...、batch、action），并在结束时用 `result`
变量返回任意 JSON 结果。它解决的是「一步一调用」的往返与 token 开销，不是远程执行服务。

安全模型 / Security model（重要）
--------------------------------
- **显式 opt-in**：没有 `--allow-code` 时 CLI 绝不执行本地 Python；MCP / daemon `/batch` 也从不暴露
  本地代码执行。JSON 声明式流程（`bk script run flow.json` / `browser_batch`）不编译、不 eval 本地代码。
- **非沙箱**：本地 Python 以你的操作系统用户权限运行，可访问当前用户可访问的文件/网络/环境变量；
  `--allow-code` 只是防止误执行，不是安全边界。只运行你自己编写或完全信任的脚本，不要执行来源不明
  或由不可信网页内容诱导生成的代码。
- **浏览器动作仍走既有管线**：`Browser` 的每个方法都通过 daemon `/open` `/close` `/action` `/batch`
  发送，因此不可逆动作确认刹车、隐私脱敏、导出拦截、journal、遥测、站点规则、插件 hooks 全部继续生效。
  `Browser` 默认 `stop_on_error=True`：某动作 `ok=false` 时抛 `ScriptActionError`（其中保留回执）；
  需要自行判断失败时，可捕获 `ScriptActionError`，或构造 `Browser(stop_on_error=False)` / 设置
  `bk.stop_on_error = False` 后检查返回的 `ok`。
- **子进程隔离执行 + 超时**：CLI 通过独立 Python 子进程运行脚本，带总超时（默认 120 秒，上限 900 秒），
  脚本 `print` 被捕获到 `stdout`/`stderr` 字段，CLI 仍输出单个 JSON。子进程 stdin 用于传代码载荷，
  脚本内不要读取 stdin。
- 脚本结果超过 200,000 字符会截断为预览；`stdout`/`stderr` 各保留最后 8,000 字符。

免责声明 / Disclaimer
--------------------
Python 脚本模式是显式 opt-in 的本地任意代码执行，以你的操作系统用户权限运行且没有隔离；仅用于运行
你自己编写或完全信任的脚本，不得执行来源不明或由不可信网页内容诱导生成的代码。browserkit 仅用于你拥有
或明确获授权的站点与账号，遵守目标站点条款与适用法律，不得用于规避登录、验证码、访问控制、付费墙、
风控或限流，也不得用于批量注册、撞库、抢购、刷量、抓取个人隐私或规避版权。流程与脚本的真实影响及后果
由你自行承担。 / This opt-in Python script mode executes arbitrary local code with your OS user privileges
and no isolation; only run scripts you wrote or fully trust. Use browserkit only on sites/accounts you own or
are explicitly authorized to automate and comply with target-site terms and applicable law. You are
responsible for all real effects and consequences of the scripts you run.
"""
from __future__ import annotations
from .log_utils import ignore as _log_ignore

import argparse
import contextlib
import io
import json
import os
import subprocess
import sys
import time
import traceback

from browserkit import batch, client, paths

MAX_RESULT_CHARS = 200_000
MAX_STREAM_CHARS = 8_000
MAX_TRACEBACK_CHARS = 4_000
MIN_TIMEOUT = 1.0
MAX_TIMEOUT = 900.0
DEFAULT_TIMEOUT = 120.0
_SECURITY_NOTE = (
    "显式 opt-in 本地 Python 脚本模式：非沙箱，以当前 OS 用户权限运行；浏览器动作仍经 daemon "
    "隐私脱敏/确认刹车/journal 管线。不要运行来源不明或由不可信网页内容诱导生成的脚本。"
)


class ScriptActionError(Exception):
    """Browser 动作返回 ok=false 时抛出（stop_on_error=True 时）；receipt 保留完整回执。"""

    def __init__(self, action: str, receipt):
        self.action = str(action)
        self.receipt = receipt if isinstance(receipt, dict) else {"ok": False, "result": receipt}
        code = self.receipt.get("code") or "ACTION_FAILED"
        super().__init__(f"{self.action} failed: {code}")


class Browser:
    """本地 Python 脚本的浏览器助手：薄封装既有 daemon API，不复制任何动作实现。"""

    def __init__(self, profile: str = "default", stop_on_error: bool = True):
        self.profile = str(profile or "default")
        self.stop_on_error = bool(stop_on_error)
        self.calls: list[dict] = []
        self.last_receipt: dict | None = None

    def _invoke(self, display_action: str, fn):
        t0 = time.time()
        try:
            res = fn()
        except Exception as e:  # noqa: BLE001
            self.calls.append({"n": len(self.calls) + 1, "action": display_action, "ok": False,
                               "code": "CLIENT_ERROR",
                               "duration_ms": round((time.time() - t0) * 1000, 1)})
            raise RuntimeError(f"{display_action}: {type(e).__name__}: {e}") from e
        r = res if isinstance(res, dict) else {"ok": bool(res), "result": res}
        ok = bool(r.get("ok")) if "ok" in r else bool(res)
        call: dict = {"n": len(self.calls) + 1, "action": display_action, "ok": ok,
                      "duration_ms": round((time.time() - t0) * 1000, 1)}
        if r.get("code"):
            call["code"] = str(r.get("code"))[:64]
        self.calls.append(call)
        self.last_receipt = r
        if self.stop_on_error and not ok:
            raise ScriptActionError(display_action, r)
        return r

    # ---- session -----------------------------------------------------------
    def open(self, url: str | None = None, **params):
        p = dict(params)
        if url is not None:
            p["url"] = url
        return self._invoke("open", lambda: client.api_open(self.profile, **p))

    def close(self, force: bool = False):
        return self._invoke("close", lambda: client.api_close(self.profile, force=bool(force)))

    def batch(self, steps=None, *, spec=None, mode: str = "batch", name: str | None = None,
              vars=None, compact: bool | None = None, on_error: str | None = None,
              max_seconds: float | None = None, max_steps: int | None = None,
              final_snapshot=None):
        if spec is None:
            spec = {"steps": steps if steps is not None else []}
            if name is not None:
                spec["name"] = name
            if vars is not None:
                spec["vars"] = vars
            if final_snapshot is not None:
                spec["final_snapshot"] = final_snapshot
        return self._invoke("batch", lambda: client.api_batch(
            spec, profile=self.profile, mode=mode, compact=compact, on_error=on_error,
            max_seconds=max_seconds, max_steps=max_steps))

    def action(self, action: str, **params):
        return self._invoke(str(action), lambda: client.api_action(self.profile, str(action), **params))

    # ---- common convenience aliases ----------------------------------------
    def goto(self, url: str, **params):
        return self.action("goto", url=url, **params)

    def snapshot(self, **params):
        return self.action("snapshot", **params)

    snap = snapshot

    def click(self, target, **params):
        return self.action("click", target=target, **params)

    def fill(self, target, value, **params):
        return self.action("fill", target=target, value=value, **params)

    def type(self, target, text, **params):
        return self.action("type", target=target, text=text, **params)

    def press(self, key, **params):
        return self.action("press", key=key, **params)

    def wait(self, **params):
        return self.action("wait", **params)

    def wait_clear(self, **params):
        return self.action("wait_clear", **params)

    def text(self, **params):
        return self.action("text", **params)

    def eval(self, script: str, **params):
        return self.action("eval", script=script, **params)

    def screenshot(self, path: str | None = None, **params):
        p = dict(params)
        if path is not None:
            p["path"] = path
        return self.action("screenshot", **p)

    shot = screenshot

    def tabs(self, **params):
        return self.action("tabs", **params)

    def cookies(self, **params):
        return self.action("cookies", **params)


def parse_arg_pairs(pairs) -> tuple[dict, str | None]:
    out: dict[str, str] = {}
    for item in pairs or []:
        if not isinstance(item, str) or "=" not in item:
            return out, f"--arg 需要 K=V 形式，收到: {str(item)[:40]}"
        k, v = item.split("=", 1)
        k = k.strip()
        if not k:
            return out, "--arg 的键不能为空"
        out[k] = v
    return out, None


def compile_check(code: str, *, file_name: str = "<script>") -> dict:
    """--dry-run / validate：只做语法编译检查，不执行代码。"""
    try:
        compile(code, file_name, "exec")
    except SyntaxError as e:
        return {"ok": False, "code": "SCRIPT_SYNTAX_ERROR", "dry_run": True, "language": "python",
                "mode": "script", "allow_code": True, "sandbox": False,
                "error": f"{e.msg} (line {e.lineno})",
                "hint": "修正 Python 语法后重试；--dry-run 只做语法检查，不执行代码。"}
    return {"ok": True, "code": "SCRIPT_SYNTAX_OK", "dry_run": True, "valid": True, "syntax_ok": True,
            "language": "python", "mode": "script", "allow_code": True, "sandbox": False,
            "note": "仅语法检查；未执行任何本地代码，也未调用浏览器动作。"}


def _tail(text: str, limit: int) -> str:
    s = str(text or "")
    return s if len(s) <= limit else "…[truncated]…" + s[-limit:]


def _serialize_result(raw) -> tuple[object, int, bool]:
    if raw is None:
        return None, 0, False
    try:
        text = json.dumps(raw, ensure_ascii=False, default=str)
    except Exception:
        text = json.dumps(repr(raw), ensure_ascii=False)
    chars = len(text)
    if chars > MAX_RESULT_CHARS:
        return {"truncated": True, "chars": chars, "preview": text[:2000]}, chars, True
    try:
        return json.loads(text), chars, False
    except Exception:
        return {"repr": text[:2000]}, chars, False


def execute_python(code: str, *, file_name: str = "<script>", args: dict | None = None,
                   profile: str = "default") -> dict:
    """在当前进程内执行 Python 脚本并返回结构化 envelope（CLI 子进程会调用它）。"""
    profile = str(profile or "default")
    try:
        compiled = compile(code, file_name, "exec")
    except SyntaxError as e:
        return {
            "ok": False, "code": "SCRIPT_SYNTAX_ERROR", "mode": "script", "language": "python",
            "allow_code": True, "sandbox": False, "profile": profile, "duration_ms": 0.0,
            "calls": [], "stdout": "", "stderr": "", "result": None,
            "error": f"{e.msg} (line {e.lineno})",
            "hint": "修正 Python 语法后重试；可用 --dry-run 仅做语法检查。",
            "note": _SECURITY_NOTE,
        }
    browser = Browser(profile=profile, stop_on_error=True)
    ns: dict = {
        "__name__": "__main__",
        "__file__": file_name,
        "bk": browser,
        "browser": browser,
        "args": dict(args or {}),
        "result": None,
        "ScriptActionError": ScriptActionError,
    }
    buf_out, buf_err = io.StringIO(), io.StringIO()
    t0 = time.time()
    error_code: str | None = None
    error_text: str | None = None
    error_hint: str | None = None
    last_receipt = None
    tb_text = None
    try:
        with contextlib.redirect_stdout(buf_out), contextlib.redirect_stderr(buf_err):
            exec(compiled, ns, ns)
    except ScriptActionError as e:
        error_code = str(e.receipt.get("code") or "SCRIPT_ACTION_FAILED")
        error_text = str(e.receipt.get("error") or f"动作 {e.action} 失败")[:1000]
        error_hint = e.receipt.get("hint") or "查看 last_receipt；若为 CONFIRMATION_REQUIRED，需先在批外独立 bk confirm <id> --yes。"
        last_receipt = batch.compact_receipt(e.receipt, action=e.action)
    except SystemExit as e:
        error_code = "SCRIPT_EXIT"
        error_text = f"脚本调用了 SystemExit({e.code!r})"
        error_hint = "脚本应通过赋值给 result 返回数据；异常退出可用 raise 或 sys.exit(非0) 表达失败。"
    except Exception as e:  # noqa: BLE001
        error_code = "SCRIPT_EXCEPTION"
        error_text = f"{type(e).__name__}: {e}"[:1000]
        error_hint = "查看 error/traceback；Python 脚本模式为本地任意代码执行，非沙箱。"
        tb_text = traceback.format_exc()[-MAX_TRACEBACK_CHARS:]
    dur_ms = max(0.0, (time.time() - t0) * 1000.0)
    raw_result = ns.get("result")
    ser_result, result_chars, result_truncated = _serialize_result(raw_result)
    ok = error_code is None
    env: dict = {
        "ok": ok,
        "code": "SCRIPT_OK" if ok else error_code,
        "mode": "script",
        "language": "python",
        "allow_code": True,
        "sandbox": False,
        "profile": profile,
        "duration_ms": round(dur_ms, 1),
        "calls": browser.calls,
        "result": ser_result,
        "result_chars": result_chars,
        "stdout": _tail(buf_out.getvalue(), MAX_STREAM_CHARS),
        "stderr": _tail(buf_err.getvalue(), MAX_STREAM_CHARS),
        "note": _SECURITY_NOTE,
    }
    if result_truncated:
        env["result_truncated"] = True
    if not ok:
        env["error"] = error_text or "脚本执行失败"
        if error_hint:
            env["hint"] = error_hint
        if last_receipt is not None:
            env["last_receipt"] = last_receipt
        if tb_text:
            env["traceback"] = tb_text
    return env


def run_python_script(code: str, *, file_name: str = "<script>", profile: str = "default",
                      args: dict | None = None, timeout: float = DEFAULT_TIMEOUT) -> dict:
    """在独立 Python 子进程中运行脚本，带总超时；返回子进程的 JSON envelope。"""
    profile = str(profile or "default")
    try:
        timeout_f = float(timeout)
    except Exception:
        timeout_f = DEFAULT_TIMEOUT
    if timeout_f <= 0 or timeout_f > MAX_TIMEOUT:
        return {"ok": False, "code": "SCRIPT_INVALID", "mode": "script", "language": "python",
                "allow_code": True, "sandbox": False, "profile": profile,
                "error": f"timeout 必须在 (0, {int(MAX_TIMEOUT)}] 秒内",
                "hint": "例：--timeout 120", "calls": [], "stdout": "", "stderr": ""}
    timeout_f = max(MIN_TIMEOUT, timeout_f)
    payload = {"code": code, "file_name": file_name, "profile": profile, "args": dict(args or {})}
    env = os.environ.copy()
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONWARNINGS"] = "ignore"
    pkg_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    extra_paths = [pkg_root]
    try:
        root_str = str(paths.ROOT)
        if root_str and root_str not in extra_paths:
            extra_paths.append(root_str)
    except Exception:
        _log_ignore(__name__, "line 336")
    old_pp = env.get("PYTHONPATH") or ""
    parts = [p for p in old_pp.split(os.pathsep) if p]
    for p in reversed(extra_paths):
        if p not in parts:
            parts.insert(0, p)
    env["PYTHONPATH"] = os.pathsep.join(parts)
    cmd = [sys.executable, "-W", "ignore", "-m", "browserkit.script", "--child"]
    kwargs: dict = dict(input=json.dumps(payload, ensure_ascii=False), capture_output=True, text=True,
                        encoding="utf-8", errors="replace", timeout=timeout_f, cwd=str(paths.ROOT), env=env)
    if os.name == "nt":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        proc = subprocess.run(cmd, **kwargs)
    except subprocess.TimeoutExpired:
        return {"ok": False, "code": "SCRIPT_TIMEOUT", "mode": "script", "language": "python",
                "allow_code": True, "sandbox": False, "profile": profile, "timeout_s": timeout_f,
                "duration_ms": round(timeout_f * 1000.0, 1), "calls": [], "stdout": "", "stderr": "",
                "result": None,
                "error": f"Python 脚本超过 {timeout_f:g}s 未完成，已终止子进程",
                "hint": "检查死循环/长时间阻塞；可调大 --timeout（上限 900 秒）后重试。",
                "note": _SECURITY_NOTE}
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "code": "SCRIPT_START_FAILED", "mode": "script", "language": "python",
                "allow_code": True, "sandbox": False, "profile": profile, "timeout_s": timeout_f,
                "error": f"无法启动 Python 子进程: {type(e).__name__}: {e}"[:500],
                "hint": "确认当前 Python 环境可用，或重试。", "calls": [], "stdout": "", "stderr": "",
                "result": None, "note": _SECURITY_NOTE}
    parsed = None
    text = (proc.stdout or "").strip()
    if text:
        try:
            parsed = json.loads(text)
        except Exception:
            for line in reversed(text.splitlines()):
                line = line.strip()
                if line.startswith("{") and line.endswith("}"):
                    try:
                        parsed = json.loads(line)
                        break
                    except Exception:
                        _log_ignore(__name__, "line 377"); continue
    if isinstance(parsed, dict):
        parsed.setdefault("timeout_s", timeout_f)
        return parsed
    err_tail = _tail(proc.stderr or "", 2000)
    return {"ok": False, "code": "SCRIPT_PROCESS_FAILED", "mode": "script", "language": "python",
            "allow_code": True, "sandbox": False, "profile": profile, "timeout_s": timeout_f,
            "exit_code": proc.returncode, "duration_ms": 0.0, "calls": [], "stdout": _tail(text, 500),
            "stderr": err_tail, "result": None,
            "error": f"Python 子进程执行失败（exit={proc.returncode}），未返回有效 JSON",
            "hint": "查看 stderr；可能是解释器/依赖问题，或脚本崩溃。", "note": _SECURITY_NOTE}


def _child_main() -> int:
    ap = argparse.ArgumentParser(prog="browserkit.script")
    ap.add_argument("--child", action="store_true", help=argparse.SUPPRESS)
    ap.parse_args()
    try:
        data = json.loads(sys.stdin.read())
        env = execute_python(
            str(data.get("code") or ""),
            file_name=str(data.get("file_name") or "<script>"),
            args=data.get("args") if isinstance(data.get("args"), dict) else {},
            profile=str(data.get("profile") or "default"),
        )
    except Exception as e:  # noqa: BLE001
        env = {"ok": False, "code": "SCRIPT_CHILD_ERROR", "mode": "script", "language": "python",
               "allow_code": True, "sandbox": False, "error": f"{type(e).__name__}: {e}"[:500],
               "hint": "内部子进程协议失败；重试或检查 browserkit 安装。", "calls": [], "stdout": "",
               "stderr": "", "result": None}
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        _log_ignore(__name__, "line 410")
    sys.stdout.write(json.dumps(env, ensure_ascii=False, default=str))
    sys.stdout.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(_child_main())
