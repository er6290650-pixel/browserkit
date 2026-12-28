"""v1.7.1 Scrapling 桥（可选 provider，子进程调用，不把 scrapling 装进 browserkit venv）。

发现顺序：
  1. 环境变量 BK_SCRAPLING_PY（scrapling 所在 venv 的 python 路径）
  2. 同级 tools/scrapling/.venv/Scripts/python.exe（Windows）或 .venv/bin/python（POSIX）
数据库：data/adaptive.db（SQLite，url=域名，identifier=选择器/ID）

覆盖 Scrapling 原生能力：
  自适应定位   save / relocate（css / xpath，返回 score/margin/candidates）
  结构化提取   extract（css / xpath / text / regex / similar）
  HTTP 获取    fetch（Fetcher：curl_cffi 请求特征兼容（impersonation）、stealthy_headers，支持 POST/PUT/DELETE 与提取）
  特征库管理   db_list / db_forget
"""
from __future__ import annotations
from .log_utils import ignore as _log_ignore

import html as html_lib
import json
import os
import re
import subprocess
from pathlib import Path

from . import lightpanda, paths


def scrapling_python() -> Path | None:
    env = os.environ.get("BK_SCRAPLING_PY")
    if env:
        p = Path(env)
        if p.exists():
            return p
    base = paths.ROOT.parent / "scrapling"
    for sub in (".venv/Scripts/python.exe", ".venv/bin/python"):
        p = base / sub
        if p.exists():
            return p
    return None


def available() -> bool:
    return scrapling_python() is not None


def _helper() -> Path:
    return Path(__file__).resolve().with_name("adaptive_helper.py")


def _db_path() -> Path:
    paths.DATA_DIR.mkdir(parents=True, exist_ok=True)
    return paths.DATA_DIR / "adaptive.db"


def _call(payload: dict, timeout: int = 60) -> dict:
    py = scrapling_python()
    if py is None:
        return {"ok": False, "code": "PROVIDER_MISSING",
                "hint": "未找到 Scrapling：安装到同级 tools/scrapling，或设环境变量 BK_SCRAPLING_PY 指向其 venv python"}
    payload = dict(payload)
    payload.setdefault("db", str(_db_path()))
    env = os.environ.copy()
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONWARNINGS"] = "ignore"
    try:
        r = subprocess.run([str(py), "-W", "ignore", str(_helper())],
                           input=json.dumps(payload, ensure_ascii=False),
                           capture_output=True, text=True, encoding="utf-8", errors="replace",
                           timeout=timeout, env=env)
    except subprocess.TimeoutExpired:
        return {"ok": False, "code": "ADAPTIVE_TIMEOUT", "error": f"Scrapling 子进程超过 {timeout}s 未返回"}
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "code": "ADAPTIVE_FAILED", "error": f"{type(e).__name__}: {e}"[:200]}
    out = (r.stdout or "").strip().splitlines()
    for line in reversed(out):
        line = line.strip()
        if line.startswith("{") and line.endswith("}"):
            try:
                return json.loads(line)
            except Exception:
                _log_ignore(__name__, "line 80"); continue
    return {"ok": False, "code": "ADAPTIVE_BAD_OUTPUT",
            "error": f"stdout={(r.stdout or '')[:200]} stderr={(r.stderr or '')[:200]}"}


# ---------------- 自适应定位 ----------------
def save(html: str, url: str, selector: str, identifier: str | None = None,
         kind: str = "css", timeout: int = 45) -> dict:
    return _call({"mode": "save", "html": html, "url": url, "selector": selector,
                  "identifier": identifier or selector, "kind": kind}, timeout=timeout)


def relocate(html: str, url: str, selector: str, identifier: str | None = None,
             percentage: int = 30, kind: str = "css", refresh: bool = False,
             min_score: float | None = None, min_margin: float | None = None,
             timeout: int = 45) -> dict:
    payload = {"mode": "relocate", "html": html, "url": url, "selector": selector,
               "identifier": identifier or selector, "percentage": int(percentage),
               "kind": kind, "refresh": bool(refresh)}
    if min_score is not None:
        payload["min_score"] = float(min_score)
    if min_margin is not None:
        payload["min_margin"] = float(min_margin)
    return _call(payload, timeout=timeout)


