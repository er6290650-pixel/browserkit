"""Agent Protocol v1 常量与通用工具。"""
from ..log_utils import ignore as _log_ignore

SCHEMA_VERSION = "agent-browser/v1"

ACTION_WHITELIST = {
    "navigate", "click", "fill", "fill_many", "type", "press", "scroll",
    "select", "hold", "drag", "drag_to", "upload", "back", "forward", "reload", "wait_for",
}

TARGET_REQUIRED = {"click", "fill", "type", "select", "upload", "hold", "drag", "drag_to"}

SUPPORTED_CAPTCHA_FAMILIES = {"recaptcha", "hcaptcha", "cloudflare_turnstile"}

STATUS_VERIFIED = "verified"
STATUS_NOT_VERIFIED = "not_verified"
STATUS_FAILED = "failed"
STATUS_BLOCKED = "blocked"
STATUS_STALE = "stale"

# v1.26：机器可读错误码目录（bk spec --json 与文档共用）
KNOWN_ERROR_CODES = [
    "NOT_OPEN", "OPEN_FAILED", "BROWSER_OPEN_FAILED", "SESSION_DEAD", "SESSION_PENDING",
    "STALE_HANDLE", "STALE_SNAPSHOT", "SNAPSHOT_REQUIRED",
    "URL_SCHEME_NOT_ALLOWED", "LOCAL_FILE_HOST_NOT_ALLOWED", "LOCAL_DIRECTORY_NOT_ALLOWED", "INVALID_URL",
    "INVALID_PROFILE", "PROFILE_NOT_FOUND", "INVALID_PROFILE_NAME",
    "PROXY_UNAVAILABLE", "PROXY_UNREACHABLE", "PROXY_ERROR", "DAEMON_VERSION_MISMATCH",
    "TARGET_REQUIRED", "INVALID_HANDLE", "INVALID_ACTION", "ACTION_NOT_IMPLEMENTED", "FIELDS_REQUIRED",
    "INVALID_FIELD", "TOO_MANY_FIELDS", "SELECT_VALUE_REQUIRED", "URL_REQUIRED",
    "ELEMENT_NOT_ACTIONABLE", "OCCLUDED", "OUT_OF_VIEWPORT", "HIT_TEST_FAILED", "NOT_VISIBLE",
    "TARGET_NOT_FOUND", "AMBIGUOUS_TARGET", "TIMEOUT", "NAVIGATION_IN_PROGRESS",
    "SELECT_OPTION_NOT_FOUND", "SELECT_NOT_CONFIRMED", "FILE_NOT_FOUND", "FILES_REQUIRED",
    "CAPTCHA", "TWO_FACTOR", "LOGIN_REQUIRED", "RISK_CONFIRM", "CHALLENGE",
    "EXPECTATION_FAILED", "VALUE_NOT_CONFIRMED", "NO_OBSERVED_CHANGE", "FILL_MANY_PARTIAL",
    "UPLOAD_NOT_CONFIRMED", "NO_SCROLL_CHANGE", "CONFIRMATION_REQUIRED", "EPHEMERAL_PROFILE_EXISTS",
    "ADAPTIVE_LOW_CONFIDENCE", "ACTION_FAILED",
]


def error_obj(code: str, message: str, details=None) -> dict:
    out = {"code": code, "message": str(message)}
    if details is not None:
        out["details"] = details
    return out


def response_status_error(code: str, message: str, details=None) -> dict:
    """错误码到动作状态的默认映射。"""
    stale_codes = {"STALE_SNAPSHOT", "STALE_HANDLE", "SNAPSHOT_REQUIRED"}
    blocked_codes = {"RISK_CONFIRM", "CAPTCHA", "LOGIN_REQUIRED", "TWO_FACTOR"}
    if code in stale_codes:
        status = STATUS_STALE
    elif code in blocked_codes:
        status = STATUS_BLOCKED
    else:
        status = STATUS_FAILED
    return {"status": status, "error": error_obj(code, message, details), "blocked": None}


def _next(action: str, params: dict | None = None, why: str = "") -> dict:
    out = {"action": action}
    if params:
        out["params"] = params
    if why:
        out["why"] = why
    return out


