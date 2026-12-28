"""Geodesic Route Memory（实验性功能 / experimental）：把每一次真实交互炼成最短路径。

注意：路线学习、轨迹蒸馏与多策略选择暂不完善，策略参数/统计结构/回执字段可能调整；
所有路线回执统一标注 ``experimental: true`` 与 ``stability: "experimental"``，默认策略为 ``ucb``。

核心闭环 / Loop
---------------
1. **上下文**：``intent + URL`` 过滤候选路线；路线按 host / path / regex 匹配。
2. **路径**：路线是一段参数化、可复用的声明式浏览器步骤（复用 ``batch`` 的 script 规格），
   不进入 LLM 上下文，直接存磁盘。
3. **结果**：执行后由独立校验器 ``verify`` 判定成功（不盲信单步 ok）。
4. **成本/奖励**：按耗时与步数归一化成本，成功得 ``1 - COST_WEIGHT * cost_norm``，失败得 0。
5. **在线学习（实验性）**：每条路线维护奖励/成本统计（平滑平均奖励 + 近期 EMA），
   默认用成本感知 UCB 选路，也可切换 thompson / epsilon_greedy / linucb / greedy 对比策略；
   失败路线自动降权，新路线获得探索机会；LinUCB 额外维护 6 维 URL 上下文线性统计。

边界 / Boundaries
-----------------
- 纯标准库 + 本地 JSON 文件，原子写入；不保存用户变量值（``--var`` 不落盘），不保存页面正文。
- 路线步骤不允许包含 ``open`` / ``close``（profile 生命周期由调用方管理）与 ``confirm``。
- 路线步骤是用户显式提供的步骤模板；不要在其中写死凭据，运行时变量用 ``${var}`` 传入。
- 路线学习整体标注为实验性功能，暂不保证跨版本参数/存储格式兼容。
"""
from __future__ import annotations

import copy
import hashlib
import json
import math
import os
import random
import re
import secrets
import tempfile
import threading
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Any
from urllib.parse import urlsplit

try:  # Windows 文件锁
    import msvcrt  # type: ignore
except ImportError:
    msvcrt = None
try:  # POSIX 文件锁
    import fcntl  # type: ignore
except ImportError:
    fcntl = None

from . import batch, paths

SCHEMA_VERSION = 1
ENV_ROUTES_PATH = "BK_ROUTES_PATH"
STORE_SUBDIR = "routes"
STORE_FILENAME = "routes.json"
MAX_ROUTES = 500
MAX_ID_LEN = 80
MAX_NAME_LEN = 80
MAX_INTENT_LEN = 64
MAX_STEPS_PER_ROUTE = 50
DEFAULT_MAX_SECONDS = 60.0
MAX_SECONDS_LIMIT = 600.0
DEFAULT_MAX_STEPS = 20
MAX_STEP_LIMIT = batch.MAX_STEPS
MAX_TEXT_CHECKS = 20
MAX_TOKEN_CHECKS = 10
MAX_PATTERN_LEN = 300

# 成本与奖励（MVP 在线学习超参数；全部可用 explain 输出审计）
DURATION_REF_MS = 30000.0   # 30s 记满耗时成本
STEPS_REF = 10.0             # 10 步记满步数成本
DURATION_WEIGHT = 0.65
STEPS_WEIGHT = 0.35
COST_WEIGHT = 0.45           # reward = 1 - COST_WEIGHT * cost_norm（成功时）
UCB_C = 0.25                 # 探索系数
PRIOR_REWARD = 0.5           # 新路线的先验平均奖励
PRIOR_WEIGHT = 2.0           # 先验伪样本数
EMA_ALPHA = 0.25             # 近期奖励/耗时指数滑动平均
LIFETIME_WEIGHT = 0.5        # 策略均值 = 0.5 * 长期均值 + 0.5 * EMA（适应站点漂移）

# 路线学习整体仍是实验性功能；对外回执/文档统一标注，避免被当作稳定能力依赖
ROUTE_LEARNING_EXPERIMENTAL = True
ROUTE_LEARNING_STABILITY = "experimental"
ROUTE_LEARNING_NOTE = (
    "实验性功能（experimental）：路线学习与策略选择仍在迭代，统计/特征/探索参数可能调整；"
    "默认 strategy=ucb，其余策略仅建议用于对比实验，暂不保证长期兼容。"
)
ENV_ROUTE_STRATEGY = "BK_ROUTE_STRATEGY"
DEFAULT_ROUTE_STRATEGY = "ucb"
STRATEGY_NAMES = ("ucb", "thompson", "epsilon_greedy", "linucb", "greedy")
STRATEGY_ALIASES = {
    "bandit": "ucb", "ucb1": "ucb", "cost_ucb": "ucb",
    "ts": "thompson", "thompson_sampling": "thompson",
    "eps": "epsilon_greedy", "epsilon": "epsilon_greedy", "epsilon-greedy": "epsilon_greedy",
    "lin_ucb": "linucb", "linear_ucb": "linucb",
    "best": "greedy", "exploit": "greedy",
}
EPSILON_EXPLORE = 0.10
THOMPSON_PRIOR_ALPHA = 1.0
THOMPSON_PRIOR_BETA = 1.0
LINUCB_DIM = 6
LINUCB_ALPHA = 0.30
LINUCB_PRIOR_LAMBDA = 1.0
STRATEGY_META = {
    "ucb": {
        "label": "成本感知 UCB",
        "kind": "contextual_bandit",
        "recommended": True,
        "experimental": True,
        "description": "奖励均值（长期+近期 EMA）加 UCB 探索奖励排序；失败降权，新路线自动获得探索机会。",
        "best_for": "当前最推荐：样本稀疏、单步反馈的路线选择场景，稳定、可解释、无需调参。",
    },
    "thompson": {
        "label": "Beta Thompson Sampling",
        "kind": "bayesian_bandit",
        "recommended": False,
        "experimental": True,
        "description": "用 Beta(成功+1, 失败+1) 采样成功率，再乘成本条件奖励；随机但探索更自然。",
        "best_for": "小样本、成功率波动大或需要概率探索时；相同 seed 可复现。",
    },
    "epsilon_greedy": {
        "label": "ε-Greedy",
        "kind": "bandit",
        "recommended": False,
        "experimental": True,
        "description": "以 1-ε 选当前奖励均值最高路线，以 ε（默认 10%）随机探索其他候选。",
        "best_for": "需要简单基线/强利用对比时；探索可能随机选中较差路线。",
    },
    "linucb": {
        "label": "LinUCB（URL 上下文特征）",
        "kind": "contextual_bandit",
        "recommended": False,
        "experimental": True,
        "description": "每条路线维护一个 6 维 URL/匹配特征线性 UCB 模型（λ=1.0, α=0.30），按上下文估计收益。",
        "best_for": "同 intent 下多 URL 子路径表现差异明显且样本足够时；小样本容易过拟合，实验性最强。",
    },
    "greedy": {
        "label": "Greedy（纯利用基线）",
        "kind": "baseline",
        "recommended": False,
        "experimental": True,
        "description": "始终选长期+近期奖励均值最高的路线，不做探索。",
        "best_for": "离线对比/验证奖励统计是否正确；不推荐长期使用，容易锁死在旧路线。",
    },
}
LEARNING_PATHS = [
    {"id": "explore", "name": "显式步骤探索", "description": "bk route run --steps-file 执行并独立 verify，成功后固化/更新路线"},
    {"id": "distill", "name": "成功轨迹蒸馏", "description": "bk route distill 从最近成功 batch/script 轨迹参数化并重放校验后固化"},
    {"id": "replay", "name": "路线复用反馈", "description": "bk route run 不带 steps 按所选策略选路执行，按独立 verify 回写奖励统计"},
]
_SAFE_ID_RE = re.compile(r"^[A-Za-z0-9_.:@-]{1,%d}$" % MAX_ID_LEN)
_VAR_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_TEMPLATE_RE = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")
RESERVED_VARS = ("u", "url", "id", "index")
TRACE_BUFFER_MAX = 40
TRACE_ID_LEN = 40
# P0 内存保护：成功轨迹缓存有界（TTL / 单条字节 / 总字节），蒸馏消费后立即移除
TRACE_TTL_SECONDS = 600.0
TRACE_MAX_BYTES = 256 * 1024
TRACE_TOTAL_BYTES = 8 * 1024 * 1024
DISTILL_UNSUPPORTED_ACTIONS = ("upload",)
_LOCK_GUARD = threading.Lock()
_PATH_LOCKS: dict[str, threading.RLock] = {}
_MATCH_KEYS = ("host", "path_prefix", "url_regex")
_VERIFY_KEYS = (
    "require_ok", "url_contains", "url_regex", "title_contains", "title_regex",
    "text_contains", "text_regex", "min_text_chars",
)


class RouteError(Exception):
    """带稳定错误码的路线错误。"""

    def __init__(self, code: str, message: str, hint: str = ""):
        super().__init__(message)
        self.code = code
        self.message = message
        self.hint = hint


def _now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def _as_int(value: Any, default: int, lo: int, hi: int) -> int:
    if isinstance(value, bool):
        return default
    try:
        n = int(value)
    except (TypeError, ValueError, OverflowError):
        return default
    return max(lo, min(hi, n))


def store_path() -> str:
    env = os.environ.get(ENV_ROUTES_PATH)
    if env:
        return env
    return str(paths.DATA_DIR / STORE_SUBDIR / STORE_FILENAME)


def _empty_doc() -> dict:
    return {"version": SCHEMA_VERSION, "routes": {}, "updated_at": _now_iso()}


def _identity_matrix(dim: int, lam: float) -> list[list[float]]:
    return [[float(lam) if i == j else 0.0 for j in range(dim)] for i in range(dim)]


def _default_linucb() -> dict:
    b = [0.0] * LINUCB_DIM
    b[0] = float(LINUCB_PRIOR_LAMBDA) * float(PRIOR_REWARD)
    return {"dim": LINUCB_DIM, "A": _identity_matrix(LINUCB_DIM, LINUCB_PRIOR_LAMBDA), "b": b}


