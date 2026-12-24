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


def select_proxy(profile_name, profile_cfg, mode_override=None, forced=None):
    """保持旧签名：返回 (entry_or_None, mode_label)。"""
    payload = {"consumer": profile_name}
    if profile_cfg.get("proxy") is not None:
        payload["profile_proxy"] = profile_cfg.get("proxy")
    if forced is not None:
        payload["forced"] = forced
    if mode_override is not None:
        payload["mode"] = mode_override
    res = pd_client.call("POST", "/v1/select", payload)
    return res.get("entry"), res.get("mode")


def rotate(profile_name=None):
    return pd_client.call("POST", "/v1/rotate", {"consumer": profile_name})


def report_proxy(pid, ok=True, error=None, ms=None, consumer=None):
    return pd_client.call("POST", "/v1/report", {"id": pid, "ok": ok, "error": error, "ms": ms,
                                                  "consumer": consumer})


def _eligible(doc):
    """兼容测试/诊断：只保留启用且非明确不健康的节点，健康节点为空时回退全部启用节点。"""
    entries = [p for p in doc.get("proxies", []) if not p.get("disabled")]
    ok = [p for p in entries if p.get("healthy") is not False]
    return ok or entries