"""下载器主执行层：从 downloader.py 拆出的 run 编排与阶段 helper。"""
from __future__ import annotations
import json, time, uuid
from pathlib import Path
from . import paths, privacy_vault
from .downloader import (
    CAPABILITIES, MODE_ALIASES, _fail_hint, _format_from_url, _make_label, _path_within,
    _run_native, _run_tbx, _snapshot_dir, auto_route, collect_artifacts,
    export_profile_cookies, probe_file, resolve_proxy, tbx_cli,
)
from .log_utils import ignore as _log_ignore

def _fail_result(code: str, error: str, hint: str | None = None, next_action=None, **extra) -> dict:
    r = {"ok": False, "code": code, "error": error}
    if hint: r["hint"] = hint
    if next_action: r["next_action"] = next_action
    r.update(extra)
    return r

def _resolve_capability(mode_l: str, mode_raw: str, urls: list):
    route_reason = "explicit"
    if mode_l in ("auto", ""):
        if not urls:
            return None, route_reason, _fail_result(
                "MISSING_URL", "缺少下载链接", "例：bk download video <url> / bk download file <url> / bk download auto <url>",
                {"action": "download", "params": {"mode": "caps"}})
        cap_id, route_reason = auto_route(urls[0])
    elif mode_l in MODE_ALIASES and MODE_ALIASES[mode_l] != "auto":
        cap_id = MODE_ALIASES[mode_l]
    elif mode_l in CAPABILITIES:
        cap_id = mode_l
    else:
        return None, route_reason, _fail_result(
            "UNKNOWN_MODE", f"未知下载模式: {mode_raw}",
            "可用模式: auto / video(media) / info / gallery / xhs / stream / record / watch / file；"
            "或直接传能力 id（如 media.download、file.download）；看清单：bk download caps",
            {"action": "download", "params": {"mode": "caps"}})
    return cap_id, route_reason, None

def _resolve_download_url(cap_id: str, cap: dict, spec: dict, urls: list):
    if spec.get("url", {}).get("required") and not urls:
        return None, _fail_result("MISSING_URL", f"{cap_id} 需要 URL", cap["usage"], {"action": "download", "params": {"mode": cap_id}})
    if cap_id == "media.xhs":
        return (" ".join(urls) if urls else None), None
    if len(urls) > 1:
        return None, _fail_result(
            "MULTI_URL_UNSUPPORTED", f"{cap_id} 一次只支持 1 个 URL（收到 {len(urls)} 个）；只有 xhs 支持多个空格分隔",
            "批量/循环下载请逐个调用，或用 file.download（aria2）传压缩包/单一直链；xhs 可写：bk download xhs \"url1 url2\"")
    return (urls[0] if urls else None), None

def _resolve_backend(backend: str | None, profile: str | None, use_cookies: bool):
    backend_l = (backend or "").strip().lower()
    if backend_l not in ("tbx", "native"):
        backend_l = "tbx" if tbx_cli() else "native"
    if backend_l == "tbx" and tbx_cli() is None:
        return "", _fail_result("TBX_NOT_FOUND", "未找到 agent gjb 的 tbx（<agent gjb>/tbx/cli.py 或 BK_TBX_CLI）",
                                "设置 BK_TBX_CLI 指向 tbx/cli.py；或用 --backend native 直接调用本地引擎")
    if use_cookies and not profile:
        return "", _fail_result(
            "MISSING_PROFILE", "--use-cookies 需要配合 -p <profile> 使用",
            "例：bk download video <url> -p <profile> --use-cookies（需先 bk open -p <profile>，登录态复用默认关闭）",
            {"action": "open", "params": {"profile": "default", "url": "about:blank"}})
    return backend_l, None

def _resolve_download_cookies(profile, cookies, cookie, use_cookies: bool, no_cookies: bool,
                              spec: dict, dry_run: bool, cap_id: str, backend_l: str):
    cookies_file = str(Path(cookies).expanduser().resolve()) if cookies else None
    cookie_str, cookie_info = cookie, None
    cookie_mode = "explicit" if (cookies_file or cookie_str) else "off"
    if profile and use_cookies and not no_cookies and not cookies_file and not cookie_str:
        if any(k in spec for k in ("cookies", "cookie", "header")):
            if dry_run:
                cookies_file = str(paths.DOWNLOADS_DIR / "tool" / "_cookies" / f"{profile}.txt")
                cookie_str = f"<cookies-from-profile:{profile}>"
                cookie_info = {"profile": profile, "dry_run": True}
            else:
                ex = export_profile_cookies(profile)
                if not ex.get("ok"):
                    return None, None, None, cookie_mode, {**ex, "capability": cap_id, "backend": backend_l}
                cookies_file, cookie_str = ex.get("cookies_file"), ex.get("cookie_header") or None
                cookie_info = {"profile": profile, "count": ex.get("count"), "file": cookies_file}
            cookie_mode = "profile"
    return cookies_file, cookie_str, cookie_info, cookie_mode, None

