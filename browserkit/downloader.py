"""v1.8.0 下载工具包装：把 agent gjb 的下载能力统一收进 browserkit。

覆盖能力（按 URL / 模式路由）：
  media.download  yt-dlp → BBDown(仅 B 站) → lux        视频/音频站点
  media.info      yt-dlp -J                              只看元信息，不下载
  media.gallery   gallery-dl                             图库/画师站（Pixiv/X/Reddit/微博…）
  media.xhs       xhs-downloader                         小红书无水印图文/视频
  stream.download N_m3u8DL-RE → yt-dlp                   HLS(m3u8)/DASH(mpd)/MSS 分片流
  stream.record   streamlink → N_m3u8DL-RE（实时合并）    直播录制（阻塞）
  stream.watch    DouyinLiveRecorder                     多平台值守录制（阻塞）
  file.download   aria2 多线程/断点续传/磁力              直链大文件/批量/磁力
两个后端（自动选择）：
  tbx     复用 agent gjb 的 tbx（<agent gjb>/tbx/cli.py），引擎/代理/日志一次到位
  native  找不到 tbx 时直接调用本地引擎（同级 tools/<tool>/... 或 PATH）

与 browserkit 的联动：
  -p <profile>   借用该 profile 的代理/日志标记；登录态复用默认关闭，加 --use-cookies 才从已打开会话导出 cookies
  --proxy auto   走 browserkit 共用代理池（proxyd /v1/select），支持 label:渠道 id:节点 direct URL
  --out DIR      默认落 data/downloads/tool/<时间戳>/，结果带 artifacts（path/bytes/kind/sha256）
  sniff          嗅探已打开页面加载的资源（netlog + DOM + performance），推荐下载模式并可 --pick N 直接下载
  所有调用都会写入 browserkit 本地日志（bk logs tail --action download 复盘）
"""
from __future__ import annotations
from .log_utils import ignore as _log_ignore

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
import uuid
from pathlib import Path
from urllib.parse import unquote, urlsplit

from . import config, paths, privacy_vault

VIDEO_EXT = {".mp4", ".mkv", ".flv", ".ts", ".webm", ".mov", ".m4v", ".avi", ".wmv", ".m3u8"}
AUDIO_EXT = {".mp3", ".m4a", ".aac", ".wav", ".flac", ".ogg", ".opus"}
IMAGE_EXT = {".jpg", ".jpeg", ".png", ".webp", ".gif", ".bmp"}

# v1.27：目录扫描/产物收集上限，避免 --out 指向大目录时全量 rglob 卡死
MAX_SCAN_FILES = 5000
MAX_ARTIFACT_FILES = 500
DOC_EXT = {".md", ".html", ".htm", ".txt", ".json", ".jsonl", ".csv", ".xml", ".srt", ".ass"}

PROGRESS_RE = re.compile(r"^\[download\]\s+\d|ETA|KiB / |MiB / |\d+% of |\[[=>\- ]{10,}\]")

# 模式别名 → 能力 id
MODE_ALIASES = {
    "auto": "auto",
    "media": "media.download",
    "video": "media.download",
    "info": "media.info",
    "gallery": "media.gallery",
    "xhs": "media.xhs",
    "stream": "stream.download",
    "record": "stream.record",
    "watch": "stream.watch",
    "file": "file.download",
}

# 自动路由的站点特征
XHS_HOSTS = ("xiaohongshu.com", "xhslink.com")
GALLERY_HOSTS = ("pixiv.net", "pximg.net", "twitter.com", "x.com", "reddit.com", "redd.it",
                 "weibo.com", "weibo.cn", "instagram.com", "pinterest.", "tumblr.com",
                 "danbooru.donmai.us", "gelbooru.com", "deviantart.com", "flickr.com",
                 "bsky.app", "threads.net")

# 能力表：参数 / 引擎顺序 / 命令行模板（{xx} 占位符无值则整项丢弃）
# 模板里 {tools} = 同级 tools 目录（agent gjb 布局），用于定位 ffmpeg
CAPABILITIES = {
    "media.info": {
        "desc": "查视频元信息（标题/作者/时长/简介/分辨率数），不下载。引擎 yt-dlp。",
        "usage": "bk download info <url> [--cookies cookies.txt] [--proxy ...]",
        "params": {"url": {"required": True, "desc": "视频链接"},
                   "cookies": {"desc": "Netscape cookies.txt"},
                   "proxy": {"desc": "代理"}},
        "engines": [{"id": "ytdlp", "parse": "ytdlp_info",
                     "args": ["-J", "--no-warnings", "--cookies", "{cookies}", "--proxy", "{proxy}", "{url}"]}],
        "examples": ["bk download info \"https://www.bilibili.com/video/BV1xx411c7mD\""],
    },
    "media.download": {
        "desc": "下载视频到本地。依次尝试 yt-dlp → BBDown（仅 B 站）→ lux；默认不整列表下载。",
        "usage": "bk download video <url> [--format 选择器] [--cookies cookies.txt] [--cookie 字符串] [--proxy ...] [--out 目录]",
        "params": {"url": {"required": True, "desc": "视频链接"},
                   "format": {"default": "bv*+ba/b", "desc": "yt-dlp 格式选择器"},
                   "cookies": {"desc": "Netscape cookies.txt（yt-dlp 用）"},
                   "cookie": {"desc": "Cookie 字符串（BBDown 用）"},
                   "proxy": {"desc": "代理"},
                   "out": {"desc": "输出目录"}},
        "engines": [
            {"id": "ytdlp", "parse": "text",
             "args": ["-P", "{out}", "-f", "{format}", "-N", "4", "--no-playlist",
                      "--merge-output-format", "mp4", "--ffmpeg-location", "{tools}/ffmpeg/bin",
                      "--cookies", "{cookies}", "--proxy", "{proxy}", "{url}"]},
            {"id": "bbdown", "when": "bilibili.com", "parse": "text",
             "args": ["{url}", "--work-dir", "{out}", "--ffmpeg-path", "{tools}/ffmpeg/bin/ffmpeg.exe",
                      "-q", "1080P 高码率,1080P 高清", "-c", "{cookie}"]},
            {"id": "lux", "parse": "text", "args": ["-o", "{out}", "{url}"]},
        ],
        "examples": ["bk download video \"https://www.bilibili.com/video/BV1xx\"",
                     "bk download video \"https://www.youtube.com/watch?v=xxx\" --format \"bv*[height=1080]+ba/b\""],
    },
    "media.gallery": {
        "desc": "批量下载图库/画师站图片视频（Pixiv/X/Reddit/微博等 150+ 站），引擎 gallery-dl。",
        "usage": "bk download gallery <url> [--cookies cookies.txt] [--proxy ...] [--out 目录]",
        "params": {"url": {"required": True, "desc": "作品/画师/标签页链接"},
                   "cookies": {"desc": "Netscape cookies.txt"},
                   "proxy": {"desc": "代理"},
                   "out": {"desc": "输出目录"}},
        "engines": [{"id": "gallery-dl", "parse": "text",
                     "args": ["-d", "{out}", "--cookies", "{cookies}", "--proxy", "{proxy}", "{url}"]}],
        "examples": ["bk download gallery \"https://www.pixiv.net/users/12345\""],
    },
    "media.xhs": {
        "desc": "下载小红书无水印图文/视频（xhs-downloader，多个链接空格分隔）。",
        "usage": "bk download xhs <url...> [--cookie \"a1=...\"] [--proxy ...] [--out 目录]",
        "params": {"url": {"required": True, "desc": "小红书作品链接（多个空格分隔）"},
                   "cookie": {"desc": "小红书网页版 Cookie 字符串"},
                   "proxy": {"desc": "代理"},
                   "out": {"desc": "输出目录"}},
        "engines": [{"id": "xhs", "parse": "text",
                     "args": ["--url", "{url}", "--work_path", "{out}", "--cookie", "{cookie}", "--proxy", "{proxy}"]}],
        "examples": ["bk download xhs \"https://www.xiaohongshu.com/explore/xxxx\""],
    },
    "stream.download": {
        "desc": "下载 HLS(m3u8)/DASH(mpd)/MSS 分片流（可解密、多线程、直播实时合并）。依次尝试 N_m3u8DL-RE → yt-dlp。",
        "usage": "bk download stream <m3u8/mpd url> [--name 文件名] [--header \"Referer: ...\"] [--out 目录]",
        "params": {"url": {"required": True, "desc": "m3u8/mpd/ism 地址"},
                   "name": {"default": "video", "desc": "保存文件名（不含扩展名）"},
                   "header": {"desc": "请求头（如 Cookie / Referer）"},
                   "format": {"default": "bv*+ba/b", "desc": "yt-dlp 兜底格式选择器"},
                   "cookies": {"desc": "cookies.txt（yt-dlp 兜底）"},
                   "proxy": {"desc": "代理"},
                   "out": {"desc": "输出目录"}},
        "engines": [
            {"id": "n-m3u8dl-re", "parse": "text",
             "args": ["{url}", "--save-dir", "{out}", "--save-name", "{name}", "--auto-select",
                      "--thread-count", "16", "--ffmpeg-binary-path", "{tools}/ffmpeg/bin/ffmpeg.exe",
                      "-H", "{header}"]},
            {"id": "ytdlp", "parse": "text",
             "args": ["-P", "{out}", "-o", "{name}.%(ext)s", "-f", "{format}",
                      "--ffmpeg-location", "{tools}/ffmpeg/bin", "--cookies", "{cookies}",
                      "--proxy", "{proxy}", "{url}"]},
        ],
        "examples": ["bk download stream \"https://example.com/index.m3u8\" --name demo --header \"Referer: https://example.com\""],
    },
    "stream.record": {
        "desc": "录制直播流（前台阻塞，直到流结束/停进程）。依次尝试 streamlink → N_m3u8DL-RE 直播合并。",
        "usage": "bk download record <直播页或流地址> [--name 文件名] [--quality best] [--out 目录]",
        "params": {"url": {"required": True, "desc": "直播页面 URL 或 m3u8 地址"},
                   "name": {"default": "live", "desc": "保存文件名（不含扩展名）"},
                   "quality": {"default": "best", "desc": "streamlink 画质，如 best/1080p/720p"},
                   "out": {"desc": "输出目录"}},
        "engines": [
            {"id": "streamlink", "parse": "text",
             "args": ["--record", "{out}/{name}.ts", "--stream-types", "hls", "{url}", "{quality}"]},
            {"id": "n-m3u8dl-re", "parse": "text",
             "args": ["{url}", "--save-dir", "{out}", "--save-name", "{name}", "--auto-select",
                      "--live-real-time-merge", "--ffmpeg-binary-path", "{tools}/ffmpeg/bin/ffmpeg.exe"]},
        ],
        "examples": ["bk download record \"https://www.twitch.tv/xxx\" --name live1 --quality best"],
    },
    "stream.watch": {
        "desc": "多平台直播间值守录制（40+ 平台，循环监控开播；先编辑 tools/douyinliverecorder/src/config/URL_config.ini）。",
        "usage": "bk download watch",
        "params": {},
        "engines": [{"id": "douyinliverecorder", "parse": "text", "args": []}],
        "examples": ["bk download watch"],
    },
    "file.download": {
        "desc": "直链大文件/批量/磁力下载（aria2 多线程分片、断点续传）。适合软件包、模型、镜像、数据集、BT/磁力。",
        "usage": "bk download file <url> [--name 文件名] [--header \"Key: Value\" ...] [--proxy auto|direct|label:渠道|id:节点|URL] [--out 目录] [--insecure]",
        "params": {"url": {"required": True, "desc": "直链 URL（http/https/ftp）或 magnet 磁力链接"},
                   "name": {"desc": "保存文件名（含扩展名；不传则按 URL 推断）"},
                   "header": {"repeat": True, "desc": "请求头，如 \"Authorization: Bearer xxx\"；可重复"},
                   "proxy": {"desc": "代理"},
                   "out": {"desc": "输出目录"},
                   "insecure": {"flag": "--check-certificate=false", "desc": "开关：跳过 TLS 证书校验"}},
        "engines": [{"id": "aria2", "parse": "text",
                     "args": ["-d", "{out}", "-o", "{name}", "-x", "16", "-s", "16", "-k", "1M",
                              "--all-proxy={proxy}", "--header={header}", "{insecure}", "{url}"]}],
        "examples": ["bk download file \"https://example.com/big.iso\" --name big.iso",
                     "bk download file \"https://example.com/a.json\" --header \"Authorization: Bearer xxx\" --proxy auto"],
    },
}

