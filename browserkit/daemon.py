"""browserkit 守护进程：常驻持有浏览器会话，向 CLI / MCP / 其他 Agent 提供本地 HTTP API（仅 127.0.0.1）。

路由：
  GET  /health            健康检查
  GET  /sessions          当前会话列表
  POST /open              打开（或复用）会话 {profile, url?, engine?, headless?, proxy?}
  POST /close             关闭会话 {profile}
  POST /action            执行动作 {profile, action, ...params}
  POST /batch             批量/声明式脚本工作流 {profile?, mode?, spec|steps, ...}（v1.18）
  POST /pipeline          Geodesic 并行流水线 {spec: {...}}（多隔离 worker；spec.mode=route 时并行执行/探索路线）
  POST /route             Geodesic 路线记忆 {action: list|show|explain|run|distill|traces|remove|reset, ...}
  POST /shutdown          关闭守护进程（会先关闭所有浏览器）

1.1.0：单实例保护（端口已有同服务则直接退出）、打开/关闭串行锁、会话存活检测（崩溃/被关返回 SESSION_DEAD）、
可选空闲回收（--idle-ttl / 环境变量 BK_IDLE_TTL，单位秒，0=关闭）。
"""
import argparse
import asyncio
import gc
import hmac
import json
import os
import secrets
import sys
import threading
import time
import traceback
import urllib.request
import warnings
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

warnings.filterwarnings("ignore")

if __package__ in (None, ""):
    # 支持 `python -m browserkit.daemon` 以及直接脚本运行
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from browserkit import (__version__, adaptive, batch, diagnostics, engine_health, ephemeral, journal, modes, paths,  # noqa: E402
                        pipeline, plugins, privacy, privacy_vault, proctree, prompt_guard, result_store, route, runtime, safety,
                        telemetry)
from browserkit.session import open_session  # noqa: E402
from browserkit.config import normalize_fallback  # noqa: E402
from browserkit import config as bk_config  # noqa: E402
from browserkit.agent import agent_act, agent_candidates, agent_observe, agent_state  # noqa: E402
from browserkit.agent.contract import attach_next_command, enrich_failure, exception_guidance  # noqa: E402
from browserkit.url_guard import UrlPolicyError, validate_navigation_url  # noqa: E402
from browserkit.daemon_workflows import (  # noqa: E402
    _batch_http_timeout, _pipeline_http_timeout, _route_http_timeout,
    handle_batch, handle_pipeline, handle_route,
)
from browserkit.daemon_actions import (_handle_action_inner, _handle_adapt, _handle_extract, _handle_fetch, _handle_v1_inner, handle_action, handle_v1)  # noqa: E402

SESSIONS = {}
LOOP = None
STOP_EVENT = None
CTRL_LOCK = None
IDLE_TTL = 0
START_TIME = time.time()
# v1.27：本机 HTTP API 鉴权与请求体上限（所有 POST 必须带 X-BK-Token）
DAEMON_TOKEN = ""
TOKEN_FILENAME = "daemon.token"
TOKEN_HEADER = "X-BK-Token"
MAX_BODY_BYTES = 8 * 1024 * 1024

def _env_int(name: str, default: int) -> int:
    try:
        v = os.environ.get(name)
        return default if v in (None, "") else int(v)
    except Exception:  # noqa: BLE001
        return default

# P1 多开资源治理：全局会话上限 + 系统内存压力阈值 + pipeline worker 经验内存预算
MAX_SESSIONS = max(0, _env_int("BK_MAX_SESSIONS", 16))  # 0 = 不限制会话数
MEM_WARN_PCT = max(0, _env_int("BK_MEM_WARN_PCT", 70))
MEM_REJECT_PCT = max(0, _env_int("BK_MEM_REJECT_PCT", 85))
MEM_EVICT_PCT = max(0, _env_int("BK_MEM_EVICT_PCT", 90))
EVICT_MAX_PER_OPEN = max(0, _env_int("BK_EVICT_MAX_PER_OPEN", 3))
WORKER_CHROMIUM_MB = max(50, _env_int("BK_WORKER_CHROMIUM_MB", 350))
WORKER_CAMOUFOX_MB = max(50, _env_int("BK_WORKER_CAMOUFOX_MB", 550))
MEM_RESERVE_MB = max(0, _env_int("BK_MEM_RESERVE_MB", 1024))
try:
    CLOSE_GRACE_SECONDS = max(0.0, float(os.environ.get("BK_CLOSE_GRACE", "0.5") or 0.5))
except Exception:  # noqa: BLE001
    CLOSE_GRACE_SECONDS = 0.5

# Geodesic Route Memory：仅存本进程内存的成功 batch/script 轨迹（不落盘、不含正文，进程退出即消失）
ROUTE_TRACES = deque(maxlen=route.TRACE_BUFFER_MAX)
# P0 资源指标：当前正在执行的 open / pipeline 数量（仅事件循环线程更新，health 只读）
OPEN_IN_PROGRESS = 0
PIPELINE_RUNS_ACTIVE = 0


def token_file():
    return paths.DATA_DIR / TOKEN_FILENAME


def write_token_file(token: str) -> None:
    """原子写入 daemon token，并尽量收紧为本用户可读写（0600）。"""
    p = token_file()
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(f"{TOKEN_FILENAME}.{os.getpid()}.tmp")
    tmp.write_text(token, encoding="utf-8")
    try:
        os.chmod(tmp, 0o600)
    except OSError:
        pass
    os.replace(tmp, p)
    try:
        os.chmod(p, 0o600)
    except OSError:
        pass


def _warn_swallow(context: str, exc: BaseException | None = None) -> None:
    """把被容错吞掉的异常写到 daemon 日志（stdout/stderr 已重定向到 daemon.log）。"""
    try:
        detail = f"{type(exc).__name__}: {exc}" if exc is not None else ""
        print(f"[warn] {context}{': ' + detail if detail else ''}", file=sys.stderr, flush=True)
    except Exception:
        pass

