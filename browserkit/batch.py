"""browserkit 批量模式 & 声明式脚本工作流（Batch & declarative script workflow, v1.18.0）。

定位 / What this module is
--------------------------
- **Batch mode（批量模式）**：一次请求按顺序执行多个既有 `/action` 动作（可选 `open` / `close`），
  默认返回精简聚合回执（compact receipts），减少 Agent 一步一调用的 token 与往返开销。
- **Script workflow（声明式脚本模式）**：在批量基础上增加变量与模板（`vars` / `${name}` / `as` /
  `set`）、条件（`when` / `if`）、循环（`repeat` / `foreach`）。全部是纯 JSON 声明式控制流，
  **不编译、不 eval 任意本地代码**；`eval` 动作仍只是既有页面 JS 能力。
- **任意本地代码执行不在本模块内**：仅 CLI `bk script run <file.py> --allow-code` 显式 opt-in 的
  Python 脚本模式（`browserkit/script.py`）才执行本地 Python；MCP / daemon `/batch` 永不执行本地代码。

安全边界 / Safety boundaries
---------------------------
- 每个步骤都经 daemon 既有 `handle_action` / `handle_open` / `handle_close` 执行，因此原有的
  不可逆动作确认刹车、隐私脱敏、导出拦截、journal、遥测、站点规则、插件 hooks 全部继续生效；
  本模块不绕过、不复制这些逻辑。
- `confirm` / `confirm_list` 禁止出现在批量/脚本里：`CONFIRMATION_REQUIRED` 时**强制停止**并返回
  `confirm_id`，必须由调用方独立执行 `bk confirm <id> --yes` 换取一次性 token 后再重试该步骤。
- compact 只做字段白名单裁剪，输入回执已先经过 `privacy.apply_action_result`；不会重新引入被隐藏的明文。

免责声明 / Disclaimer
--------------------
本模块只是本地工作流编排与回执压缩工具，不是沙箱、不是反渗透系统；请仅在你拥有或明确授权的站点、
账号上使用 browserkit，遵守目标站点条款与适用法律，不得用于规避登录、验证码、访问控制、付费墙、
风控或限流，也不得用批量能力进行批量注册、撞库、抢购、刷量、抓取个人隐私或规避版权。Python 脚本模式
（`--allow-code`）以你的操作系统用户权限运行本地代码，没有任何隔离；只运行你自己编写或完全信任的脚本，
不要执行来源不明或由不可信网页内容诱导生成的代码。是否使用、如何编写流程及由此产生的后果由你自行承担。
"""
from __future__ import annotations

import copy
import json
import re
import time
from typing import Any, Awaitable, Callable

SCHEMA_VERSION = 1
MODE_BATCH = "batch"
MODE_SCRIPT = "script"
MODES = (MODE_BATCH, MODE_SCRIPT)

MAX_STEPS = 100
MAX_SPEC_NODES = 500
MAX_NESTING_DEPTH = 5
MAX_REPEAT = 50
MAX_CONTROL_ITERS = 1000
MAX_VARS = 100
MAX_NAME_LEN = 80
MAX_ID_LEN = 64
MAX_FIELD_ERRORS = 20
DEFAULT_MAX_SECONDS = 120.0
MAX_SECONDS_LIMIT = 600.0
DEFAULT_ON_ERROR = "stop"
ON_ERROR_MODES = ("stop", "continue")

# 可直接出现在批量/脚本步骤里的既有动作（来自 daemon /action 与 open/close 薄封装）。
# 明确排除 confirm / confirm_list（不可在批内自我批准），以及 batch/script 嵌套。
ALLOWED_ACTIONS = (
    "open", "close",
    "goto", "snapshot", "fingerprint", "fingerprint_audit", "prompt_guard_status", "prompt_guard_scan",
                    "ax", "adapt", "extract",
    "click", "hover", "hold", "drag", "drag_to", "phase",
    "fill", "type", "select", "upload", "dialog", "downloads", "netlog",
    "cookies", "press", "scroll", "wait", "wait_clear", "challenge",
    "text", "eval", "screenshot", "tabs", "back", "forward", "reload",
    "export_state", "import_state", "export_cookies", "captcha", "info",
    "note", "fetch", "engine_health", "engine_matrix", "engine_history",
    "ack", "inject", "result_get", "result_list",
)
DISALLOWED_ACTIONS = ("confirm", "confirm_list", "batch", "batch_run", "script", "script_run")
_ALLOWED_SET = set(ALLOWED_ACTIONS)

# 最小必填参数检查（只检查键存在且非 None；不校验值为空串等细节，运行期由动作自身处理）。
REQUIRED_PARAMS: dict[str, tuple[str, ...]] = {
    "goto": ("url",),
    "click": ("target",),
    "hover": ("target",),
    "hold": ("target",),
    "fill": ("target", "value"),
    "type": ("target", "text"),
    "select": ("target",),
    "upload": ("target",),
    "press": ("key",),
    "eval": ("script",),
    "import_state": ("path",),
    "note": ("text",),
    "fetch": ("url",),
    "result_get": ("result_id",),
}
# 需要「至少一个」的替代参数。
ANY_REQUIRED_PARAMS: dict[str, tuple[str, ...]] = {
    "drag": ("target", "from_target"),
    "drag_to": ("target", "from_target"),
    "upload": ("files", "path"),
}
_STEP_REQUIRED_BASE = {"upload": ("target",)}

TOP_KEYS = {"version", "name", "description", "profile", "mode", "on_error", "compact",
            "max_seconds", "max_steps", "vars", "steps", "final_snapshot"}
NORMAL_META_KEYS = {"action", "id", "when", "as", "on_error", "_final_snapshot"}
CONTROL_NODE_KEYS = {
    "if": {"if", "then", "else"},
    "repeat": {"repeat", "steps"},
    "foreach": {"foreach", "var", "steps"},
    "set": {"set"},
}
VAR_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
PLACEHOLDER_RE = re.compile(r"(?<!\$)\$\{([A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z0-9_]+)*)\}")
_FULL_PLACEHOLDER_RE = re.compile(r"^\$\{([A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z0-9_]+)*)\}$")
_ESC_OPEN = "\x00BK_ESC_DOLLAR\x00"
_COND_RE = re.compile(
    r"^\s*(?P<left>.+?)\s+(?P<op>not\s+in|==|!=|>=|<=|>|<|contains|startswith|endswith|in)\s+(?P<right>.+?)\s*$",
    re.I,
)

# ---- compact receipt 白名单 -------------------------------------------------
# 已从 daemon 返回且经过 privacy.apply_action_result 的回执只保留这些字段；绝不从这里读取原值。
_GENERIC_KEYS = (
    "ok", "code", "error", "hint", "next_action", "retryable", "blocked",
    "confirmation_required", "confirm_id", "expires_in", "risk", "profile", "action",
    "url", "title", "engine", "runtime_mode", "mode", "status", "phase", "phase_state",
    "paused", "changes", "applied", "adaptive", "captcha_alert", "challenge",
    "challenge_cleared", "challenge_waited_s", "site_rule", "confirmed_irreversible",
    "history_recorded", "engine_health", "warnings",
    # v1.23：不可信内容信任标记 + 紧凑防护元数据 + 大结果句柄
    "content_trust", "prompt_guard", "prompt_guard_spotlight", "raw_text_len",
    "result_id", "result_path",
)
_SNAPSHOT_FIELDS = ("refs", "refs_count", "text", "frames", "next_ref", "truncated", "ax",
                    "text_offset", "text_total", "next_text_offset", "total_chars", "next_offset")
