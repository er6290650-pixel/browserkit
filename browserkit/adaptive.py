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

import json
import os
import subprocess
from pathlib import Path

from . import paths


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
                continue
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


# ---------------- HTTP 抓取（Scrapling Fetcher / curl_cffi 指纹） ----------------
def fetch(url: str, method: str = "GET", impersonate: str = "chrome", proxy: str | None = None,
          timeout: float | None = None, headers: dict | None = None, params: dict | None = None,
          data=None, json_body=None, out: str | None = None, queries: list | None = None,
          limit: int = 30, show_html: bool = False, max_chars: int = 0,
          subprocess_timeout: int = 90) -> dict:
    req_timeout = float(timeout or 25)
    return _call({"mode": "fetch", "url": url, "method": (method or "GET").upper(),
                  "impersonate": impersonate or "chrome", "proxy": proxy, "timeout": req_timeout,
                  "headers": headers, "params": params, "data": data, "json": json_body,
                  "out": out, "queries": queries or [], "limit": int(limit or 30),
                  "show_html": bool(show_html), "max_chars": int(max_chars or 0)},
                 timeout=max(int(subprocess_timeout), int(req_timeout) + 30))


# ---------------- 特征库管理 ----------------
def db_list(limit: int = 50, timeout: int = 20) -> dict:
    return _call({"mode": "db_list", "limit": int(limit or 50)}, timeout=timeout)


def db_forget(domain: str | None = None, identifier: str | None = None, all_: bool = False,
              timeout: int = 20) -> dict:
    return _call({"mode": "db_forget", "domain": domain, "identifier": identifier, "all": bool(all_)},
                 timeout=timeout)