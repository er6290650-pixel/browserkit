"""Geodesic Pipeline：最短路径的并行流水线执行内核。

定位 / What this module is
--------------------------
- **一条规格，多隔离 worker 并发**：把同一组声明式步骤（完全复用 ``batch`` 的 script 规格）
  应用到多个 job，每个 worker 使用独立临时 profile 与会话，跨 job 复用会话，避免重复启动浏览器。
- **最短控制面路径**：整批任务只经一次 CLI/MCP/daemon 请求完成，worker 内部直接串行执行步骤；
  输出里明确记录 ``roundtrips=1``、执行步数、观测步数与并发度指标，方便比较“绕了多少路”。
- **稳定状态转移**：每个 job 独立超时；失败默认只影响当前 job（``on_error=continue``）；
  ``on_error=stop`` 时停止派发新 job，但已派发的 job 会自然收尾；所有 worker 在结束时强制回收。

边界 / Boundaries
-----------------
- 纯标准库调度层：不直接导入浏览器/Playwright，也不绕过任何安全护栏；真正的步骤执行由 daemon
  注入的 ``run_job`` 调用既有 ``batch.run`` → ``handle_action`` 管线完成，因此隐私脱敏、
  不可逆动作确认刹车、journal、遥测、prompt_guard 与插件 hooks 全部继续生效。
- 步骤中禁止 ``open`` / ``close``（worker 生命周期由本模块管理）；禁止 ``confirm`` 等批内自批准动作
  （沿用 batch 白名单）。
- worker 是全新临时 profile（``eph_*`` 风格），不共享用户已有 profile 的登录态；只应在
  自有或明确授权的站点/账号上使用，并遵守目标站点条款与适用法律。
"""
from __future__ import annotations

import asyncio
import copy
import json
import math
import re
import time
from collections import deque
from typing import Any, Awaitable, Callable

from . import batch
from .url_guard import validate_navigation_url

SCHEMA_VERSION = 1
MODE_PIPELINE = "pipeline"
MODE_ROUTE = "route"
MAX_WORKERS = 8
MAX_JOBS = 200
MAX_SECONDS_LIMIT = 3600.0
MAX_JOB_TIMEOUT = 600.0
DEFAULT_WORKERS = 2
DEFAULT_MAX_SECONDS = 600.0
DEFAULT_JOB_TIMEOUT = 120.0
DEFAULT_ON_ERROR = "continue"
ON_ERROR_MODES = ("continue", "stop")
MAX_ID_LEN = 64
MAX_NAME_LEN = 80
MAX_ERRORS = 20
MAX_JOBS_PER_WORKER_DEFAULT = 25
# P0 内存/响应体保护：单 job 结果超过阈值则落盘 data/results 并返回 result_id；总结果响应也有硬上限
JOB_RESULT_BYTES_LIMIT = 64 * 1024
TOTAL_RESULTS_BYTES_LIMIT = 512 * 1024

TOP_KEYS = {
    "version", "name", "description", "workers", "jobs", "steps", "on_error", "compact",
    "max_seconds", "job_timeout_seconds", "max_steps", "engine", "headless",
    # 归一化输出中携带、允许再次校验（幂等）的字段
    "mode", "workers_requested",
}
JOB_KEYS = {"id", "url", "vars", "index"}
RESERVED_VARS = ("u", "url", "id", "index")
ALLOWED_ENGINES = ("chromium", "camoufox")
VAR_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
OBSERVATION_ACTIONS = {"snapshot", "text", "extract", "ax", "adapt", "netlog", "cookies",
                       "downloads", "fingerprint", "fingerprint_audit", "engine_health",
                       "engine_matrix", "engine_history", "result_get", "result_list"}

DISCLAIMER_ZH = (
    "免责声明：Geodesic Pipeline 仅用于把你已授权的浏览器动作按最短路径并发编排，并复用既有的"
    "隐私脱敏、不可逆动作确认刹车、提示词防护与日志机制；它不是沙箱，也不是反渗透系统。"
    "请仅在你拥有或明确获授权的站点与账号上使用，遵守目标站点条款与适用法律；不得用于规避登录、"
    "验证码、访问控制、付费墙、风控或限流，不得用于批量注册、撞库、抢购、刷量、抓取个人隐私或"
    "规避版权。所有 job 的真实影响与后果由你自行承担。"
)
DISCLAIMER_EN = (
    "Disclaimer: Geodesic Pipeline only orchestrates browser actions you are already authorized to run "
    "along a shorter control path, reusing existing privacy redaction, irreversible-action confirmation, "
    "prompt-injection guard and journal mechanisms; it is not a sandbox or anti-exfiltration system. "
    "Use it only on sites and accounts you own or are explicitly authorized to automate, and follow "
    "target-site terms and applicable law; do not use it to bypass login, CAPTCHA, access controls, "
    "paywalls, risk controls, or rate limits, or for bulk registration, credential stuffing, scalping, "
    "engagement farming, harvesting personal data, or circumventing copyright. You are responsible for "
    "all real effects and consequences of every job."
)


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(float(value))


def _err(errors: list[str], message: str) -> None:
    if len(errors) < MAX_ERRORS:
        errors.append(str(message)[:300])


def _clean_label(value: Any, limit: int) -> str | None:
    if not isinstance(value, str):
        return None
    out = "".join(ch for ch in value.strip() if ch >= " " and ch != "\x7f")
    return out[:limit] or None


def _valid_var_name(name: Any) -> bool:
    return isinstance(name, str) and bool(VAR_NAME_RE.match(name)) and len(name) <= 64


def job_vars(job: dict) -> dict:
    """返回某个 job 的模板变量作用域（保留变量不可被用户覆盖）。"""
    out = copy.deepcopy(job.get("vars") or {})
    url = job.get("url") or ""
    out["u"] = url
    out["url"] = url
    out["id"] = job.get("id") or ""
    out["index"] = int(job.get("index") or 0)
    return out