# ---------------- 结构化提取 ----------------
def extract(html: str, url: str, query: dict, limit: int = 50, include_html: bool = False,
            timeout: int = 45) -> dict:
    return _call({"mode": "extract", "html": html, "url": url, "query": query or {},
                  "limit": int(limit), "include_html": bool(include_html)}, timeout=timeout)


# ---------------- HTTP / 外部渲染抓取 ----------------
def _apply_basic_html(req: dict, out: dict, html: str, url: str) -> dict:
    """Scrapling 不可用时的最小 HTML 收尾：落盘、title、show_html 预览（不做选择器提取）。"""
    if req.get("out"):
        try:
            with open(req["out"], "w", encoding="utf-8") as f:
                f.write(html)
            out["out"] = os.path.abspath(req["out"])
        except Exception as e:  # noqa: BLE001
            out["out_error"] = f"{type(e).__name__}: {e}"
    try:
        m = re.search(r"<title[^>]*>(.*?)</title>", html, re.I | re.S)
        if m:
            title = re.sub(r"<[^>]+>", "", m.group(1))
            out["title"] = re.sub(r"\s+", " ", html_lib.unescape(title)).strip()[:200]
        else:
            out["title"] = ""
    except Exception:  # noqa: BLE001
        out["title"] = ""
    max_chars = int(req.get("max_chars") or 0)
    if req.get("show_html"):
        out["html"] = html[:max_chars] if max_chars > 0 else html[:20000]
    if req.get("queries"):
        out["extracts"] = []
    return out


def _fetch_lightpanda(url: str, *, method: str = "GET", proxy: str | None = None,
                      timeout: float | None = None, headers: dict | None = None,
                      params: dict | None = None, data=None, json_body=None, out: str | None = None,
                      queries: list | None = None, limit: int = 30, show_html: bool = False,
                      max_chars: int = 0, subprocess_timeout: int | None = None,
                      wait_until: str = "done", wait_ms: int = 5000, obey_robots: bool = False) -> dict:
    """Lightpanda 外部只读抓取：执行 JS 拿 HTML，再尽量复用 Scrapling 做提取/标题。"""
    m = (method or "GET").upper()
    if m != "GET":
        return {"ok": False, "code": "LIGHTPANDA_UNSUPPORTED",
                "error": f"Lightpanda 只支持 GET 只读抓取（不支持 {m}）",
                "hint": "需要 POST/PUT/DELETE 请用默认 --engine http（Scrapling Fetcher），交互操作请用 bk open + goto。"}
    if data is not None or json_body is not None:
        return {"ok": False, "code": "LIGHTPANDA_UNSUPPORTED",
                "error": "Lightpanda 抓取不支持请求体 data/json",
                "hint": "改用默认 --engine http，或使用 bk open + goto。"}
    if headers:
        return {"ok": False, "code": "LIGHTPANDA_UNSUPPORTED",
                "error": "Lightpanda CLI 不支持自定义请求头/Cookie（不会静默忽略）",
                "hint": "需要请求头或登录态请用默认 --engine http 或 bk open -p P --url URL。"}
    target_url = lightpanda._merge_url_params(url, params)
    req_timeout = float(timeout or 25)
    lp = lightpanda.fetch(
        target_url, proxy=proxy, timeout=req_timeout, wait_until=wait_until, wait_ms=wait_ms,
        obey_robots=obey_robots,
        subprocess_timeout=(max(int(subprocess_timeout), int(req_timeout) + 30)
                            if subprocess_timeout else None),
    )
    if not lp.get("ok"):
        return lp
    html = lp.get("html") or ""
    out_dict = {
        "ok": True, "mode": "fetch", "status": None, "url": target_url, "method": "GET",
        "headers": {}, "cookies": 0, "elapsed_ms": lp.get("elapsed_ms"),
        "html_len": len(html), "renderer": "lightpanda", "engine": lightpanda.ENGINE_ID,
        "license": lightpanda.LICENSE, "external": True, "js_executed": True,
        "render": False, "screenshot": False,
        "wait_until": lp.get("wait_until"), "wait_ms": lp.get("wait_ms"),
        "obey_robots": bool(lp.get("obey_robots")),
    }
    fmt_req = {"html": html, "url": target_url, "queries": queries or [], "limit": int(limit or 30),
               "show_html": bool(show_html), "max_chars": int(max_chars or 0), "out": out}
    if available():
        fmt = _call({"mode": "fetch_html", **fmt_req}, timeout=max(45, int(req_timeout) + 30))
        if fmt.get("ok"):
            for k in ("title", "out", "out_error", "extracts", "html"):
                if k in fmt:
                    out_dict[k] = fmt[k]
            out_dict["html_formatter"] = "scrapling"
            return out_dict
        out_dict = _apply_basic_html(fmt_req, out_dict, html, target_url)
        out_dict["html_formatter"] = "basic"
        out_dict["warning"] = (f"SCRAPLING_EXTRACT_FAILED: {fmt.get('code') or 'helper_error'}；"
                               "仅返回基础 HTML/title，未执行选择器提取")
        return out_dict
    out_dict = _apply_basic_html(fmt_req, out_dict, html, target_url)
    out_dict["html_formatter"] = "basic"
    if queries:
        out_dict["warning"] = ("SCRAPLING_MISSING: 未找到 Scrapling，queries 选择器提取未执行；"
                               "Lightpanda 原始 HTML/title 已返回")
    return out_dict


