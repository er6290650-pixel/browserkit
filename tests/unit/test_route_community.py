"""Community route packs: sanitized share, verified import, hybrid search, local-first fallback."""
import asyncio
import json

import pytest

from browserkit import cli, mcp_server, route, route_community


def _steps(url="${u}"):
    return [
        {"action": "goto", "url": url, "as": "nav"},
        {"action": "text", "max_chars": 100, "when": "${nav.ok}"},
    ]


def _route(rid="pricecrawl@shop.example", host="shop.example", intent="pricecrawl", name="price", **kw):
    raw = {
        "id": rid, "intent": intent, "name": name, "description": kw.pop("description", ""),
        "match": {"host": host, "path_prefix": kw.pop("path_prefix", "/p")},
        "steps": kw.pop("steps", _steps()),
        "verify": kw.pop("verify", {"require_ok": True, "text_contains": ["价格"]}),
    }
    raw.update(kw)
    return route.normalize_route(raw)


def _res(url="https://shop.example/p/1", text="价格 9 元", ok=True):
    return {
        "ok": ok, "code": "OK" if ok else "PAGE_LOAD_ERROR", "status": "completed" if ok else "failed",
        "duration_ms": 1000, "executed": 2, "total": 2,
        "steps": [
            {"action": "goto", "ok": ok, "url": url, "title": "P"},
            {"action": "text", "ok": True, "url": url, "title": "P", "text": text},
        ],
    }


def _write_local(path, routes):
    doc = route.load_store(str(path))
    for r in routes:
        doc["routes"][r["id"]] = r
    route.save_store(doc, str(path))


def _env(tmp_path, monkeypatch):
    local = tmp_path / "routes.json"
    comm = tmp_path / "community.json"
    monkeypatch.setenv("BK_ROUTES_PATH", str(local))
    monkeypatch.setenv("BK_COMMUNITY_ROUTES_PATH", str(comm))
    return local, comm


def test_share_sanitizes_personal_and_secret_strings_and_checksum(tmp_path):
    local = tmp_path / "routes.json"
    r = _route(description="联系 user@example.com 手机 13800138000 token=sk-SECRET123",
               name="价格抓取 user@example.com")
    _write_local(local, [r])
    out = tmp_path / "pack.json"
    res = route_community.share_pack(out=str(out), author="alice", license="MIT",
                                     name="demo", local_path=str(local))
    assert res["ok"] and res["route_count"] == 1 and out.exists()
    raw = out.read_text(encoding="utf-8")
    assert "user@example.com" not in raw and "13800138000" not in raw and "sk-SECRET123" not in raw
    pack = json.loads(raw)
    assert pack["format"] == "geodesic.route-pack/v1" and pack["checksum"].startswith("sha256:")
    parsed = route_community.validate_pack(pack)
    assert parsed["pack"]["author"] == "alice" and parsed["routes"][0]["source"] == "community"
    assert "stats" not in pack["routes"][0] and "created_at" not in pack["routes"][0]


def test_share_rejects_private_host_and_private_url(tmp_path):
    local = tmp_path / "routes.json"
    private_host = _route(rid="private@local", host="127.0.0.1", name="local")
    _write_local(local, [private_host])
    with pytest.raises(route.RouteError) as ei:
        route_community.share_pack(out=str(tmp_path / "a.json"), local_path=str(local))
    assert ei.value.code == "ROUTE_COMMUNITY_PRIVATE"
    local2 = tmp_path / "routes2.json"
    internal_url = _route(rid="private@steps", host="shop.example", name="step-private",
                          steps=[{"action": "goto", "url": "http://192.168.1.20/admin"},
                                 {"action": "text", "max_chars": 50}])
    _write_local(local2, [internal_url])
    with pytest.raises(route.RouteError) as ei2:
        route_community.share_pack(out=str(tmp_path / "b.json"), local_path=str(local2))
    assert ei2.value.code == "ROUTE_COMMUNITY_PRIVATE"