def _normalize_linucb(raw: Any) -> dict:
    """归一化每条路线的 LinUCB 充分统计（A 矩阵 + b 向量）；损坏时回退默认先验。"""
    default = _default_linucb()
    if not isinstance(raw, dict):
        return default
    try:
        dim = int(raw.get("dim") or 0)
        if dim != LINUCB_DIM:
            return default
        A = raw.get("A")
        b = raw.get("b")
        if not (isinstance(A, list) and len(A) == dim and isinstance(b, list) and len(b) == dim):
            return default
        out_a: list[list[float]] = []
        for row in A:
            if not (isinstance(row, list) and len(row) == dim):
                return default
            vals = []
            for v in row:
                fv = float(v)
                if not math.isfinite(fv):
                    return default
                vals.append(round(fv, 6))
            out_a.append(vals)
        out_b = []
        for v in b:
            fv = float(v)
            if not math.isfinite(fv):
                return default
            out_b.append(round(fv, 6))
        return {"dim": dim, "A": out_a, "b": out_b}
    except (TypeError, ValueError, OverflowError):
        return default


def _normalize_stats(raw: Any) -> dict:
    raw = raw if isinstance(raw, dict) else {}
    trials = _as_int(raw.get("trials"), 0, 0, 10 ** 9)
    successes = _as_int(raw.get("successes"), 0, 0, trials)
    failures = _as_int(raw.get("failures"), 0, 0, trials)
    if successes + failures != trials:
        failures = max(0, trials - successes)
    stats = {
        "trials": trials,
        "successes": successes,
        "failures": failures,
        "sum_reward": float(raw.get("sum_reward") or 0.0),
        "sum_cost_norm": float(raw.get("sum_cost_norm") or 0.0),
        "ema_reward": float(raw.get("ema_reward") if raw.get("ema_reward") is not None else PRIOR_REWARD),
        "ema_cost_ms": float(raw.get("ema_cost_ms") or 0.0),
        "consecutive_failures": _as_int(raw.get("consecutive_failures"), 0, 0, 10 ** 9),
        "last_used_at": raw.get("last_used_at"),
        "last_ok": raw.get("last_ok"),
        "last_reward": raw.get("last_reward"),
        "last_cost_norm": raw.get("last_cost_norm"),
        "last_duration_ms": raw.get("last_duration_ms"),
        "last_steps": raw.get("last_steps"),
        "last_error": raw.get("last_error"),
        "linucb": _normalize_linucb(raw.get("linucb")),
    }
    return stats


def load_store(path: str | None = None) -> dict:
    """读取本地路线库；不存在返回空库，JSON 损坏则抛错（不静默覆盖）。"""
    p = path or store_path()
    if not os.path.exists(p):
        return _empty_doc()
    try:
        with open(p, "r", encoding="utf-8-sig") as f:
            doc = json.load(f)
    except Exception as e:  # noqa: BLE001
        raise RouteError("ROUTE_STORE_CORRUPT", f"路线库不是合法 JSON: {type(e).__name__}: {str(e)[:160]}",
                         f"检查或备份后删除损坏的路线库文件：{p}") from e
    if not isinstance(doc, dict) or not isinstance(doc.get("routes"), dict):
        raise RouteError("ROUTE_STORE_CORRUPT", "路线库结构无效（缺少 routes 对象）",
                         f"检查或备份后删除损坏的路线库文件：{p}")
    routes: dict[str, dict] = {}
    for rid, r in doc["routes"].items():
        if isinstance(rid, str) and isinstance(r, dict):
            r = dict(r)
            r["id"] = rid
            r["stats"] = _normalize_stats(r.get("stats"))
            routes[rid] = r
    return {"version": int(doc.get("version") or SCHEMA_VERSION), "routes": routes,
            "updated_at": doc.get("updated_at") or _now_iso()}


def save_store(doc: dict, path: str | None = None) -> str:
    """原子写入路线库（同目录临时文件 + os.replace）。"""
    p = path or store_path()
    parent = os.path.dirname(os.path.abspath(p))
    os.makedirs(parent, exist_ok=True)
    doc = dict(doc)
    doc["version"] = SCHEMA_VERSION
    doc["updated_at"] = _now_iso()
    fd, tmp = tempfile.mkstemp(prefix=".routes-", suffix=".tmp", dir=parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(doc, f, ensure_ascii=False, indent=2)
            f.write("\n")
        os.replace(tmp, p)
    finally:
        if os.path.exists(tmp):
            try:
                os.remove(tmp)
            except OSError:
                pass
    return p


def _thread_lock_for(path: str) -> threading.RLock:
    key = os.path.normcase(os.path.abspath(path))
    with _LOCK_GUARD:
        lk = _PATH_LOCKS.get(key)
        if lk is None:
            lk = threading.RLock()
            _PATH_LOCKS[key] = lk
        return lk


@contextmanager
def store_lock(path: str | None = None, timeout: float = 10.0):
    """路线库写锁：进程内 RLock + 跨进程文件锁（msvcrt / flock）。

    只包住「读-改-写」临界区，绝不在浏览器执行期间持锁。锁文件为 ``<routes>.lock``，保留不删，
    避免删锁文件与另一次打开之间产生竞态。
    """
    p = path or store_path()
    parent = os.path.dirname(os.path.abspath(p))
    os.makedirs(parent, exist_ok=True)
    tlock = _thread_lock_for(p)
    if not tlock.acquire(timeout=max(0.0, float(timeout))):
        raise RouteError("ROUTE_STORE_BUSY", f"路线库被占用超过 {timeout:.1f}s", "稍后重试；或检查是否有卡住的写入进程。")
    fd = None
    locked = False
    try:
        lock_path = p + ".lock"
        fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
        if os.fstat(fd).st_size == 0:
            os.write(fd, b"\0")
        deadline = time.monotonic() + max(0.0, float(timeout))
        while True:
            try:
                if msvcrt is not None:
                    os.lseek(fd, 0, os.SEEK_SET)
                    msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
                elif fcntl is not None:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                locked = True
                break
            except OSError:
                if time.monotonic() >= deadline:
                    raise RouteError("ROUTE_STORE_BUSY", f"路线库被占用超过 {timeout:.1f}s",
                                     "稍后重试；或检查是否有卡住的写入进程。")
                time.sleep(0.03)
        yield p
    finally:
        try:
            if fd is not None and locked:
                if msvcrt is not None:
                    os.lseek(fd, 0, os.SEEK_SET)
                    msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
                elif fcntl is not None:
                    fcntl.flock(fd, fcntl.LOCK_UN)
        except OSError:
            pass
        finally:
            if fd is not None:
                try:
                    os.close(fd)
                except OSError:
                    pass
            tlock.release()


def _clean_str(value: Any, limit: int) -> str:
    if not isinstance(value, str):
        return ""
    out = "".join(ch for ch in value.strip() if ch >= " " and ch != "\x7f")
    return out[:limit]


def normalize_intent(value: Any) -> str:
    intent = _clean_str(value, MAX_INTENT_LEN)
    if not intent:
        raise RouteError("ROUTE_INVALID", "intent 必须是非空字符串（≤64 字符）",
                         "例：--intent pricecrawl 或 --intent login-check")
    return intent


def normalize_id(value: Any) -> str:
    rid = _clean_str(value, MAX_ID_LEN)
    if not rid or not _SAFE_ID_RE.match(rid):
        raise RouteError("ROUTE_INVALID_ID", "route id 只能含字母/数字/下划线/点/冒号/@/-，且 ≤80 字符",
                         "省略 --route-id 可自动生成；或使用如 pricecrawl@example.com")
    return rid


def make_route_id(intent: Any, host: Any = "", path_prefix: Any = "") -> str:
    """根据 intent + host (+ path) 生成稳定可读 id；非 ASCII 时追加短哈希避免碰撞。"""
    intent_s = normalize_intent(intent)
    host_s = _clean_str(host, 120).lower()
    prefix = _clean_str(path_prefix, 80)
    raw = f"{intent_s}@{host_s or 'any'}"
    if prefix and prefix != "/":
        raw += ":" + prefix.strip("/")
    slug = re.sub(r"[^a-z0-9_.@:-]+", "-", raw.lower()).strip("-")
    if not slug:
        slug = "route"
    if re.search(r"[^a-z0-9_.@:-]", raw.lower()):
        slug = f"{slug[:MAX_ID_LEN - 9]}-{hashlib.sha1(raw.encode('utf-8')).hexdigest()[:8]}"
    return slug[:MAX_ID_LEN]


def normalize_match(raw: Any) -> dict:
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise RouteError("ROUTE_INVALID", "match 必须是对象")
    unknown = sorted(str(k) for k in raw if k not in _MATCH_KEYS)
    if unknown:
        raise RouteError("ROUTE_INVALID", f"match 含未知字段: {', '.join(unknown)}")
    out: dict[str, Any] = {}
    host = raw.get("host")
    if host is not None:
        host = _clean_str(host, 255).lower()
        if not host:
            raise RouteError("ROUTE_INVALID", "match.host 必须是非空字符串")
        out["host"] = host
    prefix = raw.get("path_prefix")
    if prefix is not None:
        prefix = _clean_str(prefix, 300)
        if prefix and not prefix.startswith("/"):
            prefix = "/" + prefix
        out["path_prefix"] = prefix
    pattern = raw.get("url_regex")
    if pattern is not None:
        pattern = _clean_str(pattern, MAX_PATTERN_LEN)
        try:
            re.compile(pattern)
        except re.error as e:
            raise RouteError("ROUTE_INVALID", f"match.url_regex 不是合法正则: {e}") from e
        out["url_regex"] = pattern
    return out


def _str_list(value: Any, field: str, limit: int) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, list) or len(value) > limit:
        raise RouteError("ROUTE_INVALID", f"verify.{field} 必须是不超过 {limit} 项的字符串（或字符串数组）")
    out = []
    for item in value:
        s = _clean_str(item, MAX_PATTERN_LEN)
        if not s:
            raise RouteError("ROUTE_INVALID", f"verify.{field} 不能包含空字符串")
        out.append(s)
    return out


def normalize_verify(raw: Any) -> dict:
    """校验并归一化独立成功校验器。"""
    if raw is None:
        raw = {}
    if not isinstance(raw, dict):
        raise RouteError("ROUTE_INVALID", "verify 必须是对象")
    unknown = sorted(str(k) for k in raw if k not in _VERIFY_KEYS)
    if unknown:
        raise RouteError("ROUTE_INVALID", f"verify 含未知字段: {', '.join(unknown)}")
    require_ok = raw.get("require_ok", True)
    if not isinstance(require_ok, bool):
        raise RouteError("ROUTE_INVALID", "verify.require_ok 必须是布尔值")
    out: dict[str, Any] = {"require_ok": require_ok}
    for key in ("url_contains", "title_contains", "text_contains"):
        vals = _str_list(raw.get(key), key, MAX_TEXT_CHECKS)
        if vals:
            out[key] = vals
    for key in ("url_regex", "title_regex", "text_regex"):
        val = raw.get(key)
        if val is None:
            continue
        val = _clean_str(val, MAX_PATTERN_LEN)
        if not val:
            raise RouteError("ROUTE_INVALID", f"verify.{key} 必须是非空正则")
        try:
            re.compile(val)
        except re.error as e:
            raise RouteError("ROUTE_INVALID", f"verify.{key} 不是合法正则: {e}") from e
        out[key] = val
    if raw.get("min_text_chars") is not None:
        n = _as_int(raw.get("min_text_chars"), -1, -1, 10_000_000)
        if n < 0:
            raise RouteError("ROUTE_INVALID", "verify.min_text_chars 必须是非负整数")
        out["min_text_chars"] = n
    return out