def _rss_mb() -> float | None:
    """当前 daemon 进程常驻内存（MB）；Windows 用 GetProcessMemoryInfo，Linux 读 /proc/self/statm。"""
    try:
        if os.name == "nt":
            import ctypes
            from ctypes import wintypes

            class _PMC(ctypes.Structure):
                _fields_ = [
                    ("cb", wintypes.DWORD), ("PageFaultCount", wintypes.DWORD),
                    ("PeakWorkingSetSize", ctypes.c_size_t), ("WorkingSetSize", ctypes.c_size_t),
                    ("QuotaPeakPagedPoolUsage", ctypes.c_size_t), ("QuotaPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t), ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                    ("PagefileUsage", ctypes.c_size_t), ("PeakPagefileUsage", ctypes.c_size_t),
                ]

            k32 = ctypes.WinDLL("kernel32", use_last_error=True)
            psapi = ctypes.WinDLL("psapi", use_last_error=True)
            k32.GetCurrentProcess.restype = wintypes.HANDLE
            psapi.GetProcessMemoryInfo.argtypes = [wintypes.HANDLE, ctypes.POINTER(_PMC), wintypes.DWORD]
            psapi.GetProcessMemoryInfo.restype = wintypes.BOOL
            pmc = _PMC()
            pmc.cb = ctypes.sizeof(_PMC)
            if psapi.GetProcessMemoryInfo(k32.GetCurrentProcess(), ctypes.byref(pmc), pmc.cb):
                return round(int(pmc.WorkingSetSize) / 1048576.0, 1)
            return None
        with open("/proc/self/statm", "r", encoding="utf-8") as f:
            pages = int(f.read().split()[1])
        return round(pages * os.sysconf("SC_PAGE_SIZE") / 1048576.0, 1)
    except Exception:  # noqa: BLE001
        return None


def _gc_objects() -> int | None:
    try:
        return len(gc.get_objects())
    except Exception:  # noqa: BLE001
        return None


def _health_resources() -> dict:
    """P0 资源观测：内存/GC/会话/并发 + 缓存字节数；只读，不触发清理或创建目录以外的操作。"""
    names = list(SESSIONS.keys())
    try:
        traces = route.trace_stats(list(ROUTE_TRACES))
    except Exception:  # noqa: BLE001
        traces = {}
    try:
        results = result_store.stats()
    except Exception:  # noqa: BLE001
        results = {}
    mem = _memory_info()
    return {
        "rss_mb": _rss_mb(),
        "gc_objects": _gc_objects(),
        "sessions": len(names),
        "max_sessions": MAX_SESSIONS,
        "pipeline_worker_sessions": sum(1 for n in names if str(n).startswith("geo_")),
        "open_in_progress": OPEN_IN_PROGRESS,
        "pipeline_runs_active": PIPELINE_RUNS_ACTIVE,
        "memory": {**mem, "level": _memory_level(mem.get("used_pct")),
                   "warn_pct": MEM_WARN_PCT, "reject_pct": MEM_REJECT_PCT, "evict_pct": MEM_EVICT_PCT},
        "limits": {
            "max_sessions": MAX_SESSIONS,
            "mem_warn_pct": MEM_WARN_PCT,
            "mem_reject_pct": MEM_REJECT_PCT,
            "mem_evict_pct": MEM_EVICT_PCT,
            "evict_max_per_open": EVICT_MAX_PER_OPEN,
            "worker_chromium_mb": WORKER_CHROMIUM_MB,
            "worker_camoufox_mb": WORKER_CAMOUFOX_MB,
            "mem_reserve_mb": MEM_RESERVE_MB,
            "close_grace_seconds": CLOSE_GRACE_SECONDS,
        },
        "route_traces": traces,
        "results": results,
    }


def _memory_info() -> dict:
    """系统物理内存使用情况（用于多开准入与 pipeline worker 裁剪）；失败时 unavailable，不阻断主流程。"""
    try:
        if os.name == "nt":
            import ctypes
            from ctypes import wintypes

            class _MEMORYSTATUSEX(ctypes.Structure):
                _fields_ = [
                    ("dwLength", wintypes.DWORD), ("dwMemoryLoad", wintypes.DWORD),
                    ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                    ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
                    ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
                    ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
                ]

            st = _MEMORYSTATUSEX()
            st.dwLength = ctypes.sizeof(_MEMORYSTATUSEX)
            if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(st)):
                return {"total_mb": None, "available_mb": None, "used_pct": None, "source": "unavailable"}
            total_mb = round(st.ullTotalPhys / 1048576.0, 1)
            avail_mb = round(st.ullAvailPhys / 1048576.0, 1)
            pct = round((1.0 - st.ullAvailPhys / max(1.0, float(st.ullTotalPhys))) * 100.0, 1)
            return {"total_mb": total_mb, "available_mb": avail_mb, "used_pct": pct, "source": "windows"}
        total_kb = avail_kb = None
        fields = {}
        with open("/proc/meminfo", "r", encoding="utf-8") as f:
            for line in f:
                if ":" not in line:
                    continue
                k, v = line.split(":", 1)
                fields[k.strip()] = v.strip()
        total_kb = int(str(fields.get("MemTotal", "0")).split()[0]) if fields.get("MemTotal") else 0
        if fields.get("MemAvailable"):
            avail_kb = int(fields["MemAvailable"].split()[0])
        elif total_kb:
            def _kb(name):
                return int(str(fields.get(name, "0")).split()[0] or 0)
            avail_kb = _kb("MemFree") + _kb("Buffers") + _kb("Cached")
        if not total_kb or avail_kb is None:
            return {"total_mb": None, "available_mb": None, "used_pct": None, "source": "unavailable"}
        total_mb = round(total_kb / 1024.0, 1)
        avail_mb = round(avail_kb / 1024.0, 1)
        pct = round((1.0 - avail_kb / max(1.0, float(total_kb))) * 100.0, 1)
        return {"total_mb": total_mb, "available_mb": avail_mb, "used_pct": pct, "source": "linux"}
    except Exception:  # noqa: BLE001
        return {"total_mb": None, "available_mb": None, "used_pct": None, "source": "unavailable"}


def _memory_level(pct) -> str:
    if pct is None:
        return "unknown"
    try:
        p = float(pct)
    except Exception:  # noqa: BLE001
        return "unknown"
    if MEM_EVICT_PCT > 0 and p >= MEM_EVICT_PCT:
        return "evict"
    if MEM_REJECT_PCT > 0 and p >= MEM_REJECT_PCT:
        return "reject"
    if MEM_WARN_PCT > 0 and p >= MEM_WARN_PCT:
        return "warn"
    return "normal"


class _ProfileBusy(Exception):
    """同一 profile 已有动作在执行（非阻塞会话锁）。"""


class _NonBlockingSessionGuard:
    """动作入口专用：拿不到会话锁立即 PROFILE_BUSY，不排队等待。"""

    def __init__(self, s):
        self.s = s
        self.acquired = False
        self._legacy_entered = False

    async def __aenter__(self):
        lock = self.s.lock
        locked_fn = getattr(lock, "locked", None)
        acquire_fn = getattr(lock, "acquire", None)
        if callable(locked_fn) and callable(acquire_fn):
            if locked_fn():
                raise _ProfileBusy()
            await acquire_fn()
            self.acquired = True
        else:
            # 兼容仅实现 async with 的轻量锁/测试假锁
            await lock.__aenter__()
            self._legacy_entered = True
        return self.s

    async def __aexit__(self, exc_type, exc, tb):
        if self.acquired:
            self.acquired = False
            self.s.lock.release()
            return False
        if self._legacy_entered:
            self._legacy_entered = False
            return await self.s.lock.__aexit__(exc_type, exc, tb)
        return False


def _nonblocking_session_guard(s):
    return _NonBlockingSessionGuard(s)


async def _evict_lru_sessions(max_count: int = 3, exclude=()) -> list[str]:
    """按 last_used 最旧优先淘汰空闲会话（跳过正持有动作锁的会话）；返回被淘汰 profile 名。"""
    excluded = set(exclude or ())
    evicted: list[str] = []
    candidates = []
    for name, s in list(SESSIONS.items()):
        if name in excluded:
            continue
        candidates.append((getattr(s, "last_used", 0) or 0, name, s))
    candidates.sort(key=lambda item: item[0])
    for _, name, s in candidates:
        if len(evicted) >= max(0, int(max_count)):
            break
        lock = getattr(s, "lock", None)
        if lock is not None and lock.locked():
            continue
        try:
            if lock is not None:
                async with lock:
                    if SESSIONS.get(name) is not s:
                        continue
                    SESSIONS.pop(name, None)
                    await _close_evicted(name, s)
                    evicted.append(name)
            else:
                if SESSIONS.get(name) is not s:
                    continue
                SESSIONS.pop(name, None)
                await _close_evicted(name, s)
                evicted.append(name)
        except Exception as e:  # noqa: BLE001
            _warn_swallow(f"evict session {name}", e)
    return evicted


async def _close_evicted(name: str, s) -> None:
    try:
        journal.record_session_end(s, "memory_pressure")
    except Exception:  # noqa: BLE001
        pass
    warnings = await _close_session_safe(s)
    if warnings:
        _warn_swallow(f"memory eviction close warnings {name}: {warnings}")
    if ephemeral.is_ephemeral(name):
        _cleanup_ephemeral(name)
    print(f"[evict] lru session closed (memory_pressure): {name}", flush=True)