def batch_spec_for_job(norm: dict, job: dict, profile: str) -> dict:
    """把 pipeline 规格中的步骤模板实例化为该 worker profile 可执行的 batch/script 规格。"""
    return {
        "version": 1,
        "mode": batch.MODE_SCRIPT,
        "name": norm.get("name") or "pipeline",
        "profile": profile,
        "on_error": "stop",
        "compact": bool(norm.get("compact", True)),
        "max_seconds": float(norm.get("job_timeout_seconds") or DEFAULT_JOB_TIMEOUT),
        "max_steps": int(norm.get("max_steps") or batch.MAX_STEPS),
        "vars": job_vars(job),
        "steps": copy.deepcopy(norm.get("steps") or []),
    }


ROUTE_TOP_KEYS = {
    "version", "mode", "name", "description", "intent", "workers", "workers_requested",
    "jobs", "steps", "verify", "route_id", "path_prefix", "no_learn", "source",
    "on_error", "compact", "max_seconds", "job_timeout_seconds", "max_steps",
    "engine", "headless", "strategy", "seed",
}


def _validate_route_spec(raw: dict, *, workers: int | None = None) -> dict:
    """校验 pipeline 的 route 模式：同一 intent 下并行探索（带 steps）或并行复用已有路线（省略 steps）。"""
    from . import route as route_mod

    errors: list[str] = []
    spec = raw
    unknown = sorted(str(k)[:30] for k in spec if k not in ROUTE_TOP_KEYS)
    if unknown:
        _err(errors, f"route 模式顶层含未知字段: {', '.join(unknown)}")
    if "version" in spec and spec["version"] is not None and spec["version"] not in (1, "1", "1.0"):
        _err(errors, "version 目前仅支持 1")
    name = None
    if "name" in spec and spec["name"] is not None:
        name = _clean_label(spec["name"], MAX_NAME_LEN)
        if not name:
            _err(errors, "name 必须是非空字符串（≤80 字符）")
    if "description" in spec and spec["description"] is not None and not isinstance(spec["description"], str):
        _err(errors, "description 必须是字符串")

    workers_in = workers if workers is not None else spec.get("workers", DEFAULT_WORKERS)
    if workers_in is None:
        workers_in = DEFAULT_WORKERS
    if not (isinstance(workers_in, int) and not isinstance(workers_in, bool) and 1 <= workers_in <= MAX_WORKERS):
        _err(errors, f"workers 必须是 1–{MAX_WORKERS} 的整数")
        workers_in = DEFAULT_WORKERS
    if "workers_requested" in spec and spec["workers_requested"] is not None:
        if not (isinstance(spec["workers_requested"], int) and not isinstance(spec["workers_requested"], bool)
                and 1 <= spec["workers_requested"] <= MAX_WORKERS):
            _err(errors, f"workers_requested 必须是 1–{MAX_WORKERS} 的整数")

    on_error = spec.get("on_error") if spec.get("on_error") is not None else DEFAULT_ON_ERROR
    if on_error not in ON_ERROR_MODES:
        _err(errors, "on_error 只能是 continue 或 stop")
        on_error = DEFAULT_ON_ERROR
    compact = spec.get("compact", True)
    if not isinstance(compact, bool):
        _err(errors, "compact 必须是布尔值")
        compact = True
    max_seconds = spec.get("max_seconds", DEFAULT_MAX_SECONDS)
    if max_seconds is None:
        max_seconds = DEFAULT_MAX_SECONDS
    if not _is_number(max_seconds) or float(max_seconds) <= 0 or float(max_seconds) > MAX_SECONDS_LIMIT:
        _err(errors, f"max_seconds 必须为 (0, {int(MAX_SECONDS_LIMIT)}] 秒的数字")
        max_seconds = DEFAULT_MAX_SECONDS
    else:
        max_seconds = float(max_seconds)
    job_timeout = spec.get("job_timeout_seconds", route_mod.DEFAULT_MAX_SECONDS)
    if job_timeout is None:
        job_timeout = route_mod.DEFAULT_MAX_SECONDS
    if (not _is_number(job_timeout) or float(job_timeout) <= 0
            or float(job_timeout) > route_mod.MAX_SECONDS_LIMIT):
        _err(errors, f"job_timeout_seconds 必须为 (0, {int(route_mod.MAX_SECONDS_LIMIT)}] 秒的数字")
        job_timeout = route_mod.DEFAULT_MAX_SECONDS
    else:
        job_timeout = float(job_timeout)
    max_steps = spec.get("max_steps", route_mod.DEFAULT_MAX_STEPS)
    if max_steps is None:
        max_steps = route_mod.DEFAULT_MAX_STEPS
    if not (isinstance(max_steps, int) and not isinstance(max_steps, bool)
            and 1 <= max_steps <= batch.MAX_STEPS):
        _err(errors, f"max_steps 必须是 1–{batch.MAX_STEPS} 的整数")
        max_steps = route_mod.DEFAULT_MAX_STEPS

    engine = spec.get("engine")
    if engine is not None:
        if not isinstance(engine, str) or engine.strip().lower() not in ALLOWED_ENGINES:
            _err(errors, f"engine 只能是 {' / '.join(ALLOWED_ENGINES)} 或省略")
            engine = None
        else:
            engine = engine.strip().lower()
    headless = spec.get("headless", True)
    if headless is None:
        headless = True
    if not isinstance(headless, bool):
        _err(errors, "headless 必须是布尔值")
        headless = True

    try:
        intent = route_mod.normalize_intent(spec.get("intent"))
    except route_mod.RouteError as e:
        _err(errors, f"intent: {e.message}")
        intent = ""
    route_id = None
    if spec.get("route_id") is not None:
        try:
            route_id = route_mod.normalize_id(spec.get("route_id"))
        except route_mod.RouteError as e:
            _err(errors, f"route_id: {e.message}")
    path_prefix = None
    if spec.get("path_prefix") is not None:
        try:
            path_prefix = route_mod.normalize_match({"path_prefix": spec.get("path_prefix")}).get("path_prefix")
        except route_mod.RouteError as e:
            _err(errors, f"path_prefix: {e.message}")
    no_learn = spec.get("no_learn", False)
    if not isinstance(no_learn, bool):
        _err(errors, "no_learn 必须是布尔值")
        no_learn = False
    source = _clean_label(spec.get("source"), 20) or "learned"
    try:
        strategy = route_mod.normalize_strategy(spec.get("strategy"))
    except route_mod.RouteError as e:
        _err(errors, f"strategy: {e.message}")
        strategy = route_mod.DEFAULT_ROUTE_STRATEGY
    seed = spec.get("seed")
    if seed is not None and not (isinstance(seed, int) and not isinstance(seed, bool)):
        _err(errors, "seed 必须是整数（可复现 thompson/epsilon_greedy）")
        seed = None

    steps_present = "steps" in spec and spec.get("steps") is not None
    verify_explicit = spec.get("verify") is not None
    steps_in: list = []
    verify_out: dict = {}
    actions: list[str] = []
    static_actions = 0
    explore = bool(steps_present)
    if steps_present:
        steps_in = spec.get("steps")
        if not isinstance(steps_in, list) or not steps_in:
            _err(errors, "steps 必须是非空数组（探索模式）；省略 steps 表示复用已有路线")
            steps_in = []
        else:
            try:
                sv = route_mod.validate_steps(steps_in, max_seconds=job_timeout, max_steps=max_steps)
            except Exception as e:  # noqa: BLE001
                _err(errors, f"steps: {str(e)[:200]}")
                sv = {"ok": False, "errors": ["步骤校验异常"]}
            if not sv.get("ok"):
                for e in sv.get("errors") or []:
                    _err(errors, f"steps: {e}")
            else:
                plan0 = sv.get("plan") or {}
                actions = [str(a) for a in (plan0.get("actions") or []) if isinstance(a, str)]
                static_actions = int(plan0.get("static_actions") or len(actions))
        try:
            verify_out = route_mod.normalize_verify(spec.get("verify") if spec.get("verify") is not None else {})
        except route_mod.RouteError as e:
            _err(errors, f"verify: {e.message}")
    else:
        if spec.get("verify") is not None:
            _err(errors, "verify 仅配合 steps 探索使用；复用模式使用每条路线自带的 verify")
        if spec.get("path_prefix") is not None:
            _err(errors, "path_prefix 仅配合 steps 探索使用；复用模式按 URL 匹配路线")
        if no_learn:
            _err(errors, "no_learn 仅配合 steps 探索使用")

    jobs_in = spec.get("jobs")
    jobs_out: list[dict] = []
    if not isinstance(jobs_in, list) or not jobs_in:
        _err(errors, "jobs 必须是非空数组")
        jobs_in = []
    elif len(jobs_in) > MAX_JOBS:
        _err(errors, f"jobs 数量 {len(jobs_in)} 超过上限 {MAX_JOBS}")
        jobs_in = jobs_in[:MAX_JOBS]
    seen_ids: set[str] = set()
    for i, raw_job in enumerate(jobs_in):
        if isinstance(raw_job, str):
            raw_job = {"url": raw_job}
        if not isinstance(raw_job, dict):
            _err(errors, f"jobs[{i}] 必须是对象或 URL 字符串")
            continue
        unknown_job = sorted(str(k)[:30] for k in raw_job if k not in JOB_KEYS)
        if unknown_job:
            _err(errors, f"jobs[{i}] 含未知字段: {', '.join(unknown_job)}")
        jid = raw_job.get("id")
        if jid is None:
            jid = f"job-{i + 1}"
        elif not isinstance(jid, str) or not _clean_label(jid, MAX_ID_LEN):
            _err(errors, f"jobs[{i}].id 必须是非空字符串（≤{MAX_ID_LEN} 字符）")
            jid = f"job-{i + 1}"
        else:
            jid = _clean_label(jid, MAX_ID_LEN)
        if jid in seen_ids:
            _err(errors, f"jobs[{i}].id 重复: {jid[:MAX_ID_LEN]}")
        seen_ids.add(jid)
        url = raw_job.get("url")
        if url is None or not isinstance(url, str) or not url.strip():
            _err(errors, f"jobs[{i}].url 必填（route 模式每个 job 需要一个 http/https URL）")
            url = None
        else:
            try:
                url = validate_navigation_url(url.strip(), allow_local_file=False)
            except Exception as e:  # noqa: BLE001
                _err(errors, f"jobs[{i}].url 不合法: {str(e)[:160]}")
                url = None
        jvars_in = raw_job.get("vars")
        jvars: dict = {}
        if jvars_in is not None:
            if not isinstance(jvars_in, dict):
                _err(errors, f"jobs[{i}].vars 必须是对象")
            else:
                if len(jvars_in) > batch.MAX_VARS:
                    _err(errors, f"jobs[{i}].vars 变量数超过 {batch.MAX_VARS}")
                for k, v in jvars_in.items():
                    if not _valid_var_name(k):
                        _err(errors, f"jobs[{i}].vars 变量名不合法（仅字母/数字/下划线，首字符非数字）")
                        continue
                    if k in RESERVED_VARS:
                        _err(errors, f"jobs[{i}].vars 不能覆盖保留变量 {k}（{', '.join(RESERVED_VARS)}）")
                        continue
                    try:
                        json.dumps(v, ensure_ascii=False, allow_nan=False)
                    except (TypeError, ValueError):
                        _err(errors, f"jobs[{i}].vars.{k} 必须是 JSON 可序列化值")
                        continue
                    jvars[k] = copy.deepcopy(v)
        job_out: dict[str, Any] = {"index": i, "id": jid, "vars": jvars}
        if url is not None:
            job_out["url"] = url
        jobs_out.append(job_out)

    if route_id and len(jobs_out) != 1:
        _err(errors, "route_id 仅适用于单 job；多 job 请省略 route_id，按各自 host 自动生成/匹配路线")

    if errors:
        return {"ok": False, "errors": errors[:MAX_ERRORS], "spec": None, "plan": None}

    job_count = len(jobs_out)
    effective_workers = min(workers_in, max(1, job_count))
    norm: dict[str, Any] = {
        "version": SCHEMA_VERSION,
        "mode": MODE_ROUTE,
        "name": name,
        "intent": intent,
        "workers": effective_workers,
        "workers_requested": workers_in,
        "jobs": jobs_out,
        "on_error": on_error,
        "compact": bool(compact),
        "max_seconds": float(max_seconds),
        "job_timeout_seconds": float(job_timeout),
        "max_steps": int(max_steps),
        "no_learn": bool(no_learn),
        "source": source,
        "engine": engine,
        "headless": bool(headless),
        "strategy": strategy,
    }
    if seed is not None:
        norm["seed"] = seed
    if route_id:
        norm["route_id"] = route_id
    if path_prefix is not None:
        norm["path_prefix"] = path_prefix
    if explore:
        norm["steps"] = copy.deepcopy(steps_in)
        norm["verify"] = copy.deepcopy(verify_out)
    plan = {
        "ok": True,
        "valid": True,
        "dry_run": True,
        "mode": MODE_ROUTE,
        "name": name,
        "intent": intent,
        "explore": explore,
        "workers": effective_workers,
        "workers_requested": workers_in,
        "jobs": job_count,
        "max_seconds": float(max_seconds),
        "job_timeout_seconds": float(job_timeout),
        "max_steps": int(max_steps),
        "on_error": on_error,
        "compact": bool(compact),
        "engine": engine,
        "headless": bool(headless),
        "static_actions": static_actions,
        "actions": actions,
        "batching": {
            "worker_profiles": "ephemeral",
            "jobs_per_worker_ceiling": int(math.ceil(job_count / effective_workers)) if effective_workers else 0,
        },
        "route": {
            "route_id": route_id or ("auto" if explore else "selected_by_ucb"),
            "strategy": strategy,
            "explore": explore,
            "verify_auto": bool(explore and not verify_explicit),
        },
        "strategy": strategy,
        "experimental": True,
        "stability": route_mod.ROUTE_LEARNING_STABILITY,
        "experimental_note": route_mod.ROUTE_LEARNING_NOTE,
        "note": ("route 模式 dry-run 只校验结构；未读取/写入路线库、未打开浏览器，也不包含 job URL、"
                 "变量值或步骤参数值 / validation only."),
    }
    return {"ok": True, "errors": [], "spec": norm, "plan": plan}


