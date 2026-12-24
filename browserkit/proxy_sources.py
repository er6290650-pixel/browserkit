"""browserkit 代理源适配：抓取/验活/入池都在 proxyd，本文件只保留旧调用入口。"""
from .proxyd_bridge import SOURCES, pd_client

__all__ = ["SOURCES", "pull_free", "dallas_proxies", "dallas_proxy"]


def pull_free(source="auto", limit=10, timeout=8, save=True):
    return pd_client.pull(source=source, limit=limit, timeout=timeout, dry_run=not save)


def dallas_proxies():
    return pd_client.dallas_proxies()


def dallas_proxy():
    urls = dallas_proxies()
    return urls[0] if urls else None