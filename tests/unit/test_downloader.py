"""Offline unit tests for downloader (download 子命令包装): no network, no real engines.

Run: pytest -q tests/unit
"""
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


def test_native_profile_cookie_dry_run_and_no_cookies(monkeypatch, tmp_path):
    monkeypatch.setattr(downloader.config, "get_profile", lambda n: {"proxy": None})
    res = downloader.run("video", ["https://www.bilibili.com/video/BV1"], profile="demo",
                         backend="native", dry_run=True)
    assert res["ok"] and res["cookies_from"]["dry_run"] is True
    plans = {e["engine"]: e["argv"] for e in res["engines"]}
    assert "--cookies" in plans["ytdlp"] and plans["ytdlp"][plans["ytdlp"].index("--cookies") + 1].endswith("demo.txt")
    # dry-run 不真导出，用占位头演示 BBDown 的 -c
    assert plans["bbdown"][plans["bbdown"].index("-c") + 1] == "<cookies-from-profile:demo>"

    # --no-cookies：不导出 cookies，只保留 profile 标记
    res2 = downloader.run("video", ["https://www.bilibili.com/video/BV1"], profile="demo", no_cookies=True,
                          backend="native", dry_run=True)
    assert res2["ok"] and "cookies_from" not in res2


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