# 引擎 id → agent gjb tools 目录内相对路径 + PATH 兜底可执行名
ENGINE_LAYOUT = {
    "ytdlp": {"rel": ["ytdlp/ytdlp.cmd", "ytdlp/ytdlp.exe", "ytdlp/bin/yt-dlp.exe", "ytdlp/.venv/Scripts/yt-dlp.exe"],
              "bin": ["yt-dlp", "yt-dlp.exe"]},
    "bbdown": {"rel": ["bbdown/bbdown.cmd", "bbdown/bin/BBDown.exe"], "bin": ["BBDown", "BBDown.exe", "bbdown"]},
    "lux": {"rel": ["lux/lux.cmd", "lux/bin/lux.exe"], "bin": ["lux", "lux.exe"]},
    "gallery-dl": {"rel": ["gallery-dl/gallery-dl.cmd", "gallery-dl/gallery-dl.exe"],
                   "bin": ["gallery-dl", "gallery-dl.exe"]},
    "xhs": {"rel": ["xhs-downloader/xhs-downloader.cmd"], "bin": ["xhs-downloader", "xhs-downloader.exe"]},
    "n-m3u8dl-re": {"rel": ["n-m3u8dl-re/n-m3u8dl-re.cmd", "n-m3u8dl-re/bin/N_m3u8DL-RE.exe"],
                    "bin": ["N_m3u8DL-RE", "N_m3u8DL-RE.exe"]},
    "streamlink": {"rel": ["streamlink/streamlink.cmd", "streamlink/.venv/Scripts/streamlink.exe"],
                   "bin": ["streamlink", "streamlink.exe"]},
    "aria2": {"rel": ["aria2/aria2.cmd", "aria2/bin/aria2c.exe"], "bin": ["aria2c", "aria2c.exe"]},
    "douyinliverecorder": {"rel": ["douyinliverecorder/douyinliverecorder.cmd"], "bin": []},
}


# ---------------- 发现 / 诊断 ----------------
_TOOLS_MARKERS = ("ytdlp", "ffmpeg", "aria2", "gallery-dl", "xhs-downloader", "n-m3u8dl-re",
                  "streamlink", "bbdown", "lux", "douyinliverecorder")


def _looks_like_tools_dir(p: Path) -> bool:
    try:
        return p.is_dir() and any((p / n).exists() for n in _TOOLS_MARKERS)
    except Exception:
        return False


def tools_dir() -> Path | None:
    """下载引擎所在的 tools 目录：BK_DL_TOOLS_DIR → 同级 tools（agent gjb 布局）→ 自身。"""
    env = os.environ.get("BK_DL_TOOLS_DIR")
    if env and Path(env).is_dir():
        return Path(env)
    for c in (paths.ROOT.parent, paths.ROOT):
        if _looks_like_tools_dir(c):
            return c
    return None


def tbx_cli() -> Path | None:
    """agent gjb 的 tbx 统一入口：BK_TBX_CLI → <agent gjb>/tbx/cli.py 等候选。"""
    env = os.environ.get("BK_TBX_CLI")
    if env:
        p = Path(env)
        if p.exists():
            return p
    for c in (paths.ROOT.parent.parent / "tbx" / "cli.py",
              paths.ROOT.parent / "tbx" / "cli.py",
              paths.ROOT / "tbx" / "cli.py"):
        try:
            if c.exists():
                return c
        except Exception:
            _log_ignore(__name__, "line 246"); continue
    return None


def tbx_python() -> str:
    """跑 tbx 的解释器：BK_TBX_PY → GJB_PYTHON → tbx/python.path → 当前解释器 → PATH。"""
    for name in ("BK_TBX_PY", "GJB_PYTHON"):
        v = os.environ.get(name)
        if v and Path(v).exists():
            return v
    tbx = tbx_cli()
    if tbx is not None:
        override = tbx.parent / "python.path"
        if override.exists():
            try:
                line = override.read_text(encoding="utf-8-sig", errors="replace").splitlines()[0].strip()
                if line and Path(line).exists():
                    return line
            except Exception:
                _log_ignore(__name__, "line 265")
    if Path(sys.executable).exists():
        return sys.executable
    return shutil.which("python") or "python"


def find_engine(engine_id: str) -> Path | None:
    layout = ENGINE_LAYOUT.get(engine_id)
    if not layout:
        return None
    bases = []
    env = os.environ.get("BK_DL_TOOLS_DIR")
    if env:
        bases.append(Path(env))
    bases += [paths.ROOT.parent, paths.ROOT]
    seen = set()
    for base in bases:
        key = str(base)
        if key in seen:
            continue
        seen.add(key)
        for rel in layout.get("rel", []):
            p = base / rel
            try:
                if p.exists():
                    return p
            except Exception:
                _log_ignore(__name__, "line 292"); continue
    for name in layout.get("bin", []):
        w = shutil.which(name)
        if w:
            return Path(w)
    return None


def _capability_engines(cap: dict) -> list[str]:
    out = []
    for e in CAPABILITIES[cap]["engines"]:
        if e["id"] not in out:
            out.append(e["id"])
    return out


def caps() -> dict:
    return {
        "ok": True,
        "backend": "tbx" if tbx_cli() else "native",
        "tbx_cli": str(tbx_cli()) if tbx_cli() else None,
        "tools_dir": str(tools_dir()) if tools_dir() else None,
        "modes": dict(MODE_ALIASES),
        "capabilities": [{
            "id": cid, "desc": c["desc"], "usage": c["usage"],
            "engines": [{"id": e["id"], **({"when": e["when"]} if e.get("when") else {})} for e in c["engines"]],
            "params": {k: {kk: vv for kk, vv in v.items() if kk in ("required", "default", "repeat", "flag", "desc")}
                       for k, v in c["params"].items()},
            "examples": c.get("examples", []),
        } for cid, c in CAPABILITIES.items()],
        "hint": "用法：bk download <mode> <url> ...；mode=auto（默认）按 URL 路由。"
                "-p <profile> 只用该 profile 的代理/日志标记，登录态复用默认关闭（需要时加 --use-cookies，需先 bk open）；"
                "--proxy auto 走代理池；--dry-run 只看命令；"
                "嗅探已打开页面资源：bk download sniff -p <profile> [--candidate id|--pick N|--download]；"
                "本地文件格式探测：bk download probe <file> [file...]。",
        "sniff": {
            "usage": "bk download sniff -p <profile> [--kind stream|video|audio|image|file|page|media] [--all] [--limit N]",
            "download_usage": "bk download sniff -p <profile> --candidate <id>（或 --pick N）[--use-cookies] [--out DIR] [--dry-run]",
            "desc": "嗅探已打开页面已加载/正在播放的资源（netlog + DOM video/source/a/img + performance），"
                    "候选带 id/label/format（mp4/mp3/m3u8…）/origin{page_url,page_title}/source_label（网络请求(media)/DOM <video>/performance/当前页面）；"
                    "下载自动带 Referer，回执带 picked 与 media_origin 标注；登录态默认不借用，需要时加 --use-cookies",
            "sources": ["netlog", "dom", "perf", "page"],
            "auto_inject": "每回合回执会自动带 media_sniff 摘要（videos/audios/streams/images/files/formats/top）",
        },
        "probe": {
            "usage": "bk download probe <file> [file...]",
            "desc": "本地文件格式探测：libmagic（全格式魔数库）→ puremagic 兜底 → ffprobe（媒体容器/编码/流/时长/码率）→ 后缀兜底；"
                    "输出 format/format_long/mime/category/streams/duration_s/bit_rate/tool",
            "tools": {"libmagic": _try_import("magic"), "puremagic": _try_import("puremagic"),
                      "ffprobe": str(ffprobe_exe()) if ffprobe_exe() else None},
        },
        "formats": {"标注": "候选与产物均带 format（短格式 token：mp4/mp3/m3u8/jpg/pdf/bin…）+ category"},
    }


def doctor(timeout: int = 60) -> dict:
    tbx = tbx_cli()
    res = {"ok": False, "backend": "tbx" if tbx else "native", "tbx_cli": str(tbx) if tbx else None,
           "tbx_python": tbx_python() if tbx else None, "tools_dir": str(tools_dir()) if tools_dir() else None,
           "format_tools": {"libmagic": _try_import("magic"), "puremagic": _try_import("puremagic"),
                            "ffprobe": str(ffprobe_exe()) if ffprobe_exe() else None},
           "tbx": None, "engines": {}}
    for eid in ENGINE_LAYOUT:
        p = find_engine(eid)
        res["engines"][eid] = {"available": bool(p), "cmd": str(p) if p else None}
    if tbx:
        env = _child_env()
        try:
            r = subprocess.run([tbx_python(), str(tbx), "doctor"], capture_output=True, text=True,
                               encoding="utf-8", errors="replace", timeout=timeout, env=env)
            res["tbx"] = _parse_json(r.stdout) or {"ok": False, "stdout": (r.stdout or "")[:500], "stderr": (r.stderr or "")[:500]}
            res["ok"] = bool(res["tbx"].get("ok"))
        except Exception as e:  # noqa: BLE001
            res["tbx"] = {"ok": False, "error": f"{type(e).__name__}: {e}"[:300]}
    else:
        core = ("ytdlp", "gallery-dl", "xhs", "n-m3u8dl-re", "streamlink", "aria2")
        res["ok"] = all(res["engines"][e]["available"] for e in core)
    if not res["ok"]:
        res.setdefault("hint", "下载引擎未就绪：agent gjb 布局下应有 <agent gjb>/tools/<引擎>/；"
                              "或设 BK_DL_TOOLS_DIR / BK_TBX_CLI 指向对应位置，或用 --backend native")
    return res


# ---------------- 路由 / 参数装配 ----------------
def auto_route(url: str) -> tuple[str, str]:
    """按 URL 自动选能力，返回 (capability_id, 理由)。"""
    u = str(url or "").strip().lower()
    path = u.split("?", 1)[0]
    if u.startswith("magnet:"):
        return "file.download", "磁力链接 → aria2 断点续传"
    if path.endswith((".m3u8", ".mpd", ".ism")):
        return "stream.download", "分片流地址（m3u8/mpd/ism）→ N_m3u8DL-RE"
    host = urlsplit(u).netloc
    if any(h in host for h in XHS_HOSTS):
        return "media.xhs", "小红书链接 → xhs-downloader 无水印"
    if any(h in host for h in GALLERY_HOSTS):
        return "media.gallery", "图库/画师站 → gallery-dl 批量"
    return "media.download", "视频站默认 → yt-dlp → BBDown(B站) → lux"