async def _admission_check(profile: str) -> tuple[dict | None, list[str]]:
    """新开浏览器前的准入：会话上限 + 系统内存压力（高压力先 LRU 淘汰，仍高则拒绝）。"""
    warnings: list[str] = []
    if MAX_SESSIONS > 0 and profile not in SESSIONS and len(SESSIONS) >= MAX_SESSIONS:
        return {
            "ok": False, "code": "SESSION_LIMIT", "profile": profile,
            "sessions": len(SESSIONS), "max_sessions": MAX_SESSIONS,
            "error": f"已打开会话数达到上限 {MAX_SESSIONS}（当前 {len(SESSIONS)}），拒绝新开 profile '{profile}'",
            "retryable": False,
            "hint": (f"先关闭不用的会话（bk close -p <profile>），可把 bk status 查看已打开列表；"
                     "或调高环境变量 BK_MAX_SESSIONS（0=不限制）后重启 daemon。"),
        }, warnings
    info = _memory_info()
    pct = info.get("used_pct")
    evicted: list[str] = []
    if pct is not None and MEM_EVICT_PCT > 0 and pct >= MEM_EVICT_PCT and EVICT_MAX_PER_OPEN > 0:
        evicted = await _evict_lru_sessions(max_count=EVICT_MAX_PER_OPEN, exclude=(profile,))
        if evicted:
            warnings.append(f"memory_pressure_evicted={','.join(evicted)}")
            info = _memory_info()
            pct = info.get("used_pct")
    if pct is not None and MEM_REJECT_PCT > 0 and pct >= MEM_REJECT_PCT:
        detail = {
            "ok": False, "code": "MEMORY_PRESSURE", "profile": profile,
            "memory": {**info, "level": _memory_level(pct),
                       "warn_pct": MEM_WARN_PCT, "reject_pct": MEM_REJECT_PCT, "evict_pct": MEM_EVICT_PCT},
            "evicted": evicted or None,
            "error": f"系统内存使用率 {pct}% 达到拒绝阈值 {MEM_REJECT_PCT}%，拒绝新开浏览器",
            "retryable": True,
            "hint": (f"先关闭空闲会话或释放系统内存后重试；可调高 BK_MEM_REJECT_PCT（当前 {MEM_REJECT_PCT}，0=关闭）"
                     "或降低 BK_MEM_EVICT_PCT 让压力更早触发淘汰（需重启 daemon）。"),
        }
        return detail, warnings
    if pct is not None and MEM_WARN_PCT > 0 and pct >= MEM_WARN_PCT:
        warnings.append(f"system memory {pct}% >= warn {MEM_WARN_PCT}%")
    return None, warnings


