"""v1.7.0 Scrapling 自适应定位桥（可选 provider，子进程调用，不把 scrapling 装进 browserkit venv）。

发现顺序：
  1. 环境变量 BK_SCRAPLING_PY（scrapling 所在 venv 的 python 路径）
  2. 同级 tools/scrapling/.venv/Scripts/python.exe（Windows）或 .venv/bin/python（POSIX）
数据库：data/adaptive.db（SQLite，键 = 域名 + identifier）
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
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


def _call(payload: dict, timeout: int = 45) -> dict:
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


def save(html: str, url: str, selector: str, identifier: str | None = None, timeout: int = 45) -> dict:
    return _call({"mode": "save", "html": html, "url": url, "selector": selector,
                  "identifier": identifier or selector}, timeout=timeout)


def relocate(html: str, url: str, selector: str, identifier: str | None = None,
             percentage: int = 30, timeout: int = 45) -> dict:
    return _call({"mode": "relocate", "html": html, "url": url, "selector": selector,
                  "identifier": identifier or selector, "percentage": int(percentage)}, timeout=timeout)