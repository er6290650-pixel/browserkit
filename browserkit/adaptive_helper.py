"""Scrapling helper (run with the scrapling venv python).

stdin JSON, stdout one JSON line (logs go elsewhere; caller reads the last JSON line).

modes:
  save       {selector, identifier, kind:"css"|"xpath", html, url, db}
             -> 保存元素特征
  relocate   {selector, identifier, kind, percentage, html, url, db, refresh:bool}
             -> {ok, count, score, margin, top_scores, items[{css,xpath,tag,text,attrs}], refreshed}
  extract    {html, url, query:{css|xpath|text|regex|similar, threshold, limit, include_html, match_text}}
             -> {ok, count, items[]}
  fetch      {url, method, impersonate, proxy, timeout, headers, params, data, json, out, max_chars, queries[]}
             -> {ok, status, url, headers, cookies, elapsed_ms, html_len, out, extracts[]}
  db_list    {db, limit}
  db_forget  {db, domain?, identifier?, all?}
"""
from .log_utils import ignore as _log_ignore
import json
import logging
import os
import re
import sqlite3
import sys
import time


# ---------------- logging capture (Scrapling adaptive scores live in DEBUG logs) ----------------
class _Capture(logging.Handler):
    def __init__(self):
        super().__init__(level=logging.DEBUG)
        self.msgs = []

    def emit(self, record):
        try:
            self.msgs.append(record.getMessage())
        except (AttributeError, TypeError, ValueError):
            _log_ignore(__name__, "line 36")


def _start_capture():
    cap = _Capture()
    lg = logging.getLogger("scrapling")
    old_level = lg.level
    lg.setLevel(logging.DEBUG)
    lg.addHandler(cap)
    return cap, lg, old_level


def _stop_capture(cap, lg, old_level):
    try:
        lg.removeHandler(cap)
        lg.setLevel(old_level)
    except (AttributeError, TypeError, ValueError):
        _log_ignore(__name__, "line 53")


def _parse_scores(msgs):
    score = None
    for m in msgs:
        m1 = re.search(r"Highest probability was ([\d.]+)%", m)
        if m1:
            score = float(m1.group(1))
        m2 = re.search(r"top score: ([\d.]+)%", m)
        if m2 and score is None:
            score = float(m2.group(1))
    tops = []
    for m in msgs:
        m3 = re.match(r"^([\d.]+) -> \[", m.strip())
        if m3:
            v = float(m3.group(1))
            if v not in tops:
                tops.append(v)
    tops = sorted(tops, reverse=True)
    if score is None and tops:
        score = tops[0]
    margin = round(tops[0] - tops[1], 2) if len(tops) >= 2 else None
    return score, margin, tops


# ---------------- element views ----------------
def _pick(v):
    if v is None:
        return None
    if callable(v):
        try:
            return v()
        except Exception:
            return None
    return v


def _item_view(el, include_html=False):
    css = _pick(getattr(el, "generate_css_selector", None))
    xpath = _pick(getattr(el, "generate_full_xpath_selector", None)) or _pick(getattr(el, "generate_xpath_selector", None))
    try:
        text = (el.text or "")
    except Exception:
        text = ""
    attrs = {}
    try:
        for k, v in list(dict(getattr(el, "attrib", {}) or {}).items())[:10]:
            attrs[str(k)] = str(v)[:100]
    except Exception:
        _log_ignore(__name__, "line 103")
    item = {
        "tag": getattr(el, "tag", None),
        "text": str(text).strip().replace("\n", " ")[:200],
        "attrs": attrs,
        "css": css,
        "xpath": xpath,
    }
    if include_html:
        try:
            item["html"] = str(el.html_content)[:600]
        except Exception:
            _log_ignore(__name__, "line 115")
    return item


