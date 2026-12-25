"""Offline unit tests for downloader (download 子命令包装): no network, no real engines.

Run: pytest -q tests/unit
"""
import os
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from browserkit import downloader


def test_auto_route():
    assert downloader.auto_route("magnet:?xt=urn:btih:abc123")[0] == "file.download"
    assert downloader.auto_route("https://cdn.example.com/a/index.m3u8?token=1")[0] == "stream.download"
    assert downloader.auto_route("https://www.xiaohongshu.com/explore/123")[0] == "media.xhs"
    assert downloader.auto_route("https://www.pixiv.net/users/1")[0] == "media.gallery"
    assert downloader.auto_route("https://www.bilibili.com/video/BV1xx")[0] == "media.download"
    assert downloader.auto_route("https://example.com/v.mp4")[0] == "media.download"


def test_build_argv_drops_empty_and_expands_repeat():
    cap = downloader.CAPABILITIES["media.download"]
    values = {"out": "OUT", "format": "b", "url": "https://x", "tools": "TOOLS"}
    argv = downloader.build_argv(cap["engines"][0]["args"], values)
    assert "--cookies" not in argv and "--proxy" not in argv
    assert argv[argv.index("-f") + 1] == "b"
    assert argv[-1] == "https://x"

    file_args = downloader.CAPABILITIES["file.download"]["engines"][0]["args"]
    argv = downloader.build_argv(file_args, {
        "out": "O", "name": "a.bin", "header": ["Cookie: x=1", "X-A: 2"], "proxy": "http://p:1",
        "insecure": "--check-certificate=false", "url": "https://x/a"})
    assert "--header=Cookie: x=1" in argv and "--header=X-A: 2" in argv
    assert "--all-proxy=http://p:1" in argv
    assert "--check-certificate=false" in argv
    assert argv[argv.index("-o") + 1] == "a.bin"

    # empty name → `-o {name}` 整项丢弃
    argv2 = downloader.build_argv(file_args, {"out": "O", "name": "", "url": "https://x/a"})
    assert "-o" not in argv2


def test_netscape_to_header():
    text = ("# Netscape HTTP Cookie File\n"
            ".example.com\tTRUE\t/\tFALSE\t0\tsid\tv1\n"
            ".example.com\tTRUE\t/\tFALSE\t0\tsid\tv2\n"
            "foo.local\tFALSE\t/\tFALSE\t0\tbar\tbaz\n")
    h = downloader.netscape_to_header(text)
    assert "sid=v2" in h and "bar=baz" in h and h.count("sid=") == 1


def test_native_dry_run_media(monkeypatch, tmp_path):
    monkeypatch.setenv("BK_DL_TOOLS_DIR", str(tmp_path))
    res = downloader.run("video", ["https://www.bilibili.com/video/BV1"], backend="native", dry_run=True)
    assert res["ok"] and res["dry_run"] and res["backend"] == "native"
    assert res["capability"] == "media.download"
    ids = [e["engine"] for e in res["engines"]]
    assert ids == ["ytdlp", "bbdown", "lux"]
    assert res["engines"][0]["argv"][-1] == "https://www.bilibili.com/video/BV1"

    # 非 B 站不启用 bbdown（when=bilibili.com）
    res2 = downloader.run("video", ["https://youtu.be/abc"], backend="native", dry_run=True)
    assert [e["engine"] for e in res2["engines"]] == ["ytdlp", "lux"]

    # --engine 强制指定
    res3 = downloader.run("video", ["https://youtu.be/abc"], engine="lux", backend="native", dry_run=True)
    assert [e["engine"] for e in res3["engines"]] == ["lux"]


