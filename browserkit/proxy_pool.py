"""browserkit 代理池薄适配层：数据与选路都在独立的 proxyd（127.0.0.1:8766）。

保留原有函数名，避免改动 session / CLI / MCP 的调用方式。
"""
from .proxyd_bridge import pd_client, pd_pool

MODES = pd_pool.MODES
parse_proxy_url = pd_pool.parse_proxy_url
normalize_proxy_url = pd_pool.normalize_proxy_url
_mask = pd_pool.mask_url


def load_doc():
    res = pd_client.list_proxies()
    return {"rotation": res.get("rotation", "sticky"), "proxies": res.get("proxies", [])}


def list_proxies(healthy=None, label=None):
    return pd_client.list_proxies(healthy=healthy, label=label)


def add_proxy(url, label="", region="", pid=None):
    return pd_client.call("POST", "/v1/proxies", {"url": url, "label": label, "region": region, "id": pid})


def import_proxies(text, label="", region="", prefix="p", source_name=""):
    return pd_client.call("POST", "/v1/import", {"text": text, "label": label, "region": region,
                                                "prefix": prefix, "source_name": source_name})


def remove_proxy(pid):
    return pd_client.call("DELETE", f"/v1/proxies/{pid}")


def set_disabled(pid, disabled=True):
    return pd_client.call("POST", f"/v1/proxies/{pid}/{'disable' if disabled else 'enable'}", {})


def set_mode(mode):
    return pd_client.call("POST", "/v1/mode", {"mode": mode})


def test_all(pid=None, concurrency=8, timeout=12, only_unhealthy=False):
    return pd_client.call("POST", "/v1/test", {"id": pid, "concurrency": concurrency, "timeout": timeout,
                                                "only_unhealthy": only_unhealthy}, timeout=600)


DIRECT_VALUES = ("direct", "none", "off", "")
AUTO_VALUES = ("auto", "pool")


def _call_select(profile_name, profile_proxy=None, forced=None, mode_override=None):
    payload = {"consumer": profile_name}
    if profile_proxy is not None:
        payload["profile_proxy"] = profile_proxy
    if forced is not None:
        payload["forced"] = forced
    if mode_override is not None:
        payload["mode"] = mode_override
    return pd_client.call("POST", "/v1/select", payload)


def _require_entry(res, profile_name):
    entry = (res or {}).get("entry")
    if not entry or not entry.get("url"):
        mode = (res or {}).get("mode") or "no_healthy_proxy"
        raise RuntimeError(
            f"代理池没有可用节点（profile={profile_name}, mode={mode}）："
            "请先用 `bk proxy test` 验活并启用健康节点，或改用 `--proxy direct`"
        )
    return entry, ((res or {}).get("mode") or "auto")


def select_proxy(profile_name, profile_cfg, mode_override=None, forced=None):
    """统一选路：返回 (entry_or_None, mode_label)。

    v1.25 语义：
    - profile.proxy 为 null/空/direct：直连，完全不访问代理池；
    - profile.proxy 为 auto/pool：按代理池轮换策略选健康节点；
    - profile.proxy 为 id/URL：固定该出口；
    - 本次显式 forced 优先于 profile（direct / auto / id / URL）。
    """
    cfg_proxy = (profile_cfg or {}).get("proxy")
    auto = False
    if forced is not None:
        f = str(forced).strip()
        low = f.lower()
        if low in DIRECT_VALUES:
            return None, "direct"
        if low in AUTO_VALUES:
            auto = True
            res = _call_select(profile_name, mode_override=mode_override)
        else:
            res = _call_select(profile_name, forced=f, mode_override=mode_override)
    else:
        if cfg_proxy is None:
            return None, "direct"
        cp = str(cfg_proxy).strip()
        if cp.lower() in DIRECT_VALUES:
            return None, "direct"
        if cp.lower() in AUTO_VALUES:
            auto = True
            res = _call_select(profile_name, mode_override=mode_override)
        else:
            res = _call_select(profile_name, profile_proxy=cp, mode_override=mode_override)
    if auto:
        return _require_entry(res, profile_name)
    entry = (res or {}).get("entry")
    return (entry, ((res or {}).get("mode") or "profile")) if entry else (None, "direct")


def rotate(profile_name=None):
    return pd_client.call("POST", "/v1/rotate", {"consumer": profile_name})


def report_proxy(pid, ok=True, error=None, ms=None, consumer=None):
    return pd_client.call("POST", "/v1/report", {"id": pid, "ok": ok, "error": error, "ms": ms,
                                                  "consumer": consumer})


def _eligible(doc):
    """兼容测试/诊断：只保留已启用且最后一次验活明确健康（healthy is True）的节点。"""
    return [p for p in doc.get("proxies", []) if not p.get("disabled") and p.get("healthy") is True]