def _classify_message(message: str) -> str:
    low = str(message or "").lower()
    if any(k in low for k in ("timeout", "timed out", "timeout exceeded", "超时")):
        return "TIMEOUT"
    if any(k in low for k in ("intercepts pointer events", "intercepted", "occluded", "遮挡", "element is not visible", "not visible", "outside of the viewport")):
        return "OCCLUDED"
    if any(k in low for k in ("execution context was destroyed", "frame was detached", "most likely because of a navigation", "navigating", "navigation")):
        return "NAVIGATION_IN_PROGRESS"
    if any(k in low for k in ("target closed", "target page, context or browser has been closed", "browser has been closed", "page closed")):
        return "SESSION_DEAD"
    if any(k in low for k in ("strict mode violation", "resolved to", "multiple elements")):
        return "AMBIGUOUS_TARGET"
    if any(k in low for k in ("未知 action", "unsupported action", "invalid action")):
        return "INVALID_ACTION"
    if any(k in low for k in ("selector", "locator")) and any(k2 in low for k2 in ("not found", "等待", "resolved to 0")):
        return "TARGET_NOT_FOUND"
    return "ACTION_FAILED"


def guidance_for(code: str, message: str = "", details=None, context: str | None = None) -> dict:
    """把失败类型翻译成可执行的 next_action + hint（工具自描述，不要求模型额外读文档）。"""
    raw_code = str(code or "").strip()
    c = raw_code.upper()
    if not c or c in ("ACTION_EXCEPTION", "ACTION_FAILED", "FAILED", "ERROR"):
        c = _classify_message(message)
    details = details if isinstance(details, (dict, list)) else None
    ctx_profile = None
    if isinstance(details, dict):
        ctx_profile = details.get("profile") or details.get("session_profile")

    if c == "NOT_OPEN":
        return {
            "next_action": _next("open", {"profile": ctx_profile or "<profile>"}, "该 profile 未打开，先 open 再动作"),
            "hint": "会话未打开：先 open（MCP browser_open / CLI bk open <profile>），再 snapshot/observe 后操作。",
            "retryable": True,
        }
    if c in ("OPEN_FAILED", "BROWSER_OPEN_FAILED"):
        return {
            "next_action": _next("doctor", {}, "检查浏览器引擎/内核/Chrome/指纹模型/代理配置"),
            "hint": "打开浏览器失败：先运行 bk doctor（MCP doctor）确认引擎、内核、Chrome 与代理；修好后再 open，不要原样重试。",
            "retryable": False,
        }
    if c == "SESSION_DEAD":
        return {
            "next_action": _next("open", {"profile": ctx_profile or "<profile>"}, "浏览器会话已断开，需要重新打开"),
            "hint": "会话进程或窗口已关闭：重新 open 同一 profile（登录态保留），再重新 observe。",
            "retryable": True,
        }
    if c == "SESSION_PENDING":
        phase = ""
        if isinstance(details, dict):
            phase = str(details.get("phase") or (details.get("phase_state") or {}).get("phase") or "")
        return {
            "next_action": _next("wait_then_close", {
                "profile": ctx_profile or "<profile>",
                "wait_seconds": 2,
                "force_if_intentional": True,
            }, "会话仍在验证/提交/跳转阶段，等待后重试 close；确认无需保留则显式 force=true"),
            "hint": f"会话正处于 {phase or '进行中'} 阶段，已拒绝静默关闭；等待页面完成后再 close，确需立即关闭传 force=true（CLI --force / MCP force=true）。",
            "retryable": True,
        }
    if c in ("STALE_HANDLE", "STALE_SNAPSHOT", "SNAPSHOT_REQUIRED"):
        return {
            "next_action": _next("observe", {}, "页面或快照已变化，重新获取观察结果和 handle"),
            "hint": "ref/handle/snapshot_id 已过期：重新 snapshot（旧接口）或 /v1/observe，再使用新 handle 操作。",
            "retryable": False,
        }
    if c in ("URL_SCHEME_NOT_ALLOWED", "LOCAL_FILE_HOST_NOT_ALLOWED", "LOCAL_DIRECTORY_NOT_ALLOWED", "INVALID_URL"):
        return {
            "next_action": _next("observe", {}, "改用允许的 http/https/about:blank；本地 HTML 需显式 --allow-local-file 且不能是目录"),
            "hint": "导航 URL 被安全策略拒绝：默认只允许 http/https/about:blank；file:// 默认关闭（需 --allow-local-file，且目录列举始终禁止）；javascript:/data:/chrome: 等不支持。",
            "retryable": False,
        }
    if c in ("INVALID_PROFILE", "PROFILE_NOT_FOUND", "INVALID_PROFILE_NAME"):
        return {
            "next_action": _next("profile_list", {}, "查看已有 profile 名称；或按规则创建新 profile"),
            "hint": "profile 名只能含字母/数字/-/_（1~40 字符），不能为空、不能含斜杠、不能使用 Windows 保留设备名（CON/PRN/AUX/NUL/COM1-9/LPT1-9），不能静默回退 default。",
            "retryable": False,
        }
    if c == "EPHEMERAL_PROFILE_EXISTS":
        return {
            "next_action": _next("open", {"ephemeral": True}, "已有同名持久 profile；省略名称并用 --ephemeral 自动生成 eph_<随机> 临时 profile"),
            "hint": "open --ephemeral 不会覆盖已有持久 profile；请换一个未占用的 profile 名称，或直接省略名称自动生成 eph_<随机>。",
            "retryable": False,
        }
    if c in ("PROXY_UNAVAILABLE", "PROXY_UNREACHABLE", "PROXY_ERROR"):
        return {
            "next_action": _next("shell", {"command": "bk proxy test"}, "检查代理节点健康或改用 --proxy direct"),
            "hint": "代理不可用：profile.proxy=null 现在表示直连；要用代理池请显式设 proxy=auto 或 --proxy auto；先 bk proxy test 验活，坏节点不要启用。",
            "retryable": False,
        }
    if c == "DAEMON_VERSION_MISMATCH":
        return {
            "next_action": _next("shell", {"command": "bk stop && bk doctor"}, "重启 daemon 以加载当前版本代码"),
            "hint": "本机 daemon 版本或源码目录与当前客户端不一致；升级后需要重启 daemon（新版客户端通常会自动重启）。",
            "retryable": False,
        }
    if c in ("TARGET_REQUIRED", "INVALID_HANDLE", "INVALID_ACTION", "ACTION_NOT_IMPLEMENTED", "FIELDS_REQUIRED",
             "INVALID_FIELD", "TOO_MANY_FIELDS", "SELECT_VALUE_REQUIRED", "URL_REQUIRED"):
        return {
            "next_action": _next("observe", {}, "查看当前可用 handle 并选择受支持的动作/参数"),
            "hint": "参数或动作不合法：动作必须在支持列表内；元素动作需要当前观察结果里的 handle；select 需 values/label/text/index 之一；navigate 需 url。",
            "retryable": False,
        }
    if c in ("ELEMENT_NOT_ACTIONABLE", "OCCLUDED", "OUT_OF_VIEWPORT", "HIT_TEST_FAILED", "NOT_VISIBLE",
             "TARGET_NOT_FOUND", "AMBIGUOUS_TARGET"):
        return {
            "next_action": _next("scroll_and_observe", {"direction": "down"}, "目标被遮挡/不可见/选择器不唯一，先滚动并重新观察"),
            "hint": "目标不可点击或定位不唯一：把目标滚入视口、关闭遮挡浮层，或改用观察结果中的 handle/更精确选择器后重试。",
            "retryable": True,
        }
    if c == "TIMEOUT":
        return {
            "next_action": _next("wait_and_observe", {"seconds": 1.5}, "等待页面稳定后重新观察，再决定是否重试"),
            "hint": "等待超时：先确认页面是否仍在加载/跳转或目标是否改版；不要原样死循环重试，重新 observe 后再选目标。",
            "retryable": True,
        }
    if c == "NAVIGATION_IN_PROGRESS":
        return {
            "next_action": _next("observe", {}, "页面正在跳转，等新文档稳定后重新观察"),
            "hint": "动作触发页面跳转导致旧上下文销毁：这通常不是失败；等页面加载完重新 observe/snapshot，再继续。",
            "retryable": True,
        }
    if c in ("SELECT_OPTION_NOT_FOUND", "SELECT_NOT_CONFIRMED"):
        return {
            "next_action": _next("observe", {}, "重新观察下拉选项，按可见文字/value 重新选择"),
            "hint": "下拉选项未命中或未确认：查看 details.options（若有）中的可选项，改用 label/value 或先点击展开后再选。",
            "retryable": True,
        }
    if c in ("FILE_NOT_FOUND", "FILES_REQUIRED"):
        return {
            "next_action": _next("provide_file", {"path": "<absolute-existing-file>"}, "传入真实存在的本地文件路径"),
            "hint": "上传文件不存在或未提供：确认路径存在（绝对路径或相对 browserkit 根目录），再调用 upload。",
            "retryable": False,
        }
    if c in ("CAPTCHA", "TWO_FACTOR", "LOGIN_REQUIRED", "RISK_CONFIRM"):
        return {
            "next_action": _next("human_or_confirm", {"reason": c}, "需要人工/验证码处理或显式风险确认"),
            "hint": "当前被登录/验证码/高风险确认阻塞：不要重复点击；验证码可先 captcha scan/solve，风险操作需要 confirm_risk=true。",
            "retryable": False,
        }
    if c == "CHALLENGE":
        return {
            "next_action": _next("wait_clear", {"timeout": 25}, "等待访问验证自动通过；超时则换干净 profile"),
            "hint": "页面停在访问验证页：先 wait_clear；仍不通过不要同一 profile 反复刷新，换新 profile 重开。",
            "retryable": True,
        }
    if c in ("EXPECTATION_FAILED", "VALUE_NOT_CONFIRMED", "NO_OBSERVED_CHANGE", "FILL_MANY_PARTIAL",
             "UPLOAD_NOT_CONFIRMED", "NO_SCROLL_CHANGE"):
        return {
            "next_action": _next("observe", {}, "动作已执行但页面未达到预期，先查看最新观察结果"),
            "hint": "动作后校验未通过：不要盲目重发同一动作；先看 observation/text/error.details，确认页面状态后再决定下一步。",
            "retryable": False,
        }
    return {
        "next_action": _next("observe", {}, "重新观察页面状态，确认是否已生效或需要换目标"),
        "hint": "动作失败：先 observe/snapshot 查看当前页面与错误 details，再调整动作或目标；不要原样循环重试。",
        "retryable": True,
    }


