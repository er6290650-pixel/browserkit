"""CLI workflow commands: batch / script / crawl / pipeline."""
from ..log_utils import ignore as _log_ignore
import json, re as _re, sys
from urllib.parse import urlsplit
from pathlib import Path
from .. import batch, client, config, pipeline
from ..url_guard import validate_navigation_url


def _read_flow_text(path):
    if path == "-":
        return sys.stdin.read(), None
    try:
        return Path(path).read_text(encoding="utf-8-sig"), None
    except Exception as e:  # noqa: BLE001
        return None, f"读取文件失败: {type(e).__name__}: {e}"[:400]


def _cmd_batch(args):
    """v1.18：bk batch run / validate（固定步骤序列，一次 /batch 调用）。"""
    sub = getattr(args, "batch_cmd", None)
    if sub not in ("run", "validate"):
        return {"ok": False, "code": "USAGE",
                "error": "用法：bk batch run <file|-> [选项] 或 bk batch validate <file|->",
                "hint": "步骤 JSON 见 docs/BATCH.md；batch validate 只校验不执行。"}
    text, err = _read_flow_text(args.file)
    if err:
        return {"ok": False, "code": "FILE_READ_FAILED", "error": err}
    try:
        raw = json.loads(text)
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "code": "INVALID_JSON", "error": f"步骤文件不是合法 JSON: {str(e)[:200]}",
                "hint": "batch 文件应为 JSON 对象（含 steps）或步骤数组；script 流程脚本也使用 JSON。"}
    v = batch.validate_spec(raw, profile=getattr(args, "profile", None), mode=batch.MODE_BATCH,
                            compact=getattr(args, "compact", None), on_error=getattr(args, "on_error", None),
                            max_seconds=getattr(args, "max_seconds", None), max_steps=getattr(args, "max_steps", None))
    if not v["ok"]:
        return {"ok": False, "code": "BATCH_INVALID", "errors": v["errors"],
                "hint": "修正步骤 JSON 后重试；batch 模式只支持固定步骤序列，控制流请用 bk script run <flow.json>。"}
    if sub == "validate" or getattr(args, "dry_run", False):
        return dict(v["plan"])
    return client.api_batch(v["spec"], timeout=batch.http_timeout(v["spec"]))