def validate_spec(raw: Any, *, workers: int | None = None) -> dict:
    """校验并归一化 pipeline 规格；mode=route 时走路线并行校验分支。"""
    if isinstance(raw, dict) and str(raw.get("mode") or "").strip().lower() == MODE_ROUTE:
        return _validate_route_spec(raw, workers=workers)
    return _validate_pipeline_spec(raw, workers=workers)


def _validate_pipeline_spec(raw: Any, *, workers: int | None = None) -> dict:
    """校验并归一化 pipeline 规格。

    返回 ``{"ok": bool, "errors": [...], "spec": normalized|None, "plan": plan|None}``。
    错误与计划均不回显 job URL、变量值或步骤参数值。
    """
    errors: list[str] = []
    if not isinstance(raw, dict):
        return {"ok": False, "errors": ["pipeline 规格必须是 JSON 对象"], "spec": None, "plan": None}
    spec = raw
    unknown_top = sorted(str(k)[:30] for k in spec if k not in TOP_KEYS)
    if unknown_top:
        _err(errors, f"顶层含未知字段: {', '.join(unknown_top)}")
    if "version" in spec and spec["version"] is not None:
        if spec["version"] not in (1, "1", "1.0"):
            _err(errors, "version 目前仅支持 1")
    if "mode" in spec and spec["mode"] is not None and str(spec["mode"]).strip().lower() != MODE_PIPELINE:
        _err(errors, f"mode 只能是 {MODE_PIPELINE}（或省略）")
    if "workers_requested" in spec and spec["workers_requested"] is not None:
        if not (isinstance(spec["workers_requested"], int) and not isinstance(spec["workers_requested"], bool)
                and 1 <= spec["workers_requested"] <= MAX_WORKERS):
            _err(errors, f"workers_requested 必须是 1–{MAX_WORKERS} 的整数")
    name = None
    if "name" in spec and spec["name"] is not None:
        name = _clean_label(spec["name"], MAX_NAME_LEN)
        if not name:
            _err(errors, "name 必须是非空字符串（≤80 字符）")
    if "description" in spec and spec["description"] is not None and not isinstance(spec["description"], str):
        _err(errors, "description 必须是字符串")

    # workers（调用参数覆盖 spec.workers）
    workers_in = workers if workers is not None else spec.get("workers", DEFAULT_WORKERS)
    if workers_in is None:
        workers_in = DEFAULT_WORKERS
    if not (isinstance(workers_in, int) and not isinstance(workers_in, bool) and 1 <= workers_in <= MAX_WORKERS):
        _err(errors, f"workers 必须是 1–{MAX_WORKERS} 的整数")
        workers_in = DEFAULT_WORKERS

    if "on_error" in spec and spec["on_error"] is not None:
        on_error = spec["on_error"]
    else:
        on_error = DEFAULT_ON_ERROR
    if on_error not in ON_ERROR_MODES:
        _err(errors, "on_error 只能是 continue 或 stop")
        on_error = DEFAULT_ON_ERROR

    compact = spec.get("compact", True)
    if not isinstance(compact, bool):
        _err(errors, "compact 必须是布尔值")
        compact = True

    max_seconds = spec.get("max_seconds", DEFAULT_MAX_SECONDS)
    if max_seconds is None:
        max_seconds = DEFAULT_MAX_SECONDS
    if not _is_number(max_seconds) or float(max_seconds) <= 0 or float(max_seconds) > MAX_SECONDS_LIMIT:
        _err(errors, f"max_seconds 必须为 (0, {int(MAX_SECONDS_LIMIT)}] 秒的数字")
        max_seconds = DEFAULT_MAX_SECONDS
    else:
        max_seconds = float(max_seconds)

    job_timeout = spec.get("job_timeout_seconds", DEFAULT_JOB_TIMEOUT)
    if job_timeout is None:
        job_timeout = DEFAULT_JOB_TIMEOUT
    if not _is_number(job_timeout) or float(job_timeout) <= 0 or float(job_timeout) > MAX_JOB_TIMEOUT:
        _err(errors, f"job_timeout_seconds 必须为 (0, {int(MAX_JOB_TIMEOUT)}] 秒的数字")
        job_timeout = DEFAULT_JOB_TIMEOUT
    else:
        job_timeout = float(job_timeout)

    max_steps = spec.get("max_steps", batch.MAX_STEPS)
    if max_steps is None:
        max_steps = batch.MAX_STEPS
    if not (isinstance(max_steps, int) and not isinstance(max_steps, bool)
            and 1 <= max_steps <= batch.MAX_STEPS):
        _err(errors, f"max_steps 必须是 1–{batch.MAX_STEPS} 的整数")
        max_steps = batch.MAX_STEPS

    engine = spec.get("engine")
    if engine is not None:
        if not isinstance(engine, str) or engine.strip().lower() not in ALLOWED_ENGINES:
            _err(errors, f"engine 只能是 {' / '.join(ALLOWED_ENGINES)} 或省略")
            engine = None
        else:
            engine = engine.strip().lower()

    headless = spec.get("headless", True)
    if headless is None:
        headless = True
    if not isinstance(headless, bool):
        _err(errors, "headless 必须是布尔值")
        headless = True

    # jobs
    jobs_in = spec.get("jobs")
    jobs_out: list[dict] = []
    if not isinstance(jobs_in, list) or not jobs_in:
        _err(errors, "jobs 必须是非空数组")
        jobs_in = []
    elif len(jobs_in) > MAX_JOBS:
        _err(errors, f"jobs 数量 {len(jobs_in)} 超过上限 {MAX_JOBS}")
        jobs_in = jobs_in[:MAX_JOBS]
    seen_ids: set[str] = set()
    for i, raw_job in enumerate(jobs_in):
        if isinstance(raw_job, str):
            raw_job = {"url": raw_job}
        if not isinstance(raw_job, dict):
            _err(errors, f"jobs[{i}] 必须是对象或 URL 字符串")
            continue
        unknown = sorted(str(k)[:30] for k in raw_job if k not in JOB_KEYS)
        if unknown:
            _err(errors, f"jobs[{i}] 含未知字段: {', '.join(unknown)}")
        jid = raw_job.get("id")
        if jid is None:
            jid = f"job-{i + 1}"
        elif not isinstance(jid, str) or not _clean_label(jid, MAX_ID_LEN):
            _err(errors, f"jobs[{i}].id 必须是非空字符串（≤{MAX_ID_LEN} 字符）")
            jid = f"job-{i + 1}"
        else:
            jid = _clean_label(jid, MAX_ID_LEN)
        if jid in seen_ids:
            _err(errors, f"jobs[{i}].id 重复: {jid[:MAX_ID_LEN]}")
        seen_ids.add(jid)

        url = raw_job.get("url")
        if url is not None:
            if not isinstance(url, str) or not url.strip():
                _err(errors, f"jobs[{i}].url 必须是非空字符串")
                url = None
            else:
                try:
                    url = validate_navigation_url(url.strip(), allow_local_file=False)
                except Exception as e:  # noqa: BLE001
                    _err(errors, f"jobs[{i}].url 不合法: {str(e)[:160]}")
                    url = None

        jvars_in = raw_job.get("vars")
        jvars: dict = {}
        if jvars_in is not None:
            if not isinstance(jvars_in, dict):
                _err(errors, f"jobs[{i}].vars 必须是对象")
            else:
                if len(jvars_in) > batch.MAX_VARS:
                    _err(errors, f"jobs[{i}].vars 变量数超过 {batch.MAX_VARS}")
                for k, v in jvars_in.items():
                    if not _valid_var_name(k):
                        _err(errors, f"jobs[{i}].vars 变量名不合法（仅字母/数字/下划线，首字符非数字）")
                        continue
                    if k in RESERVED_VARS:
                        _err(errors, f"jobs[{i}].vars 不能覆盖保留变量 {k}（{', '.join(RESERVED_VARS)}）")
                        continue
                    try:
                        json.dumps(v, ensure_ascii=False, allow_nan=False)
                    except (TypeError, ValueError):
                        _err(errors, f"jobs[{i}].vars.{k} 必须是 JSON 可序列化值")
                        continue
                    jvars[k] = copy.deepcopy(v)

        job_out: dict[str, Any] = {"index": i, "id": jid, "vars": jvars}
        if url is not None:
            job_out["url"] = url
        jobs_out.append(job_out)

    # steps：用 batch.validate_spec 做同一套白名单/结构校验
    steps_in = spec.get("steps")
    actions: list[str] = []
    static_actions = 0
    if not isinstance(steps_in, list) or not steps_in:
        _err(errors, "steps 必须是非空数组")
        steps_in = []
    else:
        sample_vars = job_vars(jobs_out[0]) if jobs_out else {}
        template = {
            "version": 1,
            "mode": batch.MODE_SCRIPT,
            "name": name or "pipeline-validate",
            "profile": "pipeline-validate",
            "on_error": "stop",
            "compact": bool(compact),
            "max_seconds": job_timeout,
            "max_steps": max_steps,
            "vars": sample_vars,
            "steps": steps_in,
        }
        bv = batch.validate_spec(template, profile="pipeline-validate", mode=batch.MODE_SCRIPT,
                                 compact=bool(compact), on_error="stop", max_seconds=job_timeout,
                                 max_steps=max_steps)
        if not bv.get("ok"):
            for e in bv.get("errors") or []:
                _err(errors, f"steps: {e}")
        else:
            plan0 = bv.get("plan") or {}
            actions = [str(a) for a in (plan0.get("actions") or []) if isinstance(a, str)]
            static_actions = int(plan0.get("static_actions") or len(actions))
            bad_lifecycle = sorted({a for a in actions if a in ("open", "close")})
            if bad_lifecycle:
                _err(errors, f"steps 不能包含 {', '.join(bad_lifecycle)}（worker 生命周期由 pipeline 管理）")

    if errors:
        return {"ok": False, "errors": errors[:MAX_ERRORS], "spec": None, "plan": None}

    job_count = len(jobs_out)
    effective_workers = min(workers_in, max(1, job_count))
    norm = {
        "version": SCHEMA_VERSION,
        "mode": MODE_PIPELINE,
        "name": name,
        "workers": effective_workers,
        "workers_requested": workers_in,
        "jobs": jobs_out,
        "steps": copy.deepcopy(steps_in),
        "on_error": on_error,
        "compact": bool(compact),
        "max_seconds": float(max_seconds),
        "job_timeout_seconds": float(job_timeout),
        "max_steps": int(max_steps),
        "engine": engine,
        "headless": bool(headless),
    }
    plan = {
        "ok": True,
        "valid": True,
        "dry_run": True,
        "mode": MODE_PIPELINE,
        "name": name,
        "workers": effective_workers,
        "workers_requested": workers_in,
        "jobs": job_count,
        "max_seconds": float(max_seconds),
        "job_timeout_seconds": float(job_timeout),
        "max_steps": int(max_steps),
        "on_error": on_error,
        "compact": bool(compact),
        "engine": engine,
        "headless": bool(headless),
        "static_actions": static_actions,
        "actions": actions,
        "batching": {
            "worker_profiles": "ephemeral",
            "jobs_per_worker_ceiling": int(math.ceil(job_count / effective_workers)) if effective_workers else 0,
        },
        "note": ("dry-run 只校验结构；未打开浏览器，也不包含 job URL、变量值或步骤参数值 / "
                 "validation only, no browser opened, no job URLs/vars/params echoed."),
    }
    return {"ok": True, "errors": [], "spec": norm, "plan": plan}