def _expand_privacy_refs(cookie_str, headers, profile):
    try:
        ctx = {"sink": "download", "profile": profile or ""}
        if isinstance(cookie_str, str) and privacy_vault.has_token(cookie_str):
            cookie_str = privacy_vault.expand(cookie_str, strict=True, context=ctx)
        if headers:
            headers = privacy_vault.expand_deep(list(headers), strict=True, context=ctx)
    except privacy_vault.VaultError as e:
        return cookie_str, headers, _fail_result(e.code, e.message, "用 bk privacy list 查看引用；privacy add 重新入库后再试。",
                                                 {"action": "privacy", "params": {"privacy_cmd": "list"}})
    return cookie_str, headers, None

def _prepare_out_dir(spec: dict, cap_id: str, out: str | None, allow_outside: bool, dry_run: bool):
    if "out" not in spec:
        return None, None
    run_id = "dl-" + time.strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:4]
    out_dir = Path(out).expanduser().resolve() if out else (paths.DOWNLOADS_DIR / "tool" / run_id)
    if out and not allow_outside and not _path_within(out_dir, paths.DOWNLOADS_DIR):
        return None, _fail_result(
            "OUTSIDE_DOWNLOADS_DIR", f"--out 必须位于下载目录内（{paths.DOWNLOADS_DIR}），实际: {out_dir}",
            "改用默认目录，或显式加 --allow-outside 允许写到下载目录之外",
            {"action": "download", "params": {"mode": cap_id, "allow_outside": True}})
    if not dry_run:
        try:
            out_dir.mkdir(parents=True, exist_ok=True)
        except OSError as e:
            return None, _fail_result("BAD_OUT", f"创建输出目录失败: {e}", "换一个可写目录：--out D:\\downloads")
    return out_dir, None

def _build_download_values(spec: dict, *, url_val, format, name, quality, cookies_file, cookie_str,
                           out_dir, proxy_url, headers, cap_id: str, insecure: bool):
    values = {k: meta["default"] for k, meta in spec.items() if "default" in meta}
    if "url" in spec: values["url"] = url_val
    if format and "format" in spec: values["format"] = format
    if name and "name" in spec: values["name"] = name
    if quality and "quality" in spec: values["quality"] = quality
    if cookies_file and "cookies" in spec: values["cookies"] = cookies_file
    if cookie_str and "cookie" in spec: values["cookie"] = cookie_str
    if out_dir is not None: values["out"] = str(out_dir)
    if proxy_url and "proxy" in spec: values["proxy"] = proxy_url
    warnings = []
    if "header" in spec:
        hdrs = [str(h) for h in (headers or []) if str(h).strip()]
        if cap_id == "file.download":
            if cookie_str and not any(h.lower().startswith("cookie:") for h in hdrs):
                hdrs.append(f"Cookie: {cookie_str}")
            values["header"] = hdrs
        else:  # stream.download: 单 header 字符串
            if len(hdrs) > 1: warnings.append("stream.download 只支持 1 个 --header，已使用第一个（其余忽略）")
            if cookie_str and not hdrs: hdrs = [f"Cookie: {cookie_str}"]
            if hdrs: values["header"] = hdrs[0]
    if cap_id == "file.download" and insecure: values["insecure"] = spec["insecure"]["flag"]
    return values, warnings

def _finalize_artifacts(res: dict, out_dir, before: dict) -> None:
    arts = res.get("artifacts") or []
    if out_dir is not None and before:
        filtered = []
        for a in arts:
            p = a.get("path")
            try:
                st = Path(p).stat()
                if before.get(str(Path(p))) == (st.st_size, st.st_mtime_ns): continue
            except OSError:
                _log_ignore(__name__, "artifact stat")
            filtered.append(a)
        arts = res["artifacts"] = filtered
    if out_dir is not None and not arts:
        arts = res["artifacts"] = collect_artifacts(out_dir, before)
    for a in arts:
        if a.get("path") and not a.get("format"):
            try:
                fi = probe_file(a["path"])
                if fi.get("ok"):
                    for k in ("format", "format_long", "mime", "category", "duration_s"):
                        if fi.get(k) is not None: a[k] = fi[k]
                    if fi.get("streams"): a["streams"] = fi["streams"]
                    if fi.get("tool"): a["format_tool"] = fi["tool"]
            except Exception:
                _log_ignore(__name__, "probe artifact")
    res["files"], res["total_bytes"] = len(arts), sum(int(a.get("bytes") or 0) for a in arts)

def _finalize_failure(res: dict, cap_id: str, url_val) -> None:
    err = res.get("error")
    if isinstance(err, dict):
        res["code"] = err.get("code") or res.get("code") or "ALL_FAILED"
        res["error"] = err.get("message") or err.get("error") or json.dumps(err, ensure_ascii=False)[:300]
        if err.get("hint"): res.setdefault("hint", err["hint"])
    res.setdefault("code", "ALL_FAILED")
    if not res.get("error"): res["error"] = "下载失败"
    res.setdefault("hint", _fail_hint(cap_id))
    res.setdefault("next_action", {"action": "download", "params": {"mode": cap_id, "url": url_val or "", "out": res.get("out_dir")}})