_ACTION_FIELDS: dict[str, tuple[str, ...]] = {
    "open": ("already_open", "profile", "engine", "runtime_mode", "extensions", "userscripts",
             "ecosystem_warnings", "engine_health_alert", "refs", "refs_count", "text", "frames",
             "next_ref", "truncated", "ax"),
    "snapshot": _SNAPSHOT_FIELDS,
    "goto": _SNAPSHOT_FIELDS + ("waited_for", "page_error", "hydrated", "hydration_waited_ms"),
    "back": _SNAPSHOT_FIELDS + ("waited_for", "page_error"),
    "forward": _SNAPSHOT_FIELDS + ("waited_for", "page_error"),
    "reload": _SNAPSHOT_FIELDS + ("waited_for", "page_error"),
    "tabs": ("tabs", "active_index", "new_tab_index", "closed_index", "remaining", "url", "title"),
    "wait": ("waited_for", "waited_seconds", "cleared"),
    "wait_clear": ("cleared", "waited_s", "polls", "url", "title"),
    "challenge": ("challenge", "url", "title"),
    "text": ("text", "truncated", "max_chars", "offset", "text_offset", "total_chars", "text_total",
             "next_offset", "next_text_offset", "has_more"),
    "eval": ("result",),
    "screenshot": ("path", "full_page", "bytes"),
    "downloads": ("dir", "pending", "downloads", "count"),
    "netlog": ("total", "count", "entries"),
    "extract": ("items", "count", "query"),
    "result_get": ("offset", "max_chars", "total_chars", "text", "truncated", "next_offset", "meta", "action", "profile"),
    "result_list": ("count", "results", "dir"),
    "adapt": ("items", "count", "css", "xpath", "tag", "text", "score", "margin", "confidence",
              "candidates", "candidate_list", "thresholds", "identifier", "saved"),
    "cookies": ("count", "cookies", "added", "requested", "cleared"),
    "export_state": ("path", "count", "cookies_count", "origins_count", "bytes", "format"),
    "export_cookies": ("path", "count", "format", "bytes"),
    "upload": ("uploaded", "count", "target"),
    "select": ("selected", "requested", "option", "display", "mode", "target"),
    "dialog": ("mode", "prompt_text", "count", "dialogs"),
    "phase": ("active", "phase", "reason", "phase_state"),
    "inject": ("staged", "staged_id", "note"),
    "note": ("noted", "text"),
    "fingerprint": ("score", "grade", "failed", "warned", "checks", "history_recorded", "engine_health"),
    "fingerprint_audit": ("score", "grade", "local", "online", "checked_at"),
    "prompt_guard_status": ("mode", "risk", "tainted", "hidden_count", "findings", "current_url"),
    "prompt_guard_scan": ("mode", "risk", "tainted", "hidden_count", "findings", "current_url", "url"),
    "fetch": ("status", "status_code", "url", "queries", "text", "json", "out", "engine",
              "headers", "bytes", "truncated", "max_chars", "title", "html_len", "elapsed_ms",
              "extracts", "cookies", "renderer", "external", "license", "render", "screenshot",
              "js_executed", "wait_until", "wait_ms", "obey_robots", "html_formatter", "warning"),
    "info": ("profile", "engine", "runtime_mode", "url", "title", "proxy", "fallback_active"),
    "hold": ("held_ms", "requested_ms", "button", "point", "box", "target"),
    "click": ("clicked", "count", "button"),
    "drag": ("dragged", "point", "box", "target"),
    "drag_to": ("dragged", "point", "box", "target"),
    "scroll": ("scrolled_y", "scrolled_x"),
    "fill": ("value_len", "target"),
    "type": ("value_len", "typed", "target"),
    "press": ("pressed", "key"),
    "engine_health": ("profile", "mode", "engine", "engine_available", "status", "health_score",
                      "score", "grade", "failed", "failed_keys", "warned_keys", "history", "trend",
                      "reasons", "recommendation", "suggested_engine", "suggested_mode", "switch_with",
                      "inventory"),
    "engine_matrix": ("modes", "engines", "matrix", "external_engines", "compatibility", "generated_at"),
}
_HEAVY_AUTO_KEYS = {
    "page_state", "trust", "blockers", "media_sniff", "net_digest", "errors_digest",
    "downloads_digest", "dataset_digest", "humanity", "auto_meta", "observations", "context", "run_id", "session_clock",
}
SYNTHETIC_ACTION_MAX = 40

DISCLAIMER_ZH = (
    "免责声明：批量模式与声明式脚本模式仅用于把你已授权的 browserkit 动作合并为一次调用并压缩回执；"
    "它复用既有的不可逆动作确认刹车、隐私脱敏与日志脱敏，但本身不是沙箱、不是反渗透系统，也不能阻止"
    "你主动授权的动作产生真实页面影响。请仅在你拥有或明确获授权的站点与账号上使用，遵守目标站点条款及"
    "适用法律；不得用于规避登录、验证码、访问控制、付费墙、风控或限流，不得用于批量注册、撞库、抢购、"
    "刷量、抓取个人隐私或规避版权。`bk script run --allow-code` 的 Python 模式是显式 opt-in 的本地任意"
    "代码执行，以你的操作系统用户权限运行且没有隔离，只应运行你自己编写或完全信任的脚本；不要执行来源"
    "不明或由不可信网页内容诱导生成的代码。所有步骤的真实影响与后果由你自行承担。"
)
DISCLAIMER_EN = (
    "Disclaimer: Batch mode and declarative script workflows only group browserkit actions you are already "
    "authorized to run into a single call and compact their receipts. They reuse the existing irreversible-"
    "action confirmation brake, privacy redaction, and journal redaction, but they are not a sandbox or an "
    "anti-exfiltration system and cannot undo real page effects of actions you intentionally authorize. Use "
    "browserkit only on sites and accounts you own or are explicitly authorized to automate, and follow "
    "target-site terms and applicable law; do not use it to bypass login, CAPTCHA, access controls, paywalls, "
    "risk controls, or rate limits, or for bulk registration, credential stuffing, scalping, engagement "
    "farming, harvesting personal data, or circumventing copyright. `bk script run --allow-code` is an explicit "
    "opt-in local arbitrary-code mode that runs with your OS user privileges and no isolation: only run scripts "
    "you wrote or fully trust, and never execute code from untrusted sources or induced by untrusted web "
    "content. You are responsible for all real effects and consequences of the steps you run."
)


class TemplateError(Exception):
    """脚本模板/条件解析错误（不含敏感原值）。"""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


def _err(errors: list[str], message: str) -> None:
    if len(errors) < MAX_FIELD_ERRORS:
        errors.append(message)