def test_native_profile_cookie_opt_in_and_no_cookies(monkeypatch, tmp_path):
    monkeypatch.setattr(downloader.config, "get_profile", lambda n: {"proxy": None})
    # 默认关闭登录态复用：-p 只借代理/日志标记，不带 cookies
    res = downloader.run("video", ["https://www.bilibili.com/video/BV1"], profile="demo",
                         backend="native", dry_run=True)
    assert res["ok"] and "cookies_from" not in res and res["login_mode"] == "off"
    assert "use-cookies" in res.get("cookies_hint", "")
    plans = {e["engine"]: e["argv"] for e in res["engines"]}
    assert "--cookies" not in plans["ytdlp"] and "-c" not in plans["bbdown"]

    # 显式打开开关 --use-cookies 才导出：dry-run 用占位符，不真导出
    res_on = downloader.run("video", ["https://www.bilibili.com/video/BV1"], profile="demo",
                            use_cookies=True, backend="native", dry_run=True)
    assert res_on["ok"] and res_on["cookies_from"]["dry_run"] is True and res_on["login_mode"] == "profile"
    plans = {e["engine"]: e["argv"] for e in res_on["engines"]}
    assert "--cookies" in plans["ytdlp"] and plans["ytdlp"][plans["ytdlp"].index("--cookies") + 1].endswith("demo.txt")
    assert plans["bbdown"][plans["bbdown"].index("-c") + 1] == "<cookies-from-profile:demo>"

    # --no-cookies 优先于 --use-cookies
    res2 = downloader.run("video", ["https://www.bilibili.com/video/BV1"], profile="demo", no_cookies=True,
                          use_cookies=True, backend="native", dry_run=True)
    assert res2["ok"] and "cookies_from" not in res2 and res2["login_mode"] == "off"

    # --use-cookies 必须配 -p
    res3 = downloader.run("video", ["https://www.bilibili.com/video/BV1"], use_cookies=True,
                          backend="native", dry_run=True)
    assert res3["code"] == "MISSING_PROFILE"


def test_classify_resource():
    c = downloader.classify_resource
    assert c("https://cdn.x/a/index.m3u8?t=1")[0] == "stream"
    assert c("https://cdn.x/a/seg-1.ts")[0] == "segment"
    assert c("https://cdn.x/a/v.m4s")[0] == "segment"
    assert c("https://cdn.x/a/ep.mp4")[0] == "video"
    assert c("https://cdn.x/a/song.m4a")[0] == "audio"
    assert c("https://cdn.x/a/p.jpg")[0] == "image"
    assert c("https://cdn.x/a.zip")[0] == "file"
    assert c("https://cdn.x/a/track.json")[0] == "file"
    assert c("https://cdn.x/a/site.js")[0] is None
    assert c("https://cdn.x/a/logo.css")[0] is None
    assert c("blob:https://x/abc")[0] is None
    assert c("https://cdn.x/a/data", content_type="video/mp4")[0] == "video"
    assert c("https://cdn.x/a/api", content_type="application/octet-stream", source="perf", resource_type="other")[0] == "file"


def _fake_sniff_client(monkeypatch):
    from browserkit import client
    entries = [
        {"url": "https://cdn.example.com/v/index.m3u8?token=1", "resource_type": "xhr", "status": 200, "ok": True,
         "content_type": "application/vnd.apple.mpegurl", "bytes": 1200, "at": 0.1},
        {"url": "https://cdn.example.com/v/seg-1.ts", "resource_type": "media", "status": 200, "ok": True,
         "content_type": "video/mp2t", "bytes": 900000},
        {"url": "https://cdn.example.com/v/ep.mp4", "resource_type": "media", "status": 200, "ok": True,
         "content_type": "video/mp4", "bytes": 5000000},
        {"url": "https://cdn.example.com/img/pixel.gif", "resource_type": "image", "status": 200, "ok": True,
         "content_type": "image/gif", "bytes": 500},
        {"url": "https://cdn.example.com/a/broken.bin", "resource_type": "other", "status": 404,
         "failed": "HTTP 404", "content_type": "application/octet-stream", "bytes": 99999},
        {"url": "blob:https://example.com/abc", "resource_type": "media", "status": 200},
        {"url": "https://cdn.example.com/site.js", "resource_type": "script", "status": 200, "ok": True,
         "content_type": "application/javascript", "bytes": 50000},
    ]
    dom = {"url": "https://example.com/watch/123", "title": "Demo Page",
           "media": [{"url": "https://cdn.example.com/v/alt.m3u8", "tag": "video"}],
           "links": [{"url": "https://cdn.example.com/file/report.pdf", "text": "PDF", "download": True}],
           "images": [{"url": "https://cdn.example.com/img/big.jpg", "alt": "big"}],
           "resources": [{"url": "https://cdn.example.com/v/ep.mp4", "initiatorType": "video", "bytes": 5000000}]}

    def fake(profile, action, **params):
        if action == "netlog":
            return {"ok": True, "total": len(entries), "count": len(entries), "entries": entries}
        if action == "eval":
            return {"ok": True, "result": dom}
        raise AssertionError(action)

    monkeypatch.setattr(client, "api_action", fake)