def run(mode: str = "auto", urls=None, *, profile: str | None = None, cookies: str | None = None,
        cookie: str | None = None, proxy: str | None = None, out: str | None = None,
        format: str | None = None, name: str | None = None, quality: str | None = None,
        headers: list | None = None, insecure: bool = False, engine: str | None = None,
        dry_run: bool = False, timeout: float | None = None, no_cookies: bool = False,
        use_cookies: bool = False, backend: str | None = None, allow_outside: bool = False) -> dict:
    t0 = time.time()
    if isinstance(urls, str): urls = [urls]
    urls = [str(u).strip() for u in (urls or []) if str(u).strip()]
    mode_l = str(mode or "auto").strip().lower()
    cap_id, route_reason, err = _resolve_capability(mode_l, mode, urls)
    if err: return err
    cap = CAPABILITIES[cap_id]
    spec = cap["params"]
    url_val, err = _resolve_download_url(cap_id, cap, spec, urls)
    if err: return err
    backend_l, err = _resolve_backend(backend, profile, use_cookies)
    if err: return err
    proxy_url, proxy_mode, perr = resolve_proxy(proxy, profile)
    if perr: return {**perr, "capability": cap_id, "backend": backend_l}
    cookies_file, cookie_str, cookie_info, cookie_mode, err = _resolve_download_cookies(
        profile, cookies, cookie, use_cookies, no_cookies, spec, dry_run, cap_id, backend_l)
    if err: return err
    cookie_str, headers, err = _expand_privacy_refs(cookie_str, headers, profile)
    if err: return err
    out_dir, err = _prepare_out_dir(spec, cap_id, out, allow_outside, dry_run)
    if err: return err
    values, warnings = _build_download_values(
        spec, url_val=url_val, format=format, name=name, quality=quality, cookies_file=cookies_file,
        cookie_str=cookie_str, out_dir=out_dir, proxy_url=proxy_url, headers=headers, cap_id=cap_id, insecure=insecure)
    before = _snapshot_dir(out_dir) if out_dir is not None else {}
    if backend_l == "tbx":
        raw, env_backend = _run_tbx(cap_id, spec, values, out_dir, engine, dry_run, timeout), "tbx"
    else:
        raw, env_backend = _run_native(cap_id, cap, values, out_dir, engine, dry_run, timeout, before), "native"
    ok = bool(raw.get("ok"))
    res = dict(raw)
    res.update({"ok": ok, "backend": env_backend, "capability": cap_id, "route_reason": route_reason, "url": url_val,
                "out_dir": str(out_dir) if out_dir else None, "proxy_mode": proxy_mode, "login_mode": cookie_mode,
                "elapsed_ms": int((time.time() - t0) * 1000)})
    if profile: res["profile"] = profile
    if url_val and cap_id != "media.info" and "media_origin" not in res:
        cap_kind = {"media.download": "video", "media.gallery": "image", "media.xhs": "file", "stream.download": "stream",
                    "stream.record": "stream", "stream.watch": "stream", "file.download": "file"}
        fmt = "magnet" if str(url_val).lower().startswith("magnet:") else _format_from_url(url_val)
        res["media_origin"] = {"id": None, "label": _make_label(cap_kind.get(cap_id, "file"), url_val, "", "", fmt),
                               "format": fmt, "kind": cap_kind.get(cap_id, "file"),
                               "origin": {"page_url": None, "page_title": None}, "source": "命令行直接传入 URL", "url": url_val}
    if cookie_info:
        res["cookies_from"] = cookie_info
    elif (profile and not no_cookies and not use_cookies and not cookies_file and not cookie_str
          and any(k in spec for k in ("cookies", "cookie", "header"))):
        res["cookies_hint"] = ("登录态复用默认关闭：-p 只借该 profile 的代理/日志标记；"
                               "需要复用该浏览器登录态请加 --use-cookies（需先 bk open -p <profile>）或 --cookies/--cookie")
    if no_cookies and use_cookies: warnings.append("--no-cookies 优先：已忽略 --use-cookies，不导出登录态")
    if warnings: res["warnings"] = list(res.get("warnings") or []) + warnings
    if ok and url_val and not dry_run and isinstance(res.get("data"), dict) and "url" not in res["data"]:
        res["data"]["url"] = url_val  # 便于后续对照
    if res.get("dry_run"):
        res.setdefault("hint", "dry-run：未实际下载；去掉 --dry-run 执行。tbx 后端 engines 为 tbx 实际将执行的命令。")
        return res
    if ok:
        _finalize_artifacts(res, out_dir, before)
        res.pop("code", None)
        hint = "录制已结束（或进程退出）；产物见 artifacts；直播录制为阻塞命令" if cap_id in ("stream.record", "stream.watch") else "产物已落盘到 out_dir；复盘：bk logs tail --action download"
        res.setdefault("hint", hint)
    else:
        _finalize_failure(res, cap_id, url_val)
    return res