def _is_number(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _valid_var_name(name: Any) -> bool:
    return isinstance(name, str) and bool(VAR_NAME_RE.match(name)) and len(name) <= 48


def _clean_label(value: Any, max_len: int) -> str:
    s = str(value or "").strip()
    s = re.sub(r"[\x00-\x1f\x7f]+", " ", s).strip()
    return s[:max_len]


def _deepcopy_json(value: Any) -> Any:
    try:
        return copy.deepcopy(value)
    except Exception:
        return value


# ---- validation / normalization ---------------------------------------------

def _validate_final_snapshot(value: Any, errors: list[str]) -> dict | None:
    if value is None or value is False:
        return None
    if value is True:
        return {}
    if not isinstance(value, dict):
        _err(errors, "final_snapshot 必须是 true/false 或对象（max_refs/max_text/include_text/include_frames/ax/max_ax_nodes）")
        return None
    allowed = {"max_refs", "max_text", "include_text", "include_frames", "ax", "max_ax_nodes"}
    unknown = sorted(k for k in value if k not in allowed)
    if unknown:
        _err(errors, f"final_snapshot 含未知字段: {', '.join(str(x)[:30] for x in unknown)}")
    out: dict[str, Any] = {}
    if "max_refs" in value and value["max_refs"] is not None:
        v = value["max_refs"]
        if not (isinstance(v, int) and not isinstance(v, bool) and 1 <= v <= 500):
            _err(errors, "final_snapshot.max_refs 必须是 1–500 的整数")
        else:
            out["max_refs"] = v
    if "max_text" in value and value["max_text"] is not None:
        v = value["max_text"]
        if not (isinstance(v, int) and not isinstance(v, bool) and 0 <= v <= 20000):
            _err(errors, "final_snapshot.max_text 必须是 0–20000 的整数")
        else:
            out["max_text"] = v
    for key in ("include_text", "include_frames", "ax"):
        if key in value and value[key] is not None:
            if not isinstance(value[key], bool):
                _err(errors, f"final_snapshot.{key} 必须是布尔值")
            else:
                out[key] = value[key]
    if "max_ax_nodes" in value and value["max_ax_nodes"] is not None:
        v = value["max_ax_nodes"]
        if not (isinstance(v, int) and not isinstance(v, bool) and 1 <= v <= 500):
            _err(errors, "final_snapshot.max_ax_nodes 必须是 1–500 的整数")
        else:
            out["max_ax_nodes"] = v
    return out


def _validate_normal_step(step: dict, path: str, errors: list[str], mode: str,
                          depth: int, counters: dict) -> None:
    if depth > MAX_NESTING_DEPTH:
        _err(errors, f"{path}: 控制流嵌套超过 {MAX_NESTING_DEPTH} 层")
        return
    if "profile" in step:
        _err(errors, f"{path}: 不支持步骤级 profile；请在批量/脚本顶层 profile 或 CLI -p 指定")
    action = step.get("action")
    if not isinstance(action, str) or not action.strip():
        _err(errors, f"{path}: action 必须是非空字符串")
        return
    action = action.strip()
    if action in DISALLOWED_ACTIONS or action in ("confirm", "confirm_list"):
        _err(errors, f"{path}: 动作 '{action[:40]}' 不允许出现在批量/脚本内（确认需独立调用 bk confirm）")
        return
    if action not in _ALLOWED_SET:
        _err(errors, f"{path}: 未知或不支持的动作 '{action[:40]}'")
        return
    counters["actions"] += 1
    counters["action_count"] += 1
    counters["action_names"].append(action)
    if "id" in step and step["id"] is not None:
        if not isinstance(step["id"], str) or len(step["id"]) > MAX_ID_LEN:
            _err(errors, f"{path}: id 必须是 ≤{MAX_ID_LEN} 字符的字符串")
    if "on_error" in step and step["on_error"] is not None:
        if step["on_error"] not in ON_ERROR_MODES:
            _err(errors, f"{path}: on_error 只能是 stop 或 continue")
    for key in ("when", "as"):
        if key in step and step[key] is not None and mode != MODE_SCRIPT:
            _err(errors, f"{path}: '{key}' 仅在 script 模式（mode=script）可用")
    if "when" in step and step["when"] is not None and not isinstance(step["when"], str):
        _err(errors, f"{path}: when 必须是条件表达式字符串")
    if "as" in step and step["as"] is not None and not _valid_var_name(step["as"]):
        _err(errors, f"{path}: as 必须是合法变量名（字母/数字/下划线，首字符非数字）")
    for key in REQUIRED_PARAMS.get(action, ()):
        if key not in step or step[key] is None:
            _err(errors, f"{path}: 动作 '{action}' 缺少必填参数 '{key}'")
    for key in _STEP_REQUIRED_BASE.get(action, ()):
        if key not in step or step[key] is None:
            _err(errors, f"{path}: 动作 '{action}' 缺少必填参数 '{key}'")
    for group in (ANY_REQUIRED_PARAMS.get(action, ()),):
        if group and not any(k in step and step[k] is not None for k in group):
            _err(errors, f"{path}: 动作 '{action}' 需要以下参数之一: {' / '.join(group)}")


def _validate_node(node: Any, path: str, errors: list[str], mode: str, depth: int, counters: dict) -> None:
    counters["nodes"] += 1
    if counters["nodes"] > MAX_SPEC_NODES:
        if not counters.get("_too_many"):
            _err(errors, f"流程节点总数超过上限 {MAX_SPEC_NODES}")
            counters["_too_many"] = True
        return
    if depth > MAX_NESTING_DEPTH:
        _err(errors, f"{path}: 控制流嵌套超过 {MAX_NESTING_DEPTH} 层")
        return
    if not isinstance(node, dict):
        _err(errors, f"{path}: 每个步骤必须是 JSON 对象")
        return
    if "action" in node:
        bad_control = [k for k in ("if", "then", "else", "repeat", "foreach", "set") if k in node]
        if bad_control:
            _err(errors, f"{path}: 不能同时包含 action 与控制节点字段 {', '.join(bad_control)}")
            return
        _validate_normal_step(node, path, errors, mode, depth, counters)
        return
    control = next((k for k in ("if", "repeat", "foreach", "set") if k in node), None)
    if control is None:
        _err(errors, f"{path}: 缺少 action（或控制节点 if/repeat/foreach/set）")
        return
    if mode != MODE_SCRIPT:
        _err(errors, f"{path}: 控制节点 '{control}' 仅在 script 模式（mode=script）可用；batch 模式只接受固定步骤序列")
        return
    allowed = CONTROL_NODE_KEYS[control]
    unknown = sorted(k for k in node if k not in allowed)
    if unknown:
        _err(errors, f"{path}: 控制节点 '{control}' 含未知字段: {', '.join(str(x)[:30] for x in unknown)}")
    if control == "if":
        if not isinstance(node.get("if"), str) or not node["if"].strip():
            _err(errors, f"{path}: if 需要非空条件表达式字符串")
        if "then" not in node or not isinstance(node["then"], list):
            _err(errors, f"{path}: if 需要 then 步骤数组")
        else:
            for i, child in enumerate(node["then"]):
                _validate_node(child, f"{path}.then[{i}]", errors, mode, depth + 1, counters)
        if "else" in node and node["else"] is not None:
            if not isinstance(node["else"], list):
                _err(errors, f"{path}: if 的 else 必须是步骤数组")
            else:
                for i, child in enumerate(node["else"]):
                    _validate_node(child, f"{path}.else[{i}]", errors, mode, depth + 1, counters)
    elif control == "repeat":
        times = node.get("repeat")
        if not (isinstance(times, int) and not isinstance(times, bool) and 0 <= times <= MAX_REPEAT) \
                and not (isinstance(times, str) and times.strip()):
            _err(errors, f"{path}: repeat 必须是 0–{MAX_REPEAT} 的整数，或引用变量的模板字符串")
        if "steps" not in node or not isinstance(node["steps"], list):
            _err(errors, f"{path}: repeat 需要 steps 步骤数组")
        else:
            for i, child in enumerate(node["steps"]):
                _validate_node(child, f"{path}.steps[{i}]", errors, mode, depth + 1, counters)
        counters["dynamic"] = True
        counters["repeat"] += 1
    elif control == "foreach":
        if not isinstance(node.get("foreach"), str) or not node["foreach"].strip():
            _err(errors, f"{path}: foreach 需要数组或引用数组变量的模板字符串")
        if not _valid_var_name(node.get("var")):
            _err(errors, f"{path}: foreach 需要合法变量名 var")
        if "steps" not in node or not isinstance(node["steps"], list):
            _err(errors, f"{path}: foreach 需要 steps 步骤数组")
        else:
            for i, child in enumerate(node["steps"]):
                _validate_node(child, f"{path}.steps[{i}]", errors, mode, depth + 1, counters)
        counters["dynamic"] = True
        counters["foreach"] += 1
    elif control == "set":
        values = node.get("set")
        if not isinstance(values, dict) or not values:
            _err(errors, f"{path}: set 需要非空对象 {{变量名: 值}}")
        else:
            if len(values) > MAX_VARS:
                _err(errors, f"{path}: set 变量数超过 {MAX_VARS}")
            for k in values:
                if not _valid_var_name(k):
                    _err(errors, f"{path}: set 变量名不合法（字母/数字/下划线，首字符非数字）")
        counters["set"] += 1


def validate_spec(raw: Any, *, profile: str | None = None, mode: str | None = None,
                  compact: bool | None = None, on_error: str | None = None,
                  max_seconds: float | None = None, max_steps: int | None = None) -> dict:
    """校验并归一化 batch/script 规格。

    返回 ``{"ok": bool, "errors": [...], "spec": normalized|None, "plan": plan|None}``。
    错误信息不回显步骤参数值/变量值，仅指出位置与字段问题。
    """
    errors: list[str] = []
    spec = raw
    if isinstance(spec, list):
        spec = {"steps": spec}
    if not isinstance(spec, dict):
        _err(errors, "mode 必须是 batch 或 script" if (raw is None) else "规格必须是 JSON 对象（或 batch 模式的步骤数组）")
        return {"ok": False, "errors": errors, "spec": None, "plan": None}
    mode_arg = mode.strip().lower() if isinstance(mode, str) and mode.strip() else None
    spec_mode = spec.get("mode")
    if spec_mode is not None:
        if not isinstance(spec_mode, str) or spec_mode.strip().lower() not in MODES:
            _err(errors, "spec.mode 必须是 batch 或 script")
        else:
            spec_mode = spec_mode.strip().lower()
            if mode_arg is None:
                mode_arg = spec_mode
            elif mode_arg != spec_mode:
                _err(errors, f"mode 参数 ({mode_arg}) 与 spec.mode ({spec_mode}) 不一致")
    mode = mode_arg or MODE_BATCH
    if mode not in MODES:
        _err(errors, "mode 必须是 batch 或 script")
        return {"ok": False, "errors": errors, "spec": None, "plan": None}
    unknown_top = sorted(k for k in spec if k not in TOP_KEYS)
    if unknown_top:
        _err(errors, f"顶层含未知字段: {', '.join(str(x)[:30] for x in unknown_top)}")
    if "version" in spec and spec["version"] is not None:
        v = spec["version"]
        if v not in (1, "1", "1.0"):
            _err(errors, "version 目前仅支持 1")
    # profile（调用参数优先于 spec）
    prof = profile if profile is not None else spec.get("profile")
    if prof is None:
        prof = "default"
    if not isinstance(prof, str) or not prof.strip() or len(prof.strip()) > 64 or re.search(r"[\x00-\x1f\x7f]", prof):
        _err(errors, "profile 必须是非空字符串（≤64 字符且无控制字符）")
        prof = "default"
    else:
        prof = prof.strip()
    name = spec.get("name")
    if name is not None and not isinstance(name, str):
        _err(errors, "name 必须是字符串")
        name = None
    name = _clean_label(name, MAX_NAME_LEN) if name else None
    if "description" in spec and spec["description"] is not None and not isinstance(spec["description"], str):
        _err(errors, "description 必须是字符串")
    # options
    if compact is None:
        compact_in = spec.get("compact", True)
    else:
        compact_in = compact
    if not isinstance(compact_in, bool):
        _err(errors, "compact 必须是布尔值")
        compact_in = True
    if on_error is None:
        on_error_in = spec.get("on_error", DEFAULT_ON_ERROR)
    else:
        on_error_in = on_error
    if on_error_in is None:
        on_error_in = DEFAULT_ON_ERROR
    if on_error_in not in ON_ERROR_MODES:
        _err(errors, "on_error 只能是 stop 或 continue")
        on_error_in = DEFAULT_ON_ERROR
    if max_seconds is None:
        ms_in = spec.get("max_seconds", DEFAULT_MAX_SECONDS)
    else:
        ms_in = max_seconds
    if ms_in is None:
        ms_in = DEFAULT_MAX_SECONDS
    if not _is_number(ms_in) or float(ms_in) <= 0 or float(ms_in) > MAX_SECONDS_LIMIT:
        _err(errors, f"max_seconds 必须为 (0, {int(MAX_SECONDS_LIMIT)}] 秒的数字")
        ms_in = DEFAULT_MAX_SECONDS
    else:
        ms_in = float(ms_in)
    if max_steps is None:
        st_in = spec.get("max_steps", MAX_STEPS)
    else:
        st_in = max_steps
    if st_in is None:
        st_in = MAX_STEPS
    if not (isinstance(st_in, int) and not isinstance(st_in, bool) and 1 <= st_in <= MAX_STEPS):
        _err(errors, f"max_steps 必须是 1–{MAX_STEPS} 的整数")
        st_in = MAX_STEPS
    final_snapshot = _validate_final_snapshot(spec.get("final_snapshot"), errors)
    # vars
    vars_out: dict[str, Any] = {}
    if "vars" in spec and spec["vars"] is not None:
        if mode != MODE_SCRIPT:
            _err(errors, "vars 仅在 script 模式（mode=script）可用；batch 模式是固定步骤序列")
        elif not isinstance(spec["vars"], dict):
            _err(errors, "vars 必须是对象")
        else:
            if len(spec["vars"]) > MAX_VARS:
                _err(errors, f"vars 变量数超过 {MAX_VARS}")
            for k, v in spec["vars"].items():
                if not _valid_var_name(k):
                    _err(errors, "vars 变量名必须是字母/数字/下划线且首字符非数字")
                    continue
                vars_out[k] = _deepcopy_json(v)
    # steps
    steps_in = spec.get("steps")
    if not isinstance(steps_in, list):
        _err(errors, "steps 必须是数组")
        steps_in = []
    elif not steps_in and final_snapshot is None:
        _err(errors, "steps 必须是非空数组（仅 auto final_snapshot 时可为空）")
    counters = {"nodes": 0, "actions": 0, "action_count": 0, "action_names": [],
                "dynamic": False, "repeat": 0, "foreach": 0, "set": 0, "if": 0}
    for i, node in enumerate(steps_in):
        if isinstance(node, dict) and "if" in node:
            counters["if"] += 1
        _validate_node(node, f"steps[{i}]", errors, mode, 1, counters)
    if mode == MODE_BATCH and counters["actions"] > st_in:
        _err(errors, f"步骤数 {counters['actions']} 超过 max_steps={st_in}")
    if not errors and counters["actions"] == 0 and final_snapshot is None:
        _err(errors, "流程至少需要一个动作步骤")
    if errors:
        return {"ok": False, "errors": errors, "spec": None, "plan": None}
    norm = {
        "version": SCHEMA_VERSION,
        "mode": mode,
        "name": name,
        "profile": prof,
        "on_error": on_error_in,
        "compact": bool(compact_in),
        "max_seconds": float(ms_in),
        "max_steps": int(st_in),
        "vars": vars_out,
        "steps": _deepcopy_json(steps_in),
        "final_snapshot": final_snapshot,
    }
    plan = _plan_from_counters(norm, counters)
    return {"ok": True, "errors": [], "spec": norm, "plan": plan}


def _static_plan_steps(steps: list, out: list, depth: int = 0) -> None:
    """收集静态计划（不包含参数值，只含 action/id/control 标记）。"""
    if depth > MAX_NESTING_DEPTH:
        return
    for node in steps:
        if not isinstance(node, dict):
            continue
        if "action" in node:
            item = {"action": str(node.get("action") or "")[:SYNTHETIC_ACTION_MAX]}
            if node.get("id"):
                item["id"] = _clean_label(node.get("id"), MAX_ID_LEN)
            if node.get("when"):
                item["conditional"] = True
            out.append(item)
        elif "if" in node:
            _static_plan_steps(node.get("then") or [], out, depth + 1)
            _static_plan_steps(node.get("else") or [], out, depth + 1)
        elif "repeat" in node:
            _static_plan_steps(node.get("steps") or [], out, depth + 1)
        elif "foreach" in node:
            _static_plan_steps(node.get("steps") or [], out, depth + 1)


def _plan_from_counters(norm: dict, counters: dict) -> dict:
    steps: list[dict] = []
    _static_plan_steps(norm.get("steps") or [], steps)
    if norm.get("final_snapshot") is not None:
        steps.append({"action": "snapshot", "id": "final_snapshot", "final_snapshot": True})
    actions = [s.get("action") for s in steps]
    return {
        "ok": True,
        "valid": True,
        "dry_run": True,
        "mode": norm["mode"],
        "profile": norm["profile"],
        "name": norm.get("name"),
        "compact": bool(norm["compact"]),
        "on_error": norm["on_error"],
        "max_seconds": norm["max_seconds"],
        "max_steps": norm["max_steps"],
        "final_snapshot": norm.get("final_snapshot") is not None,
        "static_actions": len(steps),
        "actions": actions,
        "steps": steps,
        "controls": {
            "if": int(counters.get("if", 0)),
            "repeat": int(counters.get("repeat", 0)),
            "foreach": int(counters.get("foreach", 0)),
            "set": int(counters.get("set", 0)),
            "dynamic": bool(counters.get("dynamic")),
        },
        "note": "dry-run 只校验结构；未执行任何动作，也不包含步骤参数或变量值 / validation only, no actions executed, no params or vars echoed.",
    }


def http_timeout(spec: Any = None, max_seconds: Any = None) -> float:
    """给 HTTP 客户端/daemon 路由计算等待批处理的总超时（永远比 max_seconds 多留缓冲）。"""
    ms = max_seconds
    if ms is None and isinstance(spec, dict):
        ms = spec.get("max_seconds")
    if ms is None:
        ms = DEFAULT_MAX_SECONDS
    try:
        ms_f = float(ms)
        if ms_f <= 0 or ms_f > MAX_SECONDS_LIMIT:
            ms_f = DEFAULT_MAX_SECONDS
    except Exception:
        ms_f = DEFAULT_MAX_SECONDS
    return max(240.0, min(900.0, ms_f + 60.0))


def plan_spec(raw: Any, **kwargs) -> dict:
    """校验并返回不含参数值的计划摘要；校验失败返回 code=BATCH_INVALID 的错误。"""
    v = validate_spec(raw, **kwargs)
    if not v["ok"]:
        return {"ok": False, "code": "BATCH_INVALID", "errors": v["errors"],
                "hint": "修正步骤 JSON 后重试；batch 模式仅支持固定步骤序列，script 模式才支持 vars/控制节点。"}
    return v["plan"]


# ---- template / condition ----------------------------------------------------

def _lookup_path(scope: dict, path: str) -> Any:
    parts = path.split(".")
    name = parts[0]
    if name not in scope:
        raise TemplateError("BATCH_UNDEFINED_VAR", f"未定义变量: {name}")
    cur = scope[name]
    for part in parts[1:]:
        if isinstance(cur, dict):
            if part not in cur:
                raise TemplateError("BATCH_TEMPLATE_ERROR", f"变量路径不存在: {path}")
            cur = cur[part]
        elif isinstance(cur, (list, tuple)):
            if not part.isdigit() or int(part) >= len(cur):
                raise TemplateError("BATCH_TEMPLATE_ERROR", f"变量列表下标无效: {path}")
            cur = cur[int(part)]
        else:
            raise TemplateError("BATCH_TEMPLATE_ERROR", f"无法在标量上继续取路径: {path}")
    return cur


def _stringify(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return str(value)
    if isinstance(value, str):
        return value
    try:
        return json.dumps(value, ensure_ascii=False, default=str)
    except Exception:
        return str(value)


def resolve_templates(value: Any, scope: dict, *, _seen: int = 0) -> Any:
    """递归解析字符串中的 ${var} / ${var.path}；整个字符串只有一个占位符时保留原类型。"""
    if _seen > 32:
        raise TemplateError("BATCH_TEMPLATE_ERROR", "模板嵌套过深")
    if isinstance(value, str):
        if "${" not in value:
            return value
        s = value.replace("$${", _ESC_OPEN)
        full = _FULL_PLACEHOLDER_RE.match(s)
        if full:
            resolved = _lookup_path(scope, full.group(1))
            # 若变量值本身含 ${...} 字符串，不递归展开（避免把页面文本当模板执行）。
            return _deepcopy_json(resolved)

        def _repl(m):
            resolved = _lookup_path(scope, m.group(1))
            return _stringify(resolved)

        try:
            out = PLACEHOLDER_RE.sub(_repl, s)
        except TemplateError:
            raise
        except Exception as e:  # noqa: BLE001
            raise TemplateError("BATCH_TEMPLATE_ERROR", f"模板解析失败: {e}")
        return out.replace(_ESC_OPEN, "${")
    if isinstance(value, dict):
        return {k: resolve_templates(v, scope, _seen=_seen + 1) for k, v in value.items()}
    if isinstance(value, list):
        return [resolve_templates(v, scope, _seen=_seen + 1) for v in value]
    return _deepcopy_json(value)


def _operand(text: str, scope: dict) -> Any:
    s = str(text).strip()
    if not s:
        return ""
    if "${" in s and not s.startswith("$${"):
        try:
            return resolve_templates(s, scope)
        except TemplateError:
            raise
    if (len(s) >= 2 and s[0] == s[-1] and s[0] in ("'", '"')):
        try:
            return json.loads(s)
        except Exception:
            return s[1:-1]
    try:
        return json.loads(s)
    except Exception:
        return s


def eval_condition(expr: str, scope: dict) -> bool:
    """无 eval 的小条件求值器：truthy / not / == != > >= < <= / contains / in / startswith / endswith。"""
    if not isinstance(expr, str) or not expr.strip():
        raise TemplateError("BATCH_CONDITION_ERROR", "条件表达式不能为空")
    s = expr.strip()
    if re.match(r"^not\s+", s, re.I):
        return not eval_condition(re.sub(r"^not\s+", "", s, count=1, flags=re.I), scope)
    m = _COND_RE.match(s)
    if not m:
        val = _operand(s, scope)
        return bool(val)
    left = _operand(m.group("left"), scope)
    right = _operand(m.group("right"), scope)
    op = re.sub(r"\s+", " ", m.group("op").lower())
    try:
        if op == "==":
            return left == right
        if op == "!=":
            return left != right
        if op in (">", ">=", "<", "<="):
            if not ((_is_number(left) and _is_number(right)) or (isinstance(left, str) and isinstance(right, str))):
                raise TemplateError("BATCH_CONDITION_ERROR", f"比较运算需要两侧同为数字或字符串: {op}")
            if op == ">":
                return left > right
            if op == ">=":
                return left >= right
            if op == "<":
                return left < right
            return left <= right
        if op == "contains":
            try:
                if isinstance(left, str):
                    return str(right) in left
                return right in left
            except TypeError:
                return False
        if op in ("in", "not in"):
            try:
                contained = left in right
            except TypeError:
                contained = False
            return (not contained) if op == "not in" else contained
        if op == "startswith":
            return str(left).startswith(str(right))
        if op == "endswith":
            return str(left).endswith(str(right))
    except TemplateError:
        raise
    except TypeError as e:
        raise TemplateError("BATCH_CONDITION_ERROR", f"条件比较失败: {e}") from None
    raise TemplateError("BATCH_CONDITION_ERROR", f"不支持的条件运算符: {op}")


# ---- compact receipt ---------------------------------------------------------

def compact_receipt(receipt: dict, *, action: str, step: int | None = None,
                    step_id: str | None = None, duration_ms: float | None = None,
                    extra: dict | None = None) -> dict:
    """把单步回执裁剪为 compact 白名单字段（只读已脱敏的回执，不新增原值）。"""
    src = receipt if isinstance(receipt, dict) else {"ok": bool(receipt), "result": receipt}
    out: dict[str, Any] = {}
    if step is not None:
        out["step"] = step
    if step_id:
        out["id"] = step_id
    out["action"] = action
    # 通用字段 + 动作专属字段；保留原值（已脱敏），不修改嵌套结构。
    keys: list[str] = list(_GENERIC_KEYS)
    keys.extend(_ACTION_FIELDS.get(action, ()))
    if action not in _ACTION_FIELDS:
        # 未知/罕见动作兜底：保留所有非重型自动上下文字段
        keys.extend(k for k in src.keys() if k not in _HEAVY_AUTO_KEYS)
    seen: set[str] = set()
    for k in keys:
        if k in seen:
            continue
        seen.add(k)
        if k in src:
            out[k] = src[k]
    if "ok" not in out:
        out["ok"] = bool(src.get("ok")) if "ok" in src else True
    if duration_ms is not None:
        out["duration_ms"] = round(float(duration_ms), 1)
    if extra:
        out.update(extra)
    return out


# ---- execution ---------------------------------------------------------------

class _StopFlow(Exception):
    pass


class _Ctx:
    def __init__(self, norm: dict, clock, executor):
        self.norm = norm
        self.clock = clock
        self.executor = executor
        self.t0 = clock()
        self.deadline = self.t0 + float(norm["max_seconds"])
        self.scope: dict[str, Any] = _deepcopy_json(norm.get("vars") or {})
        self.seq = 0
        self.control_iters = 0
        self.executed = 0
        self.succeeded = 0
        self.failed = 0
        self.skipped = 0
        self.steps: list[dict] = []
        self.first_error: dict | None = None
        self.status = "running"  # running / completed / failed / confirmation_required / timeout
        self.code: str | None = None
        self.error: str | None = None
        self.hint: str | None = None
        self.next_action: dict | None = None
        self.confirmation: dict | None = None
        self.stopped_at: int | None = None
        self.final_snapshot: dict | None = None

    def expired(self) -> bool:
        return self.clock() >= self.deadline

    def stop(self, status: str, code: str, *, hint: str | None = None,
             error: str | None = None, next_action: dict | None = None,
             stopped_at: int | None = None) -> None:
        if self.status != "running":
            return
        self.status = status
        self.code = code
        if hint is not None:
            self.hint = hint
        if error is not None:
            self.error = error
        if next_action is not None:
            self.next_action = next_action
        self.stopped_at = (self.seq if stopped_at is None else stopped_at) or None

    def _record_failure_summary(self, entry: dict) -> None:
        if self.first_error is None:
            fe = {"step": entry.get("step"), "action": entry.get("action"),
                  "code": entry.get("code")}
            if entry.get("id"):
                fe["id"] = entry.get("id")
            self.first_error = fe

    def _new_step_no(self) -> int:
        self.seq += 1
        return self.seq

    def record_skip(self, step: dict) -> None:
        n = self._new_step_no()
        entry = {"step": n, "action": step.get("action"), "ok": True, "skipped": True, "reason": "when_false"}
        if step.get("id"):
            entry["id"] = _clean_label(step.get("id"), MAX_ID_LEN)
        self.steps.append(entry)
        self.skipped += 1

    def record_synthetic_success(self, action: str, **extra: Any) -> dict:
        n = self._new_step_no()
        entry: dict[str, Any] = {"step": n, "action": action, "ok": True}
        entry.update(extra)
        self.steps.append(entry)
        self.executed += 1
        self.succeeded += 1
        return entry

    def record_synthetic_failure(self, action: str, code: str, error: str,
                                 *, step_id: str | None = None, count_attempt: bool = True,
                                 hint: str | None = None, extra: dict | None = None) -> dict:
        n = self._new_step_no()
        entry: dict[str, Any] = {"step": n, "action": action, "ok": False, "code": code, "error": error}
        if step_id:
            entry["id"] = _clean_label(step_id, MAX_ID_LEN)
        if hint:
            entry["hint"] = hint
        if extra:
            entry.update(extra)
        self.steps.append(entry)
        if count_attempt:
            self.executed += 1
        self.failed += 1
        self._record_failure_summary(entry)
        return entry

    def record_receipt(self, action: str, receipt: dict, duration_ms: float,
                       *, step_id: str | None = None, full: bool = False,
                       extra_meta: dict | None = None) -> dict:
        n = self._new_step_no()
        self.executed += 1
        ok = bool(receipt.get("ok")) if isinstance(receipt, dict) and "ok" in receipt else bool(receipt)
        if full:
            entry = dict(receipt) if isinstance(receipt, dict) else {"ok": ok, "result": receipt}
            # 保留原回执字段，另附 step/id 便于聚合引用；不重复覆盖原字段。
            entry["step"] = n
            if step_id:
                entry["id"] = step_id
            entry.setdefault("action", action)
        else:
            entry = compact_receipt(receipt, action=action, step=n, step_id=step_id,
                                    duration_ms=duration_ms, extra=extra_meta)
            entry["ok"] = ok
        self.steps.append(entry)
        if ok:
            self.succeeded += 1
        else:
            self.failed += 1
            self._record_failure_summary(entry)
        return entry

    def as_confirmation(self, receipt: dict) -> bool:
        if not isinstance(receipt, dict) or receipt.get("ok") is not False:
            return False
        code = str(receipt.get("code") or "")
        return code == "CONFIRMATION_REQUIRED" or bool(receipt.get("confirmation_required"))


async def _exec_normal(step: dict, ctx: _Ctx, depth: int = 0) -> None:
    if ctx.status != "running":
        return
    if depth > MAX_NESTING_DEPTH:
        ctx.record_synthetic_failure("control", "BATCH_CONTROL_ERROR",
                                     f"控制流嵌套超过 {MAX_NESTING_DEPTH} 层")
        ctx.stop("failed", "BATCH_CONTROL_ERROR", hint="简化控制流嵌套后重试。")
        return
    if ctx.executed >= ctx.norm["max_steps"]:
        ctx.stop("failed", "BATCH_STEP_LIMIT",
                 error=f"已执行步骤数达到 max_steps={ctx.norm['max_steps']}，后续步骤未执行",
                 hint=f"拆分流程或调大 max_steps（上限 {MAX_STEPS}）后重试。")
        return
    if ctx.expired():
        ctx.stop("timeout", "BATCH_TIMEOUT",
                 error=f"流程超过 max_seconds={ctx.norm['max_seconds']}，后续步骤未执行",
                 hint="拆分流程或调大 max_seconds（上限 600 秒）后重试；本预算在步骤之间检查，不能中断单个进行中的动作。")
        return
    action = str(step.get("action") or "").strip()
    step_id = _clean_label(step.get("id"), MAX_ID_LEN) if step.get("id") else None
    mode = ctx.norm["mode"]
    # 条件 when（仅 script 模式）
    if mode == MODE_SCRIPT and step.get("when") is not None:
        try:
            cond = eval_condition(step["when"], ctx.scope)
        except TemplateError as e:
            entry = ctx.record_synthetic_failure(action, e.code, e.message, step_id=step_id)
            ctx.hint = "检查 when 表达式与变量定义。"
            ctx.code = e.code
            _apply_failure_policy(step, ctx, entry, None)
            return
        if not cond:
            ctx.record_skip(step)
            return
    # 模板替换（仅 script 模式）：只替换动作参数，不替换保留元数据
    params: dict[str, Any] = {k: v for k, v in step.items() if k not in NORMAL_META_KEYS}
    if mode == MODE_SCRIPT:
        try:
            params = resolve_templates(params, ctx.scope)
        except TemplateError as e:
            entry = ctx.record_synthetic_failure(action, e.code, e.message, step_id=step_id)
            ctx.hint = "检查 vars / as / set 定义的变量及 ${...} 模板路径。"
            ctx.code = e.code
            _apply_failure_policy(step, ctx, entry, None)
            return
    # 执行
    t0 = ctx.clock()
    receipt = None
    try:
        receipt = await ctx.executor(ctx.norm["profile"], action, params)
    except Exception as e:  # noqa: BLE001
        receipt = {"ok": False, "code": "BATCH_EXECUTOR_ERROR",
                   "error": f"{type(e).__name__}: {e}", "hint": "检查 daemon 日志或该动作参数。"}
    if not isinstance(receipt, dict):
        receipt = {"ok": bool(receipt), "result": receipt}
    dur_ms = max(0.0, (ctx.clock() - t0) * 1000.0)
    extra_meta = {"final_snapshot": True} if step.get("_final_snapshot") else None
    entry = ctx.record_receipt(action, receipt, dur_ms, step_id=step_id,
                               full=not ctx.norm["compact"], extra_meta=extra_meta)
    if step.get("_final_snapshot"):
        entry["final_snapshot"] = True
        ctx.final_snapshot = entry
    # 关键：不可逆动作确认刹车命中 → 无论 on_error 一律停止，等待独立确认
    if ctx.as_confirmation(receipt):
        code = "CONFIRMATION_REQUIRED"
        cid = receipt.get("confirm_id")
        na = receipt.get("next_action") or ({"action": "confirm",
                                             "params": {"confirm_id": cid, "yes": True}} if cid else None)
        ctx.confirmation = {"step": entry.get("step"), "action": action, "confirm_id": cid,
                            "expires_in": receipt.get("expires_in"), "risk": receipt.get("risk"),
                            "next_action": na, "hint": receipt.get("hint")}
        if step_id:
            ctx.confirmation["id"] = step_id
        ctx.next_action = na
        base_hint = receipt.get("hint") or "检测到不可逆动作，批量流程已在此步停止且未执行。"
        ctx.stop("confirmation_required", code, next_action=na,
                 hint=(f"{base_hint} 请独立运行 `bk confirm {cid or '<id>'} --yes` 换取一次性 "
                       "confirm_token，再把它放进该步骤的 confirm_token 重试。"))
        return
    # script as 捕获（原始回执，供后续模板引用）
    if mode == MODE_SCRIPT and step.get("as"):
        ctx.scope[step["as"]] = receipt
    if entry.get("ok"):
        return
    if ctx.status == "running":
        ctx.code = ctx.code or str(receipt.get("code") or "ACTION_FAILED")
        if not ctx.hint:
            ctx.hint = receipt.get("hint") or "某一步失败；查看 steps[].error/code，修正后重试。"
    _apply_failure_policy(step, ctx, entry, receipt)


def _apply_failure_policy(step: dict, ctx: _Ctx, entry: dict, receipt: dict | None) -> None:
    policy = step.get("on_error") or ctx.norm.get("on_error") or DEFAULT_ON_ERROR
    if policy == "continue":
        return
    ctx.stop("failed", str(entry.get("code") or (receipt or {}).get("code") or "ACTION_FAILED"),
             hint=ctx.hint or "流程在失败步骤停止；修正失败原因后重试。",
             stopped_at=entry.get("step"))


async def _exec_steps(steps: list, ctx: _Ctx, depth: int = 0) -> None:
    if depth > MAX_NESTING_DEPTH:
        entry = ctx.record_synthetic_failure("control", "BATCH_CONTROL_ERROR",
                                             f"控制流嵌套超过 {MAX_NESTING_DEPTH} 层")
        ctx.stop("failed", "BATCH_CONTROL_ERROR", hint="简化控制流嵌套后重试。")
        return
    for node in steps:
        if ctx.status != "running":
            return
        if not isinstance(node, dict):
            continue
        if "action" in node:
            await _exec_normal(node, ctx, depth)
            continue
        if ctx.norm["mode"] != MODE_SCRIPT:
            continue
        # ---- script 控制节点（无 action） ----
        if "set" in node:
            if ctx.executed >= ctx.norm["max_steps"]:
                ctx.stop("failed", "BATCH_STEP_LIMIT",
                         error=f"已执行步骤数达到 max_steps={ctx.norm['max_steps']}，后续步骤未执行",
                         hint=f"拆分流程或调大 max_steps（上限 {MAX_STEPS}）后重试。")
                return
            values = node.get("set") or {}
            try:
                resolved = {k: resolve_templates(v, ctx.scope) for k, v in values.items()}
            except TemplateError as e:
                ctx.record_synthetic_failure("set", e.code, e.message)
                ctx.stop("failed", e.code, hint="检查 set 的变量模板。", stopped_at=ctx.seq)
                return
            ctx.scope.update(resolved)
            # 只记录变量名，不回显变量值，避免敏感数据进入回执与日志
            ctx.record_synthetic_success("set", keys=sorted(resolved.keys()))
            continue
        if "if" in node:
            try:
                cond = eval_condition(node.get("if"), ctx.scope)
            except TemplateError as e:
                ctx.record_synthetic_failure("if", e.code, e.message)
                ctx.stop("failed", e.code, hint="检查 if 条件表达式与变量定义。", stopped_at=ctx.seq)
                return
            branch = node.get("then") if cond else node.get("else")
            if isinstance(branch, list):
                await _exec_steps(branch, ctx, depth + 1)
            continue
        if "repeat" in node:
            try:
                times = node.get("repeat")
                if isinstance(times, str):
                    times = resolve_templates(times, ctx.scope)
                if isinstance(times, str):
                    try:
                        times = json.loads(times)
                    except Exception:
                        times = int(times)
                if not (isinstance(times, int) and not isinstance(times, bool) and 0 <= times <= MAX_REPEAT):
                    raise TemplateError("BATCH_CONTROL_ERROR", f"repeat 次数必须是 0–{MAX_REPEAT} 的整数")
            except TemplateError as e:
                ctx.record_synthetic_failure("repeat", e.code, e.message)
                ctx.stop("failed", e.code, hint="检查 repeat 次数。", stopped_at=ctx.seq)
                return
            except Exception as e:  # noqa: BLE001
                ctx.record_synthetic_failure("repeat", "BATCH_CONTROL_ERROR", f"repeat 次数无效: {e}")
                ctx.stop("failed", "BATCH_CONTROL_ERROR", hint="检查 repeat 次数。", stopped_at=ctx.seq)
                return
            for _ in range(times):
                if ctx.status != "running":
                    break
                ctx.control_iters += 1
                if ctx.control_iters > MAX_CONTROL_ITERS:
                    prev_seq = ctx.seq
                    ctx.record_synthetic_failure("repeat", "BATCH_CONTROL_LIMIT",
                                                 f"控制流循环总次数超过上限 {MAX_CONTROL_ITERS}",
                                                 count_attempt=False)
                    ctx.stop("failed", "BATCH_CONTROL_LIMIT",
                             hint="减少嵌套 repeat/foreach 次数或拆分流程。", stopped_at=prev_seq)
                    break
                await _exec_steps(node.get("steps") or [], ctx, depth + 1)
            continue
        if "foreach" in node:
            try:
                raw_items = node.get("foreach")
                items = resolve_templates(raw_items, ctx.scope) if isinstance(raw_items, str) else raw_items
                if not isinstance(items, (list, tuple)):
                    raise TemplateError("BATCH_CONTROL_ERROR", "foreach 需要数组（来自 vars/as 或模板解析）")
                if len(items) > MAX_REPEAT:
                    raise TemplateError("BATCH_CONTROL_ERROR", f"foreach 元素数超过 {MAX_REPEAT}")
            except TemplateError as e:
                ctx.record_synthetic_failure("foreach", e.code, e.message)
                ctx.stop("failed", e.code, hint="检查 foreach 的 items 变量/模板。", stopped_at=ctx.seq)
                return
            var = node.get("var")
            if not _valid_var_name(var):
                ctx.record_synthetic_failure("foreach", "BATCH_CONTROL_ERROR", "foreach var 不合法")
                ctx.stop("failed", "BATCH_CONTROL_ERROR", hint="检查 foreach var。", stopped_at=ctx.seq)
                return
            for item in items:
                if ctx.status != "running":
                    break
                ctx.control_iters += 1
                if ctx.control_iters > MAX_CONTROL_ITERS:
                    prev_seq = ctx.seq
                    ctx.record_synthetic_failure("foreach", "BATCH_CONTROL_LIMIT",
                                                 f"控制流循环总次数超过上限 {MAX_CONTROL_ITERS}",
                                                 count_attempt=False)
                    ctx.stop("failed", "BATCH_CONTROL_LIMIT",
                             hint="减少嵌套 repeat/foreach 次数或拆分流程。", stopped_at=prev_seq)
                    break
                ctx.scope[var] = _deepcopy_json(item)
                await _exec_steps(node.get("steps") or [], ctx, depth + 1)
            continue


async def run(executor: Callable[[str, str, dict], Awaitable[dict]], norm: dict, *,
              clock: Callable[[], float] | None = None) -> dict:
    """执行已归一化（validate_spec 返回的 spec）的批量/脚本流程。"""
    clock = clock or time.monotonic
    ctx = _Ctx(norm, clock, executor)
    try:
        await _exec_steps(norm.get("steps") or [], ctx, 0)
        # 可选：成功后自动附带最终快照（作为最后一个自动步骤，计入聚合）
        if ctx.status == "running" and norm.get("final_snapshot") is not None:
            snap_step: dict[str, Any] = {"action": "snapshot", "id": "final_snapshot", "_final_snapshot": True}
            snap_step.update(norm["final_snapshot"])
            await _exec_normal(snap_step, ctx, 0)
    except _StopFlow:
        pass
    # 汇总状态
    if ctx.status == "running":
        if ctx.failed > 0:
            ctx.status = "failed"
            ctx.code = ctx.code or "BATCH_PARTIAL_FAILURE"
            if not ctx.hint:
                ctx.hint = "部分步骤失败（on_error=continue 已继续执行）；查看 steps[] 与 summary.first_error。"
        else:
            ctx.status = "completed"
            ctx.code = "OK"
    dur_ms = max(0.0, (clock() - ctx.t0) * 1000.0)
    ok = ctx.status == "completed" and ctx.failed == 0
    out: dict[str, Any] = {
        "ok": ok,
        "code": ctx.code or ("OK" if ok else "BATCH_FAILED"),
        "status": ctx.status,
        "mode": norm.get("mode", MODE_BATCH),
        "profile": norm["profile"],
        "dry_run": False,
        "compact": bool(norm["compact"]),
        "on_error": norm["on_error"],
        "max_seconds": norm["max_seconds"],
        "max_steps": norm["max_steps"],
        "total": len(ctx.steps),
        "executed": ctx.executed,
        "succeeded": ctx.succeeded,
        "failed": ctx.failed,
        "skipped": ctx.skipped,
        "stopped_at": ctx.stopped_at,
        "duration_ms": round(dur_ms, 1),
        "steps": ctx.steps,
        "summary": {
            "status": ctx.status,
            "executed": ctx.executed,
            "succeeded": ctx.succeeded,
            "failed": ctx.failed,
            "skipped": ctx.skipped,
            "first_error": ctx.first_error,
            "duration_ms": round(dur_ms, 1),
            "compact": bool(norm["compact"]),
        },
    }
    if norm.get("name"):
        out["name"] = norm["name"]
    if ctx.final_snapshot is not None:
        out["final_snapshot"] = ctx.final_snapshot
    if ctx.confirmation is not None:
        out["confirmation"] = ctx.confirmation
    if ctx.next_action is not None:
        out["next_action"] = ctx.next_action
    if ctx.hint:
        out["hint"] = ctx.hint
    if ctx.error and not ok:
        out["error"] = ctx.error
    return out


async def run_raw(executor: Callable[[str, str, dict], Awaitable[dict]], raw: Any, *,
                  profile: str | None = None, mode: str | None = None,
                  compact: bool | None = None, on_error: str | None = None,
                  max_seconds: float | None = None, max_steps: int | None = None,
                  clock: Callable[[], float] | None = None) -> dict:
    """校验 + 执行 raw spec；校验失败直接返回 BATCH_INVALID（不执行任何步骤）。"""
    v = validate_spec(raw, profile=profile, mode=mode, compact=compact, on_error=on_error,
                      max_seconds=max_seconds, max_steps=max_steps)
    if not v["ok"]:
        return {"ok": False, "code": "BATCH_INVALID", "errors": v["errors"],
                "hint": "修正步骤 JSON 后重试；batch 模式仅支持固定步骤序列，script 模式才支持 vars/控制节点。"}
    return await run(executor, v["spec"], clock=clock)