def _extract_from(page, query, limit=50, include_html=False):
    limit = max(1, min(int(limit or 50), 200))
    elems = []
    kind = None
    if query.get("css"):
        kind = "css"
        elems = list(page.css(query["css"]) or [])
    elif query.get("xpath"):
        kind = "xpath"
        elems = list(page.xpath(query["xpath"]) or [])
    elif query.get("text"):
        kind = "text"
        r = page.find_by_text(str(query["text"]), first_match=False, partial=True)
        elems = list(r or []) if r is not None else []
    elif query.get("regex"):
        kind = "regex"
        r = page.find_by_regex(str(query["regex"]), first_match=False)
        elems = list(r or []) if r is not None else []
    elif query.get("similar"):
        kind = "similar"
        base = list(page.css(query["similar"]) or [])
        if base:
            r = base[0].find_similar(
                similarity_threshold=float(query.get("threshold", 0.3)),
                match_text=bool(query.get("match_text", False)),
            )
            elems = list(r or []) if r is not None else []
    items = []
    for el in elems[:limit]:
        try:
            items.append(_item_view(el, include_html=include_html))
        except (AttributeError, TypeError, ValueError):
            _log_ignore(__name__, "line 151"); continue
    return {"kind": kind, "count": len(elems), "items": items, "truncated": len(elems) > len(items)}


# ---------------- modes ----------------
def mode_save(req):
    from scrapling import Selector

    page = Selector(req["html"], url=req.get("url", ""), adaptive=True, storage_args={"storage_file": req["db"]})
    sel = req["selector"]
    ident = req.get("identifier") or sel
    kind = req.get("kind") or "css"
    if kind == "xpath":
        res = page.xpath(sel, identifier=ident, auto_save=True)
    else:
        res = page.css(sel, identifier=ident, auto_save=True)
    items = [_item_view(el) for el in list(res or [])[:5]]
    return {"ok": True, "mode": "save", "count": len(items), "identifier": ident, "kind": kind, "items": items}


def mode_relocate(req):
    from scrapling import Selector

    page = Selector(req["html"], url=req.get("url", ""), adaptive=True, storage_args={"storage_file": req["db"]})
    sel = req["selector"]
    ident = req.get("identifier") or sel
    kind = req.get("kind") or "css"
    pct = int(req.get("percentage") or 30)
    refresh = bool(req.get("refresh"))
    min_score = float(req.get("min_score") if req.get("min_score") is not None else 45)
    min_margin = float(req.get("min_margin") if req.get("min_margin") is not None else 10)
    cap, lg, old = _start_capture()
    try:
        # 注意：auto_save 固定 False —— 先算分、判置信度，只有高置信度被接受后才刷新特征库（低置信度拦截时不能污染存档）
        if kind == "xpath":
            res = page.xpath(sel, identifier=ident, adaptive=True, auto_save=False, percentage=pct)
        else:
            res = page.css(sel, identifier=ident, adaptive=True, auto_save=False, percentage=pct)
        elems = list(res or [])
        msgs = list(cap.msgs)
    finally:
        _stop_capture(cap, lg, old)
    score, margin, tops = _parse_scores(msgs)
    conf = "low"
    if elems:
        if score is None:
            conf = "high" if len(elems) == 1 else "low"
        elif len(elems) == 1 and score >= min_score and (margin is None or margin >= min_margin):
            conf = "high"
    refreshed = False
    if refresh and conf == "high" and elems:
        try:
            page.save(elems[0], ident)
            refreshed = True
        except Exception:
            _log_ignore(__name__, "line 206")
    items = [_item_view(el) for el in elems[:8]]
    out = {"ok": True, "mode": "relocate", "kind": kind, "count": len(elems), "items": items,
           "score": score, "margin": margin, "top_scores": tops, "confidence": conf,
           "refreshed": refreshed, "thresholds": {"min_score": min_score, "min_margin": min_margin}}
    if not elems and msgs:
        out["warning"] = msgs[-1][:300]
    return out


