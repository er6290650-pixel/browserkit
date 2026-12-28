"""CLI handlers for community route share/search/import/list/remove (kept out of cli.py)."""
from __future__ import annotations

from . import route, route_community


def _share(args) -> dict:
    ids = list(getattr(args, "route_id", None) or [])
    out = route_community.share_pack(
        route_ids=ids or None,
        out=getattr(args, "out", None),
        author=str(getattr(args, "author", "") or ""),
        license=str(getattr(args, "license", "") or ""),
        name=str(getattr(args, "name", "") or ""),
        pack_id=getattr(args, "pack_id", None),
        local_path=route.store_path(),
    )
    return route.mark_experimental(out, "ucb")


def _community(args) -> dict:
    sub = getattr(args, "community_cmd", None) or "list"
    if sub == "search":
        return route_community.search_community(
            str(getattr(args, "query", "") or ""),
            intent=getattr(args, "intent", None),
            url=getattr(args, "url", None),
            top_k=int(getattr(args, "top_k", 10) or 10),
            local_path=route.store_path(),
            compatible_only=bool(getattr(args, "compatible_only", False)),
        )
    if sub == "import":
        source = getattr(args, "file", None) or getattr(args, "url", None)
        out = route_community.import_pack(str(source or ""),
                                          replace=bool(getattr(args, "replace", False)),
                                          local_path=route.store_path())
        return route.mark_experimental(out, "ucb")
    if sub == "list":
        return route_community.list_community(local_path=route.store_path())
    if sub == "remove":
        out = route_community.remove_community_route(
            route_id=getattr(args, "route_id", None),
            pack_id=getattr(args, "pack_id", None),
            yes=bool(getattr(args, "yes", False)),
            local_path=route.store_path(),
        )
        return route.mark_experimental(out, "ucb")
    return route.mark_experimental({"ok": False, "code": "USAGE",
                                    "error": f"未知 community 子命令: {sub}",
                                    "hint": "search/import/list/remove"}, "ucb")


def handle(args, sub: str) -> dict:
    if sub == "share":
        return _share(args)
    if sub == "community":
        return _community(args)
    return route.mark_experimental({"ok": False, "code": "USAGE",
                                    "error": f"未知 route 社区子命令: {sub}"}, "ucb")