def _worker_budget(norm: dict) -> tuple[int, dict]:
    """按 CPU 与可用内存裁剪 pipeline worker 数（至少 1；MAX_WORKERS/任务数仍为硬上限）。"""
    jobs_n = len(norm.get("jobs") or []) or 1
    validated = max(1, int(norm.get("workers") or 1))
    requested = max(validated, int(norm.get("workers_requested") or validated))
    engine = str(norm.get("engine") or "camoufox").strip().lower()
    per_worker = WORKER_CHROMIUM_MB if engine == "chromium" else WORKER_CAMOUFOX_MB
    cpu = max(1, int(os.cpu_count() or 1))
    cpu_slots = cpu
    mem = _memory_info()
    avail = mem.get("available_mb")
    memory_slots = None
    if avail is not None:
        try:
            memory_slots = max(1, int(max(0.0, float(avail) - MEM_RESERVE_MB) // per_worker))
        except Exception:  # noqa: BLE001
            memory_slots = None
    limits = [validated, jobs_n, pipeline.MAX_WORKERS, cpu_slots]
    if memory_slots is not None:
        limits.append(memory_slots)
    effective = max(1, min(limits))
    budget = {
        "requested": requested,
        "validated_workers": validated,
        "effective": effective,
        "trimmed": effective < validated,
        "engine": engine,
        "per_worker_mb": per_worker,
        "reserve_mb": MEM_RESERVE_MB,
        "available_mb": avail,
        "system_used_pct": mem.get("used_pct"),
        "cpu_count": cpu,
        "cpu_slots": cpu_slots,
        "memory_slots": memory_slots,
        "jobs": len(norm.get("jobs") or []),
    }
    return effective, budget


def _kill_session_children(s) -> dict:
    pids = list(getattr(s, "_child_pids", []) or [])
    try:
        setattr(s, "_child_pids", [])
    except Exception:  # noqa: BLE001
        pass
    if not pids:
        return {"requested": [], "killed": [], "failed": []}
    try:
        return proctree.kill_pids(pids)
    except Exception:  # noqa: BLE001
        return {"requested": pids, "killed": [], "failed": pids}


async def _close_session_safe(s, timeout: float | None = None) -> list[str]:
    """P0：关闭会话带超时兜底；超时/异常/正常关闭后都清理会话登记的后代进程树并返回 warning。"""
    try:
        tmo = float(timeout if timeout is not None else (os.environ.get("BK_CLOSE_TIMEOUT") or 8.0))
    except Exception:  # noqa: BLE001
        tmo = 8.0
    tmo = max(0.2, tmo)
    out: list[str] = []
    timed_out = False
    task = asyncio.create_task(s.close())
    try:
        done, pending = await asyncio.wait({task}, timeout=tmo)
        if pending:
            timed_out = True
            task.cancel()
            try:
                await asyncio.wait({task}, timeout=1.0)
            except Exception:  # noqa: BLE001
                pass
            out.append(f"close timeout after {tmo:.1f}s; aborted wait")
        else:
            try:
                res = task.result()
            except Exception as e:  # noqa: BLE001
                out.append(f"close error: {type(e).__name__}: {e}"[:200])
            else:
                if isinstance(res, list):
                    out.extend(str(x) for x in res if x)
    except asyncio.CancelledError:
        task.cancel()
        raise
    # 正常关闭后给浏览器进程短暂退出窗口，减少对刚退出进程的误杀；超时则立即清理
    if not timed_out and CLOSE_GRACE_SECONDS > 0:
        pids = [p for p in (getattr(s, "_child_pids", []) or []) if isinstance(p, int)]
        if pids:
            deadline = time.time() + CLOSE_GRACE_SECONDS
            while time.time() < deadline:
                alive_now = []
                for pid in pids:
                    try:
                        if proctree.pid_alive(pid):
                            alive_now.append(pid)
                    except Exception:  # noqa: BLE001
                        pass
                if not alive_now:
                    break
                await asyncio.sleep(0.05)
    killed = _kill_session_children(s)
    k_n = len(killed.get("killed") or [])
    f_n = len(killed.get("failed") or [])
    if k_n or f_n:
        out.append(f"forced process cleanup: killed={k_n} failed={f_n}")
    return out


# v1.7：每回合都推进时钟/检测环境变更的动作集合；刹车期间只放行 ack / close / inject / info
_CLOCK_ACTIONS = {
    "goto", "snapshot", "click", "hover", "hold", "drag", "drag_to", "fill", "type", "select", "upload",
    "press", "scroll", "eval", "text", "screenshot", "tabs", "back", "forward", "reload", "wait", "wait_clear",
    "challenge", "phase", "info", "captcha", "cookies", "downloads", "netlog", "dialog", "ax", "adapt", "extract",
    "fingerprint", "fingerprint_audit",
}
# 暂存注入（staged）只随「会改变页面/发请求」的动作应用；只读查询（snap/ax/extract/adapt）不会触发它
_STAGED_ACTIONS = {
    "goto", "click", "hover", "hold", "drag", "drag_to", "fill", "type", "select", "upload",
    "press", "scroll", "back", "forward", "reload", "wait", "wait_clear", "tabs",
}
_PAUSE_ALLOW = {"ack", "close", "inject", "info", "fingerprint", "fingerprint_audit", "prompt_guard_status", "prompt_guard_scan"}


def _alive(s):
    try:
        return bool(s.alive())
    except Exception:
        return False


async def _handle_inject(s, p):
    """v1.7 暂存注入管理（stage/list/drop/clear）——只改内存，不碰浏览器、不发请求。"""
    sub = p.get("inject_action") or "stage"
    url = p.get("url") or (s.page.url if s.page is not None else None)
    if sub == "list":
        return {"ok": True, "profile": s.profile, "staged": s.rt.staged_view()}
    if sub == "drop":
        st = s.rt.staged
        if not st:
            return {"ok": True, "profile": s.profile, "staged": None, "note": "当前没有暂存注入"}
        idx = p.get("index")
        if idx is not None:
            try:
                idx = int(idx)
            except Exception:
                idx = 0
            ops = st.get("ops") or []
            if idx < 0:
                idx = len(ops) + idx
            if 0 <= idx < len(ops):
                ops.pop(idx)
            st["ops"] = ops
            if not ops:
                s.rt.staged = None
        return {"ok": True, "profile": s.profile, "staged": s.rt.staged_view()}
    if sub == "clear":
        s.rt.staged = None
        return {"ok": True, "profile": s.profile, "staged": None}
    ops = []
    for name, value in (p.get("cookies") or {}).items():
        op = {"op": "cookie", "name": name, "value": value}
        if p.get("domain"):
            op["domain"] = p["domain"]
        elif p.get("cookie_url"):
            op["url"] = p["cookie_url"]
        ops.append(op)
    for k, v in (p.get("storage") or {}).items():
        ops.append({"op": "storage", "key": k, "value": v})
    for sc in (p.get("init_scripts") or []):
        if sc:
            ops.append({"op": "init_script", "script": sc})
    if not ops:
        return enrich_failure({"ok": False, "code": "NOTHING_TO_STAGE", "error": "至少提供一个 --cookie / --storage / --init-script",
                               "hint": "例：bk inject stage -p P --cookie sid=env:MY_SID --storage theme=dark",
                               "next_action": {"action": "inject", "params": {"profile": s.profile, "inject_action": "stage"}}})
    st = s.rt.stage(ops, url=url)
    return {"ok": True, "profile": s.profile, "staged": s.rt.staged_view(), "staged_id": st["id"],
            "note": "已暂存（尚未写入浏览器）；下一次动作（click/fill/type/goto/…）会自动带上并原子应用，回执里出现 applied。"}


async def _prepare_action(s, action, payload):
    """每回合统一入口：推进时钟 → 检测环境变更（critical 即刹车）→ 应用暂存注入 → 注入页面时钟。
    返回 (ctx, blocked)：blocked 非空时直接把它作为回执返回，绝不执行动作、不发任何请求。"""
    rt = s.rt
    clock = rt.tick(s, action)
    rt.check_env(s)
    extra = {}
    if rt.paused and action not in _PAUSE_ALLOW:
        return {"clock": clock}, {
            "ok": False, "code": "HALTED_ENV_CHANGED", "profile": s.profile, "action": action, "blocked": True,
            "paused": dict(rt.paused),
            "changes": rt.drain(),
            "session_clock": clock,
            "retryable": False,
            "next_action": {"action": "ack", "params": {"profile": s.profile}},
            "hint": (f"会话运行环境中途发生关键变更（{rt.paused.get('reason')}: {rt.paused.get('from')} → {rt.paused.get('to')}），"
                     "已自动暂停：本次动作未执行、未发出任何请求。确认按当前环境继续：bk ack -p " + str(s.profile) +
                     "；要恢复原身份/出口：bk close -p " + str(s.profile) + " 后重新 open。"),
        }
    if rt.staged and action in _STAGED_ACTIONS and action not in ("ack",):
        applied = await runtime.apply_staged(s)
        if applied:
            extra["applied"] = applied
    await runtime.inject_clock(s)
    ch = rt.drain()
    if ch:
        extra["changes"] = ch
    return {"clock": clock, "extra": extra}, None


# v1.10：自动注入上下文（page_state/blockers/media_sniff/net_digest/errors/downloads/trust）
_AUTO_SKIP = {"netlog", "cookies", "fingerprint", "fingerprint_audit", "downloads", "export_state", "export_cookies",
              "phase", "info", "close", "ack", "inject", "prompt_guard_status", "prompt_guard_scan",
              "prompt_guard_mode", "prompt_guard_reset"}


async def _attach_auto(s, res, action):
    """把本回合自动观察上下文合并进回执；失败绝不影响主流程。"""
    if action in _AUTO_SKIP or not isinstance(res, dict):
        return res
    try:
        auto = await s.context_summary(action=action)
        if isinstance(auto, dict):
            res.update(auto)
    except Exception:
        pass
    return res


def _run_id(s):
    run = journal.get_run(s)
    return run["id"] if run else None


def _decorate(s, res, ctx):
    if not isinstance(res, dict) or not ctx:
        return res
    extra = ctx.get("extra") or {}
    for k, v in extra.items():
        if v is not None:
            res[k] = v
    if ctx.get("clock") is not None:
        res["session_clock"] = ctx["clock"]
    elif hasattr(s, "rt"):
        try:
            res.setdefault("session_clock", s.rt.clock_view())
        except Exception:
            pass
    rid = _run_id(s)
    if rid:
        res.setdefault("run_id", rid)
    try:
        res = attach_next_command(res, getattr(s, "profile", None))
    except Exception:
        pass
    return res


def _ensure_open_profile(profile, payload):
    """v1.24.1：open 遇到缺失 profile 时按传入 engine/headless 自动创建，返回是否新建。"""
    if profile in bk_config.profile_names():
        return False
    init = {}
    if payload.get("engine"):
        init["engine"] = payload["engine"]
    if payload.get("headless") is not None:
        init["headless"] = bool(payload["headless"])
    bk_config.create_profile(profile, **init)
    return True


def _open_profile_name(payload):
    """区分“未传 profile”(默认 default) 与显式空串/非法类型（绝不静默回退）。"""
    if "profile" not in payload or payload.get("profile") is None:
        return "default", None
    raw = payload.get("profile")
    if not isinstance(raw, str) or not raw.strip():
        err = enrich_failure({
            "ok": False, "code": "INVALID_PROFILE", "profile": str(raw),
            "error": "profile 名称不能为空字符串或非字符串（不会静默回退 default）。",
            "retryable": False,
            "next_action": {"action": "profile_list", "why": "查看合法 profile 名称，或显式传入 -p default / 新 profile 名"},
        })
        return None, err
    return raw.strip(), None


def _cleanup_ephemeral(profile):
    try:
        return ephemeral.cleanup_profile(profile)
    except Exception:
        return None


async def _handle_open_inner(payload):
    ephemeral_flag = bool(payload.get("ephemeral"))
    profile = None
    profile_created = False
    ephemeral_created = False
    if not ephemeral_flag:
        profile, perr = _open_profile_name(payload)
        if perr:
            return perr
    else:
        raw = payload.get("profile")
        if raw is not None:
            try:
                profile = bk_config.validate_profile_name(str(raw).strip())
            except Exception as e:  # noqa: BLE001
                return enrich_failure({"ok": False, "code": "INVALID_PROFILE", "profile": str(raw),
                                       "error": f"{type(e).__name__}: {e}",
                                       "hint": "profile 名称需为 1~40 位字母/数字/-/_，且不能使用保留设备名。"})
    url = payload.get("url")
    allow_local = bool(payload.get("allow_local_file"))
    if url:
        try:
            url = validate_navigation_url(url, allow_local_file=allow_local)
        except UrlPolicyError as e:
            return enrich_failure({**e.to_dict(), "profile": profile or "default"})
    if ephemeral_flag:
        if profile is None:
            profile = ephemeral.new_name()
        if profile in bk_config.profile_names():
            if ephemeral.is_ephemeral(profile) and profile in SESSIONS:
                pass  # 复用当前已打开的临时会话，不重建
            elif ephemeral.is_ephemeral(profile):
                _cleanup_ephemeral(profile)
                try:
                    bk_config.create_profile(profile, **{k: payload[k] for k in ("engine", "headless") if payload.get(k) is not None})
                    ephemeral.register(profile)
                    profile_created = ephemeral_created = True
                except Exception as e:  # noqa: BLE001
                    return enrich_failure({"ok": False, "code": "INVALID_PROFILE", "profile": profile,
                                           "error": f"{type(e).__name__}: {e}"})
            else:
                return enrich_failure({"ok": False, "code": "EPHEMERAL_PROFILE_EXISTS", "profile": profile,
                                       "error": f"profile '{profile}' 已是持久 profile，--ephemeral 不会覆盖它",
                                       "next_action": {"action": "open", "params": {"ephemeral": True},
                                                       "why": "省略 profile 名并加 --ephemeral，自动生成 eph_<随机> 临时 profile（不会覆盖已有持久 profile）"}})
        else:
            try:
                bk_config.create_profile(profile, **{k: payload[k] for k in ("engine", "headless") if payload.get(k) is not None})
                ephemeral.register(profile)
                profile_created = ephemeral_created = True
            except Exception as e:  # noqa: BLE001
                return enrich_failure({"ok": False, "code": "INVALID_PROFILE", "profile": profile,
                                       "error": f"{type(e).__name__}: {e}"})
    else:
        try:
            profile_created = _ensure_open_profile(profile, payload)
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "code": "INVALID_PROFILE", "profile": profile,
                    "error": f"{type(e).__name__}: {e}",
                    "hint": "profile 名称需为 1~40 位字母/数字/-/_，且不能与已有 profile 冲突。",
                    "retryable": False,
                    "next_action": {"action": "profile_create", "why": "先修正 profile 名称后重新 open"}}
    async with CTRL_LOCK:
        s = SESSIONS.get(profile)
        if s is not None and not _alive(s):
            try:
                journal.record_session_end(s, "dead")
            except Exception:
                pass
            SESSIONS.pop(profile, None)
            await _close_session_safe(s)
            s = None
        if s is not None:
            active_mode = modes.active_mode_name()
            if getattr(s, "runtime_mode", None) and s.runtime_mode != active_mode:
                return enrich_failure({
                    "ok": False, "code": "MODE_CHANGED", "profile": profile,
                    "session_mode": s.runtime_mode, "active_mode": active_mode,
                    "error": f"运行模式已从 {s.runtime_mode} 切换为 {active_mode}，当前会话仍按旧模式启动。",
                    "hint": (f"运行模式是启动期预设：先 `bk close -p {profile}`（必要时 --force）再重新 open；"
                             "若要继续旧会话，可 bk ack 但启动参数/资源拦截不会改变。"),
                    "next_action": {"action": "close", "params": {"profile": profile, "force": True}},
                })
            s.last_used = time.time()
            if payload.get("fallback") in ("off", "dallas"):
                s.fallback = normalize_fallback(payload["fallback"])  # 当前全局强制 off（IP 回退自动关闭）
            s.ensure_live_page()
            if url:
                try:
                    await s.goto(url, allow_local_file=allow_local)
                except UrlPolicyError as e:
                    return enrich_failure({**e.to_dict(), "profile": profile})
            snap = await s.snapshot()
            s.rt.tick(s, "open")
            s.rt.note_action("open")
            s.rt.check_env(s)
            if url and s.page is not None:
                s.rt.note_nav(s.page.url)
            await runtime.inject_clock(s)
            snap["session_clock"] = s.rt.clock_view()
            ch = s.rt.drain()
            if ch:
                snap["changes"] = ch
            await _attach_auto(s, snap, "open")
            try:
                hb = engine_health.brief(profile, session=s)
                if hb.get("status") in ("degraded", "unsupported"):
                    snap["engine_health_alert"] = hb
            except Exception:
                pass
            if journal.get_run(s) is None:
                try:
                    journal.session_start(s, profile)
                except Exception:
                    pass
            return {"ok": True, "already_open": True, "run_id": _run_id(s), **s.info(), **snap}
        # P1 准入：全局会话上限 + 系统内存压力（高压力先淘汰最旧空闲会话，仍高压则拒绝新开）
        admission_err, admission_warnings = await _admission_check(profile)
        if admission_err is not None:
            if ephemeral_created:
                _cleanup_ephemeral(profile)
            return enrich_failure(admission_err)
        try:
            before_children = proctree.descendant_pids()
        except Exception:  # noqa: BLE001
            before_children = set()
        try:
            s = await open_session(profile, url=url, engine=payload.get("engine"),
                                   headless=payload.get("headless"), proxy_override=payload.get("proxy"),
                                   fallback_override=payload.get("fallback"), allow_local_file=allow_local)
        except UrlPolicyError as e:
            try:
                leaked = proctree.descendant_pids() - before_children
                if leaked:
                    proctree.kill_pids(leaked)
            except Exception:  # noqa: BLE001
                pass
            if ephemeral_created:
                _cleanup_ephemeral(profile)
            return enrich_failure({**e.to_dict(), "profile": profile})
        except Exception as e:  # noqa: BLE001
            try:
                leaked = proctree.descendant_pids() - before_children
                if leaked:
                    proctree.kill_pids(leaked)
            except Exception:  # noqa: BLE001
                pass
            if ephemeral_created:
                _cleanup_ephemeral(profile)
            code = getattr(e, "code", None)
            if code:
                return enrich_failure({"ok": False, "code": str(code), "profile": profile,
                                       "error": f"{type(e).__name__}: {e}"})
            return enrich_failure({"ok": False, "code": "OPEN_FAILED", "profile": profile,
                                   "error": f"{type(e).__name__}: {e}",
                                   "hint": "可运行 bk doctor 检查引擎 / 内核 / Chrome / 指纹模型"})
        try:
            s._child_pids = sorted(proctree.descendant_pids() - before_children)
        except Exception:  # noqa: BLE001
            s._child_pids = []
        SESSIONS[profile] = s
        s.last_used = time.time()
        try:
            snap = await s.snapshot()
        except Exception as e:  # noqa: BLE001
            SESSIONS.pop(profile, None)
            await _close_session_safe(s)
            if ephemeral_created:
                _cleanup_ephemeral(profile)
            return enrich_failure({"ok": False, "code": "OPEN_FAILED", "profile": profile,
                                   "error": f"{type(e).__name__}: {e}",
                                   "hint": "浏览器已启动但首屏 snapshot 失败：运行 bk doctor 并在 open 后重试 snapshot；若页面卡死可 force close 后重开。"})
        s.rt.tick(s, "open")
        s.rt.note_action("open")
        s.rt.check_env(s)
        if s.page is not None:
            s.rt.note_nav(s.page.url)
        await runtime.inject_clock(s)
        snap["session_clock"] = s.rt.clock_view()
        ch = s.rt.drain()
        if ch:
            snap["changes"] = ch
        await _attach_auto(s, snap, "open")
        try:
            hb = engine_health.brief(profile, session=s)
            if hb.get("status") in ("degraded", "unsupported"):
                snap["engine_health_alert"] = hb
        except Exception:
            pass
        try:
            journal.session_start(s, profile)
        except Exception:
            pass
        out = {"ok": True, "already_open": False, "run_id": _run_id(s), **s.info(), **snap}
        if admission_warnings:
            out["memory_warning"] = {
                "level": "warn", "messages": admission_warnings,
                "memory": {**_memory_info(), "level": _memory_level(_memory_info().get("used_pct")),
                           "warn_pct": MEM_WARN_PCT, "reject_pct": MEM_REJECT_PCT, "evict_pct": MEM_EVICT_PCT},
            }
        if profile_created:
            out["profile_created"] = True
            if ephemeral.is_ephemeral(profile):
                out["profile_created_note"] = (f"已创建临时 profile '{profile}'（--ephemeral）；"
                                               "close / 空闲回收 / daemon 重启时自动删除配置与数据。")
            else:
                out["profile_created_note"] = (f"profile '{profile}' 不存在，已按本次 open 的 engine/headless 自动创建；"
                                               "之后可用 bk profile set 调整或 bk profile delete 删除。")
        if ephemeral.is_ephemeral(profile):
            out["ephemeral"] = True
            out["ephemeral_note"] = "临时 profile：close 或空闲回收时自动删除，不写入长期配置；若需保留请改用普通 profile。"
        return out


def _fire_plugin_hooks(res, event, profile, t0, action=None):
    """v1.13：hooks_auto=true 时向已启用的 hook 插件分发安全元数据（失败绝不影响动作）。"""
    try:
        if isinstance(res, dict) and plugins.has_auto_hooks(event):
            fired = plugins.dispatch(event, {
                "action": action or event, "profile": profile, "ok": bool(res.get("ok")),
                "code": res.get("code") if isinstance(res, dict) else None,
                "duration_ms": round((time.time() - t0) * 1000, 1),
            }, timeout=3)
            if fired.get("results"):
                res["plugin_hooks"] = fired["results"]
    except Exception:
        pass
    return res


async def handle_open(payload):
    """v1.7.2 包装：open 的入参与回执写入 journal（kind=open）。"""
    global OPEN_IN_PROGRESS
    t0 = time.time()
    profile = payload.get("profile") or "default"
    params = {k: v for k, v in payload.items() if k != "profile"}
    res = None
    OPEN_IN_PROGRESS += 1
    try:
        res = await _handle_open_inner(payload)
        if isinstance(res, dict):
            if res.get("profile"):
                profile = res.get("profile")
            res = privacy.apply_action_result(res, action="open", params=params, profile=profile)
            res = _fire_plugin_hooks(res, "on_open", profile, t0, action="open")
        return res
    finally:
        OPEN_IN_PROGRESS = max(0, OPEN_IN_PROGRESS - 1)
        dur = (time.time() - t0) * 1000
        s = SESSIONS.get(profile)
        fake_res = res if res is not None else {"ok": False}
        try:
            journal.record_action("open", "open", profile, params, fake_res, dur, session=s)
        except Exception:
            pass
        try:
            telemetry.observe_action(profile, "open", params, fake_res, dur, session=s, kind="open")
        except Exception:
            pass


async def _handle_close_inner(payload):
    profile = payload.get("profile") or "default"
    force = bool(payload.get("force"))
    async with CTRL_LOCK:
        s = SESSIONS.get(profile)
        if s is None:
            out = {"ok": True, "profile": profile, "note": "该 profile 当前未打开"}
            if ephemeral.is_ephemeral(profile):
                purged = _cleanup_ephemeral(profile)
                out["ephemeral_purged"] = True
                out["purged"] = purged
            return out
        async with s.lock:
            if not force and _alive(s):
                try:
                    phase = await s.phase_probe()
                except Exception:
                    phase = {"active": False, "phase": "idle", "reason": "probe_failed"}
                if phase.get("active"):
                    return enrich_failure({
                        "ok": False,
                        "code": "SESSION_PENDING",
                        "profile": profile,
                        "closed": False,
                        "phase": phase.get("phase"),
                        "phase_state": phase,
                        "error": (f"会话仍在 {phase.get('phase')} 阶段（{phase.get('reason')}），已拒绝静默关闭"),
                        "next_action": phase.get("next_action"),
                        "hint": phase.get("hint"),
                        "can_force": True,
                    })
            SESSIONS.pop(profile, None)
            errs = await _close_session_safe(s)
            out = {"ok": True, "profile": profile, "closed": True, "warnings": errs or None}
            if ephemeral.is_ephemeral(profile):
                purged = _cleanup_ephemeral(profile)
                out["ephemeral"] = True
                out["ephemeral_purged"] = True
                out["purged"] = purged
            return out


async def handle_close(payload):
    """v1.7.2 包装：close 写 action 日志；真正关掉时额外写 kind=session_end 会话汇总。"""
    t0 = time.time()
    profile = payload.get("profile") or "default"
    reason = str(payload.get("reason") or ("force" if payload.get("force") else "close"))
    params = {k: v for k, v in payload.items() if k not in ("profile", "reason")}
    s = SESSIONS.get(profile)
    res = None
    try:
        res = await _handle_close_inner(payload)
        if isinstance(res, dict) and s is not None and res.get("closed"):
            res.setdefault("run_id", _run_id(s))
        res = _fire_plugin_hooks(res, "on_close", profile, t0, action="close")
        return res
    finally:
        dur = (time.time() - t0) * 1000
        try:
            if s is not None and isinstance(res, dict) and res.get("closed"):
                journal.record_session_end(s, reason=reason, res=res, duration_ms=dur)
            journal.record_action("close", "close", profile, params, res, dur, session=s)
        except Exception:
            pass


async def _dispatch(s, action, p):
    if action in ("click", "hover", "hold", "fill", "type", "select", "upload"):
        if not str(p.get("target") or "").strip():
            return enrich_failure({"ok": False, "code": "TARGET_REQUIRED", "action": action,
                                   "error": f"动作 {action} 缺少必填参数: target",
                                   "hint": "先 snapshot/observe 获取元素 ref/target，再发起动作；不要重复发送缺少 target 的请求。"})
    if action == "goto" and not str(p.get("url") or "").strip():
        return enrich_failure({"ok": False, "code": "URL_REQUIRED", "action": action,
                               "error": "动作 goto 缺少必填参数: url",
                               "hint": "goto 必须提供 url，例如 https://example.com 或 about:blank。"})
    if action == "goto":
        allow = p.get("allow_local_file")
        if allow is None:
            allow = getattr(s, "allow_local_file", False)
        try:
            nav_url = validate_navigation_url(p["url"], allow_local_file=bool(allow))
        except UrlPolicyError as e:
            return enrich_failure({**e.to_dict(), "action": action})
        return await s.goto(nav_url, wait_until=p.get("wait_until", "domcontentloaded"), timeout=p.get("timeout", 45000),
                            challenge_wait=p.get("challenge_wait", 12.0), allow_local_file=bool(allow),
                            hydration_wait=p.get("hydration_wait", 3.5))
    if action == "fingerprint":
        return await s.fingerprint_check()
    if action == "fingerprint_audit":
        return await s.fingerprint_audit(online=bool(p.get("online")), only=p.get("only"), timeout=p.get("timeout", 20))
    if action == "prompt_guard_status":
        return await s.prompt_guard_status()
    if action == "prompt_guard_scan":
        return await s.prompt_guard_scan(max_text=p.get("max_text"))
    if action == "prompt_guard_reset":
        return await prompt_guard.reset_and_reassess(s, yes=bool(p.get("yes")))
    if action == "snapshot":
        res = await s.snapshot(max_refs=p.get("max_refs"), max_text=p.get("max_text"),
                               include_text=p.get("include_text", True),
                               include_frames=p.get("include_frames"),
                               text_offset=p.get("text_offset", 0))
        if p.get("ax"):
            try:
                ax = await s.ax(max_nodes=p.get("max_ax_nodes", 80))
                res["ax"] = ax
            except Exception as e:  # noqa: BLE001
                res["ax"] = {"ok": False, "code": "AX_FAILED", "error": f"{type(e).__name__}: {e}"[:160]}
        return res
    if action == "ax":
        return await s.ax(max_nodes=p.get("max_nodes", 200))
    if action == "adapt":
        return await _handle_adapt(s, p)
    if action == "extract":
        return await _handle_extract(s, p)
    if action == "click":
        return await s.click(p["target"], button=p.get("button", "left"), click_count=p.get("click_count", 1), timeout=p.get("timeout", 15000))
    if action == "hover":
        return await s.hover(p["target"], timeout=p.get("timeout", 15000))
    if action == "hold":
        return await s.hold(p["target"], hold_ms=p.get("hold_ms", p.get("ms", 5000)),
                            button=p.get("button", "left"), jitter=p.get("jitter", True),
                            timeout=p.get("timeout", 15000))
    if action in ("drag", "drag_to"):
        return await s.drag(
            p.get("target") or p.get("from_target"), p.get("to_target") or p.get("dest_target"),
            to_x=p.get("to_x"), to_y=p.get("to_y"), from_x=p.get("from_x"), from_y=p.get("from_y"),
            dx=p.get("dx"), dy=p.get("dy"), steps=p.get("steps"), duration_ms=p.get("duration_ms"),
            button=p.get("button", "left"), jitter=p.get("jitter", True),
            timeout=p.get("timeout", 15000),
        )
    if action == "phase":
        return {"ok": True, **await s.phase_probe()}
    if action in ("fill", "type"):
        key = "value" if action == "fill" else "text"
        raw = p.get(key)
        try:
            expanded = privacy_vault.expand(raw, strict=True, context={"sink": action, "target": str(p.get("target") or "")[:120]})
        except privacy_vault.VaultError as e:
            return enrich_failure({"ok": False, "code": e.code, "error": e.message,
                                   "profile": s.profile, "action": action,
                                   "hint": "用 bk privacy list 查看可用引用；privacy add 重新入库后再试。"})
        if action == "fill":
            return await s.fill(p["target"], expanded, timeout=p.get("timeout", 15000))
        return await s.type(p["target"], expanded, timeout=p.get("timeout", 15000))
    if action == "select":
        values = p.get("values")
        if values is None and p.get("value") is not None:
            values = [p.get("value")]
        return await s.select(p["target"], values=values, label=p.get("label"), index=p.get("index"),
                              timeout=p.get("timeout", 15000))
    if action == "upload":
        files = p.get("files")
        if files is None and p.get("path") is not None:
            files = [p.get("path")]
        return await s.upload(p["target"], files or [], timeout=p.get("timeout", 15000))
    if action == "dialog":
        return s.dialog_config(mode=p.get("mode"), prompt_text=p.get("prompt_text"), clear=bool(p.get("clear")))
    if action == "downloads":
        return await s.get_downloads(wait_seconds=p.get("wait_seconds", 0))
    if action == "netlog":
        return s.netlog(limit=p.get("limit", 100), filter=p.get("filter"), resource_type=p.get("resource_type"),
                        clear=bool(p.get("clear")))
    if action == "cookies":
        ck_val = p.get("value")
        try:
            ck_val = privacy_vault.expand(ck_val, strict=True, context={"sink": "cookies", "domain": str(p.get("domain") or p.get("url") or "")[:160]})
        except privacy_vault.VaultError as e:
            return enrich_failure({"ok": False, "code": e.code, "error": e.message, "profile": s.profile})
        return await s.cookies(cookie_action=p.get("cookie_action", "get"), urls=p.get("urls"), cookies=p.get("cookies"),
                               name=p.get("name"), value=ck_val, url=p.get("url"), domain=p.get("domain"),
                               path=p.get("path"), http_only=p.get("http_only"), secure=p.get("secure"),
                               same_site=p.get("same_site"))
    if action == "press":
        return await s.press(p["key"])
    if action == "scroll":
        return await s.scroll(p.get("direction", "down"), p.get("amount", 600))
    if action == "wait":
        return await s.wait(seconds=p.get("seconds"), selector=p.get("selector"), text=p.get("text"), timeout=p.get("timeout", 30000))
    if action == "wait_clear":
        return await s.wait_clear(timeout=p.get("timeout", 25), interval=p.get("interval", 2.0))
    if action == "challenge":
        ch = await s.challenge_probe()
        return {"ok": True, "challenge": ch, "url": s.page.url, "title": await s._safe_title(),
                **({"hint": "页面停在访问验证页，可用 wait_clear 等它自动通过"} if ch else {})}
    if action == "text":
        return await s.text(max_chars=p.get("max_chars", 8000), offset=p.get("offset", 0),
                            save=bool(p.get("save", True)))
    if action == "eval":
        return await s.eval(p["script"])
    if action == "screenshot":
        return await s.screenshot(path=p.get("path"), full_page=p.get("full_page", False))
    if action == "tabs":
        return await s.tabs(action=p.get("tab_action", "list"), index=p.get("index", 0), url=p.get("url"))
    if action in ("back", "forward", "reload"):
        return await s.history(action)
    if action == "export_state":
        return await s.export_state(p.get("path"))
    if action == "import_state":
        return await s.import_state(p["path"])
    if action == "export_cookies":
        return await s.export_cookies(p.get("path"), p.get("format", "netscape"))
    if action == "captcha":
        return await s.captcha(
            action=p.get("action_kind", "scan"), captcha_type=p.get("captcha_type"),
            sitekey=p.get("sitekey"), url=p.get("url"), page_action=p.get("page_action"),
            invisible=p.get("invisible"), proxy=p.get("proxy"), task_type=p.get("task_type"),
            timeout=p.get("timeout", 170), no_inject=bool(p.get("no_inject")),
            provider=p.get("provider") or "auto", kind=p.get("kind"),
            target=p.get("target"), fill_target=p.get("fill_target"))
    if action == "info":
        return {"ok": True, **s.info(), "url": s.page.url, "title": await s._safe_title()}
    raise ValueError(f"未知 action: {action}")




class _BodyTooLarge(Exception):
    pass


class _BadBody(Exception):
    pass


class Handler(BaseHTTPRequestHandler):
    server_version = "browserkit/1.2"
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):  # 静默访问日志
        pass

    def _send(self, code, obj):
        if isinstance(obj, dict):
            try:
                obj = attach_next_command(obj)
            except Exception:
                pass
        body = json.dumps(obj, ensure_ascii=False, default=str).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        try:
            self.wfile.write(body)
        except Exception:
            self.close_connection = True

    def _reject(self, status: int, code: str, error: str, hint: str = "") -> None:
        self.close_connection = True
        obj = {"ok": False, "code": code, "error": error}
        if hint:
            obj["hint"] = hint
        self._send(status, obj)

    def _host_ok(self) -> bool:
        raw = (self.headers.get("Host") or "").strip().lower()
        if not raw:
            return False
        if raw.startswith("["):
            host, _, rest = raw[1:].partition("]")
            port = rest[1:] if rest.startswith(":") else ""
        else:
            host, _, port = raw.partition(":")
        if host not in ("127.0.0.1", "localhost", "::1"):
            return False
        if port:
            try:
                return int(port) == int(self.server.server_port)
            except ValueError:
                return False
        return int(self.server.server_port) == 80

    def _origin_ok(self) -> bool:
        origin = (self.headers.get("Origin") or "").strip()
        if not origin:
            return True
        port = int(self.server.server_port)
        allowed = {
            f"http://127.0.0.1:{port}",
            f"http://localhost:{port}",
            f"http://[::1]:{port}",
        }
        return origin.rstrip("/").lower() in allowed

    def _guard_request(self) -> bool:
        if not self._host_ok():
            self._reject(403, "FORBIDDEN_HOST", "仅允许通过 127.0.0.1 / localhost 访问 daemon",
                         "请使用本机地址 http://127.0.0.1:<port>；远程 Host 或 DNS rebinding 一律拒绝")
            return False
        if not self._origin_ok():
            self._reject(403, "FORBIDDEN_ORIGIN", "拒绝来自非本机页面的跨域请求",
                         "daemon 仅允许 Origin 为 http://127.0.0.1:<port> / http://localhost:<port>")
            return False
        return True

    def _authorized(self) -> bool:
        token = str(self.headers.get(TOKEN_HEADER) or "")
        return bool(DAEMON_TOKEN) and hmac.compare_digest(token, DAEMON_TOKEN)

    def _require_auth(self) -> bool:
        if self._authorized():
            return True
        self._reject(401, "UNAUTHORIZED", f"缺少或无效的 {TOKEN_HEADER}",
                     f"从 data/{TOKEN_FILENAME} 读取本机 daemon token，并通过 {TOKEN_HEADER} 请求头发送")
        return False

    def _body(self):
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except ValueError as e:
            raise _BadBody("invalid Content-Length") from e
        if n < 0:
            raise _BadBody("negative Content-Length")
        if n > MAX_BODY_BYTES:
            raise _BodyTooLarge()
        if not n:
            return {}
        raw = self.rfile.read(n)
        try:
            payload = json.loads(raw.decode("utf-8"))
        except Exception as e:
            raise _BadBody("invalid JSON body") from e
        if not isinstance(payload, dict):
            raise _BadBody("JSON body must be an object")
        return payload

    def _run(self, coro, timeout=240):
        fut = asyncio.run_coroutine_threadsafe(coro, LOOP)
        return fut.result(timeout=timeout)

    def do_GET(self):
        if not self._guard_request():
            return
        path = self.path.split("?", 1)[0]
        if path.startswith("/health"):
            obj = {"ok": True, "service": "browserkit-daemon", "version": __version__,
                   "root": str(paths.ROOT),
                   "pid": os.getpid(), "uptime_s": int(time.time() - START_TIME),
                   "idle_ttl_s": IDLE_TTL, "resources": _health_resources()}
            if self._authorized():
                obj["sessions"] = list(SESSIONS.keys())
            self._send(200, obj)
        elif path.startswith("/sessions"):
            if not self._require_auth():
                return
            self._send(200, {"ok": True, "sessions": [s.info() for s in SESSIONS.values()]})
        else:
            self._send(404, {"ok": False, "error": "not found", "code": "NOT_FOUND"})

    def do_POST(self):
        if not self._guard_request():
            return
        if not self._require_auth():
            return
        try:
            payload = self._body()
        except _BodyTooLarge:
            return self._reject(413, "PAYLOAD_TOO_LARGE",
                                f"请求体超过上限（{MAX_BODY_BYTES} bytes）",
                                "精简请求体；daemon 已关闭该连接")
        except _BadBody as e:
            return self._reject(400, "BAD_REQUEST", f"请求体无效：{e}",
                                "请求必须是 JSON 对象，且 Content-Length 合法")
        try:
            if self.path.startswith("/open"):
                res = self._run(handle_open(payload))
            elif self.path.startswith("/close"):
                res = self._run(handle_close(payload))
            elif self.path.startswith("/action"):
                res = self._run(handle_action(payload))
            elif self.path.startswith("/batch"):
                res = self._run(handle_batch(payload), timeout=_batch_http_timeout(payload))
            elif self.path.startswith("/pipeline"):
                res = self._run(handle_pipeline(payload), timeout=_pipeline_http_timeout(payload))
            elif self.path.startswith("/route"):
                res = self._run(handle_route(payload), timeout=_route_http_timeout(payload))
            elif self.path.startswith("/v1/observe"):
                res = self._run(handle_v1("observe", payload))
            elif self.path.startswith("/v1/candidates"):
                res = self._run(handle_v1("candidates", payload))
            elif self.path.startswith("/v1/act"):
                res = self._run(handle_v1("act", payload))
            elif self.path.startswith("/v1/state"):
                res = self._run(handle_v1("state", payload))
            elif self.path.startswith("/shutdown"):
                try:
                    journal.record_event("daemon", "shutdown", ok=True, pid=os.getpid())
                except Exception as e:
                    _warn_swallow("record shutdown journal", e)
                self._send(200, {"ok": True, "stopping": True})
                threading.Thread(target=lambda: LOOP.call_soon_threadsafe(STOP_EVENT.set), daemon=True).start()
                return
            else:
                return self._send(404, {"ok": False, "error": "not found", "code": "NOT_FOUND",
                                        "next_action": {"action": "health", "params": {}},
                                        "hint": "检查请求路径：常用 /open /close /action /batch /pipeline /route /v1/observe /v1/act /v1/state"})
            res = enrich_failure(res, context=self.path.split("?", 1)[0])
            self._send(200, res)
        except Exception as e:  # noqa: BLE001
            out = exception_guidance(e, context=self.path.split("?", 1)[0])
            trace = traceback.format_exc(limit=4)
            try:
                print(f"[error] {self.path.split('?', 1)[0]}: {trace}", file=sys.stderr, flush=True)
            except Exception:
                pass
            debug = os.environ.get("BK_DEBUG") == "1"
            if debug:
                out["trace"] = trace
            try:
                journal.record_event("error", action=self.path.split("?", 1)[0], ok=False,
                                     code=out.get("code"), error=str(out.get("error") or e)[:1000],
                                     trace=trace[:2000] if debug else "")
            except Exception as je:
                _warn_swallow("record daemon error journal", je)
            self._send(200, out)