def _fill_template(template: str, values: dict) -> str:
    out = re.sub(r"\{(\w+)\}", lambda m: str(values[m.group(1)]), template)
    if any(p in template for p in ("{tools}", "{out}", "{root}")):
        if os.name == "nt":
            out = out.replace("/", "\\")
    return out


def _expand_token(template: str, values: dict) -> list[str]:
    names = re.findall(r"\{(\w+)\}", template)
    if len(names) == 1 and isinstance(values.get(names[0]), list):
        out = []
        for item in values[names[0]]:
            if item in (None, ""):
                continue
            merged = dict(values)
            merged[names[0]] = item
            out.append(_fill_template(template, merged))
        return out
    if any(values.get(n) in (None, "", []) for n in names):
        return []
    return [_fill_template(template, values)]


def build_argv(templates: list, values: dict) -> list[str]:
    """按模板拼 argv：占位符没值的参数整项丢弃（含前面的 flag，如 `--cookies {cookies}`）。"""
    out, i = [], 0
    while i < len(templates):
        t = templates[i]
        if re.search(r"\{\w+\}", t):
            out.extend(_expand_token(t, values))
            i += 1
        elif t.startswith("-") and i + 1 < len(templates) and re.search(r"\{\w+\}", templates[i + 1]):
            for v in _expand_token(templates[i + 1], values):
                out += [t, v]
            i += 2
        else:
            out.append(t)
            i += 1
    return out


def netscape_to_header(text: str) -> str:
    """从 Netscape cookies.txt 生成 Cookie 请求头字符串（同名取最后一条）。"""
    seen = {}
    for ln in (text or "").splitlines():
        if not ln.strip() or ln.startswith("#"):
            continue
        cols = ln.rstrip("\n").split("\t")
        if len(cols) >= 7:
            seen[cols[5]] = cols[6]
    return "; ".join(f"{k}={v}" for k, v in seen.items())


def _child_env() -> dict:
    env = os.environ.copy()
    env.update({"PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8", "PYTHONWARNINGS": "ignore"})
    return env


def _parse_json(text: str):
    s = (text or "").strip()
    if not s:
        return None
    try:
        return json.loads(s)
    except Exception:
        _log_ignore(__name__, "line 459")
    a, b = s.find("{"), s.rfind("}")
    if a != -1 and b > a:
        try:
            return json.loads(s[a:b + 1])
        except Exception:
            return None
    return None


def _strip_progress(text: str) -> str:
    lines = [ln for ln in (text or "").splitlines() if ln.strip() and not PROGRESS_RE.search(ln)]
    return "\n".join(lines)


def _kind_of(path) -> str:
    ext = Path(path).suffix.lower()
    if ext in VIDEO_EXT:
        return "video"
    if ext in AUDIO_EXT:
        return "audio"
    if ext in IMAGE_EXT:
        return "image"
    if ext in DOC_EXT:
        return "doc"
    return "other"


def _path_within(path: Path, root: Path) -> bool:
    try:
        p = os.path.normcase(os.path.realpath(str(path)))
        r = os.path.normcase(os.path.realpath(str(root)))
        return os.path.commonpath([p, r]) == r
    except (OSError, ValueError):
        return False


def _iter_files_limited(root: Path, limit: int | None = None):
    """有界遍历目录（按目录/文件名排序，达到上限即停），避免大目录长时间 IO。"""
    if limit is None:
        limit = MAX_SCAN_FILES
    count = 0
    if not root or not root.exists():
        return
    try:
        for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
            dirnames.sort()
            filenames.sort()
            for name in filenames:
                if count >= limit:
                    return
                p = Path(dirpath) / name
                try:
                    if p.is_file():
                        yield p
                        count += 1
                except OSError:
                    _log_ignore(__name__, "line 516"); continue
    except OSError:
        return


def _snapshot_dir(d: Path | None) -> dict:
    snap = {}
    if not d or not d.exists():
        return snap
    for p in _iter_files_limited(d):
        try:
            st = p.stat()
            snap[str(p)] = (st.st_size, st.st_mtime_ns)
        except Exception:
            _log_ignore(__name__, "line 530"); continue
    return snap


def collect_artifacts(out_dir: Path | None, before: dict | None = None) -> list[dict]:
    """收集 out_dir 下本次新增/更新的文件（含 sha256，≤512MB；有界扫描）。"""
    items = []
    if not out_dir or not out_dir.exists():
        return items
    before = before or {}
    for p in _iter_files_limited(out_dir):
        if len(items) >= MAX_ARTIFACT_FILES:
            break
        try:
            st = p.stat()
        except Exception:
            _log_ignore(__name__, "line 546"); continue
        if before.get(str(p)) == (st.st_size, st.st_mtime_ns):
            continue
        entry = {"path": str(p), "bytes": st.st_size, "kind": _kind_of(p)}
        if st.st_size <= 512 * 1024 * 1024:
            try:
                h = hashlib.sha256()
                with open(p, "rb") as f:
                    for chunk in iter(lambda: f.read(1 << 20), b""):
                        h.update(chunk)
                entry["sha256"] = h.hexdigest()
            except Exception:
                _log_ignore(__name__, "line 558")
        try:
            fi = probe_file(p)
            if fi.get("ok"):
                for k in ("format", "format_long", "mime", "category", "duration_s"):
                    if fi.get(k) is not None:
                        entry[k] = fi[k]
                if fi.get("streams"):
                    entry["streams"] = fi["streams"]
                if fi.get("tool"):
                    entry["format_tool"] = fi["tool"]
        except Exception:
            _log_ignore(__name__, "line 570")
        items.append(entry)
    return items


# ---------------- 代理 / cookies 复用 ----------------
def resolve_proxy(value=None, profile: str | None = None):
    """统一代理入口 → (proxy_url|None, mode_label, error|None)。

    显式 URL 直接返回；direct 返回空；auto/pool/label:x/id:x 走 proxyd 选路；
    只给 -p profile 且该 profile 配置了代理时按 profile 选路（与浏览器会话同一出口策略）；
    否则直连。
    """
    v = str(value).strip() if value is not None else ""
    low = v.lower()
    if v and low == "direct":
        return None, "direct", None
    if v and "://" in v:
        return v, "url", None
    label = forced = prof_proxy = None
    if not v:
        if not profile:
            return None, "direct", None
        try:
            cfg = config.get_profile(profile)
        except Exception as e:  # noqa: BLE001
            return None, None, {"ok": False, "code": "PROFILE_NOT_FOUND", "error": str(e)[:300]}
        if not cfg.get("proxy"):
            return None, "direct", None
        prof_proxy = cfg.get("proxy")
        mode = "profile"
    else:
        if low in ("auto", "pool"):
            mode = low
        elif low.startswith(("auto:", "label:", "pool:")):
            label = v.split(":", 1)[1].strip()
            if not label:
                return None, None, {"ok": False, "code": "BAD_PROXY", "error": f"--proxy {value} 缺少标签",
                                    "hint": "用 label:渠道名，例如 --proxy label:berry"}
            mode = v
        elif low.startswith("id:"):
            forced = v.split(":", 1)[1].strip()
            if not forced:
                return None, None, {"ok": False, "code": "BAD_PROXY", "error": f"--proxy {value} 缺少节点 id",
                                    "hint": "用 id:节点id；先用 bk proxy list 查看"}
            mode = v
        else:
            return None, None, {"ok": False, "code": "BAD_PROXY", "error": f"无法识别的 --proxy: {value}",
                                "hint": "用 direct / auto / label:渠道名 / id:节点id / 显式 URL"}
    try:
        from .proxyd_bridge import pd_client
        payload = {"consumer": f"bk:download:{profile or 'default'}"}
        if label:
            payload["label"] = label
        if forced:
            payload["forced"] = forced
        if prof_proxy:
            payload["profile_proxy"] = prof_proxy
        res = pd_client.call("POST", "/v1/select", payload)
    except Exception as e:  # noqa: BLE001
        return None, None, {"ok": False, "code": "PROXY_ERROR", "error": f"proxyd 选路失败: {e}"[:300],
                            "hint": "检查 proxyd（127.0.0.1:8766）是否运行，或改用 --proxy direct"}
    entry = (res or {}).get("entry")
    if not entry or not entry.get("url"):
        return None, None, {"ok": False, "code": "PROXY_ERROR", "error": "proxyd 未选出可用代理",
                            "hint": "检查代理池/标签（bk proxy list），或改用 --proxy direct"}
    return entry["url"], mode, None


def export_profile_cookies(profile: str) -> dict:
    """从已打开的浏览器会话导出 cookies（Netscape 文件 + Cookie 头）。未打开则报错。"""
    from . import client
    hint_open = (f"先打开已登录的浏览器会话：bk open -p {profile} --url <站点>，再重试；"
                 f"或改用 --cookies cookies.txt / --no-cookies（只标记 profile 不导出 cookies）")
    h = client.health()
    if not (h and h.get("ok")):
        return {"ok": False, "code": "PROFILE_NOT_OPEN",
                "error": f"profile '{profile}' 的浏览器会话未打开（守护进程未运行）",
                "hint": hint_open, "next_action": {"action": "open", "params": {"profile": profile}}}
    ck_dir = paths.DOWNLOADS_DIR / "tool" / "_cookies"
    try:
        ck_dir.mkdir(parents=True, exist_ok=True)
    except Exception:
        _log_ignore(__name__, "line 653")
    ck_file = ck_dir / f"{profile}.txt"
    try:
        res = client.api_action(profile, "export_cookies", path=str(ck_file), format="netscape")
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "code": "COOKIE_EXPORT_FAILED", "error": f"导出 cookies 失败: {e}"[:300], "hint": hint_open}
    if not isinstance(res, dict) or not res.get("ok"):
        code = "PROFILE_NOT_OPEN" if (isinstance(res, dict) and res.get("code") == "NOT_OPEN") else "COOKIE_EXPORT_FAILED"
        err = (res or {}).get("error") if isinstance(res, dict) else "守护进程返回异常"
        return {"ok": False, "code": code, "error": f"profile '{profile}' cookies 导出失败: {err}"[:300],
                "hint": hint_open, "next_action": {"action": "open", "params": {"profile": profile}}}
    text = ""
    try:
        text = ck_file.read_text(encoding="utf-8", errors="replace")
    except Exception:
        _log_ignore(__name__, "line 668")
    header = netscape_to_header(text)
    return {"ok": True, "cookies_file": str(ck_file), "cookie_header": header,
            "count": int(res.get("count") or 0)}