def test_validate_pack_rejects_tamper_and_private_route():
    r = _route()
    pack = route_community.make_pack([r], name="p")
    tampered = json.loads(json.dumps(pack))
    tampered["routes"][0]["name"] = "hacked"
    with pytest.raises(route.RouteError) as ei:
        route_community.validate_pack(tampered)
    assert ei.value.code == "ROUTE_COMMUNITY_CHECKSUM"
    bad = json.loads(json.dumps(pack))
    bad["routes"][0]["match"]["host"] = "localhost"
    bad["checksum"] = route_community._checksum(bad)
    with pytest.raises(route.RouteError) as ei2:
        route_community.validate_pack(bad)
    assert ei2.value.code == "ROUTE_COMMUNITY_PRIVATE"


def test_import_list_remove_and_id_collision_with_local(tmp_path, monkeypatch):
    local, comm = _env(tmp_path, monkeypatch)
    r = _route(rid="pricecrawl@shop.example", name="社区价格路线")
    _write_local(local, [r])
    pack_path = tmp_path / "pack.json"
    route_community.share_pack(out=str(pack_path), local_path=str(local), author="bob", pack_id="pack-demo")
    # 本地已有同 id 路线：导入时改名，避免覆盖/串统计
    _write_local(local, [r])
    imp = route_community.import_pack(str(pack_path), local_path=str(local))
    assert imp["imported_count"] == 1 and imp["imported"][0]["id"] != "pricecrawl@shop.example"
    rid = imp["imported"][0]["id"]
    listed = route_community.list_community(local_path=str(local))
    assert listed["count"] == 1 and listed["routes"][0]["source"] == "community"
    assert listed["routes"][0]["community"]["pack_id"] == "pack-demo"
    assert listed["pack_count"] == 1
    again = route_community.import_pack(str(pack_path), local_path=str(local))
    assert again["imported_count"] == 0 and again["skipped_count"] == 1
    rep = route_community.import_pack(str(pack_path), replace=True, local_path=str(local))
    assert rep["imported_count"] == 1 and rep["imported"][0]["id"] == rid
    no = route_community.remove_community_route(route_id=rid, local_path=str(local))
    assert no["code"] == "CONFIRM_REQUIRED"
    gone = route_community.remove_community_route(route_id=rid, yes=True, local_path=str(local))
    assert gone["removed_count"] == 1
    assert route_community.list_community(local_path=str(local))["count"] == 0
    assert comm.parent == local.parent


def test_search_hybrid_scores_compatibility_and_custom_embedder(tmp_path, monkeypatch):
    local, _ = _env(tmp_path, monkeypatch)
    r1 = _route(rid="pricecrawl@shop.example", host="shop.example", intent="pricecrawl",
                name="商品价格抓取", description="提取商品价格、库存与优惠信息", path_prefix="/p")
    r2 = _route(rid="article@news.example", host="news.example", intent="article",
                name="新闻正文提取", description="提取新闻正文长文章", path_prefix="/n",
                verify={"require_ok": True})
    packs = route_community.make_pack([r1, r2], pack_id="pack-search")
    p = tmp_path / "search.json"
    p.write_text(json.dumps(packs, ensure_ascii=False), encoding="utf-8")
    route_community.import_pack(str(p), local_path=str(local))
    res = route_community.search_community("商品价格 优惠", intent="pricecrawl",
                                           url="https://shop.example/p/9", top_k=5,
                                           local_path=str(local))
    assert res["ok"] and res["count"] == 2 and res["backend"] == "builtin-char-ngram-hash"
    top = res["results"][0]
    assert top["id"] == "pricecrawl@shop.example" and top["compatible"] is True
    assert {"bm25", "vector", "structured", "final", "why"} <= set(top)
    assert top["structured"] >= 0.8 and top["bm25"] > 0 and top["final"] > res["results"][1]["final"]
    only = route_community.search_community("新闻", intent="article",
                                            url="https://news.example/n/1", local_path=str(local),
                                            compatible_only=True)
    assert only["count"] == 1 and only["results"][0]["id"] == "article@news.example"
    calls = []
    def emb(text):
        calls.append(text)
        return [1.0, 0.0, 0.0]
    custom = route_community.search_community("价格", intent="pricecrawl",
                                               url="https://shop.example/p/1",
                                               local_path=str(local), embedder=emb, top_k=1)
    assert custom["backend"] == "custom-embedder" and calls