def exception_guidance(exc: BaseException, context: str | None = None) -> dict:
    """把未捕获异常转成结构化失败响应（daemon 兜底用）。"""
    msg = f"{type(exc).__name__}: {exc}"
    inferred = str(getattr(exc, "code", "") or _classify_message(msg)).upper()
    g = guidance_for(inferred, msg, None, context=context)
    out = {
        "ok": False,
        "code": inferred,
        "error": msg,
        "next_action": g["next_action"],
        "hint": g["hint"],
        "retryable": g["retryable"],
    }
    if context:
        out["context"] = context
    return enrich_failure(out, context=context)


def enrich_failure(res: dict, context: str | None = None) -> dict:
    """给旧接口/v1 的失败结果补齐 next_action / hint / retryable（保留已有字段）。"""
    if not isinstance(res, dict):
        return res
    failed = (res.get("ok") is False) or (res.get("status") in (STATUS_FAILED, STATUS_STALE, STATUS_BLOCKED))
    if not failed:
        return res
    err = res.get("error")
    code = res.get("code")
    message = ""
    details = None
    if isinstance(err, dict):
        code = code or err.get("code")
        message = str(err.get("message") or "")
        details = err.get("details")
    elif err:
        message = str(err)
    if not code:
        code = _classify_message(message)
    g = guidance_for(code, message, details, context=context)
    res.setdefault("code", str(code))
    res.setdefault("next_action", g["next_action"])
    res.setdefault("hint", g["hint"])
    res.setdefault("retryable", g["retryable"])
    try:
        from .. import diagnostics as _diag
        fc, env_rel = _diag.classify_failure(str(res.get("code") or code or ""), message or str(res.get("error") or ""))
        res.setdefault("failure_class", fc)
        res.setdefault("env_related", env_rel)
    except Exception:
        _log_ignore(__name__, "line 277")
    return attach_next_command(res)