# ---------------- 执行后端 ----------------
def _run_tbx(cap_id: str, spec: dict, values: dict, out_dir: Path | None, engine: str | None,
             dry_run: bool, timeout: float | None) -> dict:
    tbx = tbx_cli()
    if tbx is None:
        return {"ok": False, "code": "TBX_NOT_FOUND",
                "error": "未找到 agent gjb 的 tbx（<agent gjb>/tbx/cli.py 或 BK_TBX_CLI）",
                "hint": "设置环境变量 BK_TBX_CLI 指向 tbx/cli.py，或用 --backend native 直接调用本地引擎"}
    tail: list[str] = []
    if "url" in spec:
        tail.append(str(values.get("url") or ""))
    for k, meta in spec.items():
        if k == "url":
            continue
        if k == "insecure":
            if values.get("insecure"):
                tail.append(meta.get("flag") or "--insecure")
            continue
        v = values.get(k)
        if v in (None, "", []):
            continue
        if meta.get("flag"):
            tail.append(meta["flag"])
        elif meta.get("repeat"):
            for item in (v if isinstance(v, list) else [v]):
                tail += [f"--{k}", str(item)]
        else:
            tail += [f"--{k}", str(v)]
    if engine:
        tail += ["--engine", engine]
    if dry_run:
        tail.append("--dry-run")
    cmd = [tbx_python(), str(tbx), "run", cap_id] + tail
    cwd = str(out_dir) if (out_dir and out_dir.exists()) else str(paths.ROOT)
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace",
                           timeout=timeout if timeout and timeout > 0 else None, cwd=cwd, env=_child_env())
    except subprocess.TimeoutExpired:
        return {"ok": False, "code": "DOWNLOAD_TIMEOUT", "error": f"下载超过 {timeout}s 被终止",
                "hint": "调大 --timeout，或检查网络/代理（--proxy auto / --proxy direct）"}
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "code": "TBX_FAILED", "error": f"启动 tbx 失败: {type(e).__name__}: {e}"[:300],
                "hint": "检查 BK_TBX_PY / tbx/python.path 指向的 Python；或用 --backend native"}
    env = _parse_json(r.stdout)
    if env is None:
        return {"ok": False, "code": "TBX_BAD_OUTPUT",
                "error": f"tbx 未返回 JSON（exit={r.returncode}）",
                "stdout": (r.stdout or "")[:500], "stderr": (r.stderr or "")[:500],
                "hint": "直接跑一次 tbx doctor 看是否正常；或改用 --backend native"}
    env["backend"] = "tbx"
    env["tbx_cli"] = str(tbx)
    env["tbx_run_dir"] = str(tbx.parent.parent / "workspace" / "runs" / str(env.get("run_id") or ""))
    return env


def _run_engine(cmd_path: Path, argv: list[str], cwd: Path, timeout: float | None) -> tuple[int, str, str, bool]:
    """执行单个引擎 → (returncode, stdout, stderr, timed_out)。Windows 下 .cmd 走 cmd /c。"""
    env = _child_env()
    kw = dict(cwd=str(cwd), env=env, capture_output=True, text=True, encoding="utf-8", errors="replace")
    to = timeout if timeout and timeout > 0 else None
    try:
        if os.name == "nt" and cmd_path.suffix.lower() in (".cmd", ".bat"):
            line = subprocess.list2cmdline([str(cmd_path)] + [str(a) for a in argv])
            r = subprocess.run('cmd.exe /d /s /c "' + line + '"', timeout=to, **kw)
        else:
            r = subprocess.run([str(cmd_path)] + [str(a) for a in argv], timeout=to, **kw)
        return r.returncode, r.stdout or "", r.stderr or "", False
    except subprocess.TimeoutExpired as e:
        out = e.stdout.decode("utf-8", "replace") if isinstance(e.stdout, bytes) else (e.stdout or "")
        err = e.stderr.decode("utf-8", "replace") if isinstance(e.stderr, bytes) else (e.stderr or "")
        return -1, out, err + f"\n[timeout] 超过 {timeout}s", True
    except Exception as e:  # noqa: BLE001
        return -1, "", f"{type(e).__name__}: {e}", False


def _parse_data(parse: str, stdout: str, stderr: str) -> dict:
    if parse == "ytdlp_info":
        try:
            j = json.loads(stdout)
        except Exception:
            return {"text": (stdout or stderr)[:4000]}
        return {
            "title": j.get("title"),
            "uploader": j.get("uploader") or j.get("channel"),
            "duration": j.get("duration"),
            "webpage_url": j.get("webpage_url"),
            "thumbnail": j.get("thumbnail"),
            "format_count": len(j.get("formats") or []),
            "description": (j.get("description") or "")[:500],
        }
    text = _strip_progress((stdout or "").strip() or (stderr or "").strip())
    return {"text": text[-6000:]} if text else {}


def _run_native(cap_id: str, cap: dict, values: dict, out_dir: Path | None, engine: str | None,
                dry_run: bool, timeout: float | None, before: dict) -> dict:
    url_hint = str(values.get("url") or "").lower()
    eligible = [e for e in cap["engines"] if not e.get("when") or e["when"].lower() in url_hint]
    if engine:
        eligible = [e for e in eligible if e["id"] == engine] or [e for e in cap["engines"] if e["id"] == engine]
    if not eligible:
        return {"ok": False, "code": "NO_ENGINE",
                "error": f"没有匹配的引擎（--engine {engine} 或链接不满足 when 条件）",
                "hint": f"可选引擎: {', '.join(_capability_engines(cap_id))}"}
    tools = tools_dir()
    merged = dict(values)
    merged["tools"] = str(tools) if tools else ""
    if out_dir is not None:
        merged["out"] = str(out_dir)
    plans = []
    for e in eligible:
        cmd_path = find_engine(e["id"])
        argv = build_argv(e.get("args", []), merged)
        plans.append((e, cmd_path, argv))
    if dry_run:
        return {"ok": True, "dry_run": True, "capability": cap_id, "backend": "native",
                "out_dir": str(out_dir) if out_dir else None,
                "engines": [{"engine": e["id"], "cmd": str(c) if c else None, "available": bool(c),
                             "argv": a} for e, c, a in plans]}
    attempts = []
    ok_engine = None
    data = {}
    for e, cmd_path, argv in plans:
        t0 = time.time()
        if cmd_path is None:
            attempts.append({"engine": e["id"], "ok": False, "ms": 0,
                             "error": f"引擎未就绪（未找到 {e['id']} 可执行文件）"})
            continue
        try:
            cwd = out_dir or paths.ROOT
            cwd.mkdir(parents=True, exist_ok=True) if out_dir else None
            rc, out_s, err_s, timed_out = _run_engine(cmd_path, argv, cwd, timeout)
        except Exception as exc:  # noqa: BLE001
            rc, out_s, err_s, timed_out = -1, "", str(exc), False
        ms = int((time.time() - t0) * 1000)
        rec = {"engine": e["id"], "ok": rc == 0, "ms": ms}
        if rc != 0:
            tail = _strip_progress(err_s).strip() or _strip_progress(out_s).strip()
            lines = tail.splitlines()
            key = [ln for ln in lines if re.search(r"(?i)panic|error|失败|找不到|not available|denied|refused|timed? ?out", ln)]
            rec["error"] = (key or lines)[-1].strip()[:300] if lines else (f"timeout > {timeout}s" if timed_out else f"exit {rc}")
        attempts.append(rec)
        if rc == 0:
            ok_engine = e
            data = _parse_data(e.get("parse", "text"), out_s, err_s)
            break
    result = {"ok": ok_engine is not None, "capability": cap_id, "backend": "native",
              "engine": ok_engine["id"] if ok_engine else None, "attempts": attempts,
              "data": data, "warnings": [],
              "artifacts": collect_artifacts(out_dir, before) if ok_engine else []}
    if not ok_engine:
        result["code"] = "ALL_FAILED"
        result["error"] = "所有候选引擎均失败，看 attempts 里的 error"
        result["hint"] = _fail_hint(cap_id)
    return result


def _fail_hint(cap_id: str) -> str:
    hints = {
        "media.download": "B 站/会员内容加 --cookie 或 -p <已登录 profile> --use-cookies 复用浏览器 cookies（登录态复用默认关闭）；网络换 --proxy auto；也可 --engine ytdlp 单测",
        "media.gallery": "需要登录的图库加 -p <profile> --use-cookies 或 --cookies；被限流换 --proxy auto",
        "media.xhs": "小红书部分内容需要网页版 Cookie：加 -p <profile> --use-cookies 或 --cookie \"a1=...\"",
        "stream.download": "分片流可能需要 --header \"Referer: ...\" 或 Cookie（-p profile --use-cookies 才带 cookies）",
        "stream.record": "直播录制是阻塞命令，确认流地址可访问；可用 --timeout 限制时长",
        "file.download": "直链 403 时加 --header \"Cookie: ...\" 或 -p profile --use-cookies；自签证书加 --insecure；磁力需网络可连 BT",
    }
    return hints.get(cap_id, "看 attempts 里的 error；可加 --dry-run 看实际命令")


# ---------------- v1.8.1 页面资源嗅探（sniff） ----------------
SEGMENT_EXT = {".ts", ".m4s"}
SNIFF_SKIP_EXT = {".js", ".css", ".woff", ".woff2", ".ttf", ".otf", ".eot", ".map", ".ico"}
SNIFF_KIND_ORDER = {"stream": 1, "video": 3, "audio": 4, "file": 5, "image": 6, "segment": 8, "page": 9}
FILE_EXT = {".zip", ".rar", ".7z", ".tar", ".gz", ".tgz", ".exe", ".msi", ".apk", ".bin", ".iso", ".img", ".dmg",
            ".pdf", ".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx", ".epub", ".torrent", ".csv", ".json", ".xml", ".txt"}
MEDIA_PAGE_HOSTS = ("bilibili.com", "b23.tv", "youtube.com", "youtu.be", "douyin.com", "tiktok.com", "vimeo.com",
                    "ixigua.com", "acfun.cn", "iqiyi.com", "youku.com", "mgtv.com", "kuaishou.com", "twitch.tv",
                    "xiaohongshu.com", "xhslink.com", "pixiv.net", "twitter.com", "x.com", "weibo.com",
                    "instagram.com", "reddit.com", "pinterest.")
SNIFF_KINDS = ("stream", "video", "audio", "image", "file", "page", "media", "any")
KIND_FILTERS = {
    "stream": {"stream"},
    "video": {"stream", "video", "page"},
    "audio": {"audio"},
    "image": {"image"},
    "file": {"file"},
    "page": {"page"},
    "media": {"stream", "video", "audio", "page"},
}
SNIFF_MODE_FOR_CAP = {"media.download": "video", "media.info": "info", "media.gallery": "gallery",
                      "media.xhs": "xhs", "stream.download": "stream", "file.download": "file"}

SNIFF_JS = r"""() => {
  const out = {url: String(location.href || ""), title: String(document.title || ""), media: [], links: [], images: [], resources: [], error: null};
  const selOf = (el) => {
    try {
      if (!el || !el.tagName) return "";
      const tag = el.tagName.toLowerCase();
      if (el.id) {
        try { return tag + "#" + CSS.escape(el.id); } catch (e) { return tag + "#" + el.id; }
      }
      let i = 1, s = el;
      while ((s = s.previousElementSibling)) { if (s.tagName === el.tagName) i += 1; }
      return tag + ":nth-of-type(" + i + ")";
    } catch (e) { return ""; }
  };
  const placeOf = (el, extra) => {
    const p = Object.assign({area: "main", selector: selOf(el)}, extra || {});
    try {
      if (el && el.getBoundingClientRect) {
        const r = el.getBoundingClientRect();
        p.visible = !!(r.width >= 2 && r.height >= 2);
      }
    } catch (e) {}
    return p;
  };
  try {
    for (const el of Array.from(document.querySelectorAll("video,audio"))) {
      const tag = el.tagName.toLowerCase();
      const place = placeOf(el, {
        playing: !!(!el.paused && !el.ended && el.readyState >= 2),
        paused: !!el.paused,
        duration_s: (isFinite(el.duration) && el.duration > 0) ? Math.round(el.duration * 10) / 10 : null,
        width: el.videoWidth ? el.videoWidth : null,
        height: el.videoHeight ? el.videoHeight : null
      });
      const srcs = [];
      if (el.currentSrc) srcs.push(el.currentSrc);
      if (el.src) srcs.push(el.src);
      for (const s of Array.from(el.querySelectorAll("source"))) { if (s.src) srcs.push(s.src); }
      for (const u of Array.from(new Set(srcs))) out.media.push({url: u, tag, place});
      if (el.poster) out.media.push({url: el.poster, tag: "poster", place});
    }
    let n = 0;
    for (const a of Array.from(document.querySelectorAll("a[href]"))) {
      out.links.push({url: a.href || a.getAttribute("href") || "", text: (a.textContent || "").trim().slice(0, 80), download: a.hasAttribute("download")});
      n += 1; if (n >= 120) break;
    }
    n = 0;
    for (const img of Array.from(document.images)) {
      const u = img.currentSrc || img.src || img.getAttribute("data-src") || img.getAttribute("data-original") || "";
      if (u) out.images.push({url: u, alt: String(img.alt || "").slice(0, 60)});
      n += 1; if (n >= 80) break;
    }
    n = 0;
    for (const e of performance.getEntriesByType("resource")) {
      out.resources.push({url: e.name, initiatorType: e.initiatorType || "", bytes: Math.max(e.transferSize || 0, e.encodedBodySize || 0)});
      n += 1; if (n >= 250) break;
    }
  } catch (err) { out.error = String(err); }
  return out;
}"""


