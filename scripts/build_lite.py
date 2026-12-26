"""v1.13 绿色免安装包构建器：把 browserkit 打成一个解压即用的 zip。

默认（--embed-python）：
  bundle/ 内嵌 Windows 嵌入式 Python 3.12 + patchright/greenlet/requests/puremagic/libmagic
  不包含任何浏览器内核；启动后完全复用本机已安装的 Chrome / Edge（BK_MODE=lite）。
  -> 解压后双击/命令行运行 bk.cmd 即可，不写注册表、不装 pip 包、不下载浏览器。

--no-embed：
  只打 browserkit 源码 + 启动脚本，要求目标机器已有 Python 3.10+；体积最小（~200KB）。

用法：
  python scripts/build_lite.py --out D:/dist/browserkit-lite.zip
  python scripts/build_lite.py --no-embed
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import stat
import sys
import tempfile
import time
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from browserkit import __version__  # noqa: E402

EMBED_PY_VERSION = "3.12.9"
EMBED_PY_URL = f"https://www.python.org/ftp/python/{EMBED_PY_VERSION}/python-{EMBED_PY_VERSION}-embed-amd64.zip"
# 官方 python-3.12.9-embed-amd64.zip 的 SHA256（v1.27 构建供应链校验）
EMBED_PY_SHA256 = "615861fb801e8b04c847598db4e1e46e4b046295017caa37cb5486dde72b5865"
# lite 包运行所需依赖（不引入 camoufox / scrapling / 浏览器内核）
VENDOR_PKGS = [
    "patchright", "greenlet", "pyee", "requests", "urllib3", "certifi",
    "charset_normalizer", "idna", "puremagic", "magic", "typing_extensions",
]
VENDOR_DIST_HINTS = (
    "patchright", "greenlet", "pyee", "requests", "urllib3", "certifi",
    "charset_normalizer", "idna", "puremagic", "python_magic_bin", "typing_extensions",
)

BK_CMD = r"""@echo off
chcp 65001 >nul
pushd "%~dp0"
set PYTHONUTF8=1
set PYTHONIOENCODING=utf-8
set PYTHONWARNINGS=ignore
set BK_PORTABLE=1
if not defined BK_IDLE_TTL set BK_IDLE_TTL=1800
if exist "runtime\python.exe" goto embed
where py >nul 2>nul
if %errorlevel%==0 goto sys_py
python -W ignore -m browserkit %*
set "RC=%ERRORLEVEL%"
popd
exit /b %RC%
:sys_py
py -3 -W ignore -m browserkit %*
set "RC=%ERRORLEVEL%"
popd
exit /b %RC%
:embed
"runtime\python.exe" -W ignore -m browserkit %*
set "RC=%ERRORLEVEL%"
popd
exit /b %RC%
"""

BK_SH = r"""#!/usr/bin/env sh
# browserkit lite launcher (Linux/macOS source-only bundle; reuse system Chrome/Edge/Chromium)
set -e
cd "$(dirname "$0")"
export PYTHONUTF8=1 PYTHONIOENCODING=utf-8 PYTHONWARNINGS=ignore
export BK_PORTABLE=1
exec python3 -W ignore -m browserkit "$@"
"""

LITE_MD = r"""# browserkit {ver} · 绿色轻量包（lite 模式）

解压即用；**不包含浏览器内核**，会话由本机已安装的 Chrome / Edge 驱动。
启动脚本会设置 `BK_PORTABLE=1`，在未指定 `BK_MODE` 且 `config/runtime.json` 无模式时默认走 `lite`（完全复用本机浏览器，不下载 Camoufox 内核、不拦截页面资源、功能保持完整）。

## 快速开始（Windows）

```bat
bk.cmd --version
bk.cmd doctor
bk.cmd mode show
bk.cmd open default --url https://example.com
bk.cmd snap -p default
bk.cmd fp check -p default
bk.cmd close -p default
```

- 需要本机至少有 Chrome 或 Edge（默认自动探测，`bk doctor` 会显示 `chrome_exe` / `edge_exe`）。
- 若想恢复满配/强校验模式：`bk.cmd mode set heavy`（本包没有 Camoufox 内核，heavy 下请用 `--engine chromium`，例如 `bk.cmd open chrome --url ... --engine chromium`，或单独安装 Camoufox）。
- 想更省资源：`bk.cmd mode set eco`（Chromium 无头 + 禁图片/媒体/字体 + 小快照 + 轻日志）。
- 数据/配置/日志都写在包目录的 `data/`、`config/` 下，整个文件夹可整体拷走；删除即卸载。