def validate_steps(steps: Any, *, max_seconds: float, max_steps: int) -> dict:
    """用 batch/script 同一套白名单校验步骤；不允许 open/close。"""
    spec = {
        "version": 1,
        "mode": batch.MODE_SCRIPT,
        "name": "route-validate",
        "profile": "route-validate",
        "on_error": "stop",
        "compact": True,
        "max_seconds": max_seconds,
        "max_steps": max_steps,
        "vars": {"u": "https://example.com/", "url": "https://example.com/", "id": "route-validate", "index": 0},
        "steps": steps,
    }
    v = batch.validate_spec(spec, profile="route-validate", mode=batch.MODE_SCRIPT,
                            compact=True, on_error="stop", max_seconds=max_seconds, max_steps=max_steps)
    if not v.get("ok"):
        return {"ok": False, "errors": list(v.get("errors") or ["步骤无效"])[:20], "plan": None}
    plan = v.get("plan") or {}
    actions = [str(a) for a in (plan.get("actions") or []) if isinstance(a, str)]
    bad = sorted({a for a in actions if a in ("open", "close")})
    if bad:
        return {"ok": False, "errors": [f"路线步骤不允许包含 {', '.join(bad)}（profile 生命周期由调用方管理）"],
                "plan": None}
    return {"ok": True, "errors": [], "plan": plan}


def normalize_route(raw: Any, *, existing: dict | None = None) -> dict:
    """校验并归一化单条路线（保留已有 stats / created_at / revision）。"""
    if not isinstance(raw, dict):
        raise RouteError("ROUTE_INVALID", "路线必须是 JSON 对象")
    rid = normalize_id(raw.get("id"))
    intent = normalize_intent(raw.get("intent"))
    name = _clean_str(raw.get("name"), MAX_NAME_LEN) or f"{intent}"
    description = _clean_str(raw.get("description"), 400)
    match = normalize_match(raw.get("match"))
    verify = normalize_verify(raw.get("verify"))
    max_seconds_raw = raw.get("max_seconds", DEFAULT_MAX_SECONDS)
    try:
        max_seconds = float(max_seconds_raw)
    except Exception:
        max_seconds = -1.0
    if not math.isfinite(max_seconds) or max_seconds <= 0 or max_seconds > MAX_SECONDS_LIMIT:
        raise RouteError("ROUTE_INVALID", f"max_seconds 必须是 (0, {int(MAX_SECONDS_LIMIT)}] 的数字")
    max_steps = _as_int(raw.get("max_steps", DEFAULT_MAX_STEPS), -1, -1, MAX_STEP_LIMIT)
    if max_steps < 1:
        raise RouteError("ROUTE_INVALID", f"max_steps 必须是 1–{MAX_STEP_LIMIT} 的整数")
    steps = raw.get("steps")
    if not isinstance(steps, list) or not steps:
        raise RouteError("ROUTE_INVALID", "路线 steps 必须是非空数组")
    if len(steps) > MAX_STEPS_PER_ROUTE:
        raise RouteError("ROUTE_INVALID", f"路线 steps 节点数不能超过 {MAX_STEPS_PER_ROUTE}")
    sv = validate_steps(steps, max_seconds=max_seconds, max_steps=max_steps)
    if not sv["ok"]:
        raise RouteError("ROUTE_STEPS_INVALID", "路线步骤校验失败: " + "; ".join(sv["errors"][:3]),
                         "路线步骤复用 bk batch/script 的 JSON 步骤格式；不可包含 open/close/confirm。")
    now = _now_iso()
    prev_source = existing.get("source") if isinstance(existing, dict) else None
    prev_rev = _as_int(existing.get("revision"), 0, 0, 10 ** 9) if isinstance(existing, dict) else 0
    same_steps = bool(existing and existing.get("steps") == steps and existing.get("verify") == verify
                      and existing.get("match") == match)
    route = {
        "id": rid,
        "intent": intent,
        "name": name,
        "description": description,
        "match": match,
        "steps": copy.deepcopy(steps),
        "verify": verify,
        "max_seconds": float(max_seconds),
        "max_steps": int(max_steps),
        "source": _clean_str(raw.get("source"), 20) or prev_source or "learned",
        "created_at": (existing or {}).get("created_at") or now,
        "updated_at": now,
        "revision": prev_rev if same_steps else prev_rev + 1,
        "stats": _normalize_stats((existing or {}).get("stats")),
    }
    return route


def match_url(route: dict, url: str) -> bool:
    """检查一条路线是否匹配该 URL（host / path_prefix / url_regex）。"""
    m = route.get("match") or {}
    parts = urlsplit(str(url or ""))
    host = (parts.hostname or "").lower()
    want_host = str(m.get("host") or "").lower()
    if want_host:
        if want_host.startswith("*."):
            suffix = want_host[1:]
            if not host.endswith(suffix):
                return False
        elif host != want_host:
            return False
    prefix = str(m.get("path_prefix") or "")
    if prefix:
        path = parts.path or "/"
        if not path.startswith(prefix):
            return False
    pattern = m.get("url_regex")
    if pattern:
        try:
            if not re.search(pattern, str(url)):
                return False
        except re.error:
            return False
    return True


def match_specificity(route: dict) -> int:
    m = route.get("match") or {}
    score = 0
    if m.get("host"):
        score += 2
    if m.get("path_prefix"):
        score += 1
    if m.get("url_regex"):
        score += 2
    return score


def matching_routes(doc: dict, intent: str, url: str) -> list[dict]:
    want = str(intent or "").strip().casefold()
    out = []
    for route in (doc.get("routes") or {}).values():
        if str(route.get("intent") or "").strip().casefold() != want:
            continue
        if match_url(route, url):
            out.append(route)
    return out


def normalize_strategy(raw: Any = None, *, default: str | None = None) -> str:
    """归一化路线学习策略名；请求 > default > 环境变量 BK_ROUTE_STRATEGY > ucb。"""
    val = raw
    if val is None or (isinstance(val, str) and not val.strip()):
        val = default if default is not None else (os.environ.get(ENV_ROUTE_STRATEGY) or DEFAULT_ROUTE_STRATEGY)
    key = str(val).strip().lower().replace(" ", "_")
    key = STRATEGY_ALIASES.get(key, key)
    if key not in STRATEGY_META:
        raise RouteError(
            "ROUTE_BAD_STRATEGY",
            f"未知路线学习策略: {raw!r}",
            "可用策略：ucb（默认，最推荐）/ thompson / epsilon_greedy / linucb / greedy；bk route strategies 查看说明。",
        )
    return key


def strategies_info() -> dict:
    """列出实验性路线学习策略与学习路径（供 CLI/MCP/daemon 自描述）。"""
    items = []
    for name in STRATEGY_NAMES:
        meta = STRATEGY_META[name]
        item = {"id": name, **meta}
        if name == "epsilon_greedy":
            item["params"] = {"epsilon": EPSILON_EXPLORE}
        elif name == "thompson":
            item["params"] = {"prior_alpha": THOMPSON_PRIOR_ALPHA, "prior_beta": THOMPSON_PRIOR_BETA}
        elif name == "linucb":
            item["params"] = {"dim": LINUCB_DIM, "alpha": LINUCB_ALPHA, "prior_lambda": LINUCB_PRIOR_LAMBDA}
        items.append(item)
    return {
        "ok": True, "mode": "route", "action": "strategies",
        "experimental": True, "stability": ROUTE_LEARNING_STABILITY,
        "experimental_note": ROUTE_LEARNING_NOTE,
        "default_strategy": DEFAULT_ROUTE_STRATEGY,
        "recommended": DEFAULT_ROUTE_STRATEGY,
        "strategy_names": list(STRATEGY_NAMES),
        "strategies": items,
        "learning_paths": copy.deepcopy(LEARNING_PATHS),
        "hint": ("当前最推荐 ucb（成本感知 UCB，稳定可解释）；其余为实验性对比策略。"
                 "用 bk route explain/run --strategy <name> 切换，同一请求可加 --seed 复现随机策略；"
                 "用 bk route evaluate 做离线/模拟评估，用 bk route assign 做确定性在线 A/B 分流。"),
    }


def evaluate_routes(req: dict | None = None, *, path: str | None = None) -> dict:
    """实验性路线策略离线评估（DM/IPS/SNIPS/DR 或候选结果模拟回放 + CI/显著性）。"""
    from . import route_eval
    return route_eval.evaluate(req or {}, store_path=path)


def assign_variant(req: dict | None = None) -> dict:
    """实验性在线 A/B 确定性分流：按 unit 哈希稳定分配策略。"""
    from . import route_eval
    return route_eval.assign_variant(req or {})


def log_run_decision(store_path: str | None, *, intent: str, url: str, route_id: str,
                     strategy: str, verified: bool, reward: float, cost: dict | None,
                     selection: dict | None = None, route_id_forced: bool = False) -> dict | None:
    """route run 复用后记录决策日志（best-effort；日志失败不影响执行结果）。"""
    try:
        from . import route_eval
        return route_eval.record_decision(
            store_path=store_path, intent=intent, url=url, route_id=route_id,
            strategy=strategy, verified=verified, reward=reward, cost=cost,
            selection=selection, route_id_forced=route_id_forced)
    except Exception:  # noqa: BLE001
        return None


def mark_experimental(out: Any, strategy: Any = None) -> Any:
    """统一标注路线学习为实验性功能（不覆盖已有字段）。"""
    if not isinstance(out, dict):
        return out
    out.setdefault("experimental", True)
    out.setdefault("stability", ROUTE_LEARNING_STABILITY)
    out.setdefault("experimental_note", ROUTE_LEARNING_NOTE)
    if strategy is not None:
        try:
            out.setdefault("learning_strategy", normalize_strategy(strategy))
        except RouteError:
            pass
    return out