def _cmd_script(args):
    """v1.18：bk script run <flow.json|flow.py>；本地 Python 必须显式 --allow-code。"""
    sub = getattr(args, "script_cmd", None)
    if sub not in ("run", "validate"):
        return {"ok": False, "code": "USAGE",
                "error": "用法：bk script run <flow.json|flow.py|-> [选项] 或 bk script validate <flow.json|->",
                "hint": "声明式流程脚本用 JSON（vars/${var}/set/if/repeat/foreach）；本地 Python 需显式 --allow-code（非沙箱）。"}
    from .. import script as script_mod
    allow_code = bool(getattr(args, "allow_code", False))
    file_arg = args.file
    is_stdin = file_arg == "-"
    suffix = "" if is_stdin else Path(file_arg).suffix.lower()
    arg_dict, arg_err = script_mod.parse_arg_pairs(getattr(args, "arg", []))
    if arg_err:
        return {"ok": False, "code": "BAD_ARG", "error": arg_err, "hint": "例：--arg q=browserkit"}
    text, err = _read_flow_text(file_arg)
    if err:
        return {"ok": False, "code": "FILE_READ_FAILED", "error": err}
    dry_run = bool(getattr(args, "dry_run", False)) or sub == "validate"
    if allow_code:
        if suffix == ".json":
            return {"ok": False, "code": "SCRIPT_FLAG_CONFLICT",
                    "error": "--allow-code 仅用于本地 Python 脚本（.py / stdin）；JSON 流程脚本请去掉 --allow-code",
                    "hint": "声明式流程脚本不执行本地代码：bk script run flow.json"}
        file_name = "<stdin>" if is_stdin else str(file_arg)
        if dry_run:
            return script_mod.compile_check(text, file_name=file_name)
        return script_mod.run_python_script(text, file_name=file_name,
                                            profile=getattr(args, "profile", None) or "default",
                                            args=arg_dict,
                                            timeout=getattr(args, "timeout", script_mod.DEFAULT_TIMEOUT))
    if suffix == ".py":
        return {"ok": False, "code": "CODE_EXECUTION_NOT_ALLOWED", "executed": False,
                "error": "本地 Python 脚本模式需要显式 opt-in：请在命令中加 --allow-code",
                "hint": "仅对你自行编写或完全信任的脚本加 --allow-code；该模式非沙箱，以当前 OS 用户权限运行。"
                        "若只需声明式流程，请改用 JSON 流程脚本（bk script run flow.json）。"}
    try:
        raw = json.loads(text)
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "code": "INVALID_JSON", "error": f"流程脚本不是合法 JSON: {str(e)[:200]}",
                "hint": "声明式流程脚本应为 JSON 对象/步骤数组；本地 Python 请用 .py 并显式加 --allow-code。"}
    if arg_dict:
        if isinstance(raw, list):
            raw = {"steps": raw}
        if isinstance(raw, dict):
            raw = dict(raw)
            cur_vars = raw.get("vars")
            if cur_vars is None or isinstance(cur_vars, dict):
                merged = dict(cur_vars or {})
                for _k, _v in arg_dict.items():
                    try:
                        merged[_k] = json.loads(_v)
                    except Exception:
                        merged[_k] = _v
                raw["vars"] = merged
    v = batch.validate_spec(raw, profile=getattr(args, "profile", None), mode=batch.MODE_SCRIPT,
                            compact=getattr(args, "compact", None), on_error=getattr(args, "on_error", None),
                            max_seconds=getattr(args, "max_seconds", None), max_steps=getattr(args, "max_steps", None))
    if not v["ok"]:
        return {"ok": False, "code": "BATCH_INVALID", "errors": v["errors"], "mode": "script",
                "hint": "修正 JSON 流程脚本后重试（vars/${var}/set/if/repeat/foreach 仅 script 模式可用）。"}
    if dry_run:
        return dict(v["plan"])
    return client.api_batch(v["spec"], timeout=batch.http_timeout(v["spec"]))


def _crawl_resolve_urls(args):
    """解析并校验 crawl URL 列表。"""
    raw_urls = list(getattr(args, "urls", None) or [])
    uf = getattr(args, "urls_file", None)
    if uf:
        try:
            blob = sys.stdin.read() if uf == "-" else Path(uf).read_text(encoding="utf-8-sig", errors="replace")
        except Exception as e:  # noqa: BLE001
            return None, {"ok": False, "code": "FILE_READ_FAILED", "error": f"{type(e).__name__}: {e}"[:200],
                          "hint": "检查 --urls-file 路径；文件每行一个 URL，# 开头为注释。"}
        for line in blob.splitlines():
            s = line.strip()
            if s and not s.startswith("#"):
                raw_urls.append(s)
    if not raw_urls:
        return None, {"ok": False, "code": "CRAWL_NO_URLS", "error": "没有提供 URL",
                      "hint": "用法：bk crawl https://a.example https://b.example，或 bk crawl --urls-file urls.txt -p <profile>"}
    if len(raw_urls) > 50:
        return None, {"ok": False, "code": "CRAWL_TOO_MANY_URLS",
                      "error": f"一次最多抓取 50 个 URL（收到 {len(raw_urls)} 个）",
                      "hint": "拆成多批（每批 ≤50）分别执行 bk crawl。"}
    norm_urls = []
    bad = []
    for i, u in enumerate(raw_urls):
        try:
            norm_urls.append(validate_navigation_url(str(u).strip(), allow_local_file=False))
        except Exception as e:  # noqa: BLE001
            bad.append({"index": i, "url": str(u)[:200], "error": str(e)[:200]})
    if bad:
        return None, {"ok": False, "code": "CRAWL_INVALID_URL", "errors": bad,
                      "hint": "crawl 只接受 http/https URL；请修正后重试。"}
    return norm_urls, None


