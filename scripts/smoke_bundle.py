"""v1.20 绿色包冒烟检查：解压 -> 基础 CLI 检查 -> 可选真实浏览器检查。

只做本地验证，不联网、不上传、不修改你的仓库数据：
- 默认解压 zip 到临时目录，并给子进程分配独立 `BK_PORT`，避免碰你正在使用的 daemon；
- 基础检查：--version / --help / fetch --help / batch validate / Lightpanda 缺失报错；
- `--browser`：用包内 launcher 启动本机 Chrome/Edge（chromium 引擎），走一遍
  open -> snap -> close，验证绿色包真实浏览器链路可用。

用法 / Usage:
  python scripts/smoke_bundle.py --bundle dist/browserkit-lite-1.20.0.zip
  python scripts/smoke_bundle.py --bundle dist/browserkit-lite-1.20.0.zip --browser

免责声明 / Disclaimer:
  本工具仅执行本地命令并读取本地文件；它会启动临时 daemon 与（`--browser` 时）本机浏览器，
  不保证第三方浏览器、系统环境或网络的可用性，也不构成任何明示或默示担保。
  This tool only runs local commands and reads local files. It may start a temporary daemon
  and, with `--browser`, a local browser. It provides no warranty of any kind and does not
  upload data or bypass any access controls.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def repo_version() -> str:
    """读取仓库内的 browserkit 版本号（不导入包，避免副作用）。"""
    text = (ROOT / "browserkit" / "__init__.py").read_text(encoding="utf-8")
    m = re.search(r'__version__\s*=\s*["\']([^"\']+)["\']', text)
    return m.group(1) if m else ""


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def safe_extract(zip_path: Path, dest: Path) -> None:
    """安全解压：拒绝绝对路径、盘符与 .. 穿越成员。"""
    dest = dest.resolve()
    with zipfile.ZipFile(zip_path) as z:
        for info in z.infolist():
            name = info.filename.replace("\\", "/")
            if name.startswith("/") or re.match(r"^[A-Za-z]:", name):
                raise ValueError(f"unsafe zip member (absolute): {info.filename}")
            parts = [p for p in name.split("/") if p not in ("", ".")]
            if any(p == ".." for p in parts):
                raise ValueError(f"unsafe zip member (traversal): {info.filename}")
            target = (dest / Path(*parts)).resolve()
            if target != dest and dest not in target.parents:
                raise ValueError(f"unsafe zip member (escape): {info.filename}")
            if info.is_dir():
                target.mkdir(parents=True, exist_ok=True)
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            with z.open(info) as src, open(target, "wb") as out:
                shutil.copyfileobj(src, out)


def find_bundle_root(base: Path) -> Path:
    """找到包含 bk.cmd 或 bk.sh 的包根目录。"""
    if (base / "bk.cmd").is_file() or (base / "bk.sh").is_file():
        return base
    candidates = []
    for name in ("bk.cmd", "bk.sh"):
        candidates.extend(p.parent for p in base.rglob(name))
    for c in sorted(set(candidates), key=lambda p: len(p.parts)):
        return c
    raise FileNotFoundError(f"bundle root not found under {base} (missing bk.cmd / bk.sh)")


def launcher_for(root: Path) -> list[str]:
    """返回当前平台的 launcher 命令前缀。"""
    if os.name == "nt":
        cmd = root / "bk.cmd"
        if not cmd.is_file():
            raise FileNotFoundError(f"missing bk.cmd in {root}")
        return ["cmd", "/c", str(cmd)]
    sh = root / "bk.sh"
    if not sh.is_file():
        raise FileNotFoundError(f"missing bk.sh in {root}")
    return ["sh", str(sh)]


def parse_json_output(text: str) -> dict:
    """从 CLI 输出里解析 JSON（容忍前置 warning/日志行）。"""
    s = (text or "").strip()
    if not s:
        raise ValueError("empty output")
    try:
        obj = json.loads(s)
        if isinstance(obj, dict):
            return obj
        raise ValueError("top-level JSON is not an object")
    except json.JSONDecodeError:
        pass
    start = s.find("{")
    end = s.rfind("}")
    if start < 0 or end <= start:
        raise ValueError(f"no JSON object in output: {s[:160]!r}")
    obj = json.loads(s[start:end + 1])
    if not isinstance(obj, dict):
        raise ValueError("top-level JSON is not an object")
    return obj


def _base_env(port: int) -> dict:
    env = os.environ.copy()
    env.update({
        "BK_PORTABLE": "1",
        "BK_PORT": str(port),
        "BK_IDLE_TTL": "90",
        "PYTHONUTF8": "1",
        "PYTHONIOENCODING": "utf-8",
        "PYTHONWARNINGS": "ignore",
    })
    return env


def run_bk(root: Path, args: list[str], env: dict, timeout: float = 120.0) -> tuple[int, str, str]:
    """调用包内 launcher，返回 (rc, stdout, stderr)。"""
    cmd = launcher_for(root) + list(args)
    p = subprocess.run(
        cmd, cwd=str(root), env=env, capture_output=True,
        text=True, encoding="utf-8", errors="replace", timeout=timeout,
    )
    return p.returncode, p.stdout or "", p.stderr or ""


def _record(checks: list[dict], name: str, ok: bool, detail: str = "") -> None:
    checks.append({"name": name, "ok": bool(ok), "detail": detail[:1200]})


def run_smoke(
    bundle: Path,
    expect_version: str | None = None,
    browser: bool = False,
    keep: bool = False,
    timeout: float = 180.0,
) -> dict:
    """执行绿色包冒烟并返回结构化结果。"""
    t0 = time.time()
    bundle = Path(bundle).resolve()
    checks: list[dict] = []
    temp_dir: Path | None = None
    root: Path | None = None
    port = _free_port()
    env = _base_env(port)
    browser_opened = False
    daemon_maybe_started = False
    try:
        if not bundle.exists():
            raise FileNotFoundError(f"bundle not found: {bundle}")
        if bundle.is_dir():
            root = find_bundle_root(bundle)
        elif bundle.suffix.lower() == ".zip":
            temp_dir = Path(tempfile.mkdtemp(prefix="bk_smoke_"))
            safe_extract(bundle, temp_dir)
            root = find_bundle_root(temp_dir)
        else:
            raise ValueError(f"unsupported bundle (need .zip or directory): {bundle}")

        # 1) --version
        rc, out, err = run_bk(root, ["--version"], env, timeout=min(timeout, 60))
        ver_text = (out + "\n" + err).strip()
        m = re.search(r"browserkit\s+([^\s]+)", ver_text)
        found_ver = m.group(1) if m else ""
        if expect_version:
            ok = rc == 0 and expect_version in ver_text
            detail = ver_text if ok else f"rc={rc}, expected={expect_version}, out={ver_text[:200]}"
        else:
            ok = rc == 0 and bool(found_ver)
            detail = ver_text
        _record(checks, "version", ok, detail)

        # 2) --help
        rc, out, err = run_bk(root, ["--help"], env, timeout=min(timeout, 60))
        _record(checks, "help", rc == 0 and "fetch" in out, f"rc={rc}, has_fetch={'fetch' in out}")

        # 3) fetch --help (v1.19 params)
        rc, out, err = run_bk(root, ["fetch", "--help"], env, timeout=min(timeout, 60))
        has = all(k in out for k in ("--engine", "--obey-robots", "lightpanda"))
        _record(checks, "fetch_help", rc == 0 and has,
                f"rc={rc}, has_engine={'--engine' in out}, has_obey={'--obey-robots' in out}, has_lp={'lightpanda' in out}")

        # 4) batch validate (offline, no browser)
        spec_dir = Path(tempfile.mkdtemp(prefix="bk_smoke_spec_"))
        try:
            spec = spec_dir / "smoke_flow.json"
            spec.write_text(json.dumps({
                "name": "bundle-smoke",
                "steps": [{"action": "note", "text": "smoke ok"}],
            }, ensure_ascii=False), encoding="utf-8")
            rc, out, err = run_bk(root, ["batch", "validate", str(spec)], env, timeout=min(timeout, 90))
            try:
                doc = parse_json_output(out or err)
                ok = rc == 0 and doc.get("ok") is True
                detail = json.dumps({"ok": doc.get("ok"), "code": doc.get("code"), "errors": doc.get("errors")},
                                    ensure_ascii=False)
            except Exception as e:  # noqa: BLE001
                ok = False
                detail = f"rc={rc}, invalid json: {e}; out={(out or err)[:200]!r}"
            _record(checks, "batch_validate", ok, detail)
        finally:
            shutil.rmtree(spec_dir, ignore_errors=True)

        # 5) lightpanda missing contract (no binary, no download, no network)
        env_missing = dict(env)
        env_missing["BK_LIGHTPANDA_BIN"] = "__bk_smoke_missing__"
        daemon_maybe_started = True
        rc, out, err = run_bk(
            root, ["fetch", "https://example.invalid", "--engine", "lightpanda", "--timeout", "2"],
            env_missing, timeout=min(timeout, 90),
        )
        try:
            doc = parse_json_output(out or err)
            ok = rc == 0 and doc.get("ok") is False and doc.get("code") == "LIGHTPANDA_MISSING"
            detail = json.dumps({"ok": doc.get("ok"), "code": doc.get("code")}, ensure_ascii=False)
        except Exception as e:  # noqa: BLE001
            ok = False
            detail = f"rc={rc}, invalid json: {e}; out={(out or err)[:200]!r}"
        _record(checks, "lightpanda_missing", ok, detail)

        # 6) optional real browser smoke via local file
        if browser:
            page_dir = Path(tempfile.mkdtemp(prefix="bk_smoke_page_"))
            try:
                # 6.0 profile create (fresh bundle has no profile yet)
                rc, out, err = run_bk(
                    root, ["profile", "create", "bk_smoke", "--engine", "chromium", "--headless"],
                    env, timeout=min(timeout, 90),
                )
                try:
                    doc = parse_json_output(out or err)
                    prof_ok = rc == 0 and doc.get("ok") is True
                    detail = json.dumps({"ok": doc.get("ok"), "code": doc.get("code"),
                                         "error": doc.get("error")}, ensure_ascii=False)
                except Exception as e:  # noqa: BLE001
                    prof_ok = False
                    detail = f"rc={rc}, invalid json: {e}; out={(out or err)[:240]!r}"
                _record(checks, "browser_profile", prof_ok, detail)

                page = page_dir / "smoke.html"
                page.write_text(
                    "<!doctype html><html><head><meta charset='utf-8'>"
                    "<title>browserkit smoke</title></head><body>"
                    "<h1>browserkit smoke</h1><button id='ok'>OK</button></body></html>",
                    encoding="utf-8",
                )
                url = page.as_uri()
                opened = False
                if prof_ok:
                    rc, out, err = run_bk(
                        root, ["open", "bk_smoke", "--url", url, "--engine", "chromium", "--headless", "--allow-local-file"],
                        env, timeout=timeout,
                    )
                    try:
                        doc = parse_json_output(out or err)
                        opened = rc == 0 and doc.get("ok") is True
                        detail = json.dumps({"ok": doc.get("ok"), "code": doc.get("code"),
                                             "engine": doc.get("engine"),
                                             "error": doc.get("error")}, ensure_ascii=False)
                    except Exception as e:  # noqa: BLE001
                        opened = False
                        detail = f"rc={rc}, invalid json: {e}; out={(out or err)[:240]!r}"
                else:
                    detail = "skipped: profile create failed"
                browser_opened = opened
                _record(checks, "browser_open", opened, detail)

                if opened:
                    rc, out, err = run_bk(root, ["snap", "-p", "bk_smoke"], env, timeout=min(timeout, 120))
                    try:
                        doc = parse_json_output(out or err)
                        # 快照回执可能没有 ok 字段；无 code/error 且带 refs/text 即视为成功
                        ok = (rc == 0 and doc.get("ok") is not False and not doc.get("code")
                              and ("refs" in doc or "text" in doc))
                        detail = json.dumps({"ok": doc.get("ok"), "code": doc.get("code"),
                                             "refs": len(doc.get("refs") or [])}, ensure_ascii=False)
                    except Exception as e:  # noqa: BLE001
                        ok = False
                        detail = f"rc={rc}, invalid json: {e}; out={(out or err)[:240]!r}"
                    _record(checks, "browser_snap", ok, detail)

                    rc, out, err = run_bk(root, ["close", "-p", "bk_smoke"], env, timeout=min(timeout, 90))
                    try:
                        doc = parse_json_output(out or err)
                        ok = rc == 0 and doc.get("ok") is True
                        detail = json.dumps({"ok": doc.get("ok"), "code": doc.get("code")}, ensure_ascii=False)
                    except Exception as e:  # noqa: BLE001
                        ok = False
                        detail = f"rc={rc}, invalid json: {e}; out={(out or err)[:240]!r}"
                    browser_opened = not ok
                    _record(checks, "browser_close", ok, detail)
                else:
                    _record(checks, "browser_snap", False, "skipped: open failed")
                    _record(checks, "browser_close", False, "skipped: open failed")
            finally:
                shutil.rmtree(page_dir, ignore_errors=True)

        summary = {
            "ok": all(c["ok"] for c in checks),
            "bundle": str(bundle),
            "root": str(root),
            "version": found_ver or (expect_version or ""),
            "browser": bool(browser),
            "port": port,
            "checks": checks,
            "seconds": round(time.time() - t0, 2),
            "note": "本地只读冒烟；独立 BK_PORT 临时 daemon，不触碰现有用户数据。",
        }
        return summary
    finally:
        # 尽力清理：关闭残余浏览器会话 + 停止临时 daemon
        if root is not None:
            if browser_opened:
                try:
                    run_bk(root, ["close", "-p", "bk_smoke"], env, timeout=30)
                except Exception:  # noqa: BLE001
                    pass
            if daemon_maybe_started or browser:
                try:
                    run_bk(root, ["stop"], env, timeout=30)
                except Exception:  # noqa: BLE001
                    pass
        if temp_dir is not None and not keep:
            shutil.rmtree(temp_dir, ignore_errors=True)


def _utf8_stdio() -> None:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:  # noqa: BLE001
            pass


def main(argv=None) -> int:
    _utf8_stdio()
    ap = argparse.ArgumentParser(description="browserkit 绿色包冒烟检查（本地，不联网）")
    ap.add_argument("--bundle", default="", help="绿色包 zip 或解压目录；默认 dist/browserkit-lite-<version>.zip")
    ap.add_argument("--expect-version", default=repo_version(), help="期望的版本号（默认取仓库版本）")
    ap.add_argument("--browser", action="store_true", help="额外运行真实浏览器 open/snap/close 冒烟")
    ap.add_argument("--keep", action="store_true", help="保留解压的临时目录（调试用）")
    ap.add_argument("--timeout", type=float, default=180.0, help="单步超时秒数（默认 180）")
    args = ap.parse_args(argv)

    ver = args.expect_version or repo_version()
    bundle = Path(args.bundle) if args.bundle else ROOT / "dist" / f"browserkit-lite-{ver}.zip"
    try:
        summary = run_smoke(
            bundle, expect_version=args.expect_version or None,
            browser=args.browser, keep=args.keep, timeout=args.timeout,
        )
    except Exception as e:  # noqa: BLE001
        summary = {"ok": False, "bundle": str(bundle), "error": f"{type(e).__name__}: {e}",
                   "seconds": 0}
    print(json.dumps(summary, ensure_ascii=False, indent=1))
    return 0 if summary.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())