def _linucb_features(route_obj: dict, context: dict | None = None) -> list[float]:
    """6 维上下文特征：偏置、匹配特异度、HTTPS、路径深度、host 长度、URL 长度。"""
    ctx = context if isinstance(context, dict) else {}
    url = str(ctx.get("url") or "")
    parts = urlsplit(url)
    spec = min(1.0, max(0.0, float(match_specificity(route_obj)) / 5.0))
    https = 1.0 if parts.scheme.lower() == "https" else 0.0
    path = parts.path or "/"
    depth = min(1.0, max(0, path.count("/") - 1) / 4.0)
    host_len = min(1.0, len(parts.hostname or "") / 40.0)
    url_len = min(1.0, len(url) / 120.0)
    return [1.0, spec, https, depth, host_len, url_len]


def _solve_linear(a: list[list[float]], b: list[float]) -> list[float] | None:
    """高斯消元求解 A x = b（纯标准库，矩阵很小）；奇异返回 None。"""
    try:
        n = len(b)
        m = [[float(a[i][j]) for j in range(n)] + [float(b[i])] for i in range(n)]
        for col in range(n):
            pivot = max(range(col, n), key=lambda r: abs(m[r][col]))
            if abs(m[pivot][col]) < 1e-12:
                return None
            if pivot != col:
                m[col], m[pivot] = m[pivot], m[col]
            pv = m[col][col]
            for r in range(col + 1, n):
                factor = m[r][col] / pv
                if factor:
                    for c in range(col, n + 1):
                        m[r][c] -= factor * m[col][c]
        x = [0.0] * n
        for i in range(n - 1, -1, -1):
            total = m[i][n] - sum(m[i][j] * x[j] for j in range(i + 1, n))
            x[i] = total / m[i][i]
        return x if all(math.isfinite(v) for v in x) else None
    except Exception:  # noqa: BLE001
        return None


def _linucb_eval(route_obj: dict, stats: dict, context: dict | None) -> dict:
    x = _linucb_features(route_obj, context)
    state = _normalize_linucb(stats.get("linucb"))
    A = state["A"]
    b = state["b"]
    theta = _solve_linear(A, b)
    if theta is None:
        theta = [PRIOR_REWARD] + [0.0] * (LINUCB_DIM - 1)
    mean = sum(theta[i] * x[i] for i in range(LINUCB_DIM))
    inv_x = _solve_linear(A, x)
    if inv_x is None:
        inv_x = [v / max(1e-9, LINUCB_PRIOR_LAMBDA) for v in x]
    var = max(0.0, sum(x[i] * inv_x[i] for i in range(LINUCB_DIM)))
    bonus = LINUCB_ALPHA * math.sqrt(var)
    return {
        "score": round(mean + bonus, 6),
        "linucb_mean": round(mean, 6),
        "explore_bonus": round(bonus, 6),
        "linucb_alpha": LINUCB_ALPHA,
        "linucb_dim": LINUCB_DIM,
        "linucb_features": [round(v, 6) for v in x],
    }


def _update_linucb_stats(stats: dict, route_obj: dict, context: dict | None, reward: float) -> None:
    """用一次真实反馈更新该路线的 LinUCB 充分统计：A += x x^T, b += r x。"""
    x = _linucb_features(route_obj, context)
    state = _normalize_linucb(stats.get("linucb"))
    A = [row[:] for row in state["A"]]
    b = list(state["b"])
    for i in range(LINUCB_DIM):
        for j in range(LINUCB_DIM):
            A[i][j] = round(A[i][j] + x[i] * x[j], 6)
        b[i] = round(b[i] + float(reward) * x[i], 6)
    stats["linucb"] = {"dim": LINUCB_DIM, "A": A, "b": b}


def policy_explain(route: dict, total_trials: int, *, strategy: str | None = None,
                   context: dict | None = None, rng: Any = None) -> dict:
    """计算一条路线的策略分数与可审计分解（支持 ucb/thompson/epsilon_greedy/linucb/greedy）。"""
    strat = normalize_strategy(strategy)
    s = _normalize_stats(route.get("stats"))
    n = s["trials"]
    lifetime = (s["sum_reward"] + PRIOR_REWARD * PRIOR_WEIGHT) / (n + PRIOR_WEIGHT)
    recent = s["ema_reward"] if n > 0 else PRIOR_REWARD
    mean_reward = LIFETIME_WEIGHT * lifetime + (1.0 - LIFETIME_WEIGHT) * recent
    mean_cost_norm = (s["sum_cost_norm"] + 0.5 * PRIOR_WEIGHT) / (n + PRIOR_WEIGHT)
    explore = UCB_C * math.sqrt(math.log(max(2, total_trials) + 2.0) / (n + 1.0))
    success_rate = (s["successes"] + 1.0) / (n + 2.0)
    out = {
        "strategy": strat,
        "strategy_label": STRATEGY_META[strat]["label"],
        "experimental": True,
        "score": round(mean_reward, 6),
        "mean_reward": round(mean_reward, 6),
        "lifetime_mean_reward": round(lifetime, 6),
        "recent_ema_reward": round(recent, 6),
        "explore_bonus": 0.0,
        "mean_cost_norm": round(mean_cost_norm, 6),
        "smoothed_success_rate": round(success_rate, 6),
        "total_trials_for_explore": int(total_trials),
    }
    if strat == "ucb":
        out["score"] = round(mean_reward + explore, 6)
        out["explore_bonus"] = round(explore, 6)
    elif strat == "greedy":
        out["score"] = round(mean_reward, 6)
        out["explore_bonus"] = 0.0
    elif strat == "epsilon_greedy":
        out["score"] = round(mean_reward, 6)
        out["explore_bonus"] = 0.0
        out["epsilon"] = EPSILON_EXPLORE
        out["explore_choice"] = False
    elif strat == "thompson":
        rr = rng if rng is not None else random
        alpha = s["successes"] + THOMPSON_PRIOR_ALPHA
        beta = s["failures"] + THOMPSON_PRIOR_BETA
        sampled = float(rr.betavariate(alpha, beta))
        conditional = max(0.0, 1.0 - COST_WEIGHT * mean_cost_norm)
        out["score"] = round(sampled * conditional, 6)
        out["explore_bonus"] = 0.0
        out["posterior_alpha"] = round(alpha, 6)
        out["posterior_beta"] = round(beta, 6)
        out["sampled_success_rate"] = round(sampled, 6)
        out["conditional_reward"] = round(conditional, 6)
    elif strat == "linucb":
        lp = _linucb_eval(route, s, context)
        out["score"] = lp["score"]
        out["explore_bonus"] = lp["explore_bonus"]
        out["linucb_mean"] = lp["linucb_mean"]
        out["linucb_alpha"] = lp["linucb_alpha"]
        out["linucb_dim"] = lp["linucb_dim"]
        out["linucb_features"] = lp["linucb_features"]
    return out


def _domain_trials(doc: dict, intent: str) -> int:
    want = str(intent or "").strip().casefold()
    total = 0
    for route in (doc.get("routes") or {}).values():
        if str(route.get("intent") or "").strip().casefold() == want:
            total += _normalize_stats(route.get("stats"))["trials"]
    return total


def route_summary(route: dict, total_trials: int | None = None, *, include_steps: bool = False,
                  strategy: str | None = None, context: dict | None = None) -> dict:
    intent = route.get("intent") or ""
    total = int(total_trials if total_trials is not None else 0)
    strat = normalize_strategy(strategy)
    policy = policy_explain(route, total, strategy=strat, context=context)
    stats = _normalize_stats(route.get("stats"))
    out: dict[str, Any] = {
        "id": route.get("id"),
        "intent": intent,
        "name": route.get("name"),
        "match": copy.deepcopy(route.get("match") or {}),
        "verify": copy.deepcopy(route.get("verify") or {}),
        "max_seconds": route.get("max_seconds"),
        "max_steps": route.get("max_steps"),
        "source": route.get("source"),
        "revision": route.get("revision", 1),
        "updated_at": route.get("updated_at"),
        "stats": stats,
        "policy": policy,
        "experimental": True,
        "stability": ROUTE_LEARNING_STABILITY,
        "learning_strategy": strat,
    }
    if include_steps:
        out["steps"] = copy.deepcopy(route.get("steps") or [])
        out["created_at"] = route.get("created_at")
        out["description"] = route.get("description", "")
    return out


def select_route(doc: dict, intent: str, url: str, *, route_id: str | None = None,
                 strategy: str | None = None, seed: Any = None) -> dict:
    """按上下文选择最佳路线；返回选中路线与完整候选排序（可审计策略分数）。"""
    strat = normalize_strategy(strategy)
    rng = random.Random(seed) if seed is not None else random
    context = {"intent": intent, "url": url}
    all_routes = doc.get("routes") or {}
    if route_id:
        rid = normalize_id(route_id)
        route = all_routes.get(rid)
        if not route:
            raise RouteError("ROUTE_NOT_FOUND", f"找不到路线: {rid}",
                             "bk route list 查看已有路线；或省略 --route-id 让策略自动选择。")
        if str(route.get("intent") or "").casefold() != str(intent or "").strip().casefold():
            raise RouteError("ROUTE_INTENT_MISMATCH",
                             f"路线 {rid} 的 intent 是 {route.get('intent')!r}，与请求的 {intent!r} 不一致",
                             "检查 --intent；或省略 --route-id。")
        total = _domain_trials(doc, intent)
        ranked = [{"route": route, "policy": policy_explain(route, total, strategy=strat,
                                                            context=context, rng=rng)}]
    else:
        candidates = matching_routes(doc, intent, url)
        total = _domain_trials(doc, intent)
        ranked = [{"route": r, "policy": policy_explain(r, total, strategy=strat,
                                                        context=context, rng=rng)} for r in candidates]
        ranked.sort(key=lambda x: (-x["policy"]["score"], -match_specificity(x["route"]),
                                   str(x["route"].get("id") or "")))
    if not ranked:
        return mark_experimental({"selected": None, "route": None, "policy": None, "candidates": [],
                                  "url": url, "intent": intent, "strategy": strat}, strat)
    explore_choice = False
    if not route_id and strat == "epsilon_greedy":
        if rng.random() < float(EPSILON_EXPLORE):
            explore_choice = True
            pick = rng.randrange(len(ranked))
            ranked = [ranked[pick]] + [x for i, x in enumerate(ranked) if i != pick]
        ranked[0]["policy"]["explore_choice"] = explore_choice
    top = ranked[0]
    if strat == "epsilon_greedy":
        top["policy"]["explore_choice"] = explore_choice
    cand_out = []
    for item in ranked[:10]:
        r = item["route"]
        cand_out.append({
            "id": r.get("id"), "name": r.get("name"), "source": r.get("source"),
            "specificity": match_specificity(r), "policy": item["policy"],
        })
    out = {
        "selected": top["route"].get("id"),
        "route": top["route"],
        "policy": top["policy"],
        "candidates": cand_out,
        "intent": intent,
        "url": url,
        "strategy": strat,
        "explore_choice": explore_choice if strat == "epsilon_greedy" else None,
    }
    return mark_experimental(out, strat)