class QuietThreadingHTTPServer(ThreadingHTTPServer):
    """本机 HTTP 服务：客户端提前断开（WinError 10054 等）时不再刷 traceback。"""

    def handle_error(self, request, client_address):
        exc = sys.exc_info()[1]
        if isinstance(exc, (ConnectionResetError, ConnectionAbortedError, BrokenPipeError, TimeoutError)):
            return
        super().handle_error(request, client_address)


def _probe_health(port):
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=1.5) as r:
            data = json.loads(r.read().decode("utf-8"))
            if data.get("ok") and data.get("service") == "browserkit-daemon":
                return data
    except Exception:
        return None
    return None


def _same_root(a, b) -> bool:
    try:
        return os.path.normcase(os.path.abspath(str(a))) == os.path.normcase(os.path.abspath(str(b)))
    except Exception:
        return str(a or "") == str(b or "")


def _already_running(port):
    data = _probe_health(port)
    if not data:
        return False
    return bool(str(data.get("version") or "") == __version__
                and _same_root(data.get("root"), paths.ROOT))


async def _gc_loop(ttl):
    interval = max(5.0, min(30.0, float(ttl) / 4.0))
    while True:
        await asyncio.sleep(interval)
        try:
            route.prune_traces(ROUTE_TRACES)
        except Exception as e:  # noqa: BLE001
            _warn_swallow("prune route traces", e)
        now = time.time()
        for name, s in list(SESSIONS.items()):
            try:
                if now - getattr(s, "last_used", now) <= ttl:
                    continue
                if s.lock.locked():
                    continue
                async with s.lock:
                    if time.time() - getattr(s, "last_used", now) <= ttl:
                        continue
                    SESSIONS.pop(name, None)
                    gc_warnings = await _close_session_safe(s)
                    if gc_warnings:
                        _warn_swallow(f"idle_gc close warnings {name}: {gc_warnings}")
                    if ephemeral.is_ephemeral(name):
                        _cleanup_ephemeral(name)
                    try:
                        journal.record_session_end(s, "idle_gc")
                    except Exception as je:
                        _warn_swallow("record idle_gc session journal", je)
                    print(f"[gc] idle session closed: {name}", flush=True)
            except Exception as e:
                _warn_swallow(f"idle_gc session {name}", e)


