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
  -p <profile>   从已打开的浏览器会话自动导出 cookies（Netscape + Cookie 头）喂给下载引擎
  --proxy auto   走 browserkit 共用代理池（proxyd /v1/select），支持 label:渠道 id:节点 direct URL
  --out DIR      默认落 data/downloads/tool/<时间戳>/，结果带 artifacts（path/bytes/kind/sha256）
  所有调用都会写入 browserkit 本地日志（bk logs tail --action download 复盘）
"""
from __future__ import annotations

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
from urllib.parse import urlsplit

from . import config, paths

VIDEO_EXT = {".mp4", ".mkv", ".flv", ".ts", ".webm", ".mov", ".m4v", ".avi", ".wmv", ".m3u8"}
AUDIO_EXT = {".mp3", ".m4a", ".aac", ".wav", ".flac", ".ogg", ".opus"}
IMAGE_EXT = {".jpg", ".jpeg", ".png", ".webp", ".gif", ".bmp"}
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
            continue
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
                pass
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
                continue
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
                "加 -p <profile> 复用已打开浏览器的 cookies；--proxy auto 走代理池；--dry-run 只看命令。",
    }


def doctor(timeout: int = 60) -> dict:
    tbx = tbx_cli()
    res = {"ok": False, "backend": "tbx" if tbx else "native", "tbx_cli": str(tbx) if tbx else None,
           "tbx_python": tbx_python() if tbx else None, "tools_dir": str(tools_dir()) if tools_dir() else None,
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
        pass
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


def _snapshot_dir(d: Path | None) -> dict:
    snap = {}
    if not d or not d.exists():
        return snap
    try:
        for p in d.rglob("*"):
            if p.is_file():
                try:
                    st = p.stat()
                    snap[str(p)] = (st.st_size, st.st_mtime_ns)
                except Exception:
                    pass
    except Exception:
        pass
    return snap


def collect_artifacts(out_dir: Path | None, before: dict | None = None) -> list[dict]:
    """收集 out_dir 下本次新增/更新的文件（含 sha256，≤512MB）。"""
    items = []
    if not out_dir or not out_dir.exists():
        return items
    before = before or {}
    for p in sorted(out_dir.rglob("*")):
        if not p.is_file():
            continue
        try:
            st = p.stat()
        except Exception:
            continue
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
                pass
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
        pass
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
        pass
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
        "media.download": "B 站/会员内容加 --cookie 或 -p <已登录 profile> 复用浏览器 cookies；网络换 --proxy auto；也可 --engine ytdlp 单测",
        "media.gallery": "需要登录的图库加 -p <profile> 或 --cookies；被限流换 --proxy auto",
        "media.xhs": "小红书部分内容需要网页版 Cookie：加 -p <profile> 或 --cookie \"a1=...\"",
        "stream.download": "分片流可能需要 --header \"Referer: ...\" 或 Cookie（-p profile 自动带）",
        "stream.record": "直播录制是阻塞命令，确认流地址可访问；可用 --timeout 限制时长",
        "file.download": "直链 403 时加 --header \"Cookie: ...\" 或 -p profile；自签证书加 --insecure；磁力需网络可连 BT",
    }
    return hints.get(cap_id, "看 attempts 里的 error；可加 --dry-run 看实际命令")


# ---------------- 主入口 ----------------
def run(mode: str = "auto", urls=None, *, profile: str | None = None, cookies: str | None = None,
        cookie: str | None = None, proxy: str | None = None, out: str | None = None,
        format: str | None = None, name: str | None = None, quality: str | None = None,
        headers: list | None = None, insecure: bool = False, engine: str | None = None,
        dry_run: bool = False, timeout: float | None = None, no_cookies: bool = False,
        backend: str | None = None) -> dict:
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

    # 4) 代理
    proxy_url, proxy_mode, perr = resolve_proxy(proxy, profile)
    if perr:
        return {**perr, "capability": cap_id, "backend": backend_l}

    # 5) cookies（-p profile 自动导出；显式 --cookies/--cookie 优先）
    cookies_file = str(Path(cookies).expanduser().resolve()) if cookies else None
    cookie_str = cookie
    cookie_info = None
    if profile and not no_cookies and not cookies_file and not cookie_str:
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

    # 6) 输出目录
    has_out = "out" in spec
    run_id = "dl-" + time.strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:4]
    out_dir = None
    if has_out:
        out_dir = Path(out).expanduser().resolve() if out else (paths.DOWNLOADS_DIR / "tool" / run_id)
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
            if cookie_str and not hdrs and cookie_info:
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
    res["elapsed_ms"] = int((time.time() - t0) * 1000)
    if profile:
        res["profile"] = profile
    if cookie_info:
        res["cookies_from"] = cookie_info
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
                    pass
                filtered.append(a)
            arts = filtered
            res["artifacts"] = arts
        if out_dir is not None and not arts:
            arts = collect_artifacts(out_dir, before)
            res["artifacts"] = arts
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