def _result_url_title_text(res: dict) -> tuple[str, str, str]:
    steps = res.get("steps") if isinstance(res.get("steps"), list) else []
    texts: list[str] = []
    url = ""
    title = ""
    for st in steps:
        if not isinstance(st, dict):
            continue
        t = st.get("text")
        if isinstance(t, str) and t:
            texts.append(t)
        for key, target in (("url", "url"), ("title", "title")):
            val = st.get(key)
            if isinstance(val, str) and val.strip():
                if target == "url":
                    url = val
                else:
                    title = val
    if isinstance(res.get("url"), str) and res["url"].strip():
        url = res["url"]
    if isinstance(res.get("title"), str) and res["title"].strip():
        title = res["title"]
    return url, title, "\n".join(texts)


def verify_result(verify: Any, res: Any) -> dict:
    """独立校验器：不盲信总 ok，按配置检查 URL/标题/正文/最小长度。"""
    v = normalize_verify(verify or {})
    if not isinstance(res, dict):
        return {"ok": False, "batch_ok": False, "checks": [{"name": "batch_result", "ok": False}],
                "reason": "batch_result_not_object"}
    checks: list[dict] = []
    batch_ok = bool(res.get("ok"))
    if v.get("require_ok", True):
        checks.append({"name": "batch_ok", "ok": batch_ok})
    url, title, text = _result_url_title_text(res)
    for key, haystack, label in (("url_contains", url, "url_contains"),
                                 ("title_contains", title, "title_contains"),
                                 ("text_contains", text, "text_contains")):
        for needle in v.get(key) or []:
            checks.append({"name": label, "ok": needle in haystack, "value_chars": len(needle)})
    for key, haystack, label in (("url_regex", url, "url_regex"),
                                 ("title_regex", title, "title_regex"),
                                 ("text_regex", text, "text_regex")):
        pat = v.get(key)
        if pat:
            try:
                ok = re.search(pat, haystack) is not None
            except re.error:
                ok = False
            checks.append({"name": label, "ok": ok})
    if v.get("min_text_chars") is not None:
        checks.append({"name": "min_text_chars", "ok": len(text) >= int(v["min_text_chars"]),
                       "actual": len(text)})
    if not checks:
        checks.append({"name": "batch_ok", "ok": batch_ok})
    failed = [c["name"] for c in checks if not c.get("ok")]
    return {
        "ok": len(failed) == 0,
        "batch_ok": batch_ok,
        "batch_code": res.get("code"),
        "checks": checks,
        "reason": "all_checks_passed" if not failed else "failed: " + ", ".join(failed),
    }


def compute_cost(res: Any) -> dict:
    """按耗时与步数计算归一化成本 [0,1]；缺失值按 0 处理并由 duration/executed 兜底。"""
    res = res if isinstance(res, dict) else {}
    try:
        dur_ms = max(0.0, float(res.get("duration_ms") or 0.0))
    except Exception:
        dur_ms = 0.0
    steps = 0
    if isinstance(res.get("steps"), list):
        steps = sum(1 for st in res["steps"] if isinstance(st, dict) and not st.get("skipped"))
    if steps == 0:
        steps = _as_int(res.get("executed"), 0, 0, 10 ** 9)
    dur_norm = min(1.0, dur_ms / DURATION_REF_MS)
    steps_norm = min(1.0, float(steps) / STEPS_REF)
    cost_norm = max(0.0, min(1.0, DURATION_WEIGHT * dur_norm + STEPS_WEIGHT * steps_norm))
    reward = max(0.0, 1.0 - COST_WEIGHT * cost_norm)
    return {
        "duration_ms": round(dur_ms, 1),
        "steps": int(steps),
        "duration_norm": round(dur_norm, 6),
        "steps_norm": round(steps_norm, 6),
        "cost_norm": round(cost_norm, 6),
        "success_reward": round(reward, 6),
    }


def update_stats(route: dict, *, verified: bool, cost: dict, error: str | None = None,
                 context: dict | None = None) -> dict:
    """把一次真实结果写入路线统计（原地修改并返回新 stats）；携带 context 时同步更新 LinUCB 充分统计。"""
    s = _normalize_stats(route.get("stats"))
    n = s["trials"]
    reward = float(cost.get("success_reward") or 0.0) if verified else 0.0
    cost_norm = float(cost.get("cost_norm") or 0.0)
    dur_ms = float(cost.get("duration_ms") or 0.0)
    steps = int(cost.get("steps") or 0)
    s["trials"] = n + 1
    s["successes"] += 1 if verified else 0
    s["failures"] += 0 if verified else 1
    s["sum_reward"] = round(float(s["sum_reward"]) + reward, 6)
    s["sum_cost_norm"] = round(float(s["sum_cost_norm"]) + cost_norm, 6)
    if n == 0:
        s["ema_reward"] = reward
        s["ema_cost_ms"] = dur_ms
    else:
        s["ema_reward"] = round(EMA_ALPHA * reward + (1.0 - EMA_ALPHA) * float(s["ema_reward"]), 6)
        s["ema_cost_ms"] = round(EMA_ALPHA * dur_ms + (1.0 - EMA_ALPHA) * float(s["ema_cost_ms"]), 2)
    s["consecutive_failures"] = 0 if verified else int(s["consecutive_failures"]) + 1
    s["last_used_at"] = _now_iso()
    s["last_ok"] = bool(verified)
    s["last_reward"] = round(reward, 6)
    s["last_cost_norm"] = round(cost_norm, 6)
    s["last_duration_ms"] = round(dur_ms, 1)
    s["last_steps"] = steps
    s["last_error"] = None if verified else _clean_str(error, 160) or "verification_failed"
    if isinstance(context, dict):
        try:
            _update_linucb_stats(s, route, context, reward)
        except Exception:  # noqa: BLE001
            pass
    route["stats"] = s
    return s


def execute_vars(url: str, route_id: str, extra: dict | None = None) -> dict:
    """构造一次执行的变量作用域：保留变量不可被覆盖。"""
    out = copy.deepcopy(extra or {})
    out["u"] = url
    out["url"] = url
    out["id"] = route_id
    out["index"] = 0
    return out


def batch_spec_for_route(route: dict, *, profile: str, url: str, extra_vars: dict | None = None,
                         compact: bool = True) -> dict:
    rid = str(route.get("id") or "route")
    return {
        "version": 1,
        "mode": batch.MODE_SCRIPT,
        "name": f"route:{rid}"[:batch.MAX_NAME_LEN],
        "profile": profile,
        "on_error": "stop",
        "compact": bool(compact),
        "max_seconds": float(route.get("max_seconds") or DEFAULT_MAX_SECONDS),
        "max_steps": int(route.get("max_steps") or DEFAULT_MAX_STEPS),
        "vars": execute_vars(url, rid, extra_vars),
        "steps": copy.deepcopy(route.get("steps") or []),
    }


def validate_batch_spec(spec: dict) -> dict:
    return batch.validate_spec(spec, profile=spec.get("profile") or "default", mode=batch.MODE_SCRIPT,
                               compact=bool(spec.get("compact", True)), on_error="stop",
                               max_seconds=spec.get("max_seconds"), max_steps=spec.get("max_steps"))


def remove_route(doc: dict, route_id: str) -> dict:
    rid = normalize_id(route_id)
    if rid not in (doc.get("routes") or {}):
        raise RouteError("ROUTE_NOT_FOUND", f"找不到路线: {rid}")
    removed = doc["routes"].pop(rid)
    return removed


def reset_stats(route: dict) -> dict:
    route["stats"] = _normalize_stats({})
    route["updated_at"] = _now_iso()
    return route["stats"]


# ---------------------------------------------------------------------------
# 统一执行引擎（CLI / daemon / MCP / pipeline 共用）
# ---------------------------------------------------------------------------

def normalize_vars(raw: Any) -> dict:
    """校验本次运行时变量：合法变量名、不可覆盖保留变量、必须可 JSON 序列化。"""
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise RouteError("ROUTE_BAD_VAR", "vars 必须是 JSON 对象", "例：{\"sku\":\"A1\"}")
    out: dict[str, Any] = {}
    for k, v in raw.items():
        if not isinstance(k, str) or not _VAR_NAME_RE.match(k) or len(k) > 64:
            raise RouteError("ROUTE_BAD_VAR", "变量名只能含字母/数字/下划线，且不能以数字开头、≤64 字符")
        if k in RESERVED_VARS:
            raise RouteError("ROUTE_BAD_VAR", f"vars 不能覆盖保留变量 {k}（u/url/id/index）")
        try:
            json.dumps(v, ensure_ascii=False, allow_nan=False)
        except (TypeError, ValueError) as e:
            raise RouteError("ROUTE_BAD_VAR", f"变量 {k} 必须是 JSON 可序列化值") from e
        out[k] = copy.deepcopy(v)
    return out


async def _run_route_batch(route_obj: dict, *, url: str, profile: str, extra_vars: dict,
                           compact: bool, call_batch) -> tuple[dict, dict]:
    spec = batch_spec_for_route(route_obj, profile=profile, url=url, extra_vars=extra_vars, compact=compact)
    v = validate_batch_spec(spec)
    if not v.get("ok"):
        return {"ok": False, "code": "ROUTE_STEPS_INVALID", "errors": v.get("errors") or [],
                "duration_ms": 0.0, "steps": [], "executed": 0}, spec
    try:
        res = await call_batch(v["spec"])
    except Exception as e:  # noqa: BLE001
        res = {"ok": False, "code": "ROUTE_DAEMON_ERROR",
               "error": f"调用浏览器守护进程失败: {type(e).__name__}: {str(e)[:200]}",
               "duration_ms": 0.0, "steps": [], "executed": 0}
    if not isinstance(res, dict):
        res = {"ok": False, "code": "ROUTE_BAD_RESPONSE", "error": "daemon 返回了非对象响应",
               "duration_ms": 0.0, "steps": [], "executed": 0}
    return res, v["spec"]