def test_sniff_filters_and_ranks(monkeypatch):
    _fake_sniff_client(monkeypatch)
    res = downloader.sniff("demo")
    assert res["ok"] and res["profile"] == "demo" and res["page"]["title"] == "Demo Page"
    urls = [c["url"] for c in res["candidates"]]
    assert urls[0] == "https://cdn.example.com/v/index.m3u8?token=1"
    assert res["candidates"][0]["kind"] == "stream" and res["candidates"][0]["mode"] == "stream"
    assert res["candidates"][0]["rank"] == 1
    assert len([u for u in urls if u == "https://cdn.example.com/v/ep.mp4"]) == 1  # netlog+perf 去重
    assert urls[-1] == "https://example.com/watch/123"  # 页面自身兜底（低优先级）
    assert "https://cdn.example.com/v/seg-1.ts" not in urls
    assert res["skipped"]["segment"] == 1 and res["skipped"]["blob"] == 1
    assert res["skipped"]["failed"] == 1 and res["skipped"]["tiny"] == 1
    assert res["counts"]["stream"] == 2 and res["counts"]["video"] == 1 and res["counts"]["page"] == 1

    only_stream = downloader.sniff("demo", kind="stream")
    assert len(only_stream["candidates"]) == 2 and all(c["kind"] == "stream" for c in only_stream["candidates"])
    only_page = downloader.sniff("demo", kind="page")
    assert [c["kind"] for c in only_page["candidates"]] == ["page"]
    assert downloader.sniff("demo", kind="bogus")["code"] == "BAD_KIND"

    all_res = downloader.sniff("demo", include_all=True)
    kinds = {c["kind"] for c in all_res["candidates"]}
    assert "segment" in kinds and "image" in kinds and "file" in kinds
    # 页面本身是视频站时 page 候选排在 stream 之后、普通视频资源之前
    from browserkit import client
    monkeypatch.setattr(client, "api_action", lambda profile, action, **p: (
        {"ok": True, "entries": []} if action == "netlog" else
        {"ok": True, "result": {"url": "https://www.bilibili.com/video/BV1xx", "title": "B站视频",
                                "media": [{"url": "https://cdn.example.com/thumb.jpg", "tag": "poster"}],
                                "links": [], "images": [{"url": "https://cdn.example.com/avatar.jpg"}],
                                "resources": []}}))
    r = downloader.sniff("demo")
    assert [c["kind"] for c in r["candidates"]][:2] == ["page", "image"]
    assert r["candidates"][0]["mode"] == "video"


def test_sniff_download_pick_and_referer(monkeypatch, tmp_path):
    _fake_sniff_client(monkeypatch)
    monkeypatch.setenv("BK_DL_TOOLS_DIR", str(tmp_path))
    monkeypatch.setattr(downloader.config, "get_profile", lambda n: {"proxy": None})
    monkeypatch.setenv("BK_TBX_CLI", str(tmp_path / "no-tbx" / "cli.py"))

    # 没有该类型资源
    r0 = downloader.sniff_download("demo", kind="audio", backend="native", dry_run=True)
    assert r0["ok"] is False and r0["code"] == "NO_SNIFFED_RESOURCE"
    # pick 越界
    r1 = downloader.sniff_download("demo", pick=99, backend="native", dry_run=True)
    assert r1["ok"] is False and r1["code"] == "BAD_PICK"

    # 选第 1 个（m3u8 流）：自动带 Referer，登录态默认不借用
    res = downloader.sniff_download("demo", pick=1, backend="native", dry_run=True)
    assert res["ok"] and res["picked"]["kind"] == "stream" and res["picked"]["rank"] == 1
    assert res["login_mode"] == "off" and "cookies_from" not in res
    assert res["sniff"]["count"] >= 5 and res["sniff"]["candidates"]
    argv = " ".join(res["engines"][0]["argv"])
    assert "Referer: https://example.com/watch/123" in argv
    assert "https://cdn.example.com/v/index.m3u8?token=1" in argv

    # 打开 --use-cookies 时：dry-run 占位 cookies 进入 yt-dlp 兜底参数
    res2 = downloader.sniff_download("demo", pick=1, backend="native", dry_run=True, use_cookies=True)
    assert res2["ok"] and res2["login_mode"] == "profile" and res2["cookies_from"]["dry_run"] is True
    fallback = [e for e in res2["engines"] if e["engine"] == "ytdlp"][0]["argv"]
    assert "--cookies" in fallback


def test_export_profile_cookies_daemon_down(monkeypatch):
    from browserkit import client
    monkeypatch.setattr(client, "health", lambda timeout=1.5: None)
    r = downloader.export_profile_cookies("default")
    assert r["ok"] is False and r["code"] == "PROFILE_NOT_OPEN"
    assert r.get("next_action", {}).get("action") == "open"