def test_fallback_local_priority_dry_run_and_persist_after_use(tmp_path, monkeypatch):
    local, _ = _env(tmp_path, monkeypatch)
    comm_route = _route(rid="price@community", name="社区价格路线")
    pack = route_community.make_pack([comm_route], pack_id="pack-fb")
    pp = tmp_path / "fb.json"
    pp.write_text(json.dumps(pack, ensure_ascii=False), encoding="utf-8")
    route_community.import_pack(str(pp), local_path=str(local))
    called = []
    async def no_batch(spec):
        called.append(spec)
        return _res()
    dry = asyncio.run(route.execute_request(
        {"action": "run", "intent": "pricecrawl", "url": "https://shop.example/p/9", "dry_run": True},
        call_batch=no_batch))
    assert dry["ok"] and dry["dry_run"] and dry["community_used"] is True
    assert called == []
    assert dry["selection"]["community"]["compatible"] is True
    assert dry["selection"]["community"]["final"] > 0
    assert route.load_store(str(local))["routes"] == {}
    # 不兼容 host 不走社区回退
    miss = asyncio.run(route.execute_request(
        {"action": "run", "intent": "pricecrawl", "url": "https://other.example/p/9", "dry_run": True},
        call_batch=no_batch))
    assert miss["ok"] is False and miss["code"] == "ROUTE_NOT_FOUND"
    # 真正执行成功后固化进本地库，保留社区来源与 provenance
    res = asyncio.run(route.execute_request(
        {"action": "run", "intent": "pricecrawl", "url": "https://shop.example/p/9"},
        call_batch=no_batch))
    assert res["ok"] and res["community_used"] is True and len(called) == 1
    saved = route.load_store(str(local))["routes"]
    assert list(saved) == ["price@community"]
    assert saved["price@community"]["source"] == "community"
    assert saved["price@community"]["community"]["pack_id"] == "pack-fb"
    assert saved["price@community"]["stats"]["trials"] == 1
    # 本地已有匹配路线：本地优先，不再提示社区回退
    second = asyncio.run(route.execute_request(
        {"action": "run", "intent": "pricecrawl", "url": "https://shop.example/p/9", "dry_run": True},
        call_batch=no_batch))
    assert second["community_used"] is False and second["selection"]["selected"] == "price@community"


def test_cli_share_import_search_list_remove(tmp_path, monkeypatch, capsys):
    local, _ = _env(tmp_path, monkeypatch)
    _write_local(local, [_route(name="CLI 社区价格")])
    out = tmp_path / "cli-pack.json"
    cli.main(["route", "share", "--out", str(out), "--author", "alice", "--license", "MIT"])
    shared = json.loads(capsys.readouterr().out)
    assert shared["ok"] and shared["route_count"] == 1 and out.exists()
    local.unlink()  # 导入到空本地库，保持原 id
    cli.main(["route", "community", "import", "--file", str(out)])
    imp = json.loads(capsys.readouterr().out)
    assert imp["ok"] and imp["imported_count"] == 1
    cli.main(["route", "community", "search", "--query", "价格", "--intent", "pricecrawl",
              "--url", "https://shop.example/p/1"])
    found = json.loads(capsys.readouterr().out)
    assert found["ok"] and found["results"][0]["id"] == "pricecrawl@shop.example"
    cli.main(["route", "community", "list"])
    listed = json.loads(capsys.readouterr().out)
    assert listed["ok"] and listed["count"] == 1
    with pytest.raises(SystemExit):
        cli.main(["route", "community", "remove", "--route-id", "pricecrawl@shop.example"])
    nope = json.loads(capsys.readouterr().out)
    assert nope["ok"] is False and nope["code"] == "CONFIRM_REQUIRED"
    cli.main(["route", "community", "remove", "--route-id", "pricecrawl@shop.example", "--yes"])
    gone = json.loads(capsys.readouterr().out)
    assert gone["ok"] and gone["removed_count"] == 1


def test_mcp_route_schema_lists_community_actions():
    tools = {t["name"]: t for t in mcp_server.TOOLS}
    props = tools["browser_route"]["inputSchema"]["properties"]
    assert {"community_search", "community_import", "community_share", "community_list",
            "community_remove"} <= set(props["action"]["enum"])
    assert {"query", "file", "out", "author", "license", "pack_id", "replace", "top_k"} <= set(props)