def _validate_run_url(value: Any) -> str:
    from .url_guard import UrlPolicyError, validate_navigation_url
    try:
        return validate_navigation_url(str(value or "").strip(), allow_local_file=False)
    except (UrlPolicyError, ValueError) as e:
        raise RouteError("ROUTE_INVALID_URL", str(e)[:200], "route 只接受 http/https URL。") from e


async def execute_request(req: dict, *, call_batch, path: str | None = None) -> dict:
    """执行一次路线请求（纯逻辑，不依赖 CLI/HTTP）。

    ``req.action``：strategies / list / show / explain / run / remove / reset。
    ``run``：提供 ``steps`` 为探索（成功后固化/更新）；省略 ``steps`` 为复用（按策略选择 + 统计回写）。
    可选 ``strategy``（ucb/thompson/epsilon_greedy/linucb/greedy，默认 ucb）与 ``seed``（复现随机策略）。
    ``call_batch(normalized_spec) -> batch result dict`` 由调用方注入：daemon 直接调 ``handle_batch``，
    CLI 走 ``client.api_batch``。写路线库的临界区统一用 ``store_lock`` 串行化。
    路线学习整体为实验性功能，所有回执统一带 experimental=true / stability="experimental"。
    """
    if not isinstance(req, dict):
        raise RouteError("ROUTE_INVALID", "请求必须是 JSON 对象")
    action = str(req.get("action") or "list").strip().lower()
    seed = req.get("seed")
    p = path or store_path()

    if action == "strategies":
        return strategies_info()
    if action == "evaluate":
        return evaluate_routes(req, path=p)
    if action == "assign":
        return assign_variant(req)
    strategy = normalize_strategy(req.get("strategy"))

    if action == "list":
        doc = load_store(p)
        total_by_intent: dict[str, int] = {}
        for r in doc["routes"].values():
            key = str(r.get("intent") or "").casefold()
            total_by_intent[key] = total_by_intent.get(key, 0) + _normalize_stats(r.get("stats"))["trials"]
        want = req.get("intent")
        routes_out = []
        for r in sorted(doc["routes"].values(), key=lambda x: (str(x.get("intent") or ""), str(x.get("id") or ""))):
            if want and str(r.get("intent") or "").casefold() != str(want).strip().casefold():
                continue
            total = total_by_intent.get(str(r.get("intent") or "").casefold(), 0)
            routes_out.append(route_summary(r, total, strategy=strategy,
                                             context={"intent": r.get("intent") or "", "url": ""}))
        return mark_experimental({
            "ok": True, "mode": "route", "path": p, "count": len(routes_out), "routes": routes_out,
            "strategy": strategy,
            "hint": ("首次用 bk route run --intent <意图> --url <url> --steps-file <steps.json> 探索；成功后自动固化，"
                     "后续直接 bk route run。可用 --strategy 切换策略（bk route strategies 查看，全部为实验性功能）。"),
        }, strategy)

    if action == "show":
        doc = load_store(p)
        rid = normalize_id(req.get("route_id"))
        r = doc["routes"].get(rid)
        if not r:
            raise RouteError("ROUTE_NOT_FOUND", f"找不到路线: {rid}", "bk route list 查看已有路线。")
        total = _domain_trials(doc, r.get("intent") or "")
        out = route_summary(r, total, include_steps=True, strategy=strategy,
                            context={"intent": r.get("intent") or "", "url": ""})
        out.update({"ok": True, "mode": "route", "path": p, "strategy": strategy})
        return mark_experimental(out, strategy)

    if action == "explain":
        doc = load_store(p)
        intent = normalize_intent(req.get("intent"))
        url = req.get("url") or ""
        sel = select_route(doc, intent, url, route_id=req.get("route_id"), strategy=strategy, seed=seed)
        out = {"ok": True, "mode": "route", "intent": intent, "url": url,
               "selected": sel["selected"], "candidates": sel["candidates"],
               "strategy": strategy, "explore_choice": sel.get("explore_choice")}
        if sel.get("policy"):
            out["policy"] = sel["policy"]
        if not sel["selected"]:
            out["hint"] = "当前上下文没有匹配路线；用 bk route run --steps-file 探索一次即可固化。"
        return mark_experimental(out, strategy)

    if action == "remove":
        if req.get("yes") is not True:
            return mark_experimental({"ok": False, "code": "CONFIRM_REQUIRED",
                                      "error": "route remove 会删除路线及其统计；确认请加 yes=true / --yes"}, strategy)
        with store_lock(p):
            doc = load_store(p)
            removed = remove_route(doc, req.get("route_id"))
            save_store(doc, p)
        return mark_experimental({"ok": True, "mode": "route",
                                  "removed": route_summary(removed, 0, strategy=strategy),
                                  "path": p}, strategy)

    if action == "reset":
        if req.get("yes") is not True:
            return mark_experimental({"ok": False, "code": "CONFIRM_REQUIRED",
                                      "error": "route reset 会清零该路线的学习统计；确认请加 yes=true / --yes"}, strategy)
        with store_lock(p):
            doc = load_store(p)
            rid = normalize_id(req.get("route_id"))
            r = doc["routes"].get(rid)
            if not r:
                raise RouteError("ROUTE_NOT_FOUND", f"找不到路线: {rid}", "bk route list 查看已有路线。")
            reset_stats(r)
            save_store(doc, p)
            total = _domain_trials(doc, r.get("intent") or "")
            out = {"ok": True, "mode": "route",
                   "route": route_summary(r, total, strategy=strategy), "path": p}
        return mark_experimental(out, strategy)

    if action != "run":
        return mark_experimental({"ok": False, "code": "USAGE", "error": f"未知 route 子命令: {action}",
                                  "hint": "strategies/list/show/explain/run/distill/traces/evaluate/assign/remove/reset"}, strategy)

    intent = normalize_intent(req.get("intent"))
    url = _validate_run_url(req.get("url"))
    extra_vars = normalize_vars(req.get("vars"))
    profile = str(req.get("profile") or "default")
    compact = bool(req.get("compact", True))
    dry_run = bool(req.get("dry_run", False))
    context = {"intent": intent, "url": url}
    steps_in = req.get("steps")
    if isinstance(steps_in, dict) and isinstance(steps_in.get("steps"), list):
        steps_in = steps_in.get("steps")

    if steps_in is not None:
        # 探索模式：执行显式步骤；独立校验通过且非 no_learn 时固化/更新路线。
        try:
            verify = normalize_verify(req.get("verify"))
        except RouteError as e:
            if e.code == "ROUTE_INVALID":
                raise RouteError("ROUTE_BAD_VERIFY", e.message, '例：{"require_ok":true,"min_text_chars":50}') from e
            raise
        host_specified = "host" in req and req.get("host") is not None
        host = (_clean_str(req.get("host"), 255).lower() if host_specified
                else (urlsplit(url).hostname or "").lower())
        path_prefix = req.get("path_prefix")
        match_raw: dict[str, Any] = {}
        if host:
            match_raw["host"] = host
        if path_prefix:
            match_raw["path_prefix"] = path_prefix
        match = normalize_match(match_raw)
        rid = (normalize_id(req.get("route_id")) if req.get("route_id")
               else make_route_id(intent, host, path_prefix or ""))
        with store_lock(p, timeout=5.0):
            pre_doc = load_store(p)
            existing = pre_doc["routes"].get(rid)
        cand = {
            "id": rid, "intent": intent,
            "name": req.get("name") or (existing or {}).get("name") or f"{intent} @ {host or 'any'}",
            "match": match, "steps": steps_in, "verify": verify,
            "max_seconds": (req.get("max_seconds") if req.get("max_seconds") is not None
                            else (existing or {}).get("max_seconds") or DEFAULT_MAX_SECONDS),
            "max_steps": (req.get("max_steps") if req.get("max_steps") is not None
                          else (existing or {}).get("max_steps") or DEFAULT_MAX_STEPS),
            "source": _clean_str(req.get("source"), 20) or "learned",
        }
        route_obj = normalize_route(cand, existing=existing)
        spec = batch_spec_for_route(route_obj, profile=profile, url=url, extra_vars=extra_vars, compact=compact)
        if dry_run:
            v = validate_batch_spec(spec)
            if not v.get("ok"):
                return mark_experimental({"ok": False, "code": "ROUTE_STEPS_INVALID",
                                          "errors": v.get("errors") or []}, strategy)
            plan = dict(v["plan"])
            plan.update({"ok": True, "mode": "route", "dry_run": True, "learn": True,
                         "route": {"id": rid, "intent": intent, "match": route_obj["match"],
                                   "verify": route_obj["verify"]},
                         "would_create": existing is None, "strategy": strategy})
            return mark_experimental(plan, strategy)
        res, _ = await _run_route_batch(route_obj, url=url, profile=profile, extra_vars=extra_vars,
                                        compact=compact, call_batch=call_batch)
        verification = verify_result(route_obj["verify"], res)
        cost = compute_cost(res)
        learned = bool(verification["ok"] and not bool(req.get("no_learn")))
        saved_route = route_obj
        if learned:
            with store_lock(p):
                doc2 = load_store(p)
                existing2 = doc2["routes"].get(rid)
                saved_route = normalize_route(cand, existing=existing2)
                update_stats(saved_route, verified=True, cost=cost, context=context)
                doc2["routes"][rid] = saved_route
                save_store(doc2, p)
            doc2 = load_store(p)
        else:
            doc2 = load_store(p)
        total = _domain_trials(doc2, intent)
        out = dict(res)
        out["mode"] = "route"
        out["strategy"] = strategy
        out["route"] = {"id": rid, "intent": intent, "name": saved_route["name"], "source": saved_route.get("source"),
                        "match": saved_route["match"], "verify": saved_route["verify"],
                        "revision": saved_route["revision"],
                        "policy": policy_explain(saved_route, total, strategy=strategy, context=context),
                        "stats": _normalize_stats(saved_route.get("stats"))}
        out["verification"] = verification
        out["cost"] = cost
        out["reward"] = cost["success_reward"] if verification["ok"] else 0.0
        out["learned"] = learned
        out["stats_updated"] = learned
        out["path"] = p
        if not verification["ok"]:
            out["ok"] = False
            out["code"] = "ROUTE_LEARN_FAILED"
            out["batch_ok"] = res.get("ok")
            out["batch_code"] = res.get("code")
            out["error"] = f"探索步骤未通过独立校验（{verification['reason']}）；未固化路线"
            out["hint"] = ("查看 verification.checks 与 batch 步骤回执，修正步骤/verify 后重新 --steps-file 探索；"
                           "失败样本未写入路线库。")
        elif learned:
            out["hint"] = (f"已学习并固化路线 {rid}；后续同上下文直接运行 bk route run --intent {intent} --url <url> 即可复用。")
        else:
            out["hint"] = "步骤已通过独立校验；no_learn=true：本次未写入路线库。"
        return mark_experimental(out, strategy)

    # 复用模式：从路线库按所选策略选择（默认成本感知 UCB）
    doc = load_store(p)
    sel = select_route(doc, intent, url, route_id=req.get("route_id"), strategy=strategy, seed=seed)
    if not sel.get("route"):
        return mark_experimental({
            "ok": False, "code": "ROUTE_NOT_FOUND",
            "error": f"没有匹配 intent={intent!r} 且 URL 对应 host 的路线",
            "intent": intent, "url": url, "strategy": strategy,
            "hint": ("首次先探索并固化：bk route run --intent <意图> --url <url> --steps-file <steps.json>；"
                     "或确认 --intent / --route-id / 目标 host。"),
        }, strategy)
    route_obj = copy.deepcopy(sel["route"])
    rid = route_obj["id"]
    spec = batch_spec_for_route(route_obj, profile=profile, url=url, extra_vars=extra_vars, compact=compact)
    if dry_run:
        v = validate_batch_spec(spec)
        if not v.get("ok"):
            return mark_experimental({"ok": False, "code": "ROUTE_STEPS_INVALID",
                                      "errors": v.get("errors") or []}, strategy)
        plan = dict(v["plan"])
        plan.update({"ok": True, "mode": "route", "dry_run": True, "learn": False,
                     "strategy": strategy,
                     "route": {"id": rid, "name": route_obj.get("name"), "match": route_obj.get("match"),
                               "verify": route_obj.get("verify")},
                     "selection": {"selected": sel["selected"], "policy": sel["policy"],
                                   "candidates": sel["candidates"], "strategy": strategy,
                                   "explore_choice": sel.get("explore_choice")}})
        return mark_experimental(plan, strategy)
    res, _ = await _run_route_batch(route_obj, url=url, profile=profile, extra_vars=extra_vars,
                                    compact=compact, call_batch=call_batch)
    verification = verify_result(route_obj["verify"], res)
    cost = compute_cost(res)
    # 会话未打开属于调用前置条件缺失，不是路线本身失败：不计学习样本、不降权。
    skip_stats = res.get("code") == "NOT_OPEN"
    saved_route = route_obj
    if not skip_stats:
        with store_lock(p):
            doc2 = load_store(p)
            target = doc2["routes"].get(rid)
            if target is None:
                target = copy.deepcopy(route_obj)
                target["stats"] = _normalize_stats(target.get("stats"))
                doc2["routes"][rid] = target
            update_stats(target, verified=bool(verification["ok"]), cost=cost,
                         error=None if verification["ok"] else verification["reason"], context=context)
            save_store(doc2, p)
            saved_route = target
        doc2 = load_store(p)
    else:
        doc2 = load_store(p)
    total = _domain_trials(doc2, intent)
    out = dict(res)
    out["mode"] = "route"
    out["strategy"] = strategy
    out["route"] = {"id": rid, "intent": saved_route["intent"], "name": saved_route["name"],
                    "source": saved_route.get("source"), "match": saved_route.get("match"),
                    "verify": saved_route.get("verify"), "revision": saved_route.get("revision"),
                    "policy_before": sel["policy"],
                    "policy_after": policy_explain(saved_route, total, strategy=strategy, context=context),
                    "stats": _normalize_stats(saved_route.get("stats"))}
    out["selection"] = {"selected": sel["selected"], "candidates": sel["candidates"],
                        "strategy": strategy, "explore_choice": sel.get("explore_choice")}
    out["verification"] = verification
    out["cost"] = cost
    out["reward"] = cost["success_reward"] if verification["ok"] else 0.0
    out["learned"] = False
    out["stats_updated"] = not skip_stats
    out["path"] = p
    if not skip_stats:
        info = log_run_decision(p, intent=intent, url=url, route_id=rid, strategy=strategy,
                                verified=bool(verification["ok"]), reward=out["reward"],
                                cost=cost, selection=out["selection"],
                                route_id_forced=bool(req.get("route_id")))
        out["decision_logged"] = bool(info)
        if info:
            out["decision_log"] = {"path": info["path"], "propensity": info["propensity"],
                                   "propensity_method": info["propensity_method"]}
    if not verification["ok"]:
        out["ok"] = False
        out["code"] = "ROUTE_VERIFY_FAILED" if res.get("ok") else (res.get("code") or "ROUTE_EXEC_FAILED")
        out["batch_ok"] = res.get("ok")
        out["batch_code"] = res.get("code")
        if skip_stats:
            out["error"] = "profile 未打开（NOT_OPEN）；未执行路线，也未计入学习统计"
            out["hint"] = f"先打开 profile：bk open {profile} --headless --url about:blank，再重试 bk route run。"
        else:
            out["error"] = f"路线 {rid} 未通过独立校验（{verification['reason']}）；已记失败并降权"
            out["hint"] = ("查看 verification.checks 与 batch 步骤回执；站点变更时用 "
                           "bk route run --intent ... --url ... --steps-file 重新探索更新路线，或 bk route explain 查看候选。")
    else:
        out["hint"] = (f"路线 {rid} 执行成功并通过独立校验；已更新奖励统计"
                       f"（cost_norm={cost['cost_norm']}, reward={out['reward']}，strategy={strategy}）。")
    return mark_experimental(out, strategy)