def test_tbx_backend_fake_cli(monkeypatch, tmp_path):
    tbx = tmp_path / "tbx" / "cli.py"
    tbx.parent.mkdir(parents=True)
    tbx.write_text(
        "import json, sys\n"
        "print(json.dumps({'ok': True, 'capability': 'media.info', 'engine': 'ytdlp', 'run_id': 'r1',\n"
        " 'attempts': [{'engine': 'ytdlp', 'ok': True, 'ms': 3}], 'data': {'title': 'T'},\n"
        " 'artifacts': [], 'warnings': [], 'argv': sys.argv[1:]}))\n",
        encoding="utf-8")
    monkeypatch.setenv("BK_TBX_CLI", str(tbx))
    res = downloader.run("info", ["https://example.com/v"], backend="tbx")
    assert res["ok"] and res["backend"] == "tbx" and res["engine"] == "ytdlp"
    assert res["capability"] == "media.info"
    assert res["argv"][:3] == ["run", "media.info", "https://example.com/v"]
    assert res["data"]["url"] == "https://example.com/v"


def test_run_validation(monkeypatch, tmp_path):
    monkeypatch.setenv("BK_DL_TOOLS_DIR", str(tmp_path))
    assert downloader.run("bogus", ["https://x"], backend="native", dry_run=True)["code"] == "UNKNOWN_MODE"
    assert downloader.run("video", [], backend="native", dry_run=True)["code"] == "MISSING_URL"
    assert downloader.run("video", ["https://a", "https://b"], backend="native", dry_run=True)["code"] == "MULTI_URL_UNSUPPORTED"
    assert downloader.run("video", ["https://a"], proxy="weird", backend="native", dry_run=True)["code"] == "BAD_PROXY"
    # xhs 支持多链接（拼成一个 --url 参数）
    res = downloader.run("xhs", ["https://www.xiaohongshu.com/explore/1", "https://www.xiaohongshu.com/explore/2"],
                         backend="native", dry_run=True)
    assert res["ok"]
    argv = res["engines"][0]["argv"]
    assert argv[argv.index("--url") + 1] == ("https://www.xiaohongshu.com/explore/1 "
                                             "https://www.xiaohongshu.com/explore/2")


def test_collect_artifacts_skips_preexisting(tmp_path):
    (tmp_path / "old.txt").write_text("old", encoding="utf-8")
    before = downloader._snapshot_dir(tmp_path)
    (tmp_path / "new.mp4").write_bytes(b"1234")
    arts = downloader.collect_artifacts(tmp_path, before)
    names = [Path(a["path"]).name for a in arts]
    assert names == ["new.mp4"]
    assert arts[0]["kind"] == "video" and arts[0]["bytes"] == 4 and len(arts[0]["sha256"]) == 64


def test_sniff_annotations_and_summary(monkeypatch):
    _fake_sniff_client(monkeypatch)
    res = downloader.sniff("demo")
    c0 = res["candidates"][0]
    assert len(c0["id"]) == 8 and c0["format"] == "m3u8"
    assert c0["label"].startswith("[m3u8] 视频流：Demo Page") and "index.m3u8" in c0["label"]
    assert c0["origin"] == {"page_url": "https://example.com/watch/123", "page_title": "Demo Page"}
    assert "网络请求" in c0["source_label"]
    mp4 = [c for c in res["candidates"] if c["url"].endswith("ep.mp4")][0]
    assert mp4["format"] == "mp4" and mp4["label"].startswith("[mp4] 视频：Demo Page")
    assert "网络请求(media)" in mp4["source_label"] and "performance" in mp4["source_label"]
    alt = [c for c in res["candidates"] if c["url"].endswith("alt.m3u8")][0]
    assert "DOM <video>" in alt["source_label"]
    pdf = [c for c in res["candidates"] if c["url"].endswith("report.pdf")][0]
    assert pdf["format"] == "pdf" and pdf["kind"] == "file" and "DOM <a>" in pdf["source_label"]
    page = [c for c in res["candidates"] if c["kind"] == "page"][0]
    assert page["label"].startswith("[page] 整页资源：Demo Page")

    # 不联网的摘要：给每回合自动注入用
    from browserkit import client
    net = client.api_action("demo", "netlog", limit=0)["entries"]
    from browserkit import downloader as dl
    # 直接从 netlog 取不到 DOM（api_action 已 mock），通过 monkeypatch 临时抓取
    dom = None
    orig = client.api_action
    def cap(profile, action, **params):
        nonlocal dom
        r = orig(profile, action, **params)
        if action == "eval":
            dom = r.get("result")
        return r
    client.api_action = cap
    try:
        dl.sniff("demo")
    finally:
        client.api_action = orig
    sm = dl.summarize_resources(net, dom)
    assert sm["videos"] == 1 and sm["streams"] == 2 and sm["images"] == 1 and sm["files"] == 1
    assert sm["formats"]["mp4"] == 1 and sm["formats"]["m3u8"] == 2
    assert sm["top"][0]["id"] == c0["id"] and sm["top"][0]["format"] == "m3u8"
    assert sm["top"][0]["origin"]["page_url"] == "https://example.com/watch/123"
    assert "candidate" in sm["hint"]


