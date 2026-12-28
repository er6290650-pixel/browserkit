"""v1.19 Lightpanda 外部可选只读抓取后端（不随包分发、不自动下载）。

Lightpanda（https://github.com/lightpanda-io/browser）是用 Zig 从零编写的无头浏览器，
使用 V8 执行 JavaScript、构造 DOM、处理网络请求，但**没有图形渲染引擎**，许可证为 AGPL-3.0。
本模块只做三件事：
  1. 发现本机已有的 Lightpanda 二进制（BK_LIGHTPANDA_BIN、PATH、同级 tools/lightpanda）；不联网、不下载；
  2. 以外部进程运行 `lightpanda fetch --dump html --wait-until ... --wait-ms ... [--http-proxy ...] [--obey-robots] URL`；
  3. 把 HTML 返回给 adaptive.py 复用既有 Scrapling 提取/输出流程。

能力边界（与 browserkit 主引擎严格区分）：
  - 仅作为 `bk fetch --engine lightpanda` / `action=fetch` 的可选后端，**不是** `open` 会话引擎；
  - 只读 GET：不支持方法/请求体/自定义请求头/Cookie 登录态；
  - 不支持截图、坐标点击、hover、滚动、可见性布局判断、扩展、Userscripts、持久化 profile、验证码或反指纹；
  - 不打包进仓库或绿色包（AGPL-3.0 边界），不自动安装；非沙箱，外部进程以当前用户权限运行。
"""
from __future__ import annotations
from .log_utils import ignore as _log_ignore

import os
import shutil
import subprocess
import time
import urllib.parse
from pathlib import Path

from . import paths

ENGINE_NAME = "lightpanda"
ENGINE_ID = "lightpanda(external)"
LICENSE = "AGPL-3.0"
WAIT_UNTIL = ("load", "domcontentloaded", "networkidle", "done")
DEFAULT_WAIT_MS = 5000
MIN_WAIT_MS = 100
MAX_WAIT_MS = 60000

CAPABILITIES = {
    "external": True,
    "bundled": False,
    "auto_download": False,
    "license": LICENSE,
    "render": False,
    "screenshot": False,
    "layout": False,
    "interactive": False,
    "extensions": False,
    "userscripts": False,
    "fingerprint_spoofing": False,
    "persistent_profile": False,
    "cookies": False,
    "js": True,
    "dom": True,
    "fetch_cli": True,
    "cdp": True,
    "read_only_fetch_only": True,
    "recommended_actions": ["fetch"],
    "unsupported_actions": [
        "open", "click", "hover", "hold", "drag", "screenshot", "upload",
        "scroll", "eval", "export_state", "import_state", "export_cookies",
    ],
}

DISCLAIMER_ZH = (
    "免责声明：Lightpanda 是第三方独立项目（AGPL-3.0），browserkit 仅以外部进程方式可选调用你本机自行安装的 "
    "Lightpanda 二进制，不随仓库或绿色包分发、不自动下载、不修改其代码。该后端只用于你已获授权的只读抓取与文本提取："
    "它执行 JavaScript 并构造 DOM，但没有图形渲染，不支持截图、坐标点击、登录态、扩展或真实浏览器指纹，不是沙箱，"
    "也不是反检测/反风控工具。请遵守目标站点条款、robots 规则与适用法律；不得用于绕过登录、验证码、访问控制、付费墙、"
    "风控或限流，不得用于批量注册、撞库、抢购、刷量、抓取个人隐私或规避版权。Lightpanda 的性能数字来自其项目自测，"
    "不代表在所有页面成立；是否安装与使用由你自行决定并承担全部责任。"
)

DISCLAIMER_EN = (
    "Disclaimer: Lightpanda is an independent third-party project licensed under AGPL-3.0. browserkit only invokes, "
    "as an optional external process, a Lightpanda binary that you installed yourself; it is not bundled in this "
    "repository or the portable package, is never downloaded automatically, and its code is not modified. This backend "
    "is for authorized read-only fetching and text extraction only: it executes JavaScript and builds a DOM but has no "
    "graphical rendering, no screenshots, no coordinate clicks, no login state, no extensions, and no real browser "
    "fingerprint. It is not a sandbox and not an anti-detection or anti-risk-control tool. Follow target-site terms, "
    "robots rules, and applicable law; do not use it to bypass login, CAPTCHA, access controls, paywalls, risk controls, "
    "or rate limits, or for bulk registration, credential stuffing, scalping, engagement farming, harvesting personal "
    "data, or circumventing copyright. Lightpanda's performance figures come from its own benchmarks and may not hold "
    "for every page. Whether to install and use it is your decision and your responsibility."
)


def binary() -> Path | None:
    """发现本机 Lightpanda 二进制；不联网、不下载。优先级：BK_LIGHTPANDA_BIN > PATH > 同级 tools/lightpanda。"""
    env = os.environ.get("BK_LIGHTPANDA_BIN", "").strip()
    if env:
        p = Path(env).expanduser()
        try:
            if p.exists() and p.is_file():
                return p
        except OSError:
            _log_ignore(__name__, "line 93")
        w = shutil.which(env)
        if w:
            return Path(w)
        return None
    for name in ("lightpanda", "lightpanda.exe"):
        w = shutil.which(name)
        if w:
            return Path(w)
    base = paths.ROOT.parent / "lightpanda"
    for sub in ("lightpanda.exe", "lightpanda", "bin/lightpanda.exe", "bin/lightpanda"):
        p = base / sub
        try:
            if p.exists() and p.is_file():
                return p
        except OSError:
            _log_ignore(__name__, "line 109")
    return None


def available() -> bool:
    return binary() is not None