def _filename_from_url(url: str) -> str:
    try:
        p = unquote(urlsplit(url).path)
    except Exception:
        return ""
    nm = p.rstrip("/").rsplit("/", 1)[-1]
    nm = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", nm).strip()
    return nm[:120]


def classify_resource(url: str, content_type: str = "", resource_type: str = "", source: str = "") -> tuple:
    """按 URL 后缀 / Content-Type / 资源类型判断候选资源类别，返回 (kind, confidence, reason)；kind=None 表示不关心。"""
    raw = str(url or "").strip()
    if not raw:
        return None, "low", "empty"
    low = raw.lower()
    if low.startswith(("blob:", "data:", "about:", "javascript:", "chrome-extension:", "file:")):
        return None, "low", "non_http"
    try:
        sp = urlsplit(raw)
    except Exception:
        return None, "low", "bad_url"
    if sp.scheme not in ("http", "https"):
        return None, "low", "non_http"
    path = sp.path.lower()
    base = path.rsplit("/", 1)[-1]
    ext = ("." + base.rsplit(".", 1)[-1]) if "." in base else ""
    ct = str(content_type or "").lower().split(";", 1)[0].strip()
    rt = str(resource_type or "").lower()
    if ext in (".m3u8", ".mpd", ".ism") or "mpegurl" in ct or "dash+xml" in ct or "smoothstreaming" in ct:
        return "stream", "high", "manifest"
    if ext in SEGMENT_EXT or re.search(r"(?:^|[/_.-])(?:seg|segment|chunk|frag)[-_]?\d+", path):
        return "segment", "low", "media_segment"
    if ext in VIDEO_EXT or ct.startswith("video/"):
        return "video", "high", "video"
    if ext in AUDIO_EXT or ct.startswith("audio/"):
        return "audio", "high", "audio"
    if ext in IMAGE_EXT or ct.startswith("image/"):
        return "image", "high" if ext in IMAGE_EXT else "medium", "image"
    if ext in SNIFF_SKIP_EXT:
        return None, "low", "static_asset"
    if ext in FILE_EXT:
        return "file", "high", "file_ext"
    if ct in ("application/octet-stream", "binary/octet-stream", "application/zip", "application/pdf",
              "application/x-rar-compressed", "application/x-7z-compressed"):
        return "file", "medium", "content_type"
    if rt == "media" and not ct.startswith(("text/", "application/json", "application/javascript")):
        return "video", "medium", "resource_type_media"
    if rt == "image":
        return "image", "medium", "resource_type_image"
    return None, "low", "not_media"


def _suggest_mode_for_kind(kind: str, url: str) -> str:
    if kind == "stream":
        return "stream"
    if kind in ("video", "audio", "image", "file", "segment"):
        return "file"
    if kind == "page":
        cap, _ = auto_route(url)
        return SNIFF_MODE_FOR_CAP.get(cap, "video")
    return "auto"


# ---------------- v1.8.2 格式标注 + 多引擎格式探测（libmagic + puremagic + ffprobe） ----------------
# 市面标杆做法：先看 URL 后缀 / Content-Type 给候选打格式（cat-catch 同款），
# 落盘后对真实文件用 libmagic（主）+ puremagic（兜底）+ ffprobe（媒体容器/编码）确认真实格式。
FORMAT_EXT_MAP = {
    "video/mp4": "mp4", "video/x-matroska": "mkv", "video/webm": "webm", "video/quicktime": "mov",
    "video/x-msvideo": "avi", "video/x-ms-wmv": "wmv", "video/x-flv": "flv", "video/mp2t": "ts",
    "video/3gpp": "3gp", "video/mpeg": "mpg",
    "audio/mpeg": "mp3", "audio/mp4": "m4a", "audio/x-m4a": "m4a", "audio/aac": "aac", "audio/wav": "wav",
    "audio/x-wav": "wav", "audio/flac": "flac", "audio/x-flac": "flac", "audio/ogg": "ogg", "audio/opus": "opus",
    "audio/webm": "weba", "audio/x-ms-wma": "wma",
    "image/jpeg": "jpg", "image/png": "png", "image/gif": "gif", "image/webp": "webp", "image/bmp": "bmp",
    "image/svg+xml": "svg", "image/avif": "avif", "image/tiff": "tiff", "image/x-icon": "ico",
    "application/pdf": "pdf", "application/zip": "zip", "application/x-7z-compressed": "7z",
    "application/x-rar-compressed": "rar", "application/x-rar": "rar", "application/gzip": "gz",
    "application/x-tar": "tar", "application/x-bittorrent": "torrent",
    "application/vnd.apple.mpegurl": "m3u8", "application/x-mpegurl": "m3u8", "audio/mpegurl": "m3u8",
    "application/dash+xml": "mpd", "application/vnd.ms-sstr+xml": "ism",
    "application/msword": "doc",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document": "docx",
    "application/vnd.ms-excel": "xls",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": "xlsx",
    "application/vnd.ms-powerpoint": "ppt",
    "application/vnd.openxmlformats-officedocument.presentationml.presentation": "pptx",
    "application/epub+zip": "epub", "text/html": "html", "application/json": "json", "application/xml": "xml",
    "text/plain": "txt", "application/x-msdownload": "exe", "application/x-dosexec": "exe",
    "application/x-msi": "msi", "application/vnd.android.package-archive": "apk",
    "application/x-executable": "bin", "application/x-mach-binary": "bin", "application/octet-stream": "bin",
}
MEDIA_FORMAT_EXT = {"mp4", "m4v", "mov", "mkv", "webm", "flv", "f4v", "avi", "wmv", "mpg", "mpeg", "ts", "m2ts",
                    "3gp", "m3u8", "mpd", "mp3", "m4a", "aac", "wav", "flac", "ogg", "oga", "opus", "weba", "wma",
                    "aiff", "amr"}
FORMAT_CATEGORY = {
    "mp4": "video", "m4v": "video", "mov": "video", "mkv": "video", "webm": "video", "flv": "video", "f4v": "video",
    "avi": "video", "wmv": "video", "mpg": "video", "mpeg": "video", "ts": "video", "m2ts": "video", "3gp": "video",
    "m3u8": "stream", "mpd": "stream", "ism": "stream",
    "mp3": "audio", "m4a": "audio", "aac": "audio", "wav": "audio", "flac": "audio", "ogg": "audio", "oga": "audio",
    "opus": "audio", "weba": "audio", "wma": "audio", "aiff": "audio", "amr": "audio",
    "jpg": "image", "jpeg": "image", "png": "image", "gif": "image", "webp": "image", "bmp": "image", "svg": "image",
    "avif": "image", "tiff": "image", "ico": "image",
    "pdf": "document", "doc": "document", "docx": "document", "xls": "document", "xlsx": "document",
    "ppt": "document", "pptx": "document", "epub": "document", "txt": "document", "md": "document",
    "html": "document", "htm": "document", "json": "document", "xml": "document", "csv": "document",
    "srt": "document", "ass": "document",
    "zip": "archive", "rar": "archive", "7z": "archive", "tar": "archive", "gz": "archive", "zst": "archive",
    "bz2": "archive", "exe": "binary", "msi": "binary", "apk": "binary", "dmg": "binary", "iso": "binary",
    "bin": "binary", "dll": "binary", "elf": "binary", "macho": "binary",
}
KIND_ZH = {"stream": "视频流", "video": "视频", "audio": "音频", "image": "图片", "file": "文件",
           "page": "整页资源", "segment": "分片"}


def _url_ext(url: str) -> str:
    try:
        path = urlsplit(str(url or "")).path.lower()
    except Exception:
        return ""
    base = path.rstrip("/").rsplit("/", 1)[-1]
    if "." not in base:
        return ""
    return base.rsplit(".", 1)[-1]


def _format_from_url(url: str, content_type: str = "") -> str | None:
    ext = _url_ext(url)
    ct = str(content_type or "").lower().split(";", 1)[0].strip()
    if ext in ("m3u8", "m3u", "mpd", "ism"):
        return "m3u8" if ext == "m3u" else ext
    if ct in FORMAT_EXT_MAP and (ext in ("", "php", "asp", "aspx", "jsp") or ct != "application/octet-stream"):
        return FORMAT_EXT_MAP[ct]
    if ext and ext not in ("html", "htm", "php", "asp", "aspx", "jsp", "do", "action"):
        return ext
    return FORMAT_EXT_MAP.get(ct)


def ffprobe_exe() -> Path | None:
    envp = os.environ.get("BK_FFPROBE")
    if envp and Path(envp).exists():
        return Path(envp)
    td = tools_dir()
    if td:
        for rel in ("ffmpeg/bin/ffprobe.exe", "ffmpeg/ffprobe.exe", "ffmpeg/bin/ffprobe"):
            p = td / rel
            if p.exists():
                return p
    w = shutil.which("ffprobe")
    return Path(w) if w else None