def http_timeout(spec: Any = None, max_seconds: Any = None) -> float:
    """给 HTTP 客户端/daemon 路由计算等待整条流水线的超时（始终留有缓冲）。"""
    ms = max_seconds
    if ms is None and isinstance(spec, dict):
        ms = spec.get("max_seconds")
    if ms is None:
        ms = DEFAULT_MAX_SECONDS
    try:
        ms_f = float(ms)
        if ms_f <= 0 or ms_f > MAX_SECONDS_LIMIT:
            ms_f = DEFAULT_MAX_SECONDS
    except (TypeError, ValueError, OverflowError):
        ms_f = DEFAULT_MAX_SECONDS
    return max(300.0, min(MAX_SECONDS_LIMIT + 120.0, ms_f + 90.0))


def _job_entry(job: dict, worker: int, res: Any, duration_ms: float) -> dict:
    if not isinstance(res, dict):
        res = {"ok": bool(res)}
    ok = bool(res.get("ok"))
    entry: dict[str, Any] = {
        "index": job["index"],
        "id": job["id"],
        "ok": ok,
        "ran": True,
        "code": res.get("code") or ("OK" if ok else "JOB_FAILED"),
        "status": res.get("status") or ("completed" if ok else "failed"),
        "worker": worker,
        "duration_ms": round(float(duration_ms), 1),
    }
    if job.get("url") is not None:
        entry["url"] = job["url"]
    for k in ("executed", "succeeded", "failed", "skipped"):
        if res.get(k) is not None:
            entry[k] = res[k]
    steps = res.get("steps")
    if isinstance(steps, list):
        entry["steps"] = steps
    for k in ("error", "hint", "next_action", "confirmation", "stopped_at",
              "diagnostics", "failure_class",
              # route 模式附加：路线选择/校验/统计回写（不改变普通 pipeline 的字段集合）
              "route", "selection", "verification", "cost", "reward", "learned", "stats_updated"):
        if res.get(k) is not None:
            entry[k] = res[k]
    return entry