def capabilities() -> dict:
    b = binary()
    out = dict(CAPABILITIES)
    out["available"] = bool(b)
    out["binary"] = str(b) if b else None
    return out


def _merge_url_params(url: str, params) -> str:
    if not params or not isinstance(params, dict):
        return url
    parts = urllib.parse.urlsplit(url)
    query = urllib.parse.parse_qsl(parts.query, keep_blank_values=True)
    for k, v in params.items():
        if v is None:
            continue
        if isinstance(v, (list, tuple)):
            query.extend((str(k), str(item)) for item in v)
        else:
            query.append((str(k), str(v)))
    return urllib.parse.urlunsplit(
        (parts.scheme, parts.netloc, parts.path, urllib.parse.urlencode(query), parts.fragment))


def fetch(url: str, *, proxy: str | None = None, timeout: float | None = 25,
          wait_until: str | None = "done", wait_ms: int | None = DEFAULT_WAIT_MS,
          obey_robots: bool = False, subprocess_timeout: int | None = None) -> dict:
    """用本机 Lightpanda 执行只读 GET 抓取并返回 HTML（不联网下载二进制）。"""
    if not isinstance(url, str) or not url.strip():
        return {"ok": False, "code": "MISSING_URL", "error": "fetch 需要 URL"}
    url = url.strip()
    try:
        parts = urllib.parse.urlsplit(url)
    except Exception:  # noqa: BLE001
        return {"ok": False, "code": "LIGHTPANDA_BAD_URL", "error": "URL 无法解析"}
    if parts.scheme.lower() not in ("http", "https") or not parts.netloc:
        return {"ok": False, "code": "LIGHTPANDA_BAD_URL",
                "error": "Lightpanda fetch 只支持 http/https URL",
                "hint": "检查 URL 是否包含 http:// 或 https://。"}
    wu = str(wait_until or "done").strip().lower()
    if wu not in WAIT_UNTIL:
        return {"ok": False, "code": "LIGHTPANDA_BAD_OPTION",
                "error": f"wait_until 不支持: {wait_until}",
                "hint": f"可选值: {', '.join(WAIT_UNTIL)}"}
    try:
        wms = int(wait_ms if wait_ms is not None else DEFAULT_WAIT_MS)
    except Exception:  # noqa: BLE001
        return {"ok": False, "code": "LIGHTPANDA_BAD_OPTION", "error": "wait_ms 必须是整数毫秒"}
    wms = max(MIN_WAIT_MS, min(wms, MAX_WAIT_MS))
    b = binary()
    if b is None:
        return {"ok": False, "code": "LIGHTPANDA_MISSING",
                "error": "未找到 Lightpanda 二进制（不自动下载）",
                "hint": ("安装 Lightpanda 后设置环境变量 BK_LIGHTPANDA_BIN 指向可执行文件，"
                         "或把 lightpanda 加入 PATH，或放到同级 tools/lightpanda/ 目录；"
                         "也可改用默认 --engine http（Scrapling Fetcher）或 bk open + goto。")}
    args = [str(b), "fetch", "--dump", "html", "--wait-until", wu, "--wait-ms", str(wms)]
    if proxy:
        args.extend(["--http-proxy", str(proxy)])
    if obey_robots:
        args.append("--obey-robots")
    args.append(url)
    req_timeout = float(timeout or 25)
    total_timeout = float(subprocess_timeout) if subprocess_timeout else max(req_timeout + 30.0, 45.0)
    env = os.environ.copy()
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    t0 = time.perf_counter()
    try:
        r = subprocess.run(args, capture_output=True, text=True, encoding="utf-8",
                           errors="replace", timeout=total_timeout, env=env)
    except subprocess.TimeoutExpired:
        return {"ok": False, "code": "LIGHTPANDA_TIMEOUT",
                "error": f"Lightpanda 子进程超过 {total_timeout:g}s 未返回",
                "hint": "增大 --timeout，或减少页面等待（--wait-ms / --wait-until load），或改用 --engine http。"}
    except FileNotFoundError:
        return {"ok": False, "code": "LIGHTPANDA_MISSING",
                "error": f"无法启动 Lightpanda: {b}"}
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "code": "LIGHTPANDA_FAILED",
                "error": f"Lightpanda 启动失败: {type(e).__name__}: {e}"[:300]}
    elapsed_ms = round((time.perf_counter() - t0) * 1000, 1)
    if r.returncode != 0:
        err = (r.stderr or r.stdout or "").strip()[-400:]
        return {"ok": False, "code": "LIGHTPANDA_FAILED",
                "error": f"Lightpanda 退出码 {r.returncode}: {err or '(no output)'}",
                "hint": "检查二进制是否可运行、URL/代理是否可达；也可改用默认 --engine http 或 bk open -p P --url URL。"}
    html = r.stdout or ""
    if not html.strip():
        return {"ok": False, "code": "LIGHTPANDA_EMPTY",
                "error": "Lightpanda 未返回 HTML 内容",
                "hint": "页面可能为空或加载失败；可尝试增大 --wait-ms 或改用 --engine http / 浏览器会话。"}
    out = {
        "ok": True,
        "html": html,
        "html_len": len(html),
        "url": url,
        "elapsed_ms": elapsed_ms,
        "wait_until": wu,
        "wait_ms": wms,
        "obey_robots": bool(obey_robots),
        "renderer": "lightpanda",
        "engine": ENGINE_ID,
        "license": LICENSE,
        "external": True,
        "js_executed": True,
        "render": False,
        "screenshot": False,
    }
    tail = (r.stderr or "").strip()
    if tail:
        out["stderr_tail"] = tail[-300:]
    return out
