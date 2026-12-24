"""Scrapling adaptive helper (run with the scrapling venv python).

stdin: {"mode": "save"|"relocate", "html": "...", "url": "...", "selector": "#old", "identifier": "...",
        "db": "path/to/adaptive.db", "percentage": 30}
stdout: {"ok": true, "count": n, "items": [{"css", "xpath", "tag", "text", "attrs"}]}
"""
import json
import sys


def _sel_str(el):
    out = {}
    for key in ("generate_css_selector", "generate_full_xpath_selector", "generate_xpath_selector"):
        try:
            v = getattr(el, key)
            out[key] = v() if callable(v) else v
        except Exception:
            pass
    return out


def main():
    raw = sys.stdin.buffer.read().decode("utf-8", errors="replace")
    req = json.loads(raw)
    try:
        from scrapling import Selector
    except Exception as e:  # noqa: BLE001
        print(json.dumps({"ok": False, "code": "SCRAPLING_MISSING", "error": str(e)}, ensure_ascii=False))
        return
    mode = req.get("mode", "relocate")
    html = req.get("html") or ""
    url = req.get("url") or ""
    selector = req.get("selector") or ""
    identifier = req.get("identifier") or selector
    db = req.get("db") or ""
    pct = int(req.get("percentage") or 30)
    try:
        page = Selector(html, url=url, adaptive=True, storage_args={"storage_file": db})
        if mode == "save":
            res = page.css(selector, identifier=identifier, auto_save=True)
        else:
            res = page.css(selector, identifier=identifier, adaptive=True, percentage=pct)
        items = []
        for el in list(res)[:5]:
            s = _sel_str(el)
            try:
                text = (el.text or "")
            except Exception:
                text = ""
            items.append({
                "css": s.get("generate_css_selector"),
                "xpath": s.get("generate_full_xpath_selector") or s.get("generate_xpath_selector"),
                "tag": getattr(el, "tag", None),
                "text": str(text).strip()[:100],
                "attrs": {k: str(v)[:80] for k, v in dict(getattr(el, "attrib", {}) or {}).items()},
            })
        print(json.dumps({"ok": True, "mode": mode, "count": len(items), "items": items}, ensure_ascii=False))
    except Exception as e:  # noqa: BLE001
        print(json.dumps({"ok": False, "code": "ADAPTIVE_FAILED", "error": f"{type(e).__name__}: {e}"[:300]}, ensure_ascii=False))


if __name__ == "__main__":
    main()