def probe_file(path) -> dict:
    """识别本地文件真实格式：libmagic(全格式魔数库) → puremagic 兜底 → ffprobe(媒体容器/编码/音轨字幕流) → 后缀兜底。"""
    p = Path(path).expanduser()
    if not p.exists() or not p.is_file():
        return {"ok": False, "path": str(p), "error": "文件不存在"}
    try:
        st = p.stat()
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "path": str(p), "error": str(e)[:200]}
    ext = p.suffix.lower().lstrip(".")
    res = {"ok": True, "path": str(p), "size": st.st_size, "ext": ext or None,
           "format": ext or None, "format_long": None,
           "category": FORMAT_CATEGORY.get(ext, "other" if ext else "unknown"),
           "mime": None, "description": None, "tool": None, "methods": [],
           "streams": [], "duration_s": None, "bit_rate": None}
    mime = desc = None
    try:
        import magic  # type: ignore
        try:
            mime = magic.from_file(str(p), mime=True)
        except Exception:
            mime = None
        try:
            desc = magic.from_file(str(p))
        except Exception:
            desc = None
        if mime or desc:
            res["methods"].append("libmagic")
            res["mime"] = mime
            res["description"] = str(desc)[:300] if desc else None
    except Exception:
        _log_ignore(__name__, "line 1111")
    fmt_from_mime = FORMAT_EXT_MAP.get(str(mime or "").lower())
    if not fmt_from_mime:
        try:
            import puremagic  # type: ignore
            pm = puremagic.from_file(str(p))
            if isinstance(pm, str) and pm:
                pext = pm if pm.startswith("*") is False else pm
                pext = pext.split("/")[-1].strip().lower()
                if pext.startswith("."):
                    pext = pext[1:]
                if pext and pext not in ("empty", "data"):
                    res["methods"].append("puremagic")
                    fmt_from_mime = pext
        except Exception:
            _log_ignore(__name__, "line 1126")
    if fmt_from_mime:
        res["format"] = fmt_from_mime
    elif ext:
        res["format"] = ext
    res["format_long"] = res.get("description") or None
    media_like = str(mime or "").startswith(("video/", "audio/")) or ext in MEDIA_FORMAT_EXT
    if media_like and ext not in ("m3u8", "mpd", "ism"):
        fp = ffprobe_exe()
        if fp:
            try:
                r = subprocess.run([str(fp), "-v", "error", "-print_format", "json", "-show_format", "-show_streams", str(p)],
                                   capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=20)
                info = _parse_json(r.stdout) if (r.stdout or "").strip() else None
                if isinstance(info, dict) and (info.get("format") or info.get("streams")):
                    fou = info.get("format") or {}
                    fname = str(fou.get("format_name") or "")
                    parts = [x for x in fname.split(",") if x]
                    cand_fmt = None
                    if ext and ext in parts:
                        cand_fmt = ext
                    elif "mp4" in parts:
                        cand_fmt = "mp4"
                    elif "matroska" in parts:
                        cand_fmt = "webm" if ext == "webm" else "mkv"
                    elif "mp3" in parts:
                        cand_fmt = "mp3"
                    elif parts:
                        cand_fmt = parts[0]
                    streams = []
                    for s in (info.get("streams") or [])[:6]:
                        item = {"type": s.get("codec_type"), "codec": s.get("codec_name")}
                        if s.get("width"):
                            item["width"] = s.get("width")
                            item["height"] = s.get("height")
                        if s.get("r_frame_rate"):
                            item["fps"] = s.get("r_frame_rate")
                        if s.get("sample_rate"):
                            item["sample_rate"] = s.get("sample_rate")
                            item["channels"] = s.get("channels")
                        streams.append(item)
                    res["streams"] = streams
                    types = {x.get("type") for x in streams}
                    if "video" in types:
                        res["category"] = "video"
                    elif "audio" in types:
                        res["category"] = "audio"
                    if cand_fmt:
                        res["format"] = cand_fmt
                    if fou.get("format_long_name"):
                        res["format_long"] = fou.get("format_long_name")
                    if fou.get("duration") not in (None, "N/A"):
                        try:
                            res["duration_s"] = round(float(fou["duration"]), 3)
                        except Exception:
                            _log_ignore(__name__, "line 1181")
                    if fou.get("bit_rate") not in (None, "N/A"):
                        try:
                            res["bit_rate"] = int(fou["bit_rate"])
                        except Exception:
                            _log_ignore(__name__, "line 1186")
                    res["methods"].append("ffprobe")
            except Exception:
                _log_ignore(__name__, "line 1189")
    fmt = str(res.get("format") or "").lower()
    res["format"] = fmt or None
    if res.get("category") not in ("video", "audio") and fmt in FORMAT_CATEGORY:
        res["category"] = FORMAT_CATEGORY[fmt]
    res["tool"] = "+".join(res["methods"]) or "extension"
    return res


def probe_files(paths) -> dict:
    files = [probe_file(x) for x in (paths or [])]
    if not files:
        return {"ok": False, "code": "MISSING_PATH", "error": "缺少文件路径",
                "hint": "用法：bk download probe <file> [file...]（或 bk dl probe <file>）"}
    ok = all(f.get("ok") for f in files)
    out = {"ok": ok, "count": len(files), "files": files,
           "tools": {"libmagic": _try_import("magic"), "puremagic": _try_import("puremagic"),
                     "ffprobe": str(ffprobe_exe()) if ffprobe_exe() else None},
           "hint": "format=短格式（mp4/mp3/pdf…）；streams 为音视频/字幕流；libmagic 看任意文件魔数，ffprobe 看媒体容器/编码"}
    if not ok:
        out["error"] = "部分文件不存在或无法读取"
    return out


def _try_import(name: str) -> bool:
    try:
        __import__(name)
        return True
    except Exception:
        return False


def _make_label(kind: str, url: str, title: str, page_url: str, fmt: str | None = None) -> str:
    zh = KIND_ZH.get(kind, kind)
    ctx = (title or "").strip() or (urlsplit(page_url).netloc if page_url else "") or "当前页面"
    if len(ctx) > 40:
        ctx = ctx[:40] + "…"
    f = str(fmt or "").lower()
    ftag = f"[{f}] " if f else ""
    if kind == "page":
        return f"{ftag}{zh}：{ctx}"
    nm = _filename_from_url(url)
    if nm and len(nm) <= 80 and nm not in ctx:
        return f"{ftag}{zh}：{ctx} · {nm}"
    return f"{ftag}{zh}：{ctx}"


def _source_detail(c: dict) -> str:
    parts = []
    if "netlog" in c.get("sources", []):
        rt = c.get("resource_type") or ""
        parts.append(f"网络请求({rt})" if rt else "网络请求")
    if "dom" in c.get("sources", []):
        tag = c.get("tag")
        if tag:
            parts.append(f"DOM <{tag}>")
        elif c.get("alt") is not None:
            parts.append("DOM <img>")
        elif c.get("link_text") is not None:
            parts.append("DOM <a>")
        else:
            parts.append("DOM")
    if "perf" in c.get("sources", []):
        parts.append("performance")
    if "page" in c.get("sources", []):
        parts.append("当前页面（站点解析）")
    return " + ".join(parts) or "页面"


def _annotate_candidate(c: dict, page_url: str, title: str) -> None:
    kind = c.get("kind") or ""
    fmt = "page" if kind == "page" else _format_from_url(c.get("url", ""), c.get("content_type", ""))
    if not fmt:
        fmt = "bin" if kind in ("file", "video", "audio", "image") else kind
    c["id"] = hashlib.sha1(str(c.get("url") or "").encode("utf-8")).hexdigest()[:8]
    c["format"] = fmt
    c["origin"] = {"page_url": page_url or None, "page_title": title or None}
    c["source_label"] = _source_detail(c)
    c["label"] = _make_label(kind, c.get("url", ""), title, page_url, fmt)


def analyze_resources(net_entries, dom=None, *, include_all: bool = False) -> dict:
    """合并 netlog + DOM/performance 为带标注候选（id/label/format/origin/source_label），按优先级排序。"""
    dom = dom if isinstance(dom, dict) else {}
    page_url = str(dom.get("url") or "").strip()
    title = str(dom.get("title") or "").strip()
    raw_items = []
    for e in (net_entries or []):
        raw_items.append({"url": e.get("url") or "", "source": "netlog",
                          "resource_type": e.get("resource_type") or "", "status": e.get("status"),
                          "failed": e.get("failed"), "content_type": e.get("content_type") or "",
                          "bytes": e.get("bytes") or 0, "at": e.get("at")})
    for m in (dom.get("media") or []):
        raw_items.append({"url": m.get("url") or "", "source": "dom", "resource_type": "media",
                          "tag": m.get("tag"), "place": m.get("place"), "bytes": 0,
                          "content_type": "", "status": None, "failed": None})
    for l in (dom.get("links") or []):
        raw_items.append({"url": l.get("url") or "", "source": "dom", "resource_type": "link",
                          "link_text": l.get("text"), "bytes": 0, "content_type": "", "status": None, "failed": None})
    for im in (dom.get("images") or []):
        raw_items.append({"url": im.get("url") or "", "source": "dom", "resource_type": "image",
                          "alt": im.get("alt"), "bytes": 0, "content_type": "", "status": None, "failed": None})
    for r in (dom.get("resources") or []):
        raw_items.append({"url": r.get("url") or "", "source": "perf",
                          "resource_type": r.get("initiatorType") or "", "bytes": r.get("bytes") or 0,
                          "content_type": "", "status": None, "failed": None})

    skipped = {"total": 0, "blob": 0, "failed": 0, "tiny": 0, "segment": 0, "ignored": 0}
    tiny_urls = set()
    for e in (net_entries or []):
        try:
            eb = int(e.get("bytes") or 0)
        except Exception:
            eb = 0
        if 0 < eb < 2048:
            tiny_urls.add(str(e.get("url") or "").split("#", 1)[0])
    tiny_counted = set()
    merged = {}
    for it in raw_items:
        u = str(it.get("url") or "").strip()
        if not u:
            continue
        skipped["total"] += 1
        if u.lower().startswith("blob:"):
            skipped["blob"] += 1
            continue
        kind_, conf, why = classify_resource(u, it.get("content_type", ""), it.get("resource_type", ""), it.get("source", ""))
        if kind_ is None:
            skipped["ignored"] += 1
            continue
        if not include_all:
            if it.get("failed") or (isinstance(it.get("status"), int) and it["status"] >= 400):
                skipped["failed"] += 1
                continue
        if kind_ == "segment" and not include_all:
            skipped["segment"] += 1
            continue
        b = int(it.get("bytes") or 0)
        norm = u.split("#", 1)[0]
        if not include_all and kind_ == "image" and ((0 < b < 2048) or norm in tiny_urls):
            if norm not in tiny_counted:
                skipped["tiny"] += 1
                tiny_counted.add(norm)
            continue
        if (not include_all and it.get("source") == "netlog" and kind_ == "file" and why == "content_type"
                and 0 < b < 51200):
            skipped["tiny"] += 1
            continue
        cur = merged.get(norm)
        if cur is None:
            cur = {"url": norm, "kind": kind_, "confidence": conf, "reason": why,
                   "mode": _suggest_mode_for_kind(kind_, norm), "sources": [],
                   "resource_type": it.get("resource_type") or "", "status": it.get("status"),
                   "content_type": it.get("content_type") or "", "bytes": b, "at": it.get("at")}
            for kk in ("link_text", "alt", "tag", "place"):
                if it.get(kk):
                    cur[kk] = it[kk]
            merged[norm] = cur
        else:
            if SNIFF_KIND_ORDER.get(kind_, 9) < SNIFF_KIND_ORDER.get(cur["kind"], 9):
                cur.update({"kind": kind_, "confidence": conf, "reason": why,
                            "mode": _suggest_mode_for_kind(kind_, norm)})
            if b > int(cur.get("bytes") or 0):
                cur["bytes"] = b
            if it.get("status") is not None and cur.get("status") is None:
                cur["status"] = it["status"]
            if it.get("content_type") and not cur.get("content_type"):
                cur["content_type"] = it["content_type"]
            if it.get("resource_type") and not cur.get("resource_type"):
                cur["resource_type"] = it["resource_type"]
            # DOM 播放器位置信息比 netlog 更具体：有则覆盖/补齐
            if it.get("place"):
                cur["place"] = it["place"]
            if not cur.get("tag") and it.get("tag"):
                cur["tag"] = it["tag"]
        if it["source"] not in cur["sources"]:
            cur["sources"].append(it["source"])

    if page_url:
        normp = page_url.split("#", 1)[0]
        if normp not in merged:
            host = urlsplit(normp).netloc.lower()
            known = any(h in host for h in MEDIA_PAGE_HOSTS)
            cap, route_reason = auto_route(normp)
            merged[normp] = {"url": normp, "kind": "page", "confidence": "medium" if known else "low",
                             "reason": "media_page" if known else "page_self", "mode": SNIFF_MODE_FOR_CAP.get(cap, "video"),
                             "sources": ["page"], "resource_type": "document", "status": None,
                             "content_type": "text/html", "bytes": 0, "name": title or "", "at": None,
                             "_known_page": known, "route_reason": route_reason}
    for c in merged.values():
        _annotate_candidate(c, page_url, title)

    def _rank(c):
        k = c["kind"]
        base = 2 if (k == "page" and c.get("_known_page")) else SNIFF_KIND_ORDER.get(k, 9)
        conf_rank = 0 if c.get("confidence") == "high" else (1 if c.get("confidence") == "medium" else 2)
        src_rank = 0 if any(s in c["sources"] for s in ("netlog", "dom")) else 1
        return (base, conf_rank, src_rank, -int(c.get("bytes") or 0), c["url"])

    cands = sorted(merged.values(), key=_rank)
    counts = {}
    for c in cands:
        counts[c["kind"]] = counts.get(c["kind"], 0) + 1
    return {"page": {"url": page_url, "title": title}, "candidates": cands, "counts": counts, "skipped": skipped}