def fetch(url: str, method: str = "GET", impersonate: str = "chrome", proxy: str | None = None,
          timeout: float | None = None, headers: dict | None = None, params: dict | None = None,
          data=None, json_body=None, out: str | None = None, queries: list | None = None,
          limit: int = 30, show_html: bool = False, max_chars: int = 0,
          subprocess_timeout: int | None = None, engine: str = "http",
          wait_until: str = "done", wait_ms: int = 5000, obey_robots: bool = False) -> dict:
    eng = str(engine or "http").strip().lower()
    if eng in ("", "http", "default", "scrapling", "scrapling-fetcher", "curl_cffi"):
        eng = "http"
    elif eng in ("lightpanda", "lp"):
        eng = "lightpanda"
    else:
        return {"ok": False, "code": "BAD_ENGINE",
                "error": f"不支持的 fetch 引擎: {engine}",
                "hint": "engine 可选 http（默认 Scrapling Fetcher）或 lightpanda（外部只读抓取）"}
    if eng == "lightpanda":
        return _fetch_lightpanda(
            url, method=method, proxy=proxy, timeout=timeout, headers=headers, params=params,
            data=data, json_body=json_body, out=out, queries=queries, limit=limit,
            show_html=show_html, max_chars=max_chars, subprocess_timeout=subprocess_timeout,
            wait_until=wait_until, wait_ms=wait_ms, obey_robots=obey_robots)
    req_timeout = float(timeout or 25)
    return _call({"mode": "fetch", "url": url, "method": (method or "GET").upper(),
                  "impersonate": impersonate or "chrome", "proxy": proxy, "timeout": req_timeout,
                  "headers": headers, "params": params, "data": data, "json": json_body,
                  "out": out, "queries": queries or [], "limit": int(limit or 30),
                  "show_html": bool(show_html), "max_chars": int(max_chars or 0)},
                 timeout=max(int(subprocess_timeout or 90), int(req_timeout) + 30))


# ---------------- 特征库管理 ----------------
def db_list(limit: int = 50, timeout: int = 20) -> dict:
    return _call({"mode": "db_list", "limit": int(limit or 50)}, timeout=timeout)


def db_forget(domain: str | None = None, identifier: str | None = None, all_: bool = False,
              timeout: int = 20) -> dict:
    return _call({"mode": "db_forget", "domain": domain, "identifier": identifier, "all": bool(all_)},
                 timeout=timeout)