# ---------------------------------------------------------------------------
# 轨迹采集与确定性蒸馏：成功轨迹 → 参数化路线 → 独立重放校验 → 固化
# ---------------------------------------------------------------------------

def _trace_bytes(trace: dict) -> int:
    """估算一条轨迹的 JSON 字节数（命中内部缓存则直接返回）。"""
    try:
        cached = trace.get("_bytes")
        if isinstance(cached, int) and cached >= 0:
            return cached
        return len(json.dumps(trace, ensure_ascii=False, default=str).encode("utf-8"))
    except (TypeError, ValueError, RecursionError):
        return 0


def _trace_ts(trace: dict, fallback: float) -> float:
    ts = trace.get("_ts")
    if isinstance(ts, (int, float)):
        return float(ts)
    raw = trace.get("created_at")
    if isinstance(raw, str) and raw:
        try:
            from datetime import datetime
            return datetime.fromisoformat(raw.replace("Z", "+00:00")).timestamp()
        except (ValueError, TypeError):
            pass
    return fallback


def prune_traces(ring, now: float | None = None) -> dict:
    """按 TTL / 单条上限 / 总字节上限清理轨迹缓存（保留最新）。

    同时兼容 deque（daemon ROUTE_TRACES）与普通 list（单测）；只在有变化时重写容器。
    """
    now = time.time() if now is None else float(now)
    if ring is None:
        return {"dropped": 0, "count": 0, "bytes": 0}
    items = []
    dropped = 0
    try:
        snapshot = list(ring)
    except Exception:  # noqa: BLE001
        return {"dropped": 0, "count": 0, "bytes": 0}
    for t in snapshot:
        if not isinstance(t, dict):
            dropped += 1
            continue
        if now - _trace_ts(t, now) > TRACE_TTL_SECONDS:
            dropped += 1
            continue
        size = _trace_bytes(t)
        if size > TRACE_MAX_BYTES:
            dropped += 1
            continue
        items.append((t, size))
    total = sum(size for _, size in items)
    cut = 0
    while total > TRACE_TOTAL_BYTES and cut < len(items):
        total -= items[cut][1]
        cut += 1
        dropped += 1
    keep = [t for t, _ in items[cut:]]
    if dropped or len(keep) != len(snapshot):
        try:
            ring.clear()
            ring.extend(keep)
        except Exception:  # noqa: BLE001
            pass
    return {"dropped": dropped, "count": len(keep), "bytes": total}


def drop_trace(traces, trace_id: str | None) -> bool:
    """从轨迹缓存中移除指定 trace_id（蒸馏消费后 / 手动丢弃）。"""
    tid = str(trace_id or "").strip()
    if not tid or traces is None:
        return False
    try:
        snapshot = list(traces)
    except Exception:  # noqa: BLE001
        return False
    keep = [t for t in snapshot if not (isinstance(t, dict) and t.get("trace_id") == tid)]
    if len(keep) == len(snapshot):
        return False
    try:
        traces.clear()
        traces.extend(keep)
        return True
    except Exception:  # noqa: BLE001
        return False


def trace_stats(traces, now: float | None = None) -> dict:
    """只读统计（不修改容器），供 /health 展示；过期条目单独计数。"""
    now = time.time() if now is None else float(now)
    count = 0
    expired = 0
    total = 0
    try:
        snapshot = list(traces or [])
    except Exception:  # noqa: BLE001
        snapshot = []
    for t in snapshot:
        if not isinstance(t, dict):
            continue
        if now - _trace_ts(t, now) > TRACE_TTL_SECONDS:
            expired += 1
            continue
        count += 1
        total += _trace_bytes(t)
    return {
        "count": count,
        "expired": expired,
        "bytes": total,
        "max_count": TRACE_BUFFER_MAX,
        "ttl_seconds": TRACE_TTL_SECONDS,
        "max_trace_bytes": TRACE_MAX_BYTES,
        "max_total_bytes": TRACE_TOTAL_BYTES,
    }