def mode_extract(req):
    from scrapling import Selector

    query = req.get("query") or {}
    page = Selector(req["html"], url=req.get("url", ""), adaptive=False)
    out = _extract_from(page, query, limit=req.get("limit", 50), include_html=bool(req.get("include_html")))
    out["ok"] = True
    out["mode"] = "extract"
    out["hits"] = out.pop("count", 0)
    return out


def _apply_html_output(req, out, html, url):
    """共用 HTML 收尾（v1.7.1 fetch 与 v1.19 fetch_html）：落盘、title、queries 提取、HTML 预览。"""
    from scrapling import Selector
    if req.get("out"):
        try:
            with open(req["out"], "w", encoding="utf-8") as f:
                f.write(html)
            out["out"] = os.path.abspath(req["out"])
        except (OSError, UnicodeError, TypeError, ValueError) as e:
            out["out_error"] = f"{type(e).__name__}: {e}"
    page = Selector(html, url=url or req.get("url") or "", adaptive=False)
    try:
        t = page.css("title::text")
        out["title"] = str(t[0]).strip()[:200] if t else ""
    except Exception:
        _log_ignore(__name__, "line 243")
    extracts = []
    for q in (req.get("queries") or []):
        try:
            r = _extract_from(page, q, limit=req.get("limit", 30), include_html=False)
            r["query"] = q
            extracts.append(r)
        except Exception as e:  # noqa: BLE001
            extracts.append({"query": q, "error": f"{type(e).__name__}: {e}"[:200], "items": []})
    if extracts:
        out["extracts"] = extracts
    max_chars = int(req.get("max_chars") or 0)
    if req.get("show_html"):
        out["html"] = html[:max_chars] if max_chars > 0 else html[:20000]
    return out


def mode_fetch_html(req):
    """v1.19：对 Lightpanda 等外部后端已拿到的 HTML 做 Scrapling 标题/选择器提取。"""
    html = req.get("html") or ""
    out = {"ok": True, "mode": "fetch", "status": req.get("status"), "url": req.get("url") or "",
           "method": "GET", "headers": {}, "cookies": 0, "elapsed_ms": req.get("elapsed_ms"),
           "html_len": len(html)}
    return _apply_html_output(req, out, html, req.get("url") or "")


def mode_fetch(req):
    from scrapling import Fetcher

    method = (req.get("method") or "GET").upper()
    kw = {"impersonate": req.get("impersonate") or "chrome",
          "timeout": req.get("timeout") or 25,
          "stealthy_headers": True}
    if req.get("proxy"):
        kw["proxy"] = req["proxy"]
    if req.get("headers"):
        kw["headers"] = req["headers"]
    if req.get("params"):
        kw["params"] = req["params"]
    t0 = time.perf_counter()
    if method == "GET":
        resp = Fetcher.get(req["url"], **kw)
    elif method == "POST":
        if req.get("json") is not None:
            kw["json"] = req["json"]
        if req.get("data") is not None:
            kw["data"] = req["data"]
        resp = Fetcher.post(req["url"], **kw)
    elif method == "PUT":
        if req.get("json") is not None:
            kw["json"] = req["json"]
        if req.get("data") is not None:
            kw["data"] = req["data"]
        resp = Fetcher.put(req["url"], **kw)
    elif method == "DELETE":
        resp = Fetcher.delete(req["url"], **kw)
    else:
        return {"ok": False, "code": "BAD_METHOD", "error": f"不支持的方法: {method}"}
    elapsed = round((time.perf_counter() - t0) * 1000, 1)
    html = resp.html_content or ""
    headers = {}
    try:
        for k, v in dict(resp.headers or {}).items():
            lk = str(k).lower()
            if lk in ("content-type", "content-length", "server", "location", "content-language", "date", "set-cookie"):
                headers[lk] = "***" if lk == "set-cookie" else str(v)[:200]
    except (AttributeError, TypeError, ValueError):
        _log_ignore(__name__, "line 310")
    cookies_n = 0
    try:
        cookies_n = len(resp.cookies or [])
    except (AttributeError, TypeError):
        _log_ignore(__name__, "line 315")
    out = {"ok": True, "mode": "fetch", "status": resp.status, "url": resp.url, "method": method,
           "headers": headers, "cookies": cookies_n, "elapsed_ms": elapsed, "html_len": len(html)}
    return _apply_html_output(req, out, html, resp.url or req["url"])