def test_sniff_download_candidate_and_media_origin(monkeypatch, tmp_path):
    _fake_sniff_client(monkeypatch)
    monkeypatch.setenv("BK_DL_TOOLS_DIR", str(tmp_path))
    monkeypatch.setattr(downloader.config, "get_profile", lambda n: {"proxy": None})
    monkeypatch.setenv("BK_TBX_CLI", str(tmp_path / "no-tbx" / "cli.py"))
    res = downloader.sniff_download("demo", pick=1, backend="native", dry_run=True)
    cid = res["picked"]["id"]
    # 用稳定 id 选择同一候选
    r2 = downloader.sniff_download("demo", candidate=cid, backend="native", dry_run=True)
    assert r2["ok"] and r2["picked"]["id"] == cid
    assert r2["media_origin"]["id"] == cid and r2["media_origin"]["format"] == "m3u8"
    assert r2["media_origin"]["label"] == res["picked"]["label"]
    assert r2["media_origin"]["origin"]["page_title"] == "Demo Page"
    # 前缀也可命中
    r3 = downloader.sniff_download("demo", candidate=cid[:6], backend="native", dry_run=True)
    assert r3["ok"] and r3["picked"]["id"] == cid
    # 不存在 / 非法 id
    r4 = downloader.sniff_download("demo", candidate="deadbeef", backend="native", dry_run=True)
    assert r4["ok"] is False and r4["code"] == "CANDIDATE_NOT_FOUND"
    # 直接 url 下载也带 media_origin 标注
    r5 = downloader.run("video", ["https://cdn.example.com/v/ep.mp4"], backend="native", dry_run=True)
    assert r5["media_origin"]["format"] == "mp4" and r5["media_origin"]["label"].startswith("[mp4] 视频")


def test_probe_file_and_files(monkeypatch, tmp_path):
    import wave
    env_ff = os.environ.get("BK_FFPROBE")
    ff_path = env_ff or shutil.which("ffprobe")
    ff = Path(ff_path) if ff_path else None
    if ff and ff.exists():
        monkeypatch.setattr(downloader, "ffprobe_exe", lambda: ff)
    wav = tmp_path / "tone.wav"
    with wave.open(str(wav), "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(8000)
        w.writeframes(b"\x00\x00" * 800)
    r = downloader.probe_file(wav)
    assert r["ok"] and r["format"] == "wav" and r["category"] == "audio" and r["size"] > 44
    if ff and ff.exists():
        assert any(s.get("type") == "audio" for s in r.get("streams", []))
        assert "ffprobe" in r["methods"]
    assert "libmagic" in r["methods"] or "puremagic" in r["methods"] or "ffprobe" in r["methods"]

    txt = tmp_path / "note.txt"
    txt.write_text("hello", encoding="utf-8")
    rt = downloader.probe_file(txt)
    assert rt["ok"] and rt["format"] in ("txt", "bin") and rt["category"] in ("document", "binary", "other")
    if "libmagic" in rt["methods"]:
        assert rt["mime"] and "text" in rt["mime"]

    res = downloader.probe_files([str(wav), str(txt)])
    assert res["ok"] and res["count"] == 2 and len(res["files"]) == 2
    assert "libmagic" in res["tools"] and "puremagic" in res["tools"]
    assert "ffprobe" in res["tools"]
    assert downloader.probe_files([])["code"] == "MISSING_PATH"
    assert downloader.probe_file(tmp_path / "nope.mp4")["ok"] is False
    # CLI / MCP 模式别名
    assert downloader.caps()["probe"]["usage"].startswith("bk download probe")
    assert "auto_inject" in downloader.caps()["sniff"]