def main(argv=None):
    global LOOP, STOP_EVENT, CTRL_LOCK, IDLE_TTL, DAEMON_TOKEN
    ap = argparse.ArgumentParser(prog="browserkit.daemon")
    ap.add_argument("--port", type=int, default=int(os.environ.get("BK_PORT", "8765")))
    ap.add_argument("--idle-ttl", type=int, default=int(os.environ.get("BK_IDLE_TTL", "1800")),
                    help="空闲会话自动回收秒数（0=关闭；默认 1800，与 bk.cmd / 文档一致）")
    args = ap.parse_args(argv)

    existing = _probe_health(args.port)
    if existing:
        if _already_running(args.port):
            print(f"browserkit daemon already running on port {args.port}; skip duplicate start", flush=True)
            return
        print(f"browserkit daemon on port {args.port} is incompatible (version={existing.get('version')!r}, "
              f"root={existing.get('root')!r}); refusing duplicate start. Run `bk stop` or restart via bk.", flush=True)
        return

    paths.ensure_dirs()
    try:
        ephemeral.cleanup_registered(active_names=[])
    except Exception as e:
        _warn_swallow("cleanup ephemeral profiles on startup", e)
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    LOOP = loop
    STOP_EVENT = asyncio.Event()
    CTRL_LOCK = asyncio.Lock()
    IDLE_TTL = max(0, int(args.idle_ttl or 0))

    try:
        httpd = QuietThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    except OSError as e:
        print(f"browserkit daemon cannot bind 127.0.0.1:{args.port}: {e}", flush=True)
        return
    httpd.daemon_threads = True
    DAEMON_TOKEN = secrets.token_urlsafe(32)
    write_token_file(DAEMON_TOKEN)
    paths.PID_FILE.write_text(str(os.getpid()), encoding="utf-8")
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    print(f"browserkit daemon listening on http://127.0.0.1:{args.port} (pid {os.getpid()}, idle_ttl={IDLE_TTL}s)", flush=True)
    try:
        journal.record_event("daemon_start", version=__version__, pid=os.getpid(), port=args.port,
                             idle_ttl=IDLE_TTL, journal_enabled=journal.enabled())
    except Exception as e:
        _warn_swallow("record daemon_start journal", e)

    async def _wait_stop():
        gc_task = asyncio.ensure_future(_gc_loop(IDLE_TTL)) if IDLE_TTL > 0 else None
        await STOP_EVENT.wait()
        if gc_task:
            gc_task.cancel()
        for name in list(SESSIONS.keys()):
            try:
                await handle_close({"profile": name, "reason": "shutdown"})
            except Exception as e:
                _warn_swallow(f"close session {name} on shutdown", e)

    try:
        loop.run_until_complete(_wait_stop())
    finally:
        try:
            journal.record_event("daemon_stop", version=__version__, pid=os.getpid(), port=args.port)
        except Exception as e:
            _warn_swallow("record daemon_stop journal", e)
        httpd.shutdown()
        httpd.server_close()
        try:
            paths.PID_FILE.unlink()
        except Exception as e:
            _warn_swallow("remove daemon pid file", e)


if __name__ == "__main__":
    main()