def _not_run_entry(job: dict, code: str, reason: str) -> dict:
    entry = {
        "index": job["index"],
        "id": job["id"],
        "ok": False,
        "ran": False,
        "code": code,
        "status": "skipped",
        "reason": reason,
        "duration_ms": 0.0,
        "steps": [],
    }
    if job.get("url") is not None:
        entry["url"] = job["url"]
    return entry


def _json_bytes(obj: Any) -> int:
    try:
        return len(json.dumps(obj, ensure_ascii=False, separators=(",", ":"), default=str).encode("utf-8"))
    except (TypeError, ValueError, RecursionError):
        return 0


def _cap_strings(obj: Any, limit: int) -> Any:
    """递归截断超长字符串字段，避免轻量摘要仍夹带大正文。"""
    if isinstance(obj, str):
        return obj if len(obj) <= limit else obj[:limit] + f"...[truncated {len(obj) - limit} chars]"
    if isinstance(obj, list):
        return [_cap_strings(x, limit) for x in obj]
    if isinstance(obj, dict):
        return {k: _cap_strings(v, limit) for k, v in obj.items()}
    return obj


def _save_full_result(action: str, obj: Any, meta: dict | None = None) -> dict:
    """把完整结果写入 data/results；失败不抛出（只失去恢复句柄，不影响主流程）。"""
    try:
        from . import result_store
        raw = json.dumps(obj, ensure_ascii=False, default=str)
        r = result_store.save_text(None, action=action, text=raw, meta=meta or {})
        return r if isinstance(r, dict) and r.get("ok") else {}
    except Exception:  # noqa: BLE001
        return {}


