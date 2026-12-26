"""免登录免费代理源：六源抓取（直连优先，不通走达拉斯）-> 验活 -> 入池。

源清单与实测说明见 skills/proxyd/SKILL.md 与 skills/browserkit/references/proxy-sources.md。
"""
import ipaddress
import json
import re
import time
from urllib.parse import quote

from . import paths, pool, store

SOURCES = {
    # GitHub 源走 jsDelivr 镜像：raw.githubusercontent 直连常超时，jsDelivr 实测 1-2 秒
    "proxmint": "https://cdn.jsdelivr.net/gh/proxmint/free-proxy-list@main/proxies/",
    "monosans": "https://cdn.jsdelivr.net/gh/monosans/proxy-list@main/proxies.json",
    "goodips": "https://www.goodips.com/",
    "zdaye": "https://www.zdaye.com/free/",
    "89ip": "https://www.89ip.cn/",
    "geonode": "https://proxylist.geonode.com/api/proxy-list?limit=500&page=1&sort_by=lastChecked&sort_type=desc",
}
AUTO_ORDER = ["proxmint", "monosans", "goodips", "zdaye", "89ip", "geonode"]
HP_RE = re.compile(r"\b\d{1,3}(?:\.\d{1,3}){3}:\d{2,5}\b")
IPV4 = r"\d{1,3}(?:\.\d{1,3}){3}"
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/131.0 Safari/537.36"}
PROBE_URL = "http://httpbin.org/ip"


def _valid(hp):
    ip, port = hp.split(":")
    try:
        a = ipaddress.ip_address(ip)
        if a.is_private or a.is_loopback or a.is_reserved or a.is_multicast or a.is_unspecified:
            return False
        if str(a).startswith(("192.0.2.", "198.51.100.", "203.0.113.")):  # 文档示例 IP
            return False
        return 1 <= int(port) <= 65535
    except ValueError:
        return False


def _scheme_of(token):
    t = str(token or "").strip().lower()
    if t.startswith("socks5"):
        return "socks5"
    if t.startswith("socks4"):
        return "socks4"
    if t in ("http", "https"):
        return "http"  # HTTP/HTTPS 代理都按 http:// 交给浏览器/requests（CONNECT 隧道）
    return None


def _push(out, seen, hp, scheme="http"):
    if not _valid(hp):
        return
    scheme = "http" if scheme in ("http", "https") else scheme
    url = f"{scheme}://{hp}"
    if url not in seen:
        seen.add(url)
        out.append(url)


def _html_rows(text):
    """从 HTML 标签文本里找 IP + 端口（支持分列两格 / `Port：8080`），顺带识别协议标签。"""
    tokens = [x for x in (re.sub(r"\s+", "", v) for v in re.findall(r">([^<>]+)<", text)) if x]
    rows = []
    for i in range(len(tokens) - 1):
        a = tokens[i]
        if not re.fullmatch(IPV4, a):
            continue
        m = re.fullmatch(r"(?:Port[:：])?(\d{2,5})", tokens[i + 1])
        if not m:
            continue
        scheme = "http"
        for extra in tokens[i + 2:i + 7]:
            sc = _scheme_of(extra)
            if sc:
                scheme = sc
                break
        rows.append((f"{a}:{m.group(1)}", scheme))
    return rows


def dallas_proxies():
    """从达拉斯文档提取入口，按优先级排序：
    8448 自动兜底(cliproxy 主 + UDeal 备；服务端 FIFO+探针) > 8443 UDeal 粘性(备用供应商)
    > 8445 cliproxy 粘性 > 8444 UDeal 轮换 > 8446 cliproxy 轮换。"""
    try:
        text = paths.DALLAS_DOC.read_text(encoding="utf-8")
        m = re.search(r"https://([^@\s/]+)@ai\.qnmd\.shop:844[3-68]", text)
        if not m:
            return []
        base = f"https://{m.group(1)}@ai.qnmd.shop"
        ports = set(re.findall(r"ai\.qnmd\.shop:(844[3-6]|8448)", text))
        return [f"{base}:{p}" for p in ("8448", "8443", "8445", "8444", "8446") if p in ports]
    except OSError:
        return []