def _crawl_via_pipeline(args, norm_urls, crawl_steps, workers, compact_opt, max_seconds):
    """多 worker 走 Geodesic Pipeline，返回 (提前返回结果或 None, 原始结果)。"""
    n = len(norm_urls)

    p_spec = {
        "version": 1,
        "name": "crawl",
        "workers": workers,
        "jobs": [{"id": f"site-{i + 1}", "url": u} for i, u in enumerate(norm_urls)],
        "steps": crawl_steps,
        "on_error": "continue",
        "compact": True if compact_opt is None else bool(compact_opt),
        "max_seconds": float(max_seconds),
        "job_timeout_seconds": min(pipeline.DEFAULT_JOB_TIMEOUT, float(max_seconds)),
        "max_steps": min(batch.MAX_STEPS, max(2, len(crawl_steps))),
        "headless": True,
    }
    pname = getattr(args, "profile", None) or "default"
    try:
        pc = config.get_profile(pname)
        if pc.get("engine"):
            p_spec["engine"] = pc.get("engine")
    except Exception:  # noqa: BLE001
        _log_ignore(__name__, "line 195")
    v = pipeline.validate_spec(p_spec, workers=workers)
    if not v["ok"]:
        return {"ok": False, "code": "PIPELINE_INVALID", "errors": v["errors"], "mode": "crawl",
                "hint": "检查 crawl 选项或降低 --workers；bk crawl --dry-run 可只校验计划。"}, None
    if getattr(args, "dry_run", False):
        plan = dict(v["plan"])
        plan["mode"] = "crawl"
        plan["urls_count"] = n
        return plan, None
    res = client.api_pipeline(v["spec"], timeout=pipeline.http_timeout(v["spec"]))
    if not isinstance(res, dict):
        return {"ok": False, "code": "CRAWL_BAD_RESPONSE", "error": "daemon 返回了非对象响应"}, None
    # 把每个 job 的步骤按输入顺序摊平，复用下方同一套站点摘要/落盘逻辑；
    # 未运行或未产生 goto 的 job 补一条合成失败 goto，保证站点序号不串位。
    flat_steps = []
    results = res.get("results") if isinstance(res.get("results"), list) else []
    for idx, job_res in enumerate(results):
        steps_r = job_res.get("steps") if isinstance(job_res, dict) and isinstance(job_res.get("steps"), list) else []
        if not any(isinstance(st, dict) and st.get("action") == "goto" for st in steps_r):
            g = {"action": "goto", "ok": False,
                 "url": norm_urls[idx] if idx < n else (job_res.get("url") if isinstance(job_res, dict) else "")}
            if isinstance(job_res, dict):
                for k in ("code", "error", "hint", "retryable"):
                    if job_res.get(k) is not None:
                        g[k] = job_res[k]
            flat_steps.append(g)
        for st in steps_r:
            if isinstance(st, dict):
                flat_steps.append(st)
    res = dict(res)
    res["steps"] = flat_steps
    return None, res



def _crawl_via_batch(args, norm_urls, crawl_steps, n, compact_opt, max_seconds):
    """单 worker 串行走 batch，返回 (提前返回结果或 None, 原始结果)。"""

    spec = {
        "mode": batch.MODE_SCRIPT,
        "name": "crawl",
        "profile": getattr(args, "profile", None),
        "on_error": getattr(args, "on_error", None) or "continue",
        "max_seconds": max_seconds,
        "max_steps": min(batch.MAX_STEPS, max(2, n * 2)),
        "compact": True if compact_opt is None else bool(compact_opt),
        "vars": {"urls": norm_urls},
        "steps": [{
            "foreach": "${urls}", "var": "u",
            "steps": crawl_steps,
        }],
    }
    v = batch.validate_spec(spec, profile=getattr(args, "profile", None), mode=batch.MODE_SCRIPT,
                            compact=getattr(args, "compact", None),
                            on_error=getattr(args, "on_error", None),
                            max_seconds=getattr(args, "max_seconds", None),
                            max_steps=getattr(args, "max_steps", None))
    if not v["ok"]:
        return {"ok": False, "code": "BATCH_INVALID", "errors": v["errors"], "mode": "crawl",
                "hint": "检查 URL 列表与选项；bk crawl --dry-run 可只校验计划。"}, None
    if getattr(args, "dry_run", False):
        plan = dict(v["plan"])
        plan["mode"] = "crawl"
        plan["urls_count"] = n
        return plan, None
    res = client.api_batch(v["spec"], timeout=batch.http_timeout(v["spec"]))
    if not isinstance(res, dict):
        return {"ok": False, "code": "CRAWL_BAD_RESPONSE", "error": "daemon 返回了非对象响应"}, None
    return None, res