def compact_results(out: dict) -> dict:
    """限制 pipeline 响应体量：大 job 落盘并返回 result_id，总结果超预算时仅保留轻量摘要。

    小结果（默认 <64KB/ job 且总响应 <512KB）原样返回，不产生额外文件。
    """
    if not isinstance(out, dict):
        return out
    results = out.get("results")
    if not isinstance(results, list) or not results:
        return out
    job_limit = max(512, int(JOB_RESULT_BYTES_LIMIT))
    total_limit = max(1024, int(TOTAL_RESULTS_BYTES_LIMIT))
    out_bytes = _json_bytes(out)
    oversized_job = any(isinstance(e, dict) and _json_bytes(e) > job_limit for e in results)
    if out_bytes <= total_limit and not oversized_job:
        return out
    full_saved = _save_full_result("pipeline", out, {"kind": "pipeline_full", "jobs": out.get("jobs")})
    compacted: list[Any] = []
    kept_bytes = 0
    compacted_jobs = 0
    for entry in results:
        if not isinstance(entry, dict):
            compacted.append(entry)
            continue
        if entry.get("results_omitted"):
            compacted.append(entry)
            kept_bytes += _json_bytes(entry)
            continue
        entry_bytes = _json_bytes(entry)
        current = entry
        if entry_bytes > job_limit:
            saved = _save_full_result("pipeline_job", entry, {
                "kind": "pipeline_job", "job_id": entry.get("id"), "index": entry.get("index"),
            })
            light = {k: v for k, v in entry.items()
                     if k not in ("steps", "text", "content", "html", "body", "markdown", "diagnostics")}
            light = _cap_strings(light, 2048)
            steps = entry.get("steps") if isinstance(entry.get("steps"), list) else []
            if steps:
                light["steps_count"] = len(steps)
                light["steps_omitted"] = True
            if isinstance(entry.get("text"), str):
                light["text_preview"] = entry["text"][:1000]
                light["text_chars"] = len(entry["text"])
            light["result_truncated"] = True
            if saved.get("id"):
                light["result_id"] = saved["id"]
                light["result_chars"] = saved.get("chars")
            current = light
            compacted_jobs += 1
            entry_bytes = _json_bytes(light)
        if kept_bytes + entry_bytes > total_limit and compacted:
            saved = {}
            if not current.get("result_id"):
                saved = _save_full_result("pipeline_job", entry, {
                    "kind": "pipeline_job", "job_id": entry.get("id"), "index": entry.get("index"),
                })
            stub = {
                "index": entry.get("index"), "id": entry.get("id"), "ok": entry.get("ok"),
                "ran": entry.get("ran"), "status": entry.get("status"), "code": entry.get("code"),
                "worker": entry.get("worker"), "duration_ms": entry.get("duration_ms"),
                "results_omitted": True,
            }
            if entry.get("url") is not None:
                stub["url"] = entry["url"]
            rid = saved.get("id") or current.get("result_id")
            if rid:
                stub["result_id"] = rid
            current = stub
            compacted_jobs += 1
            entry_bytes = _json_bytes(stub)
        compacted.append(current)
        kept_bytes += entry_bytes
    out["results"] = compacted
    if full_saved.get("id"):
        out["result_id"] = full_saved["id"]
        out["result_chars"] = full_saved.get("chars")
    if compacted_jobs:
        out["results_compacted"] = True
        out["compacted_jobs"] = compacted_jobs
        out["results_limit_bytes"] = total_limit
        out["hint"] = ((out.get("hint") + "；" if out.get("hint") else "")
                       + "部分 job 结果过大已落盘：用 result_id 通过 bk result get / browser_result_get 分页读取完整内容。")
    return out