def summarize_resources(net_entries, dom=None, *, max_top: int = 3) -> dict | None:
    """给每回合自动注入/下载回执用的精简嗅探摘要：各类型计数 + 格式分布 + 前 N 个带标注候选。"""
    try:
        info = analyze_resources(net_entries, dom, include_all=False)
    except Exception:
        return None
    page, cands, counts = info["page"], info["candidates"], info["counts"]
    if not page.get("url") and not cands:
        return None
    formats = {}
    for c in cands:
        fmt = str(c.get("format") or "bin")
        formats[fmt] = formats.get(fmt, 0) + 1
    summary = {"videos": counts.get("video", 0), "audios": counts.get("audio", 0),
               "streams": counts.get("stream", 0), "images": counts.get("image", 0),
               "files": counts.get("file", 0), "total": len(cands), "formats": formats}
    av = [c for c in cands if c["kind"] in ("stream", "video", "audio")
          or (c["kind"] == "page" and c.get("_known_page"))]
    if not av:
        av = [c for c in cands if c["kind"] == "file"]
    top = []
    for c in av[:max_top]:
        item = {"id": c["id"], "kind": c["kind"], "format": c.get("format"), "mode": c.get("mode"),
                "label": c.get("label"), "source": c.get("source_label"), "origin": c.get("origin"),
                "url": str(c.get("url") or "")[:300]}
        if c.get("place"):
            pl = c["place"]
            item["place"] = {k: pl.get(k) for k in ("area", "selector", "playing", "paused", "duration_s",
                                                      "width", "height", "visible") if pl.get(k) is not None}
        if c.get("bytes"):
            item["bytes"] = int(c["bytes"])
        if isinstance(c.get("status"), int):
            item["status"] = c["status"]
        top.append(item)
    if top:
        summary["top"] = top
        summary["hint"] = ("下载其中某个：bk download sniff -p <profile> --candidate <id>（或 --pick <rank>）；"
                           "自动带 Referer；登录态默认不借用，需要时加 --use-cookies")
    return summary


def sniff(profile: str = "default", *, kind: str | None = None, include_all: bool = False,
          limit: int = 30) -> dict:
    """嗅探已打开页面加载/正在播放的资源：netlog + DOM（video/source/a/img）+ performance + 页面自身兜底。"""
    from . import client
    prof = str(profile or "default")
    kf = str(kind or "").strip().lower()
    if kf and kf not in SNIFF_KINDS:
        return {"ok": False, "code": "BAD_KIND", "error": f"未知资源类型过滤: {kind}",
                "hint": "可用：stream / video / audio / image / file / page / media / any"}
    hint_open = (f"先打开目标页面：bk open -p {prof} --url <页面>（需要先让资源加载/播放），"
                 f"再执行 bk download sniff -p {prof}")
    try:
        net = client.api_action(prof, "netlog", limit=0)
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "code": "PROFILE_NOT_OPEN", "error": f"无法连接浏览器会话 '{prof}': {e}"[:300],
                "hint": hint_open, "next_action": {"action": "open", "params": {"profile": prof}}}
    if not isinstance(net, dict) or not net.get("ok"):
        code = "PROFILE_NOT_OPEN" if (isinstance(net, dict) and net.get("code") in ("NOT_OPEN", "NO_SESSION")) else "SNIFF_FAILED"
        err = (net or {}).get("error") if isinstance(net, dict) else "守护进程返回异常"
        return {"ok": False, "code": code, "error": f"profile '{prof}' 资源嗅探失败: {err}"[:300],
                "hint": hint_open, "next_action": {"action": "open", "params": {"profile": prof}}}
    dom = {}
    try:
        ev = client.api_action(prof, "eval", script=SNIFF_JS)
        if isinstance(ev, dict) and ev.get("ok") and isinstance(ev.get("result"), dict):
            dom = ev["result"]
    except Exception:  # noqa: BLE001
        dom = {}
    page_url = str(dom.get("url") or "").strip()
    title = str(dom.get("title") or "").strip()
    info = analyze_resources(net.get("entries") or [], dom, include_all=include_all)
    page = info["page"]
    page_url = page.get("url") or page_url
    title = page.get("title") or title
    cands = list(info["candidates"])
    counts = dict(info["counts"])
    if kf and kf not in ("any", "all"):
        allowed = KIND_FILTERS.get(kf, {kf})
        cands = [c for c in cands if c["kind"] in allowed]
    try:
        lim = int(limit) if limit else 30
    except Exception:
        lim = 30
    lim = max(1, min(lim, 200))
    total = len(cands)
    shown = []
    for i, c in enumerate(cands[:lim], 1):
        item = dict(c)
        item.pop("_known_page", None)
        item["rank"] = i
        shown.append(item)
    res = {"ok": True, "profile": prof, "page": {"url": page_url, "title": title},
           "count": total, "returned": len(shown), "counts": counts, "candidates": shown,
           "skipped": info["skipped"],
           "hint": ("下载某个候选：bk download sniff -p %s --candidate <id>（或 --pick <rank>；自动带 Referer；"
                    "登录态默认不借用，需要时加 --use-cookies）；过滤：--kind stream|video|audio|image|file|page|media" % prof)
           if total else ("没嗅探到可下载资源：先播放/滚动页面让请求发生（或等几秒）；"
                          "可加 --all 看被过滤项（blob/failed/segment 不可或不宜直接下载）；"
                          "也可直接 bk download <页面URL> 走站点解析")}
    if dom.get("error"):
        res["warnings"] = [f"DOM/performance 采集异常: {dom['error']}"[:200]]
    return res


def sniff_download(profile: str = "default", *, kind: str | None = None, pick: int = 1,
                   candidate: str | None = None,
                   include_all: bool = False, limit: int = 30, use_cookies: bool = False,
                   cookies: str | None = None, cookie: str | None = None, proxy: str | None = None,
                   out: str | None = None, format: str | None = None, name: str | None = None,
                   quality: str | None = None, headers=None, insecure: bool = False,
                   engine: str | None = None, dry_run: bool = False, timeout: float | None = None,
                   no_cookies: bool = False, backend: str | None = None,
                   allow_outside: bool = False) -> dict:
    """先嗅探页面资源，再按 --candidate <id> / --pick N 选候选交给 downloader.run 下载（自动带 Referer）。"""
    prof = str(profile or "default")
    sn = sniff(prof, kind=kind, include_all=include_all, limit=limit)
    if not sn.get("ok"):
        return sn
    cands = sn.get("candidates") or []
    brief = {"page": sn.get("page"), "count": sn.get("count"), "returned": sn.get("returned"),
             "counts": sn.get("counts"), "skipped": sn.get("skipped")}
    if not cands:
        return {"ok": False, "code": "NO_SNIFFED_RESOURCE", "error": "当前页面没有嗅探到可下载资源",
                "hint": sn.get("hint"), "sniff": brief}
    if candidate:
        cid = str(candidate).strip().lower()
        matches = [c for c in cands if str(c.get("id") or "").lower() == cid]
        if not matches:
            matches = [c for c in cands if str(c.get("id") or "").lower().startswith(cid)]
        if len(matches) != 1:
            return {"ok": False, "code": "CANDIDATE_NOT_FOUND",
                    "error": f"未找到候选 id={candidate}（当前 {len(cands)} 个候选）" if not matches
                    else f"候选 id={candidate} 不唯一，请写完整 8 位 id",
                    "hint": "先用 bk download sniff -p <profile> 看候选的 id / label / format / origin",
                    "sniff": {**brief, "candidates": cands[:10]}}
        cand = matches[0]
    else:
        try:
            idx = int(pick if pick is not None else 1)
        except Exception:
            idx = 1
        if idx < 1 or idx > len(cands):
            return {"ok": False, "code": "BAD_PICK",
                    "error": f"--pick {idx} 超出范围（当前候选共 {len(cands)} 个，rank 从 1 开始）",
                    "hint": "先用 bk download sniff -p <profile> 查看候选列表",
                    "sniff": {**brief, "candidates": cands[:10]}}
        cand = cands[idx - 1]
    hdrs = [str(h) for h in (headers or []) if str(h).strip()]
    page_url = (sn.get("page") or {}).get("url")
    if page_url and not any(h.lower().startswith("referer:") for h in hdrs):
        hdrs.append(f"Referer: {page_url}")
    nm = name
    if not nm and cand.get("kind") in ("video", "audio", "image", "file", "segment"):
        nm = _filename_from_url(cand.get("url", ""))
        if nm and "." not in nm:
            nm = None
    dl = run(cand["mode"], [cand["url"]], profile=profile, cookies=cookies, cookie=cookie,
             proxy=proxy, out=out, format=format, name=nm, quality=quality,
             headers=hdrs or None, insecure=insecure, engine=engine, dry_run=dry_run,
             timeout=timeout, no_cookies=no_cookies, backend=backend, use_cookies=use_cookies,
             allow_outside=allow_outside)
    res = dict(dl)
    res["sniff"] = {**brief, "candidates": cands[:10]}
    res["picked"] = cand
    res["media_origin"] = {"id": cand.get("id"), "label": cand.get("label"), "format": cand.get("format"),
                           "kind": cand.get("kind"), "origin": cand.get("origin"),
                           "source": cand.get("source_label"), "url": cand.get("url")}
    if not res.get("ok") and not res.get("hint") and sn.get("hint"):
        res["hint"] = sn["hint"]
    return res