# ---------- v1.26：可执行 next_action.command ----------
import re as _re


def _qarg(v) -> str:
    s = "" if v is None else str(v)
    if not s:
        return '""'
    if _re.search(r'[\s"&|<>^]', s):
        return '"' + s.replace('"', r'\"') + '"'
    return s


def command_for_next_action(action: str, params: dict | None = None, profile: str | None = None) -> str | None:
    """把结构化 next_action 转成一条可直接复制的 CLI 命令（无法安全推导时返回 None）。"""
    a = str(action or "").strip()
    p = params if isinstance(params, dict) else {}
    if a == "shell":
        cmd = p.get("command")
        return str(cmd) if cmd else None
    prof = str(p.get("profile") or profile or "default")
    if not prof or prof == "None":
        prof = "default"
    if a == "open":
        eph = bool(p.get("ephemeral"))
        explicit = p.get("profile") or p.get("name")
        if eph:
            parts = ["bk", "open"]
            if explicit:
                parts.append(_qarg(explicit))
            if p.get("url"):
                parts += ["--url", _qarg(p["url"])]
            if p.get("allow_local_file"):
                parts.append("--allow-local-file")
            parts.append("--ephemeral")
            return " ".join(parts)
        parts = ["bk", "open", _qarg(prof)]
        if p.get("url"):
            parts += ["--url", _qarg(p["url"])]
        if p.get("allow_local_file"):
            parts.append("--allow-local-file")
        return " ".join(parts)
    if a in ("observe", "snapshot"):
        return f"bk snap -p {_qarg(prof)}"
    if a == "close":
        cmd = f"bk close -p {_qarg(prof)}"
        if p.get("force") or p.get("force_if_intentional"):
            cmd += " --force"
        return cmd
    if a == "wait_then_close":
        return f"bk close -p {_qarg(prof)}"
    if a == "ack":
        return f"bk ack -p {_qarg(prof)}"
    if a == "logs":
        sub = str(p.get("logs_cmd") or "tail")
        if sub not in ("tail", "path", "note", "stats", "clear"):
            sub = "tail"
        cmd = f"bk logs {sub} -p {_qarg(prof)}"
        if sub == "clear" and p.get("all"):
            cmd += " --all"
        return cmd
    if a == "profile_list":
        return "bk profile list"
    if a == "profile_create":
        name = p.get("name") or p.get("profile_name")
        return f"bk profile create {_qarg(name)}" if name and name != "<profile>" else "bk profile create my-profile"
    if a == "inject":
        sub = str(p.get("inject_action") or p.get("inject_cmd") or "stage")
        if sub not in ("stage", "list", "drop", "clear"):
            sub = "stage"
        return f"bk inject -p {_qarg(prof)} {_qarg(sub)}"
    if a == "adapt":
        sub = str(p.get("adapt_action") or "list")
        cmd = f"bk adapt -p {_qarg(prof)} {_qarg(sub)}"
        if p.get("selector") and sub != "list":
            cmd += f" {_qarg(p['selector'])}"
        return cmd
    if a == "fetch":
        if p.get("url"):
            cmd = f"bk fetch {_qarg(p['url'])}"
            if p.get("engine"):
                cmd += f" --engine {_qarg(p['engine'])}"
            return cmd
        return "bk fetch https://example.com"
    if a == "confirm":
        cid = p.get("confirm_id") or p.get("id") or "<confirm_id>"
        return f"bk confirm {_qarg(cid)} --yes"
    if a == "health":
        return "bk status"
    if a == "doctor":
        return "bk doctor"
    if a == "trust":
        return "bk trust show"
    if a == "wait_clear":
        cmd = f"bk wait-clear -p {_qarg(prof)}"
        if p.get("timeout") is not None:
            cmd += f" --timeout {int(p['timeout'])}"
        return cmd
    if a == "wait_and_observe":
        return f"bk snap -p {_qarg(prof)}"
    if a == "scroll_and_observe":
        return f"bk scroll -p {_qarg(prof)} --direction down; bk snap -p {_qarg(prof)}"
    if a in ("watch", "text"):
        return f"bk text -p {_qarg(prof)}"
    if a in ("provide_file", "human_or_confirm"):
        return None
    # 未知 action：不臆造命令，保留结构化 action/params 给调用方
    return None


def attach_next_command(res: dict, profile: str | None = None) -> dict:
    """为响应里的 next_action 补 command（已有则保留；不修改原始 params/why）。"""
    if not isinstance(res, dict):
        return res
    na = res.get("next_action")
    if isinstance(na, dict) and na.get("action"):
        if not na.get("command"):
            cmd = command_for_next_action(str(na.get("action")), na.get("params") if isinstance(na.get("params"), dict) else {},
                                          res.get("profile") or res.get("session_profile") or profile)
            if cmd:
                na["command"] = cmd
    return res