def mode_db_list(req):
    db = req.get("db")
    if not db or not os.path.exists(db):
        return {"ok": True, "mode": "db_list", "total": 0, "items": [], "db": db or ""}
    limit = max(1, min(int(req.get("limit") or 50), 500))
    con = sqlite3.connect(db)
    try:
        cur = con.cursor()
        cur.execute("SELECT COUNT(*) FROM storage")
        total = cur.fetchone()[0]
        rows = cur.execute(
            "SELECT url, identifier, element_data FROM storage ORDER BY id DESC LIMIT ?", (limit,)
        ).fetchall()
    finally:
        con.close()
    items = []
    for dom, ident, data in rows:
        tag, text = None, ""
        try:
            d = json.loads(data)
            tag = d.get("tag")
            text = str(d.get("text") or "")[:80]
        except (AttributeError, TypeError, ValueError):
            _log_ignore(__name__, "line 344")
        items.append({"domain": dom, "identifier": ident, "tag": tag, "text": text})
    return {"ok": True, "mode": "db_list", "total": total, "items": items, "db": db}


def mode_db_forget(req):
    db = req.get("db")
    if not db or not os.path.exists(db):
        return {"ok": True, "mode": "db_forget", "deleted": 0}
    con = sqlite3.connect(db)
    try:
        cur = con.cursor()
        if req.get("all"):
            cur.execute("DELETE FROM storage")
        elif req.get("identifier") and req.get("domain"):
            cur.execute("DELETE FROM storage WHERE LOWER(url)=LOWER(?) AND identifier=?", (req["domain"], req["identifier"]))
        elif req.get("identifier"):
            cur.execute("DELETE FROM storage WHERE identifier=?", (req["identifier"],))
        elif req.get("domain"):
            cur.execute("DELETE FROM storage WHERE LOWER(url)=LOWER(?)", (req["domain"],))
        else:
            cur.execute("DELETE FROM storage")
        n = cur.rowcount
        con.commit()
    finally:
        con.close()
    return {"ok": True, "mode": "db_forget", "deleted": n}


def main():
    raw = sys.stdin.buffer.read().decode("utf-8", errors="replace")
    try:
        req = json.loads(raw)
    except (TypeError, ValueError) as e:
        print(json.dumps({"ok": False, "code": "BAD_REQUEST", "error": str(e)}, ensure_ascii=False))
        return
    mode = req.get("mode", "relocate")
    try:
        if mode == "db_list":
            out = mode_db_list(req)
        elif mode == "db_forget":
            out = mode_db_forget(req)
        else:
            try:
                import scrapling  # noqa: F401
            except (ImportError, OSError) as e:
                print(json.dumps({"ok": False, "code": "SCRAPLING_MISSING", "error": str(e)}, ensure_ascii=False))
                return
            fn = {"save": mode_save, "relocate": mode_relocate, "extract": mode_extract,
                  "fetch": mode_fetch, "fetch_html": mode_fetch_html}.get(mode)
            if fn is None:
                out = {"ok": False, "code": "BAD_MODE", "error": f"未知 mode: {mode}"}
            else:
                out = fn(req)
        print(json.dumps(out, ensure_ascii=False, default=str))
    except Exception as e:  # noqa: BLE001
        print(json.dumps({"ok": False, "code": "HELPER_FAILED", "mode": mode,
                          "error": f"{type(e).__name__}: {e}"[:400]}, ensure_ascii=False))


if __name__ == "__main__":
    main()