## 三种运行模式

| 模式 | 定位 | 引擎 | 关键行为 |
|---|---|---|---|
| `eco` | 边缘设备/小内存节能 | Chromium 无头 | 禁图片/媒体/字体/WebRTC/WebGL，快照 40 refs，媒体嗅探 top1·ttl8，日志轻量，netlog 200 |
| `lite` | 绿色轻量（本包默认） | 本机 Chrome/Edge | 不拦资源、功能完整，快照 120 refs，媒体嗅探 top3·ttl2.5，netlog 500 |
| `heavy` | 重型武器（满配） | profile 引擎（默认 Camoufox） | 深快照 400 refs、netlog 1500、媒体嗅探 top6·ttl1.2、全量日志 |

`bk mode set eco|lite|heavy` 写入 `config/runtime.json`；`BK_MODE` 环境变量优先；已打开的会话在切换后会被环境刹车拦下，请 `bk close` 后重开。

## 信任模式（v1.10，默认关闭）

默认不信任：回执/自动注入里的密钥、Cookie、密码、邮箱手机号、银行卡、表单值和 URL 参数全部隐藏。
调试确需查看时：

```bat
bk.cmd trust show
bk.cmd trust on --hide personal,payment
bk.cmd trust off
```

## 自动注入（v1.10）

`open` 与每个动作回执自带 `page_state`、`trust`、`blockers`、`media_sniff`（含 `place` 选择器/iframe 位置）、`net_digest`、`errors_digest`、`downloads_digest`，按 eco/lite/heavy 预算自动裁剪。

## 隐私引用库（v1.11）

不信任模式下，LLM 只看到 `<bk:类型:格式头:h=加盐哈希>` 引用，真值留在 `data/privacy_vault.json`（Windows 下 DPAPI 加密），只在 fill/type/cookies/fetch/download/inject 运行时注入：

```bat
set OPENAI_KEY=sk-...
bk.cmd privacy add --type api_key --value-env OPENAI_KEY
bk.cmd privacy list
bk.cmd privacy inject "<bk:api_key:sk-***:h=...>" -p default --target "#api-key"
bk.cmd privacy status
```

仅避免 LLM 看见明文，不构成完整的高级泄露防护系统；origin 绑定/TTL/一次性引用等仅保留占位钩子。

## 本地偏好画像（v1.12）

纯本地、非隐私：只读取 browserkit 自己日志里的白名单使用信号（动作/耗时/成败/引擎/模式/下载类型/格式/时段），不联网无遥测，不保存 URL/正文/参数/Cookie/凭据；只输出聚合计数与可解释建议。仅用于用户本人调整自己的偏好，详见 LITE 内免责声明与 `SECURITY.md`。

```bat
bk.cmd pref learn
bk.cmd pref show --no-signals
bk.cmd pref apply
bk.cmd pref status
```

`pref apply` 默认 dry-run，确认加 `--yes`（仅修改运行模式）；`pref export --out FILE` / `pref reset --yes` 可导出或删除。

## 插件生态与本地优先市场（v1.13）

优先适配已有的 agent gjb 工具/脚本生态（registry.json 中 active 的 CLI 工具自动成为 adapter 插件），并支持社区 registry JSON 索引聚合。默认不自动下载/不自动执行：远程安装需 `--yes`，第三方插件默认禁用，hooks 默认关闭。

```bat
bk.cmd plugin status
bk.cmd plugin search download --limit 8
bk.cmd plugin index
bk.cmd plugin install cat-catch
bk.cmd plugin run cat-catch -- --help
bk.cmd plugin new my-plugin --kind script
```

详见 `docs\PLUGINS.md` 与 `marketplace\README.md`。

## 环境一致性自检

```bat
bk.cmd fp check -p default
```

读取当前页面真实信号（navigator.webdriver / UA / platform / languages / 时区 / Client Hints / 屏幕硬件 / WebGL / canvas），
与 profile 的 `os`、`locale`、`timezone` 及当前运行模式比对，输出 score 与 pass/warn/fail 明细。

## 依赖说明