# ---------------- 主入口 ----------------
def run(mode: str = "auto", urls=None, *, profile: str | None = None, cookies: str | None = None,
        cookie: str | None = None, proxy: str | None = None, out: str | None = None,
        format: str | None = None, name: str | None = None, quality: str | None = None,
        headers: list | None = None, insecure: bool = False, engine: str | None = None,
        dry_run: bool = False, timeout: float | None = None, no_cookies: bool = False,
        use_cookies: bool = False, backend: str | None = None, allow_outside: bool = False) -> dict:
    t0 = time.time()
    if isinstance(urls, str):
        urls = [urls]
    urls = [str(u).strip() for u in (urls or []) if str(u).strip()]
    mode_l = str(mode or "auto").strip().lower()

    def fail(code: str, error: str, hint: str | None = None, next_action=None, **extra) -> dict:
        r = {"ok": False, "code": code, "error": error}
        if hint:
            r["hint"] = hint
        if next_action:
            r["next_action"] = next_action
        r.update(extra)
        return r

    # 1) 能力路由
    route_reason = "explicit"
    if mode_l in ("auto", ""):
        if not urls:
            return fail("MISSING_URL", "缺少下载链接",
                        "例：bk download video <url> / bk download file <url> / bk download auto <url>",
                        {"action": "download", "params": {"mode": "caps"}})
        cap_id, route_reason = auto_route(urls[0])
    elif mode_l in MODE_ALIASES and MODE_ALIASES[mode_l] != "auto":
        cap_id = MODE_ALIASES[mode_l]
    elif mode_l in CAPABILITIES:
        cap_id = mode_l
    else:
        return fail("UNKNOWN_MODE", f"未知下载模式: {mode}",
                    "可用模式: auto / video(media) / info / gallery / xhs / stream / record / watch / file；"
                    "或直接传能力 id（如 media.download、file.download）；看清单：bk download caps",
                    {"action": "download", "params": {"mode": "caps"}})
    cap = CAPABILITIES[cap_id]
    spec = cap["params"]

    # 2) URL 校验
    if spec.get("url", {}).get("required") and not urls:
        return fail("MISSING_URL", f"{cap_id} 需要 URL", cap["usage"],
                    {"action": "download", "params": {"mode": cap_id}})
    if cap_id == "media.xhs":
        url_val = " ".join(urls) if urls else None
    else:
        if len(urls) > 1:
            return fail("MULTI_URL_UNSUPPORTED",
                        f"{cap_id} 一次只支持 1 个 URL（收到 {len(urls)} 个）；只有 xhs 支持多个空格分隔",
                        "批量/循环下载请逐个调用，或用 file.download（aria2）传压缩包/单一直链；"
                        "xhs 可写：bk download xhs \"url1 url2\"")
        url_val = urls[0] if urls else None

    # 3) 后端
    backend_l = (backend or "").strip().lower()
    if backend_l not in ("tbx", "native"):
        backend_l = "tbx" if tbx_cli() else "native"
    if backend_l == "tbx" and tbx_cli() is None:
        return fail("TBX_NOT_FOUND", "未找到 agent gjb 的 tbx（<agent gjb>/tbx/cli.py 或 BK_TBX_CLI）",
                    "设置 BK_TBX_CLI 指向 tbx/cli.py；或用 --backend native 直接调用本地引擎")
    if use_cookies and not profile:
        return fail("MISSING_PROFILE", "--use-cookies 需要配合 -p <profile> 使用",
                    "例：bk download video <url> -p <profile> --use-cookies（需先 bk open -p <profile>，登录态复用默认关闭）",
                    {"action": "open", "params": {"profile": "default", "url": "about:blank"}})

    # 4) 代理
    proxy_url, proxy_mode, perr = resolve_proxy(proxy, profile)
    if perr:
        return {**perr, "capability": cap_id, "backend": backend_l}

    # 5) cookies（登录态复用默认关闭：仅显式 --use-cookies / --cookies / --cookie 才带）
    cookies_file = str(Path(cookies).expanduser().resolve()) if cookies else None
    cookie_str = cookie
    cookie_info = None
    cookie_mode = "explicit" if (cookies_file or cookie_str) else "off"
    if profile and use_cookies and not no_cookies and not cookies_file and not cookie_str:
        if any(k in spec for k in ("cookies", "cookie", "header")):
            if dry_run:
                # dry-run 不碰浏览器/文件：只展示计划中的 cookies 路径与占位头
                cookies_file = str(paths.DOWNLOADS_DIR / "tool" / "_cookies" / f"{profile}.txt")
                cookie_str = f"<cookies-from-profile:{profile}>"
                cookie_info = {"profile": profile, "dry_run": True}
            else:
                ex = export_profile_cookies(profile)
                if not ex.get("ok"):
                    return {**ex, "capability": cap_id, "backend": backend_l}
                cookies_file = ex.get("cookies_file")
                cookie_str = ex.get("cookie_header") or None
                cookie_info = {"profile": profile, "count": ex.get("count"), "file": cookies_file}
            cookie_mode = "profile"

    # 5.1) v1.11：--cookie / --header 里的 <bk:...> 引用在子进程启动前由隐私库展开（回执仍只显示引用）
    try:
        ctx = {"sink": "download", "profile": profile or ""}
        if isinstance(cookie_str, str) and privacy_vault.has_token(cookie_str):
            cookie_str = privacy_vault.expand(cookie_str, strict=True, context=ctx)
        if headers:
            headers = privacy_vault.expand_deep(list(headers), strict=True, context=ctx)
    except privacy_vault.VaultError as e:
        return fail(e.code, e.message, "用 bk privacy list 查看引用；privacy add 重新入库后再试。",
                    {"action": "privacy", "params": {"privacy_cmd": "list"}})

    # 6) 输出目录
    has_out = "out" in spec
    run_id = "dl-" + time.strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:4]
    out_dir = None
    if has_out:
        out_dir = Path(out).expanduser().resolve() if out else (paths.DOWNLOADS_DIR / "tool" / run_id)
        if out and not allow_outside and not _path_within(out_dir, paths.DOWNLOADS_DIR):
            return fail("OUTSIDE_DOWNLOADS_DIR",
                        f"--out 必须位于下载目录内（{paths.DOWNLOADS_DIR}），实际: {out_dir}",
                        "改用默认目录，或显式加 --allow-outside 允许写到下载目录之外",
                        {"action": "download", "params": {"mode": cap_id, "allow_outside": True}})
        if not dry_run:
            try:
                out_dir.mkdir(parents=True, exist_ok=True)
            except Exception as e:  # noqa: BLE001
                return fail("BAD_OUT", f"创建输出目录失败: {e}", "换一个可写目录：--out D:\\downloads")

    # 6) 组装参数 values
    values: dict = {}
    for k, meta in spec.items():
        if "default" in meta:
            values[k] = meta["default"]
    if "url" in spec:
        values["url"] = url_val
    if format and "format" in spec:
        values["format"] = format
    if name and "name" in spec:
        values["name"] = name
    if quality and "quality" in spec:
        values["quality"] = quality
    if cookies_file and "cookies" in spec:
        values["cookies"] = cookies_file
    if cookie_str and "cookie" in spec:
        values["cookie"] = cookie_str
    if out_dir is not None:
        values["out"] = str(out_dir)
    if proxy_url and "proxy" in spec:
        values["proxy"] = proxy_url
    warnings = []
    if "header" in spec:
        hdrs = [str(h) for h in (headers or []) if str(h).strip()]
        if cap_id == "file.download":
            if cookie_str and not any(h.lower().startswith("cookie:") for h in hdrs):
                hdrs.append(f"Cookie: {cookie_str}")
            values["header"] = hdrs
        else:  # stream.download: 单 header 字符串
            if len(hdrs) > 1:
                warnings.append("stream.download 只支持 1 个 --header，已使用第一个（其余忽略）")
            if cookie_str and not hdrs:
                hdrs = [f"Cookie: {cookie_str}"]
            if hdrs:
                values["header"] = hdrs[0]
    if cap_id == "file.download" and insecure:
        values["insecure"] = spec["insecure"]["flag"]

    # 7) 执行
    before = _snapshot_dir(out_dir) if out_dir is not None else {}
    raw = None
    if backend_l == "tbx":
        env = _run_tbx(cap_id, spec, values, out_dir, engine, dry_run, timeout)
        raw = env
        env_backend = "tbx"
    else:
        env = _run_native(cap_id, cap, values, out_dir, engine, dry_run, timeout, before)
        raw = env
        env_backend = "native"

    ok = bool(raw.get("ok"))
    res = dict(raw)
    res["ok"] = ok
    res["backend"] = env_backend
    res["capability"] = cap_id
    res["route_reason"] = route_reason
    res["url"] = url_val
    res["out_dir"] = str(out_dir) if out_dir else None
    res["proxy_mode"] = proxy_mode
    res["login_mode"] = cookie_mode
    res["elapsed_ms"] = int((time.time() - t0) * 1000)
    if profile:
        res["profile"] = profile
    if url_val and cap_id != "media.info" and "media_origin" not in res:
        _cap_kind = {"media.download": "video", "media.gallery": "image", "media.xhs": "file",
                     "stream.download": "stream", "stream.record": "stream", "stream.watch": "stream",
                     "file.download": "file"}
        _fmt = "magnet" if str(url_val).lower().startswith("magnet:") else _format_from_url(url_val)
        res["media_origin"] = {"id": None, "label": _make_label(_cap_kind.get(cap_id, "file"), url_val, "", "", _fmt),
                               "format": _fmt, "kind": _cap_kind.get(cap_id, "file"),
                               "origin": {"page_url": None, "page_title": None},
                               "source": "命令行直接传入 URL", "url": url_val}
    if cookie_info:
        res["cookies_from"] = cookie_info
    elif (profile and not no_cookies and not use_cookies and not cookies_file and not cookie_str
          and any(k in spec for k in ("cookies", "cookie", "header"))):
        res["cookies_hint"] = ("登录态复用默认关闭：-p 只借该 profile 的代理/日志标记；"
                               "需要复用该浏览器登录态请加 --use-cookies（需先 bk open -p <profile>）或 --cookies/--cookie")
    if no_cookies and use_cookies:
        warnings.append("--no-cookies 优先：已忽略 --use-cookies，不导出登录态")
    if warnings:
        res["warnings"] = list(res.get("warnings") or []) + warnings
    if ok and url_val and not dry_run and isinstance(res.get("data"), dict) and "url" not in res["data"]:
        res["data"]["url"] = url_val  # 便于后续对照

    if res.get("dry_run"):
        res.setdefault("hint", "dry-run：未实际下载；去掉 --dry-run 执行。tbx 后端 engines 为 tbx 实际将执行的命令。")
        return res

    if ok:
        # 过滤掉运行前已存在且未变化的文件
        arts = res.get("artifacts") or []
        if out_dir is not None and before:
            filtered = []
            for a in arts:
                p = a.get("path")
                try:
                    st = Path(p).stat()
                    if before.get(str(Path(p))) == (st.st_size, st.st_mtime_ns):
                        continue
                except Exception:
                    _log_ignore(__name__, "line 1791")
                filtered.append(a)
            arts = filtered
            res["artifacts"] = arts
        if out_dir is not None and not arts:
            arts = collect_artifacts(out_dir, before)
            res["artifacts"] = arts
        for a in arts:
            if a.get("path") and not a.get("format"):
                try:
                    fi = probe_file(a["path"])
                    if fi.get("ok"):
                        for k in ("format", "format_long", "mime", "category", "duration_s"):
                            if fi.get(k) is not None:
                                a[k] = fi[k]
                        if fi.get("streams"):
                            a["streams"] = fi["streams"]
                        if fi.get("tool"):
                            a["format_tool"] = fi["tool"]
                except Exception:
                    _log_ignore(__name__, "line 1811")
        total = sum(int(a.get("bytes") or 0) for a in arts)
        res["files"] = len(arts)
        res["total_bytes"] = total
        res.pop("code", None)
        hint = "产物已落盘到 out_dir；复盘：bk logs tail --action download"
        if cap_id in ("stream.record", "stream.watch"):
            hint = "录制已结束（或进程退出）；产物见 artifacts；直播录制为阻塞命令"
        res.setdefault("hint", hint)
    else:
        err = res.get("error")
        if isinstance(err, dict):
            res["code"] = err.get("code") or res.get("code") or "ALL_FAILED"
            res["error"] = err.get("message") or err.get("error") or json.dumps(err, ensure_ascii=False)[:300]
            if err.get("hint"):
                res.setdefault("hint", err["hint"])
        res.setdefault("code", "ALL_FAILED")
        if not res.get("error"):
            res["error"] = "下载失败"
        res.setdefault("hint", _fail_hint(cap_id))
        res.setdefault("next_action", {"action": "download", "params": {"mode": cap_id, "url": url_val or "", "out": res.get("out_dir")}})
    return res