def _get(url, timeout=15, direct_timeout=8):
    """直连优先；超时/连接失败/HTTP>=400 时改走达拉斯代理。返回 (response, route)。"""
    import requests

    def fetch(proxy=None, t=timeout):
        proxies = {"http": proxy, "https": proxy} if proxy else None
        return requests.get(url, headers=UA, timeout=(min(4, t), t), proxies=proxies)

    last = None
    try:
        r = fetch(t=direct_timeout)
        if r.status_code < 400:
            return r, "direct"
        last = f"direct http {r.status_code}"
        if r.status_code in (404, 405):
            raise RuntimeError(f"抓取失败: {url} ({last})")
    except RuntimeError:
        raise
    except Exception as e:  # noqa: BLE001
        last = f"direct {type(e).__name__}"
    for proxy in dallas_proxies():
        try:
            r = fetch(proxy=proxy)
            r.raise_for_status()
            return r, "dallas"
        except Exception as e:  # noqa: BLE001
            last = f"{last}; dallas {type(e).__name__}: {str(e)[:100]}"
    raise RuntimeError(f"抓取失败: {url} ({last})")


def _parse_proxmint(timeout):
    urls, seen, route = [], set(), "direct"
    base = SOURCES["proxmint"]
    for fname, scheme in (("http.txt", "http"), ("https.txt", "http"), ("socks5.txt", "socks5"), ("socks4.txt", "socks4")):
        r, rt = _get(base + fname, timeout=timeout)
        if rt != "direct":
            route = rt
        for hp in HP_RE.findall(r.text):
            _push(urls, seen, hp, scheme)
    return urls, route


def _parse_monosans(timeout):
    r, route = _get(SOURCES["monosans"], timeout=max(timeout, 20))
    data = json.loads(r.text)
    rows, urls, seen = [], [], set()
    for x in data:
        proto = str(x.get("protocol") or "").lower()
        host, port = x.get("host"), x.get("port")
        if proto not in ("http", "socks4", "socks5") or not host or not port:
            continue
        hp = f"{host}:{port}"
        if not _valid(hp):
            continue
        auth = ""
        if x.get("username"):
            auth = f"{quote(str(x['username']))}:{quote(str(x.get('password') or ''))}@"
        to = x.get("timeout")
        rows.append((float(to) if isinstance(to, (int, float)) else 99.0, f"{proto}://{auth}{hp}"))
    for _, url in sorted(rows, key=lambda z: z[0]):
        if url not in seen:
            seen.add(url)
            urls.append(url)
    return urls, route


def _parse_geonode_json(text):
    d = json.loads(text)
    rows, urls, seen = [], [], set()
    for x in d.get("data") or []:
        ip, port = x.get("ip"), str(x.get("port") or "")
        if not ip or not port.isdigit():
            continue
        hp = f"{ip}:{port}"
        if not _valid(hp):
            continue
        scheme = "http"
        for p in x.get("protocols") or []:
            sc = _scheme_of(p)
            if sc:
                scheme = sc
                break
        up = x.get("upTime") if isinstance(x.get("upTime"), (int, float)) else 0
        rt = x.get("responseTime") if isinstance(x.get("responseTime"), (int, float)) else 9999
        rows.append((-float(up), float(rt), f"{scheme}://{hp}"))
    for _, _, url in sorted(rows, key=lambda z: (z[0], z[1])):
        if url not in seen:
            seen.add(url)
            urls.append(url)
    return urls


def _parse_paged_html(base_url, page_url, pages=4, timeout=15):
    urls, seen, route = [], set(), "direct"
    for page in range(1, pages + 1):
        u = base_url if page == 1 else page_url.format(page=page)
        if page > 1:
            time.sleep(0.4)
        r, rt = _get(u, timeout=timeout)
        if rt != "direct":
            route = rt
        rows = _html_rows(r.text)
        if not rows:
            break
        before = len(urls)
        for hp, scheme in rows:
            _push(urls, seen, hp, scheme)
        if len(rows) < 10 or len(urls) == before:
            break
    return urls, route


