"""登录态导出/导入：Playwright storage_state（cookies + localStorage）、Netscape cookies.txt、Cookie 请求头。"""
from .log_utils import ignore as _log_ignore
import json
import time
from pathlib import Path

from . import paths


def _abs(path, base=None):
    p = Path(path)
    if not p.is_absolute():
        p = (base or paths.ROOT) / p
    return p


def _default_state_path(profile):
    paths.ensure_dirs()
    return paths.EXPORTS_DIR / f"{profile}-state-{time.strftime('%Y%m%d-%H%M%S')}.json"


async def export_state(context, profile, path=None):
    """导出 cookies + localStorage 到 Playwright storage_state JSON。"""
    p = _abs(path) if path else _default_state_path(profile)
    p.parent.mkdir(parents=True, exist_ok=True)
    await context.storage_state(path=str(p))
    data = json.loads(p.read_text(encoding="utf-8"))
    return {
        "ok": True, "path": str(p),
        "cookies": len(data.get("cookies", [])),
        "origins": len(data.get("origins", [])),
        "saved_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "note": "storage_state 包含 cookies + localStorage；IndexedDB 不在 Playwright 快照范围内",
    }


def _sanitize_cookie(c):
    out = {"name": c.get("name", ""), "value": c.get("value", "")}
    for k in ("domain", "path", "expires", "httpOnly", "secure", "sameSite"):
        if k in c and c[k] is not None:
            out[k] = c[k]
    if "url" in c and "domain" not in c:
        out["url"] = c["url"]
    if isinstance(out.get("expires"), (int, float)) and out["expires"] < 0:
        out.pop("expires", None)
    if "sameSite" in out and out["sameSite"] not in ("Strict", "Lax", "None"):
        out.pop("sameSite", None)
    return out


async def import_state(context, path):
    """把 storage_state JSON 注入当前持久化上下文（cookies + 各 origin 的 localStorage）。"""
    p = _abs(path)
    if not p.exists():
        raise FileNotFoundError(f"状态文件不存在: {p}")
    data = json.loads(p.read_text(encoding="utf-8"))
    cookies = [_sanitize_cookie(c) for c in data.get("cookies", []) if c.get("name")]
    added = 0
    if cookies:
        try:
            await context.add_cookies(cookies)
            added = len(cookies)
        except Exception:
            for c in cookies:  # 逐条兜底，跳过坏 cookie
                try:
                    await context.add_cookies([c])
                    added += 1
                except Exception:
                    _log_ignore(__name__, "line 68")
    origins_ok = 0
    ls_items = 0
    for o in data.get("origins", []):
        origin = o.get("origin") or ""
        items = o.get("localStorage") or []
        if not origin.startswith("http"):
            continue
        page = await context.new_page()
        try:
            await page.goto(origin, wait_until="domcontentloaded", timeout=30000)
            if items:
                await page.evaluate(
                    "(items) => { for (const it of items) { try { localStorage.setItem(it.name, it.value); } catch (e) {} } }",
                    items,
                )
                ls_items += len(items)
            origins_ok += 1
        except Exception:
            _log_ignore(__name__, "line 87")
        finally:
            try:
                await page.close()
            except Exception:
                _log_ignore(__name__, "line 92")
    return {"ok": True, "path": str(p), "cookies_added": added,
            "origins_restored": origins_ok, "local_storage_items": ls_items}


def cookies_to_netscape(cookies):
    lines = ["# Netscape HTTP Cookie File", "# exported by browserkit", ""]
    for c in cookies:
        domain = c.get("domain", "")
        if not domain:
            continue
        include_sub = "TRUE" if domain.startswith(".") else "FALSE"
        path = c.get("path", "/") or "/"
        secure = "TRUE" if c.get("secure") else "FALSE"
        expires = int(c.get("expires", 0) or 0)
        if expires <= 0:
            expires = 0
        lines.append("\t".join([domain, include_sub, path, secure, str(expires),
                                c.get("name", ""), c.get("value", "")]))
    return "\n".join(lines) + "\n"


def cookies_to_header(cookies):
    return "; ".join(f"{c['name']}={c['value']}" for c in cookies if c.get("name"))


async def export_cookies(context, profile, path=None, fmt="netscape"):
    cookies = await context.cookies()
    fmt = (fmt or "netscape").lower()
    if fmt in ("header", "headers", "string"):
        content = cookies_to_header(cookies)
        suffix = "cookies-header.txt"
    else:
        content = cookies_to_netscape(cookies)
        suffix = "cookies.txt"
        fmt = "netscape"
    if path:
        p = _abs(path)
    else:
        paths.ensure_dirs()
        p = paths.EXPORTS_DIR / f"{profile}-{time.strftime('%Y%m%d-%H%M%S')}-{suffix}"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(content, encoding="utf-8")
    return {"ok": True, "path": str(p), "count": len(cookies), "format": fmt}