def _crawl_summarize(res, args, norm_urls, use_pipeline, n):
    """把 batch/pipeline 原始步骤汇总为 crawl 站点报告。"""

    out_dir = getattr(args, "out_dir", None)
    out_path = Path(out_dir) if out_dir else None
    if out_path is not None:
        try:
            out_path.mkdir(parents=True, exist_ok=True)
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "code": "CRAWL_OUT_DIR_FAILED", "error": f"{type(e).__name__}: {e}"[:200],
                    "hint": "检查 --out-dir 路径是否可写。"}
    include_text = not bool(getattr(args, "no_text", False)) and out_path is None
    sites = []
    cur = None
    cur_i = 0
    for st in res.get("steps") or []:
        if not isinstance(st, dict):
            continue
        act = st.get("action")
        if act == "goto":
            cur_i += 1
            fallback_url = norm_urls[cur_i - 1] if cur_i - 1 < len(norm_urls) else ""
            cur = {"index": cur_i, "url": st.get("url") or fallback_url,
                   "ok": bool(st.get("ok")), "code": st.get("code"),
                   "title": st.get("title"), "hydrated": st.get("hydrated"),
                   "hydration_waited_ms": st.get("hydration_waited_ms")}
            for k in ("page_error", "error", "hint", "retryable", "warning"):
                if st.get(k) is not None:
                    cur[k] = st[k]
            sites.append(cur)
        elif act == "text" and cur is not None:
            if st.get("skipped"):
                cur["text_skipped"] = True
                cur["text_ok"] = False
                continue
            cur["text_ok"] = bool(st.get("ok"))
            if st.get("code"):
                cur["text_code"] = st.get("code")
            total = st.get("total_chars", st.get("text_total"))
            if total is not None:
                cur["total_chars"] = total
            if st.get("truncated") is not None:
                cur["truncated"] = st.get("truncated")
            if st.get("result_id"):
                cur["result_id"] = st.get("result_id")
            txt = st.get("text")
            if isinstance(txt, str):
                if out_path is not None:
                    try:
                        host = urlsplit(str(cur.get("url") or "")).hostname or "site"
                        safe_host = _re.sub(r"[^A-Za-z0-9._-]+", "_", host)[:60] or "site"
                        fp = out_path / f"{cur_i:02d}_{safe_host}.txt"
                        fp.write_text(txt, encoding="utf-8", newline="\n")
                        cur["text_file"] = str(fp)
                    except Exception as e:  # noqa: BLE001
                        cur["text_write_error"] = f"{type(e).__name__}: {e}"[:160]
                if include_text:
                    cur["text"] = txt
    processed = len(sites)
    succeeded = sum(1 for s in sites if s.get("ok") and s.get("text_ok"))
    crawl_out = {
        "ok": bool(res.get("ok")),
        "code": res.get("code"),
        "status": res.get("status"),
        "mode": "crawl",
        "profile": res.get("profile") or getattr(args, "profile", None) or "default",
        "count": n,
        "processed": processed,
        "succeeded": succeeded,
        "failed": max(0, processed - succeeded),
        "unprocessed": max(0, n - processed),
        "duration_ms": res.get("duration_ms"),
        "sites": sites,
    }
    if use_pipeline:
        for k in ("workers", "workers_opened", "roundtrips", "metrics", "mode"):
            if res.get(k) is not None:
                crawl_out[k] = res[k]
        crawl_out["mode"] = "crawl"
        crawl_out["parallel"] = True
    for k in ("hint", "error", "next_action", "confirmation", "stopped_at"):
        if res.get(k) is not None:
            crawl_out[k] = res.get(k)
    if processed < n and not crawl_out.get("hint"):
        crawl_out["hint"] = "流程提前停止（见 status/code 与 sites[]）；修复后对未处理 URL 重试。"
    return crawl_out