def record_trace(ring, *, profile: str, norm: dict, res: dict) -> str | None:
    """把一次成功的 batch/script 执行记入 daemon 内存环形缓冲（不落盘；不含页面正文）。

    轨迹只用于同一 daemon 生命周期内的蒸馏；受 TTL / 单条字节 / 总字节上限约束，
    daemon 重启、过期或蒸馏消费后消失。
    """
    if not isinstance(norm, dict) or not isinstance(res, dict) or not res.get("ok"):
        return None
    start_url = ""
    for st in res.get("steps") or []:
        if isinstance(st, dict) and st.get("action") == "goto" and st.get("url"):
            start_url = str(st["url"])
            break
    if not start_url:
        u = (norm.get("vars") or {}).get("u") or (norm.get("vars") or {}).get("url")
        if isinstance(u, str) and u:
            start_url = u
    if not start_url:
        for node in norm.get("steps") or []:
            if isinstance(node, dict) and node.get("action") == "goto" and isinstance(node.get("url"), str):
                if not _TEMPLATE_RE.search(node["url"]):
                    start_url = node["url"]
                    break
    final_url, title, text = _result_url_title_text(res)
    if not start_url:
        start_url = final_url
    trace = {
        "trace_id": f"tr_{secrets.token_hex(6)}",
        "created_at": _now_iso(),
        "profile": str(profile or "default")[:64],
        "name": _clean_str(norm.get("name"), MAX_NAME_LEN) or None,
        "mode": norm.get("mode") or batch.MODE_BATCH,
        "ok": True,
        "code": res.get("code"),
        "duration_ms": res.get("duration_ms"),
        "executed": res.get("executed"),
        "start_url": start_url,
        "final_url": final_url,
        "text_chars": len(text),
        "spec": {
            "steps": copy.deepcopy(norm.get("steps") or []),
            "vars": copy.deepcopy(norm.get("vars") or {}),
        },
        "_ts": time.time(),
        "_bytes": 0,
    }
    try:
        size = len(json.dumps(trace, ensure_ascii=False, default=str).encode("utf-8"))
    except (TypeError, ValueError, RecursionError):
        return None
    trace["_bytes"] = size
    if size > TRACE_MAX_BYTES:
        return None
    try:
        ring.append(trace)
    except Exception:  # noqa: BLE001
        return None
    prune_traces(ring)
    return trace["trace_id"]


def trace_summary(trace: dict) -> dict:
    """对外只暴露元数据：不返回步骤、变量值、URL 路径或页面正文。"""
    return {
        "trace_id": trace.get("trace_id"),
        "created_at": trace.get("created_at"),
        "profile": trace.get("profile"),
        "name": trace.get("name"),
        "mode": trace.get("mode"),
        "duration_ms": trace.get("duration_ms"),
        "executed": trace.get("executed"),
        "text_chars": trace.get("text_chars"),
    }


def pick_trace(traces, trace_id: str | None = None, profile: str | None = None) -> dict | None:
    items = [t for t in (traces or []) if isinstance(t, dict)]
    tid = str(trace_id).strip() if trace_id else ""
    if tid and tid.lower() not in ("last", "latest"):
        for t in reversed(items):
            if t.get("trace_id") == tid:
                return t
        return None
    for t in reversed(items):
        if profile and t.get("profile") != profile:
            continue
        return t
    return None


def _collect_defined_vars(nodes: list) -> set[str]:
    defined: set[str] = set()
    stack = [nodes]
    while stack:
        cur = stack.pop()
        for n in cur or []:
            if not isinstance(n, dict):
                continue
            if isinstance(n.get("as"), str):
                defined.add(n["as"])
            if isinstance(n.get("set"), dict):
                defined.update(k for k in n["set"] if isinstance(k, str))
            if "foreach" in n and isinstance(n.get("var"), str):
                defined.add(n["var"])
            if isinstance(n.get("then"), list):
                stack.append(n["then"])
            if isinstance(n.get("else"), list):
                stack.append(n["else"])
            if isinstance(n.get("steps"), list):
                stack.append(n["steps"])
    return defined


def _collect_template_refs(obj: Any) -> set[str]:
    refs: set[str] = set()
    if isinstance(obj, str):
        for m in _TEMPLATE_RE.finditer(obj):
            refs.add(m.group(1))
    elif isinstance(obj, dict):
        for v in obj.values():
            refs.update(_collect_template_refs(v))
    elif isinstance(obj, list):
        for v in obj:
            refs.update(_collect_template_refs(v))
    return refs


def distill_trace(trace: dict, req: dict | None = None) -> dict:
    """把成功轨迹确定性蒸馏成参数化路线候选（不含任何字面量输入值）。

    安全/泛化规则：
    - 移除 open/close 生命周期；含 upload 的轨迹拒绝蒸馏（避免把本地文件路径落盘）。
    - ``fill.value`` / ``type.text`` / ``set`` 字面量 / 非起始 ``goto`` URL 自动替换为 ``${inputN}`` /
      ``${linkN}`` 占位符；原始值只放在返回的 ``runtime_vars`` 供本次重放校验使用，绝不写入路线库或回执。
    - 轨迹原有 ``vars`` 不落盘；引用到但未由步骤定义的变量名汇总在 ``required_vars``。
    - 未显式提供 verify 时生成弱校验（require_ok + min_text_chars），并在 warnings 标注。
    """
    req = req if isinstance(req, dict) else {}
    if not isinstance(trace, dict):
        raise RouteError("ROUTE_TRACE_NOT_FOUND", "没有可蒸馏的成功轨迹",
                         "先用 bk batch run / browser_batch 成功执行一次，再调用 route distill。")
    intent = normalize_intent(req.get("intent"))
    start_url = str(trace.get("start_url") or "")
    raw_url = req.get("url") if req.get("url") is not None else start_url
    url = _validate_run_url(raw_url)
    spec = trace.get("spec") if isinstance(trace.get("spec"), dict) else {}
    raw_steps = spec.get("steps")
    if not isinstance(raw_steps, list) or not raw_steps:
        raise RouteError("ROUTE_DISTILL_EMPTY", "轨迹没有可蒸馏的步骤")

    runtime_vars: dict[str, Any] = {}
    for k, v in (spec.get("vars") or {}).items():
        if isinstance(k, str) and _VAR_NAME_RE.match(k) and k not in RESERVED_VARS:
            runtime_vars[k] = copy.deepcopy(v)
    used_names = set(runtime_vars) | set(RESERVED_VARS)
    counter = {"n": 0}
    placeholders: list[dict] = []
    warnings: list[str] = []

    def new_var(prefix: str) -> str:
        while True:
            counter["n"] += 1
            cand = f"{prefix}{counter['n']}"
            if cand not in used_names:
                used_names.add(cand)
                return cand

    def param_text(val: str, prefix: str) -> str:
        var = new_var(prefix)
        runtime_vars[var] = val
        placeholders.append({"var": var, "kind": "text"})
        return "${" + var + "}"

    def walk(nodes: list, depth: int = 0) -> list:
        if depth > 12:
            raise RouteError("ROUTE_DISTILL_UNSAFE", "轨迹控制流嵌套过深，无法安全蒸馏")
        out: list = []
        for node in nodes:
            if not isinstance(node, dict):
                continue
            n = copy.deepcopy(node)
            if "action" in n:
                action = str(n.get("action") or "").strip()
                if action in ("open", "close"):
                    continue
                if action in DISTILL_UNSUPPORTED_ACTIONS:
                    raise RouteError(
                        "ROUTE_DISTILL_UNSAFE",
                        f"成功轨迹含 {action} 步骤，自动蒸馏不会把本地文件路径等参数写入路线库",
                        "去掉该步骤后重试，或改用 bk route run --steps-file 显式探索。")
                if action == "goto" and isinstance(n.get("url"), str):
                    uv = n["url"]
                    if not _TEMPLATE_RE.search(uv):
                        if start_url and uv == start_url:
                            n["url"] = "${u}"
                        else:
                            var = new_var("link")
                            runtime_vars[var] = uv
                            placeholders.append({"var": var, "kind": "url"})
                            n["url"] = "${" + var + "}"
                elif action == "fill" and isinstance(n.get("value"), str):
                    if not _TEMPLATE_RE.search(n["value"]):
                        n["value"] = param_text(n["value"], "input")
                elif action == "type" and isinstance(n.get("text"), str):
                    if not _TEMPLATE_RE.search(n["text"]):
                        n["text"] = param_text(n["text"], "input")
                elif action == "eval":
                    warnings.append("轨迹包含 eval 步骤；已保留脚本，请确认不含凭据并显式提供 verify")
                out.append(n)
            elif "if" in n:
                n["then"] = walk(n.get("then") or [], depth + 1)
                if "else" in n and isinstance(n.get("else"), list):
                    n["else"] = walk(n.get("else") or [], depth + 1)
                out.append(n)
            elif "repeat" in n:
                n["steps"] = walk(n.get("steps") or [], depth + 1)
                out.append(n)
            elif "foreach" in n:
                n["steps"] = walk(n.get("steps") or [], depth + 1)
                out.append(n)
            elif "set" in n:
                vals = n.get("set") if isinstance(n.get("set"), dict) else {}
                new_vals: dict[str, Any] = {}
                for k, v in vals.items():
                    if isinstance(v, str) and not _TEMPLATE_RE.search(v):
                        var = new_var("input")
                        runtime_vars[var] = v
                        placeholders.append({"var": var, "kind": "text"})
                        new_vals[k] = "${" + var + "}"
                    else:
                        new_vals[k] = v
                n["set"] = new_vals
                out.append(n)
            else:
                out.append(n)
        return out

    steps = walk(raw_steps)
    if not steps:
        raise RouteError("ROUTE_DISTILL_EMPTY", "移除生命周期步骤后没有可蒸馏的动作")

    verify_auto = req.get("verify") is None
    if verify_auto:
        vraw: dict[str, Any] = {"require_ok": True}
        chars = int(trace.get("text_chars") or 0)
        if chars > 0:
            vraw["min_text_chars"] = min(20, chars)
        warnings.append("未提供 verify：已生成弱校验（require_ok + min_text_chars）；"
                        "建议显式提供 url/title/text 校验器以固化更强的成功判据。")
    else:
        vraw = req.get("verify")
    try:
        verify = normalize_verify(vraw)
    except RouteError as e:
        if e.code == "ROUTE_INVALID":
            raise RouteError("ROUTE_BAD_VERIFY", e.message, '例：{"require_ok":true,"text_contains":["价格"]}') from e
        raise

    host_specified = "host" in req and req.get("host") is not None
    host = (_clean_str(req.get("host"), 255).lower() if host_specified
            else (urlsplit(url).hostname or "").lower())
    path_prefix = req.get("path_prefix")
    refs = _collect_template_refs(steps)
    defined = _collect_defined_vars(steps)
    required_vars = sorted(v for v in (refs - set(RESERVED_VARS) - defined)
                           if isinstance(v, str))
    info = {
        "trace_id": trace.get("trace_id"),
        "trace_profile": trace.get("profile"),
        "verify_auto": verify_auto,
        "placeholders": placeholders,
        "required_vars": required_vars,
        "warnings": warnings,
        "steps_count": len(steps),
    }
    return {"intent": intent, "url": url, "host": host, "path_prefix": path_prefix,
            "steps": steps, "verify": verify, "runtime_vars": runtime_vars, "info": info}