async def run(norm: dict, *, open_worker: Callable[[int], Awaitable[dict]],
              run_job: Callable[[int, str, dict], Awaitable[dict]],
              close_worker: Callable[[int, str], Awaitable[Any]],
              clock: Callable[[], float] | None = None) -> dict:
    """在隔离 worker 上并发执行归一化后的 pipeline 规格。

    依赖注入（由 daemon 提供真实实现，单测提供假实现）：
    - ``open_worker(worker_index) -> {"ok": bool, "profile": str, ...}``
    - ``run_job(worker_index, profile, job) -> batch 结果对象``
    - ``close_worker(worker_index, profile) -> Any``（必须可重复调用/失败不阻断回收）
    """
    clock = clock or time.monotonic
    t0 = clock()
    jobs: list[dict] = list(norm["jobs"])
    n = len(jobs)
    n_workers = min(int(norm["workers"]), max(1, n))
    max_seconds = float(norm["max_seconds"])
    job_timeout = float(norm["job_timeout_seconds"])
    on_error = norm["on_error"]
    deadline = t0 + max_seconds
    queue: deque[int] = deque(range(n))
    results: list[dict | None] = [None] * n
    reports: dict[int, dict] = {}
    stop_requested = False
    timed_out = False

    async def _worker(idx: int) -> None:
        nonlocal stop_requested
        report: dict[str, Any] = {"worker": idx, "ok": False, "jobs": 0}
        reports[idx] = report
        try:
            opened = await open_worker(idx)
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001
            opened = {"ok": False, "code": "WORKER_OPEN_FAILED", "error": f"{type(e).__name__}: {e}"}
        if not isinstance(opened, dict):
            opened = {"ok": bool(opened)}
        if not opened.get("ok"):
            report["code"] = opened.get("code") or "WORKER_OPEN_FAILED"
            if opened.get("error"):
                report["error"] = str(opened.get("error"))[:300]
            return
        profile = str(opened.get("profile") or "")
        report["ok"] = True
        report["closed"] = False
        try:
            while True:
                if stop_requested or clock() >= deadline:
                    break
                if not queue:
                    break
                job_i = queue.popleft()
                job = jobs[job_i]
                jt0 = clock()
                remaining = max(0.001, deadline - jt0)
                timeout = min(job_timeout, remaining)
                try:
                    res = await asyncio.wait_for(run_job(idx, profile, job), timeout=timeout)
                except asyncio.TimeoutError:
                    res = {"ok": False, "code": "JOB_TIMEOUT", "status": "failed",
                           "error": f"job 超出预算 {timeout:.1f}s"}
                except asyncio.CancelledError:
                    raise
                except Exception as e:  # noqa: BLE001
                    res = {"ok": False, "code": "JOB_FAILED", "status": "failed",
                           "error": f"{type(e).__name__}: {e}"[:300]}
                dur_ms = max(0.0, (clock() - jt0) * 1000.0)
                entry = _job_entry(job, idx, res, dur_ms)
                results[job_i] = entry
                report["jobs"] = int(report.get("jobs") or 0) + 1
                if not entry["ok"] and on_error == "stop":
                    stop_requested = True
                    break
        finally:
            try:
                await close_worker(idx, profile)
                report["closed"] = True
            except asyncio.CancelledError:
                raise
            except Exception as e:  # noqa: BLE001
                report["close_error"] = f"{type(e).__name__}: {e}"[:200]

    if n and n_workers:
        tasks = [asyncio.create_task(_worker(i)) for i in range(n_workers)]
        # 正常路径由 worker 内部的 deadline 收口；外层超时是最后一道保险（防 open/close 卡死）。
        try:
            await asyncio.wait_for(asyncio.gather(*tasks, return_exceptions=True),
                                   timeout=max_seconds + 2.0)
        except asyncio.TimeoutError:
            timed_out = True
            for t in tasks:
                if not t.done():
                    t.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

    wall_ms = max(0.0, (clock() - t0) * 1000.0)
    opened_workers = [r for r in reports.values() if r.get("ok")]
    all_failed = len(opened_workers) == 0
    overall_expired = timed_out or (clock() >= deadline)

    # 为没有执行的 job 填充明确原因（保持输入顺序）
    for i, job in enumerate(jobs):
        if results[i] is not None:
            continue
        if all_failed:
            results[i] = _not_run_entry(job, "PIPELINE_WORKER_OPEN_FAILED", "no_worker_opened")
        elif overall_expired:
            results[i] = _not_run_entry(job, "PIPELINE_TIMEOUT", "deadline_exceeded")
        elif stop_requested:
            results[i] = _not_run_entry(job, "PIPELINE_STOPPED_ON_ERROR", "stopped_on_error")
        else:
            results[i] = _not_run_entry(job, "PIPELINE_NOT_RUN", "not_scheduled")

    final_results = [r for r in results if r is not None]
    ran = [r for r in final_results if r.get("ran")]
    succeeded = sum(1 for r in ran if r.get("ok"))
    failed = sum(1 for r in ran if not r.get("ok"))
    unprocessed = n - len(ran)

    steps_all: list[dict] = []
    for r in ran:
        for st in r.get("steps") or []:
            if isinstance(st, dict):
                steps_all.append(st)
    steps_executed = sum(1 for st in steps_all if not st.get("skipped"))
    steps_skipped = sum(1 for st in steps_all if st.get("skipped"))
    observations = sum(1 for st in steps_all if st.get("action") in OBSERVATION_ACTIONS
                       and not st.get("skipped"))

    if unprocessed:
        if all_failed:
            status, code, ok = "failed", "PIPELINE_WORKER_OPEN_FAILED", False
        elif overall_expired:
            status, code, ok = "timeout", "PIPELINE_TIMEOUT", False
        elif stop_requested:
            status, code, ok = "stopped", "PIPELINE_STOPPED_ON_ERROR", False
        else:
            status, code, ok = "failed", "PIPELINE_INCOMPLETE", False
    elif failed == 0:
        status, code, ok = "completed", "OK", True
    elif succeeded:
        status, code, ok = "partial", "PIPELINE_PARTIAL_FAILURE", False
    else:
        status, code, ok = "failed", "PIPELINE_FAILED", False

    sum_job_ms = sum(float(r.get("duration_ms") or 0) for r in ran)
    avg_concurrency = round(sum_job_ms / wall_ms, 2) if wall_ms > 0 and ran else 0.0
    worker_reports = []
    for idx in sorted(reports):
        rep = reports[idx]
        item = {"worker": idx, "ok": bool(rep.get("ok")), "jobs": int(rep.get("jobs") or 0),
                "closed": bool(rep.get("closed"))}
        for k in ("code", "error", "close_error"):
            if rep.get(k) is not None:
                item[k] = rep[k]
        worker_reports.append(item)

    out: dict[str, Any] = {
        "ok": ok,
        "code": code,
        "status": status,
        "mode": norm.get("mode") or MODE_PIPELINE,
        "dry_run": False,
        "name": norm.get("name"),
        "workers": n_workers,
        "workers_requested": int(norm.get("workers_requested") or n_workers),
        "workers_opened": len(opened_workers),
        "jobs": n,
        "processed": len(ran),
        "succeeded": succeeded,
        "failed": failed,
        "unprocessed": unprocessed,
        "max_seconds": max_seconds,
        "job_timeout_seconds": job_timeout,
        "on_error": on_error,
        "roundtrips": 1,
        "duration_ms": round(wall_ms, 1),
        "steps_executed": steps_executed,
        "observations": observations,
        "metrics": {
            "roundtrips": 1,
            "wall_ms": round(wall_ms, 1),
            "sum_job_ms": round(sum_job_ms, 1),
            "avg_concurrency": avg_concurrency,
            "steps_executed": steps_executed,
            "steps_skipped": steps_skipped,
            "observations": observations,
        },
        "workers_detail": worker_reports,
        "results": final_results,
    }
    if norm.get("mode") == MODE_ROUTE:
        out["intent"] = norm.get("intent")
        out["explore"] = norm.get("steps") is not None
    if norm.get("name"):
        out["name"] = norm["name"]
    if all_failed:
        out["error"] = "所有 pipeline worker 打开失败"
        out["hint"] = "先 bk doctor 检查引擎/浏览器；或降低 workers，必要时在规格中显式设置 engine 与 headless。"
    elif status == "timeout":
        out["error"] = f"pipeline 超出总预算 {max_seconds:.1f}s，未执行 job 已标记为未处理"
        out["hint"] = "提高 max_seconds 或 workers，或缩小单 job 的步骤/等待时间后重试未处理 job。"
    elif status == "stopped":
        out["hint"] = "on_error=stop：首个 job 失败后已停止派发新 job；修复失败原因后重试未处理 job。"
    elif status == "partial":
        out["hint"] = "部分 job 失败（on_error=continue 已继续执行）；查看 results[] 中 failed job 的 code/hint。"
    elif status == "failed":
        out["hint"] = "所有已执行 job 均失败；查看 results[] 中首个错误与步骤回执。"
    return compact_results(out)