def _cmd_crawl(args):
    """v1.27.1：bk crawl <urls>：一次 CLI/daemon 请求内 foreach 执行 goto+text，避免逐站起进程。"""
    norm_urls, err = _crawl_resolve_urls(args)
    if err is not None:
        return err
    n = len(norm_urls)
    try:
        mc = max(1, min(50000, int(getattr(args, "max_chars", 4000) or 4000)))
    except Exception:  # noqa: BLE001
        mc = 4000
    try:
        hyd = max(0.0, min(15.0, float(getattr(args, "hydration_wait", 3.5))))
    except Exception:  # noqa: BLE001
        hyd = 3.5
    compact_opt = getattr(args, "compact", None)
    workers_raw = getattr(args, "workers", 1)
    if workers_raw is None:
        workers_raw = 1
    try:
        workers = int(workers_raw)
    except Exception:  # noqa: BLE001
        workers = 1
    if workers < 1 or workers > pipeline.MAX_WORKERS:
        return {"ok": False, "code": "CRAWL_INVALID_WORKERS",
                "error": f"workers 必须在 1–{pipeline.MAX_WORKERS} 之间",
                "hint": "降低并发 worker 数后重试；单 worker 默认走串行 crawl，多 worker 走 Geodesic Pipeline。"}
    use_pipeline = workers > 1
    max_seconds = getattr(args, "max_seconds", None) or 600.0
    crawl_steps = [
        {"action": "goto", "url": "${u}", "hydration_wait": hyd, "as": "nav"},
        {"action": "text", "max_chars": mc, "save": bool(getattr(args, "save", True)), "when": "${nav.ok}"},
    ]
    if use_pipeline:
        early, res = _crawl_via_pipeline(args, norm_urls, crawl_steps, workers, compact_opt, max_seconds)
    else:
        early, res = _crawl_via_batch(args, norm_urls, crawl_steps, n, compact_opt, max_seconds)
    if early is not None:
        return early
    return _crawl_summarize(res, args, norm_urls, use_pipeline, n)

def _cmd_pipeline(args):
    """Geodesic Pipeline：一次请求内多 worker 并发执行多个 job。"""
    sub = getattr(args, "pipeline_cmd", None)
    if sub not in ("run", "validate"):
        return {"ok": False, "code": "USAGE",
                "error": "用法：bk pipeline run <file|-> [--workers N] [--dry-run] 或 bk pipeline validate <file|->",
                "hint": "流水线规格见 docs/ARCHITECTURE.md；bk pipeline validate 只校验不执行。"}
    text, err = _read_flow_text(args.file)
    if err:
        return {"ok": False, "code": "FILE_READ_FAILED", "error": err}
    try:
        raw = json.loads(text)
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "code": "INVALID_JSON", "error": f"流水线规格不是合法 JSON: {str(e)[:200]}",
                "hint": "pipeline 文件应为 JSON 对象（含 jobs 与 steps）；bk pipeline validate <file> 可预先校验。"}
    if isinstance(raw, dict) and getattr(args, "workers", None) is not None:
        raw = dict(raw)
        raw["workers"] = args.workers
    v = pipeline.validate_spec(raw)
    if not v.get("ok"):
        return {"ok": False, "code": "PIPELINE_INVALID", "errors": v.get("errors") or [],
                "mode": pipeline.MODE_PIPELINE,
                "hint": "修正 pipeline 规格后重试；bk pipeline validate <file> 只校验不执行。"}
    if sub == "validate" or getattr(args, "dry_run", False):
        plan = dict(v["plan"])
        if sub == "validate":
            plan["valid"] = True
        return plan
    return client.api_pipeline(v["spec"], timeout=pipeline.http_timeout(v["spec"]))