- 含内嵌 Python 时：`runtime/` 内已带 Python {pv} 嵌入式运行时与 patchright/greenlet/requests/puremagic/libmagic，无需安装 Python 或 pip。
- 不含内嵌 Python（--no-embed 构建）时：需要系统 Python 3.10+，并自行 `pip install patchright requests puremagic python-magic-bin`。
- 下载引擎 tbx 为可选外部工具（`BK_TBX_CLI` 指向 agent gjb 的 tbx/cli.py）；无 tbx 时 `download` 自动使用内置 native/requests 后端。
- `fetch/extract` 的 Scrapling 可选依赖未打入本包；未安装时会明确提示 PROVIDER_MISSING，不影响浏览器会话能力。
"""


def _copy_tree(src: Path, dst: Path, ignore=None):
    if not src.exists():
        return
    shutil.copytree(src, dst, ignore=ignore, dirs_exist_ok=True)


def _ignore_pycache(_dir, names):
    out = []
    for n in names:
        if n == "__pycache__" or n.endswith((".pyc", ".pyo")):
            out.append(n)
    return out


def _site_packages() -> Path:
    # 优先当前 venv 的 site-packages；否则退回当前解释器
    cand = Path(sys.executable).resolve().parent.parent / "Lib" / "site-packages"
    if cand.exists():
        return cand
    import sysconfig
    return Path(sysconfig.get_paths()["purelib"])


def _find_venv_site() -> Path:
    cand = _site_packages()
    if cand.exists() and (cand / "patchright").exists():
        return cand
    # 允许显式指定含依赖的 site-packages（开发机 / CI 可用 BK_BUILD_SITE_PACKAGES）
    env_site = os.environ.get("BK_BUILD_SITE_PACKAGES")
    if env_site:
        alt = Path(env_site).expanduser()
        if alt.exists() and (alt / "patchright").exists():
            return alt
    raise SystemExit("找不到含 patchright 的 site-packages；请用 browserkit 的 venv python 运行本脚本，或设置 BK_BUILD_SITE_PACKAGES")


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _download_embed(cache: Path) -> Path:
    if cache.exists() and cache.stat().st_size > 1_000_000:
        actual = _sha256_file(cache)
        if actual == EMBED_PY_SHA256:
            return cache
        raise SystemExit(
            f"嵌入式 Python 缓存 SHA256 校验失败：{cache}\n  期望 {EMBED_PY_SHA256}\n  实际 {actual}\n"
            "请删除该缓存文件后重新构建。"
        )
    cache.parent.mkdir(parents=True, exist_ok=True)
    print(f"[lite] 下载嵌入式 Python: {EMBED_PY_URL}", flush=True)
    tmp = cache.with_suffix(".tmp")
    with urllib.request.urlopen(EMBED_PY_URL, timeout=120) as r, open(tmp, "wb") as f:
        shutil.copyfileobj(r, f)
    actual = _sha256_file(tmp)
    if actual != EMBED_PY_SHA256:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise SystemExit(
            f"嵌入式 Python 下载 SHA256 校验失败：\n  期望 {EMBED_PY_SHA256}\n  实际 {actual}"
        )
    os.replace(tmp, cache)
    return cache


def _safe_extract_zip(z: zipfile.ZipFile, dest: Path) -> None:
    """解包前拒绝绝对路径、盘符、..、反斜杠逃逸与符号链接条目。"""
    root = dest.resolve()
    for info in z.infolist():
        raw = info.filename
        if not raw:
            continue
        norm = raw.replace("\\", "/")
        if norm.startswith("/") or re.match(r"^[A-Za-z]:", norm) or any(part == ".." for part in norm.split("/")):
            raise SystemExit(f"拒绝不安全 zip 条目: {raw!r}")
        mode = (getattr(info, "external_attr", 0) >> 16) & 0xFFFF
        if mode and stat.S_ISLNK(mode):
            raise SystemExit(f"拒绝符号链接 zip 条目: {raw!r}")
        target = (root / norm).resolve()
        try:
            p = os.path.normcase(str(target))
            r = os.path.normcase(str(root))
            if os.path.commonpath([p, r]) != r:
                raise SystemExit(f"zip 条目越出目标目录: {raw!r}")
        except ValueError:
            raise SystemExit(f"zip 条目越出目标目录: {raw!r}")
    z.extractall(root)


def _prepare_runtime(stage: Path, embed_zip: Path, site: Path):
    rt = stage / "runtime"
    rt.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(embed_zip) as z:
        _safe_extract_zip(z, rt)
    pths = list(rt.glob("*._pth"))
    for pth in pths:
        lines = ["python312.zip", ".", "..", r"Lib\site-packages"]
        pth.write_text("\n".join(lines) + "\n", encoding="utf-8")
    sp = rt / "Lib" / "site-packages"
    sp.mkdir(parents=True, exist_ok=True)
    copied = []
    for name in VENDOR_PKGS:
        src = site / name
        if src.exists():
            _copy_tree(src, sp / name, ignore=_ignore_pycache)
            copied.append(name)
    for item in site.iterdir():
        low = item.name.lower()
        if item.is_dir() and low.endswith(".dist-info") and any(low.startswith(h) for h in VENDOR_DIST_HINTS):
            _copy_tree(item, sp / item.name, ignore=_ignore_pycache)
    # 记录依赖清单便于审计
    (stage / "runtime" / "VENDORED.txt").write_text("\n".join(copied) + "\n", encoding="utf-8")
    return copied


def _prepare_stage(stage: Path, embed: bool, cache_dir: Path):
    # 源码（只带运行所需）
    _copy_tree(ROOT / "browserkit", stage / "browserkit", ignore=_ignore_pycache)
    if (ROOT / "proxyd").exists():
        _copy_tree(ROOT / "proxyd", stage / "proxyd", ignore=_ignore_pycache)
    for name in ("LICENSE", "NOTICE", "THIRD_PARTY_NOTICES.md", "README.md", "config.example.json", "requirements.txt"):
        if (ROOT / name).exists():
            shutil.copy2(ROOT / name, stage / name)
    if (ROOT / "docs").exists():
        _copy_tree(ROOT / "docs", stage / "docs", ignore=_ignore_pycache)
    for dname in ("marketplace", "plugins", "site_rules"):
        if (ROOT / dname).exists():
            _copy_tree(ROOT / dname, stage / dname, ignore=_ignore_pycache)
    (stage / "bk.cmd").write_text(BK_CMD, encoding="ascii")
    (stage / "bk.sh").write_text(BK_SH, encoding="utf-8")
    (stage / "LITE.md").write_text(LITE_MD.format(ver=__version__, pv=EMBED_PY_VERSION), encoding="utf-8")
    (stage / "config").mkdir(exist_ok=True)
    (stage / "data").mkdir(exist_ok=True)
    vendored = []
    if embed:
        embed_zip = _download_embed(cache_dir / f"python-{EMBED_PY_VERSION}-embed-amd64.zip")
        vendored = _prepare_runtime(stage, embed_zip, _find_venv_site())
    return vendored


def _zip_dir(stage: Path, out: Path, root_name: str):
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_suffix(out.suffix + ".tmp")
    n = 0
    with zipfile.ZipFile(tmp, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as z:
        for p in sorted(stage.rglob("*")):
            if p.is_file():
                arc = str(Path(root_name) / p.relative_to(stage))
                z.write(p, arc)
                n += 1
    os.replace(tmp, out)
    return n


def main(argv=None):
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:  # noqa: BLE001
            pass
    ap = argparse.ArgumentParser(description="构建 browserkit 绿色轻量包")
    ap.add_argument("--out", default=str(ROOT / "dist" / f"browserkit-lite-{__version__}.zip"))
    ap.add_argument("--no-embed", action="store_true", help="不内嵌 Python（目标机器需自备 Python 3.10+）")
    ap.add_argument("--cache-dir", default=str(ROOT / "dist" / ".cache"), help="嵌入式 Python 缓存目录")
    args = ap.parse_args(argv)
    out = Path(args.out).resolve()
    embed = not args.no_embed
    stage_parent = Path(tempfile.mkdtemp(prefix="bk_lite_"))
    root_name = f"browserkit-lite-{__version__}"
    stage = stage_parent / root_name
    t0 = time.time()
    try:
        vendored = _prepare_stage(stage, embed, Path(args.cache_dir))
        files = _zip_dir(stage, out, root_name)
    finally:
        shutil.rmtree(stage_parent, ignore_errors=True)
    res = {
        "ok": True,
        "version": __version__,
        "zip": str(out),
        "size_mb": round(out.stat().st_size / 1024 / 1024, 2),
        "files": files,
        "embedded_python": embed,
        "vendored": vendored,
        "seconds": round(time.time() - t0, 1),
        "usage": f"解压 {out.name} 后运行 bk.cmd --version / bk.cmd doctor；默认 BK_MODE=lite，完全复用本机 Chrome/Edge。",
    }
    print(json.dumps(res, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())