def _parse_89ip(timeout):
    r, route = _get(SOURCES["89ip"], timeout=timeout)
    urls, seen = [], set()
    for hp, scheme in _html_rows(r.text):
        _push(urls, seen, hp, scheme)
    return urls, route


def _fetch_source(source, timeout=15):
    if source == "proxmint":
        return _parse_proxmint(timeout)
    if source == "monosans":
        return _parse_monosans(timeout)
    if source == "goodips":
        return _parse_paged_html("https://www.goodips.com/?page=1&size=100",
                                 "https://www.goodips.com/?page={page}&size=100", pages=4, timeout=timeout)
    if source == "zdaye":
        return _parse_paged_html("https://www.zdaye.com/free/", "https://www.zdaye.com/free/{page}/", pages=2, timeout=timeout)
    if source == "89ip":
        return _parse_89ip(timeout)
    if source == "geonode":
        r, route = _get(SOURCES["geonode"], timeout=max(timeout, 25))
        return _parse_geonode_json(r.text), route
    raise ValueError(f"source 只能是: auto, {', '.join(SOURCES)}")


def fetch_candidates(source, timeout=15, with_route=False):
    if source not in SOURCES:
        raise ValueError(f"source 只能是: auto, {', '.join(SOURCES)}")
    urls, route = _fetch_source(source, timeout=timeout)
    return (urls, route) if with_route else urls


def _probe(url, timeout=8):
    """复用 pool._probe：HTTPS 出口 IP + example.com 双目标验活。"""
    res = pool._probe({"url": url}, timeout=max(4, int(timeout or 8)))
    if res.get("ok") and res.get("ip"):
        return True, res["ip"]
    return False, res.get("error") or "probe failed"


def pull_free(source="auto", limit=10, timeout=8, save=True, enable=False):
    """拉取并验活免费代理。v1.25 起入池默认 disabled，需显式 enable=True 才会被选路。"""
    want = max(1, int(limit))
    queue = AUTO_ORDER if source == "auto" else [source]
    if source != "auto" and source not in SOURCES:
        raise ValueError(f"source 只能是: auto, {', '.join(SOURCES)}")
    healthy, added_ips, details = [], {}, []
    for src in queue:
        if len(healthy) >= want:
            break
        existing = {p.get("url") for p in store.load_doc()["proxies"]}
        try:
            candidates, route = fetch_candidates(src, timeout=max(15, timeout + 4), with_route=True)
        except Exception as e:  # noqa: BLE001
            if source != "auto":
                raise
            details.append({"source": src, "error": str(e)[:200]})
            continue
        candidates = [u for u in candidates if u not in existing]
        need = want - len(healthy)
        cap = need if source != "auto" else max(2, need * 3)
        tested = 0
        for url in candidates[:cap]:
            tested += 1
            ok, info = _probe(url, timeout=timeout)
            if not ok:
                continue
            healthy.append({"url": url, "ip": info, "source": src})
            if save:
                try:
                    pool.add_proxy(url, label=f"{src}-free", source=src, disabled=not bool(enable))
                    added_ips[url] = info
                except ValueError:
                    pass
            if len(healthy) >= want:
                break
        details.append({"source": src, "route": route, "candidates": len(candidates), "tested": tested})
    if added_ips:
        with store.LOCK:
            doc = store.load_doc()
            ts = time.strftime("%Y-%m-%d %H:%M:%S")
            for p in doc["proxies"]:
                if p.get("url") in added_ips:
                    p.update({"healthy": True, "last_ip": added_ips[p["url"]], "last_checked": ts})
            store.save_doc(doc)
    return {"ok": True, "source": source, "fetched": sum(d.get("candidates", 0) for d in details),
            "tested": sum(d.get("tested", 0) for d in details), "healthy": len(healthy),
            "added": len(added_ips), "saved": bool(save), "enabled": bool(enable),
            "note": ("已入池并启用" if enable else "已入池但默认 disabled；确认可用后用 bk proxy test / enable，或 bk proxy pull --enable"),
            "details": details, "proxies": healthy}