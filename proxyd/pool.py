"""代理池核心：解析/导入/启停/验活/选路/轮换/运行反馈。

保持无数据库、无额外状态：代理在 config/proxies.json，粘性绑定在 data/runtime.json。
"""
import random
import time
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import unquote, urlsplit

from . import store

MODES = ("sticky", "round_robin", "random", "none")
PROXY_SCHEMES = ("http", "https", "socks5", "socks4")
DIRECT_VALUES = ("direct", "none", "off", "")


def parse_proxy_url(url):
    """代理 URL -> Playwright proxy 字典 {server, username?, password?}。"""
    u = urlsplit((url or "").strip())
    if u.scheme not in PROXY_SCHEMES:
        raise ValueError("代理 URL 需以 http:// https:// socks5:// socks4:// 开头")
    if not u.hostname or not u.port:
        raise ValueError("代理 URL 缺少主机或端口")
    d = {"server": f"{u.scheme}://{u.hostname}:{u.port}"}
    if u.username:
        d["username"] = unquote(u.username)
    if u.password:
        d["password"] = unquote(u.password)
    return d


def normalize_proxy_url(raw, default_scheme="http"):
    s = (raw or "").strip().strip('"\'')
    if not s:
        raise ValueError("空行")
    if "://" not in s:
        s = f"{default_scheme}://{s}"
    parse_proxy_url(s)
    return s


def mask_url(url):
    """脱敏显示，隐藏密码。"""
    try:
        u = urlsplit(url)
        if u.password:
            return f"{u.scheme}://{u.username}:***@{u.hostname}:{u.port}"
    except Exception:
        pass
    return url


def _safe_entry(entry):
    item = dict(entry)
    item["url"] = mask_url(entry.get("url", ""))
    return item


def _stats(doc):
    allp = doc["proxies"]
    return {
        "total": len(allp),
        "enabled": sum(1 for p in allp if not p.get("disabled")),
        "disabled": sum(1 for p in allp if p.get("disabled")),
        "healthy": sum(1 for p in allp if p.get("healthy") is True and not p.get("disabled")),
        "unhealthy": sum(1 for p in allp if p.get("healthy") is False and not p.get("disabled")),
        "untested": sum(1 for p in allp if p.get("healthy") is None and not p.get("disabled")),
    }


def list_proxies(healthy=None, label=None):
    doc = store.load_doc()
    items = []
    for p in doc["proxies"]:
        if label and str(label).lower() not in str(p.get("label", "")).lower():
            continue
        if healthy is True and (p.get("healthy") is not True or p.get("disabled")):
            continue
        if healthy is False and (p.get("healthy") is not False and not p.get("disabled")):
            continue
        items.append(_safe_entry(p))
    return {"ok": True, "rotation": doc.get("rotation"), "count": len(items),
            "stats": _stats(doc), "proxies": items}


def _next_id(doc, prefix="p"):
    used = {p.get("id") for p in doc["proxies"]}
    n = 1
    while f"{prefix}{n}" in used:
        n += 1
    return f"{prefix}{n}"


def add_proxy(url, label="", region="", pid=None, disabled=False, source=""):
    url = (url or "").strip()
    parse_proxy_url(url)
    with store.LOCK:
        doc = store.load_doc()
        if any(p.get("url") == url for p in doc["proxies"]):
            raise ValueError("该代理已存在")
        if not pid:
            pid = _next_id(doc)
        while any(p.get("id") == pid for p in doc["proxies"]):
            pid = f"p{random.randint(100, 999)}"
        entry = {
            "id": pid, "url": url, "label": label, "region": region,
            "source": source or "manual",
            "disabled": bool(disabled), "added_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        }
        doc["proxies"].append(entry)
        store.save_doc(doc)
    return {"ok": True, "proxy": _safe_entry(entry)}


def import_proxies(text, label="", region="", prefix="p", source_name=""):
    with store.LOCK:
        doc = store.load_doc()
        seen = {p.get("url") for p in doc["proxies"]}
        used_ids = {p.get("id") for p in doc["proxies"]}
        added, skipped, errors = [], [], []

        def alloc_id():
            n = 1
            while f"{prefix}{n}" in used_ids:
                n += 1
            used_ids.add(f"{prefix}{n}")
            return f"{prefix}{n}"

        for ln, raw_line in enumerate(str(text or "").splitlines(), 1):
            line = raw_line.strip()
            if not line or line.startswith("#") or line.startswith("//"):
                continue
            parts = line.replace("\t", " ").split()
            cand, tags = parts[0], parts[1:]
            if "|" in cand:
                cand, *more = cand.split("|")
                tags = more + tags
            try:
                url = normalize_proxy_url(cand)
            except Exception as e:  # noqa: BLE001
                errors.append({"line": ln, "raw": line[:120], "error": str(e)})
                continue
            if url in seen:
                skipped.append({"line": ln, "reason": "duplicate", "url": mask_url(url)})
                continue
            seen.add(url)
            entry = {
                "id": alloc_id(), "url": url,
                "label": (" ".join(tags).strip() or label), "region": region,
                "source": source_name or "manual",
                "disabled": False, "added_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            }
            doc["proxies"].append(entry)
            added.append({"id": entry["id"], "url": mask_url(url), "label": entry["label"]})
        if added:
            store.save_doc(doc)
        total = len(doc["proxies"])
    return {"ok": True, "added": len(added), "skipped": len(skipped), "errors": len(errors),
            "entries": added, "skipped_items": skipped[:50], "error_items": errors[:50],
            "total": total}


def remove_proxy(pid):
    with store.LOCK:
        doc = store.load_doc()
        before = len(doc["proxies"])
        doc["proxies"] = [p for p in doc["proxies"] if p.get("id") != pid]
        if len(doc["proxies"]) == before:
            raise KeyError(f"代理 '{pid}' 不存在")
        store.save_doc(doc)
        runtime = store.load_runtime()
        bindings = runtime.get("proxy_bindings", {})
        stale = [k for k, v in bindings.items() if v == pid]
        for k in stale:
            bindings.pop(k, None)
        if stale:
            store.save_runtime(runtime)
    return {"ok": True, "removed": pid}


def set_disabled(pid, disabled=True):
    with store.LOCK:
        doc = store.load_doc()
        for p in doc["proxies"]:
            if p.get("id") == pid:
                p["disabled"] = bool(disabled)
                store.save_doc(doc)
                return {"ok": True, "proxy": _safe_entry(p)}
    raise KeyError(f"代理 '{pid}' 不存在")


def set_mode(mode):
    if mode not in MODES:
        raise ValueError(f"rotation 只能是: {', '.join(MODES)}")
    with store.LOCK:
        doc = store.load_doc()
        doc["rotation"] = mode
        store.save_doc(doc)
    return {"ok": True, "rotation": mode}


def _eligible(doc, label=None):
    """只返回启用且明确验活成功的节点；不再回退到未验活/已失效节点。"""
    entries = [p for p in doc["proxies"] if not p.get("disabled") and p.get("healthy") is True]
    if label:
        key = str(label).lower()
        entries = [p for p in entries if key in str(p.get("label", "")).lower()]
    return entries


def _probe(entry, timeout=12):
    """走代理做双目标 HTTPS 验活：出口 IP + 真实站点 example.com 可达。不写池。"""
    import requests
    proxies = {"http": entry["url"], "https": entry["url"]}
    res = {"id": entry.get("id"), "ok": False}
    t0 = time.time()
    last_err = None
    headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/131.0 Safari/537.36"}

    def _get(url, t):
        return requests.get(url, proxies=proxies, timeout=(min(4.0, max(1.0, float(t))), float(t)),
                            headers=headers)

    ip = None
    try:
        r = _get("https://api.ipify.org?format=json", timeout)
        if r.status_code == 200:
            ip = (r.json() or {}).get("ip")
            if not ip:
                last_err = "ipify 返回缺少 ip"
        else:
            last_err = f"ipify HTTP {r.status_code}"
    except Exception as e:  # noqa: BLE001
        last_err = f"ipify {type(e).__name__}: {str(e)[:160]}"
    if ip:
        try:
            r2 = _get("https://example.com/", timeout)
            if r2.status_code == 200 and (r2.text or "").strip():
                res.update(ok=True, ip=ip, ms=int((time.time() - t0) * 1000))
            else:
                last_err = f"example.com HTTP {r2.status_code}"
        except Exception as e:  # noqa: BLE001
            last_err = f"example.com {type(e).__name__}: {str(e)[:160]}"
    if res.get("ok"):
        # 地理位置只是补充信息，失败不影响验活结果
        try:
            rg = _get("http://ip-api.com/json/?fields=status,country,countryCode,city,timezone,query",
                      min(float(timeout), 4.0))
            data = rg.json() if rg.status_code == 200 else {}
            if data.get("status") == "success":
                res.update(country=data.get("country"), country_code=data.get("countryCode"),
                           city=data.get("city"), timezone=data.get("timezone"))
        except Exception:  # noqa: BLE001
            pass
    if not res.get("ok") and last_err:
        res["error"] = last_err
    return res


def _apply_result(p, res):
    p["last_checked"] = time.strftime("%Y-%m-%d %H:%M:%S")
    p["healthy"] = bool(res.get("ok"))
    p["last_ip"] = res.get("ip")
    p["last_ms"] = res.get("ms")
    for k in ("country", "country_code", "city", "timezone"):
        if res.get(k) is not None:
            p[k] = res[k]
    if res.get("error"):
        p["last_error"] = res["error"]
    else:
        p.pop("last_error", None)


def test_proxy(entry, timeout=12):
    res = _probe(entry, timeout=timeout)
    with store.LOCK:
        doc = store.load_doc()
        for p in doc["proxies"]:
            if p.get("id") == entry.get("id"):
                _apply_result(p, res)
                store.save_doc(doc)
                break
    return res


def test_all(pid=None, concurrency=8, timeout=12, only_unhealthy=False):
    with store.LOCK:
        doc = store.load_doc()
        if pid is not None:
            targets = [p for p in doc["proxies"] if p.get("id") == pid]
            if not targets:
                raise KeyError(f"代理 '{pid}' 不存在")
        else:
            targets = [p for p in doc["proxies"]
                       if not p.get("disabled") and (not only_unhealthy or p.get("healthy") is not True)]
    if not targets:
        return {"ok": True, "total": 0, "healthy": 0, "unhealthy": 0, "ms": 0, "results": []}
    t0 = time.time()
    workers = max(1, min(int(concurrency or 8), len(targets)))
    with ThreadPoolExecutor(max_workers=workers) as ex:
        results = list(ex.map(lambda p: _probe(p, timeout=timeout), targets))
    by_id = {r.get("id"): r for r in results}
    with store.LOCK:
        doc = store.load_doc()
        for p in doc["proxies"]:
            if p.get("id") in by_id:
                _apply_result(p, by_id[p["id"]])
        store.save_doc(doc)
    ok_n = sum(1 for r in results if r.get("ok"))
    return {"ok": True, "total": len(results), "healthy": ok_n, "unhealthy": len(results) - ok_n,
            "ms": int((time.time() - t0) * 1000), "results": results}


def _rr_pick(entries, runtime, exclude_id=None):
    pool = [p for p in entries if p.get("id") != exclude_id] or entries
    if not pool:
        return None
    idx = int(runtime.get("rr_index", 0)) % len(pool)
    runtime["rr_index"] = (idx + 1) % max(1, len(pool))
    return pool[idx]


def select(consumer="default", profile_proxy=None, forced=None, mode_override=None, label=None):
    """统一选路：返回 (entry_or_None, mode_label)。

    consumer 是调用方标识（browserkit:<profile> / tbx:<能力> / 自定义），sticky 模式按它绑定。
    """
    consumer = str(consumer or "default")
    with store.LOCK:
        doc = store.load_doc()
        runtime = store.load_runtime()
        bindings = runtime.setdefault("proxy_bindings", {})
        mode = mode_override or doc.get("rotation", "sticky")

        if forced is not None:
            f = str(forced).strip()
            if f.lower() in DIRECT_VALUES:
                bindings.pop(consumer, None)
                store.save_runtime(runtime)
                return None, "direct"
            entry = next((p for p in doc["proxies"] if p.get("id") == f), None)
            if entry is not None:
                bindings[consumer] = entry["id"]
                store.save_runtime(runtime)
                return dict(entry), "forced"
            parse_proxy_url(f)
            bindings.pop(consumer, None)
            store.save_runtime(runtime)
            return {"id": "adhoc", "url": f, "label": "adhoc"}, "forced"

        if profile_proxy:
            pp = str(profile_proxy).strip()
            if pp.lower() in DIRECT_VALUES:
                return None, "direct"
            entry = next((p for p in doc["proxies"] if p.get("id") == pp), None)
            if entry is not None:
                return dict(entry), "profile"
            parse_proxy_url(pp)
            return {"id": "adhoc", "url": pp, "label": "profile"}, "profile"

        entries = _eligible(doc, label=label)
        if not entries or mode == "none":
            return None, ("none" if mode == "none" else "no_healthy_proxy")

        entry = None
        if mode == "sticky":
            bound = bindings.get(consumer)
            entry = next((p for p in entries if p.get("id") == bound), None)
            if entry is None:
                entry = _rr_pick(entries, runtime)
                if entry:
                    bindings[consumer] = entry["id"]
        elif mode == "round_robin":
            entry = _rr_pick(entries, runtime)
            if entry:
                bindings[consumer] = entry["id"]
        elif mode == "random":
            entry = random.choice(entries)
            bindings[consumer] = entry["id"]
        store.save_runtime(runtime)
        return (dict(entry) if entry else None), mode


def rotate(consumer=None):
    with store.LOCK:
        doc = store.load_doc()
        runtime = store.load_runtime()
        entries = _eligible(doc)
        if not entries:
            return {"ok": False, "error": "代理池为空或全部停用，先 proxyd import/add 添加"}
        bindings = runtime.setdefault("proxy_bindings", {})
        exclude = bindings.get(consumer) if consumer else None
        entry = _rr_pick(entries, runtime, exclude_id=exclude)
        if entry and consumer:
            bindings[consumer] = entry["id"]
        store.save_runtime(runtime)
    return {"ok": True, "consumer": consumer, "next_proxy": _safe_entry(entry),
            "note": "对已打开会话：先 close 再 open 才会用新代理"}


def report(pid, ok=True, error=None, ms=None, consumer=None):
    """调用方回报实际使用结果（参考 proxyhub 的 /report 语义）。"""
    with store.LOCK:
        doc = store.load_doc()
        entry = next((p for p in doc["proxies"] if p.get("id") == pid), None)
        if entry is None:
            raise KeyError(f"代理 '{pid}' 不存在")
        entry["healthy"] = bool(ok)
        entry["last_checked"] = time.strftime("%Y-%m-%d %H:%M:%S")
        if ms is not None:
            entry["last_ms"] = int(ms)
        if ok:
            entry.pop("last_error", None)
        else:
            entry["last_error"] = str(error or "reported failure")[:200]
            runtime = store.load_runtime()
            bindings = runtime.get("proxy_bindings", {})
            if consumer and bindings.get(consumer) == pid:
                bindings.pop(consumer, None)
                store.save_runtime(runtime)
        store.save_doc(doc)
        return {"ok": True, "proxy": _safe_entry(entry)}


def export_urls(healthy=False, label=None):
    doc = store.load_doc()
    out = []
    for p in doc["proxies"]:
        if p.get("disabled"):
            continue
        if healthy and p.get("healthy") is not True:
            continue
        if label and str(label).lower() not in str(p.get("label", "")).lower():
            continue
        out.append({"id": p["id"], "url": p["url"], "label": p.get("label", "")})
    return {"ok": True, "count": len(out), "rotation": doc.get("rotation"), "proxies": out}