"""browserkit 命令行（bk）。所有动作命令输出 JSON，方便 Agent 直接解析。"""
import argparse
import importlib.util
import json
import os
import sys
import time
import warnings
from pathlib import Path

warnings.filterwarnings("ignore")

from . import (__version__, batch, client, config, data_clean, dataset, downloader, engine_health, ephemeral, humanity,
               journal, modes, output, paths, pipeline, plugins, preferences, privacy, privacy_vault, prompt_guard,
               proxy_pool, proxy_sources, result_store, route, safety, session, spec, telemetry, textml)
from .engines import CHROME_CANDIDATES, EDGE_CANDIDATES  # noqa: E402
from .agent.contract import attach_next_command, enrich_failure  # noqa: E402

_CLI_LOG_CTX = None
_CLI_LOGGED = False
_OUT_OPTS = {"brief": False, "fields": None, "est_tokens": False}


def _extract_output_opts(argv):
    """v1.26：预扫描全局输出整形选项（--brief / --fields / --est-tokens），从 argv 移除后再交给 argparse。"""
    brief = False
    est = False
    fields = None
    rest = []
    i = 0
    n = len(argv)
    while i < n:
        a = str(argv[i])
        if a == "--brief":
            brief = True
        elif a == "--est-tokens":
            est = True
        elif a == "--fields":
            if i + 1 < n:
                fields = argv[i + 1]
                i += 1
            else:
                fields = ""
        elif a.startswith("--fields="):
            fields = a.split("=", 1)[1]
        else:
            rest.append(argv[i])
        i += 1
    _OUT_OPTS["brief"] = brief
    _OUT_OPTS["fields"] = fields
    _OUT_OPTS["est_tokens"] = est
    return rest


def _log_cli_result(obj):
    """v1.7.2：CLI 本地命令写一行到 data/logs/cli/（日志失败绝不影响命令输出）。"""
    global _CLI_LOGGED
    ctx = _CLI_LOG_CTX
    if not ctx or ctx.get("skip") or _CLI_LOGGED:
        return
    _CLI_LOGGED = True
    try:
        journal.record_cli(ctx.get("argv") or [], ctx.get("profile"), obj, (time.time() - ctx.get("t0", time.time())) * 1000,
                           cmd=ctx.get("cmd"))
    except Exception:
        pass


def _redact_argv(argv):
    """日志脱敏：不把一次性 confirm_token 写进 CLI 日志。"""
    out_argv = []
    hide_next = False
    for a in argv:
        if hide_next:
            out_argv.append("***")
            hide_next = False
            continue
        if a == "--confirm-token":
            out_argv.append(a)
            hide_next = True
        elif isinstance(a, str) and a.startswith("--confirm-token="):
            out_argv.append("--confirm-token=***")
        else:
            out_argv.append(a)
    return out_argv


def out(obj, code=0):
    try:
        if isinstance(obj, dict):
            obj = attach_next_command(obj)
            if _OUT_OPTS.get("brief") or _OUT_OPTS.get("fields") or _OUT_OPTS.get("est_tokens"):
                obj = output.shape_output(obj, brief=bool(_OUT_OPTS.get("brief")),
                                          fields=_OUT_OPTS.get("fields"),
                                          est_tokens=bool(_OUT_OPTS.get("est_tokens")))
    except Exception:
        pass
    _log_cli_result(obj)
    print(json.dumps(obj, ensure_ascii=False, indent=1, default=str))
    if code:
        sys.exit(code)


def _pkg_ver(name):
    try:
        from importlib.metadata import version
        return version(name)
    except Exception:
        return None


def _csv(value):
    """逗号分隔字符串 -> 去重列表（None 返回 None，空串返回 []）。"""
    if value is None:
        return None
    if isinstance(value, (list, tuple)):
        items = [str(x).strip() for x in value]
    else:
        items = [x.strip() for x in str(value).split(",")]
    out = []
    for x in items:
        if x and x not in out:
            out.append(x)
    return out


def _profile(args):
    return getattr(args, "profile", None) or "default"


from .cli_commands import register_all as _register_cli_commands  # noqa: E402
from .cli_commands.common import add_confirm_opts as _add_confirm_opts, add_profile_opt as _add_profile_opt  # noqa: E402


def _cmd_engine(args):
    sub = getattr(args, "engine_cmd", None) or "health"
    prof = _profile(args)
    if sub == "matrix":
        return engine_health.matrix()
    if sub == "history":
        lim = int(getattr(args, "limit", 20) or 20)
        hist = engine_health.load_history(prof, limit=lim)
        return {"ok": True, "profile": prof, "count": len(hist), "history": hist,
                "summary": engine_health.summarize(prof),
                "privacy": "仅本地摘要；不含 URL/标题/页面正文/signals"}
    if getattr(args, "check", False):
        rep = client.api_action(prof, "fingerprint", no_record=bool(getattr(args, "no_record", False)))
        if not rep.get("ok"):
            return rep
        h = engine_health.health(prof)
        h["check"] = engine_health.brief(prof, report=rep)
        return h
    return engine_health.health(prof)


def _cmd_confirm(args):
    if getattr(args, "list", False):
        return safety.list_pending()
    if getattr(args, "clear", False):
        return safety.clear()
    cid = getattr(args, "confirm_id", None)
    if not cid:
        return {"ok": False, "code": "MISSING_CONFIRM_ID",
                "error": "用法：bk confirm <confirm_id> --yes（或 bk confirm --list）",
                "hint": "从 CONFIRMATION_REQUIRED 回执读取 confirm_id"}
    return safety.approve_confirmation(cid, yes=bool(getattr(args, "yes", False)))


def _cmd_telemetry(args):
    sub = getattr(args, "telemetry_cmd", None) or "status"
    if sub in ("on", "enable"):
        return telemetry.set_enabled(True)
    if sub in ("off", "disable"):
        return telemetry.set_enabled(False)
    if sub == "report":
        return telemetry.report(days=int(getattr(args, "days", telemetry.DEFAULT_DAYS) or telemetry.DEFAULT_DAYS))
    if sub == "clear":
        return telemetry.clear_events(yes=bool(getattr(args, "yes", False)))
    return telemetry.status()


def _cmd_dataset(args):
    sub = getattr(args, "dataset_cmd", None) or "status"
    if sub in ("on", "enable"):
        return dataset.set_enabled(True)
    if sub in ("off", "disable"):
        return dataset.set_enabled(False)
    if sub == "probe":
        return dataset.probe_url(args.url, samples=args.samples, max_bytes=args.max_bytes,
                                 bandwidth_bytes=args.bandwidth_bytes, timeout=args.timeout,
                                 record=not bool(getattr(args, "no_record", False)))
    if sub == "clean":
        return dataset.clean_records(share=bool(getattr(args, "share", False)), limit=getattr(args, "limit", None))
    if sub == "export":
        return dataset.export_bundle(out_dir=getattr(args, "out", None),
                                     share=not bool(getattr(args, "local", False)),
                                     limit=getattr(args, "limit", None),
                                     use_llm=bool(getattr(args, "llm", False)),
                                     repo=getattr(args, "repo", None))
    if sub == "upload":
        return dataset.upload_bundle(getattr(args, "file", None) or "", getattr(args, "repo", None) or "",
                                     tag=getattr(args, "tag", None), yes=bool(getattr(args, "yes", False)))
    if sub == "clear":
        return dataset.clear_records(yes=bool(getattr(args, "yes", False)))
    if sub == "list":
        recs = dataset.load_records(limit=getattr(args, "limit", 20), kind=getattr(args, "kind", None))
        return {"ok": True, "count": len(recs), "records": recs,
                "note": "仅本地隐私消除记录；公开域名保留，IP/内网主机仅短哈希。"}
    return dataset.status()


def _cmd_humanity(args):
    sub = getattr(args, "humanity_cmd", None) or "status"
    if sub == "clear":
        return humanity.clear(yes=bool(getattr(args, "yes", False)))
    if sub in ("on", "enable"):
        return humanity.set_enabled(True)
    if sub in ("off", "disable"):
        return humanity.set_enabled(False)
    if sub in ("score", "show"):
        res = humanity.snapshot(profile=getattr(args, "profile", None),
                                url=getattr(args, "url", None), host=getattr(args, "host", None))
        res["hint"] = "三组分数：strict=常用封控规则最严合集（本地代理）；sources/labels=保留来源类别（如 cf_low）；daily=日常操作分（generic + site）。正常时不会自动注入，变化显著才提示。"
        return res
    return humanity.status()


def _read_pred_inputs(args, allow_features: bool = False):
    """TextML 预测输入：--text 可重复（- 读 stdin），或 --file JSONL/纯文本行。"""
    texts = []
    rows = []
    file_path = getattr(args, "file", None)
    if file_path:
        try:
            raw = sys.stdin.read() if file_path == "-" else Path(file_path).expanduser().read_text(encoding="utf-8-sig")
        except Exception as e:  # noqa: BLE001
            return None, None, f"读取预测文件失败: {type(e).__name__}: {e}"
        for line in raw.splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
                if isinstance(obj, dict):
                    rows.append(obj)
                    texts.append(str(obj.get("text") or ""))
                    continue
            except Exception:
                pass
            texts.append(line)
            rows.append({"text": line})
    for t in (getattr(args, "text", None) or []):
        if t == "-":
            t = sys.stdin.read()
        texts.append(str(t))
        rows.append({"text": str(t)})
    if not texts:
        return None, None, "需要 --text TEXT（可重复，- 读 stdin）或 --file FILE"
    if allow_features and getattr(args, "features", None):
        try:
            feats = json.loads(args.features)
            if not isinstance(feats, dict):
                return None, None, "--features 必须是 JSON 对象"
        except Exception as e:  # noqa: BLE001
            return None, None, f"--features 解析失败: {e}"
        if len(rows) == 1:
            rows[0]["features"] = feats
        else:
            for r in rows:
                r.setdefault("features", feats)
    return texts, rows, None


def _cmd_textml(args):
    sub = getattr(args, "textml_cmd", None) or "status"
    if sub in ("status", None):
        return textml.status()
    if sub == "list":
        return textml.list_models()
    if sub == "clear":
        return textml.clear(yes=bool(getattr(args, "yes", False)))
    if sub == "bm25":
        act = getattr(args, "textml_action", None) or "index"
        if act == "index":
            return textml.index_bm25(args.data, name=args.name, k1=args.k1, b=args.b,
                                      char_ngrams=args.char_ngrams, use_jieba=bool(args.jieba))
        return textml.search_bm25(args.name, args.query, top_k=args.top_k)
    act = getattr(args, "textml_action", None) or "train"
    if act == "train":
        kw = {}
        for k in ("backend", "epochs", "lr", "l2", "min_df", "max_features", "char_ngrams",
                  "include_word", "use_jieba", "test_ratio", "seed", "epoch", "word_ngrams", "dim", "nbits"):
            if hasattr(args, k):
                kw[k] = getattr(args, k)
        if sub == "ner":
            kw = {k: kw[k] for k in ("epochs", "seed", "backend") if k in kw}
        if sub in ("fasttext", "vw"):
            keep = {"backend", "epochs", "lr", "seed", "nbits"}
            if sub == "fasttext":
                keep |= {"epoch", "word_ngrams", "dim"}
            kw = {k: kw[k] for k in keep if k in kw}
        return textml.train_task(sub, args.data, args.name, **kw)
    texts, rows, err = _read_pred_inputs(args, allow_features=(sub == "tabular"))
    if err:
        return {"ok": False, "experimental": True, "code": "MISSING_TEXT", "error": err,
                "hint": "bk textml <task> predict --name NAME --text '文本' 或 --file preds.jsonl"}
    return textml.predict_task(sub, args.name, texts, rows=rows if sub == "tabular" else None)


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
    from . import script as script_mod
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


def _cmd_crawl(args):
    """v1.27.1：bk crawl <urls>：一次 CLI/daemon 请求内 foreach 执行 goto+text，避免逐站起进程。"""
    import re as _re
    from urllib.parse import urlsplit
    from .url_guard import validate_navigation_url

    raw_urls = list(getattr(args, "urls", None) or [])
    uf = getattr(args, "urls_file", None)
    if uf:
        try:
            if uf == "-":
                blob = sys.stdin.read()
            else:
                blob = Path(uf).read_text(encoding="utf-8-sig", errors="replace")
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "code": "FILE_READ_FAILED", "error": f"{type(e).__name__}: {e}"[:200],
                    "hint": "检查 --urls-file 路径；文件每行一个 URL，# 开头为注释。"}
        for line in blob.splitlines():
            s = line.strip()
            if s and not s.startswith("#"):
                raw_urls.append(s)
    if not raw_urls:
        return {"ok": False, "code": "CRAWL_NO_URLS",
                "error": "没有提供 URL",
                "hint": "用法：bk crawl https://a.example https://b.example，或 bk crawl --urls-file urls.txt -p <profile>"}
    if len(raw_urls) > 50:
        return {"ok": False, "code": "CRAWL_TOO_MANY_URLS",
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
        return {"ok": False, "code": "CRAWL_INVALID_URL", "errors": bad,
                "hint": "crawl 只接受 http/https URL；请修正后重试。"}
    try:
        mc = max(1, min(50000, int(getattr(args, "max_chars", 4000) or 4000)))
    except Exception:
        mc = 4000
    try:
        hyd = max(0.0, min(15.0, float(getattr(args, "hydration_wait", 3.5))))
    except Exception:
        hyd = 3.5
    n = len(norm_urls)
    compact_opt = getattr(args, "compact", None)
    workers_raw = getattr(args, "workers", 1)
    if workers_raw is None:
        workers_raw = 1
    try:
        workers = int(workers_raw)
    except Exception:
        workers = 1
    if workers < 1 or workers > pipeline.MAX_WORKERS:
        return {"ok": False, "code": "CRAWL_INVALID_WORKERS",
                "error": f"workers 必须在 1–{pipeline.MAX_WORKERS} 之间",
                "hint": "降低并发 worker 数后重试；单 worker 默认走串行 crawl，多 worker 走 Geodesic Pipeline。"}
    use_pipeline = workers > 1
    max_seconds = getattr(args, "max_seconds", None) or 600.0
    crawl_steps = [
        {"action": "goto", "url": "${u}", "hydration_wait": hyd, "as": "nav"},
        {"action": "text", "max_chars": mc, "save": bool(getattr(args, "save", True)),
         "when": "${nav.ok}"},
    ]
    if use_pipeline:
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
            pass
        v = pipeline.validate_spec(p_spec, workers=workers)
        if not v["ok"]:
            return {"ok": False, "code": "PIPELINE_INVALID", "errors": v["errors"], "mode": "crawl",
                    "hint": "检查 crawl 选项或降低 --workers；bk crawl --dry-run 可只校验计划。"}
        if getattr(args, "dry_run", False):
            plan = dict(v["plan"])
            plan["mode"] = "crawl"
            plan["urls_count"] = n
            return plan
        res = client.api_pipeline(v["spec"], timeout=pipeline.http_timeout(v["spec"]))
        if not isinstance(res, dict):
            return {"ok": False, "code": "CRAWL_BAD_RESPONSE", "error": "daemon 返回了非对象响应"}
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
    else:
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
                    "hint": "检查 URL 列表与选项；bk crawl --dry-run 可只校验计划。"}
        if getattr(args, "dry_run", False):
            plan = dict(v["plan"])
            plan["mode"] = "crawl"
            plan["urls_count"] = n
            return plan
        res = client.api_batch(v["spec"], timeout=batch.http_timeout(v["spec"]))
        if not isinstance(res, dict):
            return {"ok": False, "code": "CRAWL_BAD_RESPONSE", "error": "daemon 返回了非对象响应"}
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


def _route_error_dict(e):
    out = {"ok": False, "code": e.code, "error": e.message}
    if e.hint:
        out["hint"] = e.hint
    return out


def _route_parse_vars(arg_list):
    from . import script as script_mod
    pairs, err = script_mod.parse_arg_pairs(list(arg_list or []))
    if err:
        return None, err
    out = {}
    for k, v in (pairs or {}).items():
        if k in ("u", "url", "id", "index"):
            return None, f"--var 不能覆盖保留变量 {k}（u/url/id/index）"
        try:
            out[k] = json.loads(v)
        except Exception:
            out[k] = v
    return out, None


def _route_run_once(route_obj, *, url, profile, extra_vars, compact=True):
    """执行一条路线并返回 batch 结果（异常也归一化为失败结果，便于记一次失败样本）。"""
    spec = route.batch_spec_for_route(route_obj, profile=profile, url=url,
                                      extra_vars=extra_vars, compact=compact)
    v = route.validate_batch_spec(spec)
    if not v.get("ok"):
        return {"ok": False, "code": "ROUTE_STEPS_INVALID", "errors": v.get("errors") or [],
                "duration_ms": 0.0, "steps": [], "executed": 0}, spec
    try:
        res = client.api_batch(v["spec"], timeout=batch.http_timeout(v["spec"]))
    except Exception as e:  # noqa: BLE001
        res = {"ok": False, "code": "ROUTE_DAEMON_ERROR",
               "error": f"调用浏览器守护进程失败: {type(e).__name__}: {str(e)[:200]}",
               "duration_ms": 0.0, "steps": [], "executed": 0}
    if not isinstance(res, dict):
        res = {"ok": False, "code": "ROUTE_BAD_RESPONSE", "error": "daemon 返回了非对象响应",
               "duration_ms": 0.0, "steps": [], "executed": 0}
    return res, v["spec"]


def _cmd_route(args):
    """Geodesic Route Memory：探索 -> 独立校验 -> 奖励 -> 持久化 -> UCB 复用。"""
    from urllib.parse import urlsplit
    from .url_guard import validate_navigation_url
    sub = getattr(args, "route_cmd", None) or "list"
    try:
        if sub == "evaluate":
            req = {"action": "evaluate", "dataset": getattr(args, "dataset", None),
                   "baseline": getattr(args, "baseline", None),
                   "bootstrap": getattr(args, "bootstrap", None),
                   "seed": getattr(args, "seed", None)}
            raw_strats = getattr(args, "strategies", None)
            if raw_strats:
                req["strategies"] = [x.strip() for x in str(raw_strats).split(",") if x.strip()]
            return route.evaluate_routes(req)
        if sub == "assign":
            return route.assign_variant({"unit": getattr(args, "unit", None),
                                         "variants": getattr(args, "variants", None),
                                         "salt": getattr(args, "salt", None)})
        strategy = route.normalize_strategy(getattr(args, "strategy", None)); seed = getattr(args, "seed", None)
        if sub in ("community", "share"): return route.route_community_cli(args, sub)
        if sub == "traces":
            payload = {"action": "traces"}
            if getattr(args, "profile", None):
                payload["profile"] = args.profile
            if getattr(args, "limit", None) is not None:
                payload["limit"] = args.limit
            return route.mark_experimental(client.api_route(payload), strategy)
        if sub == "strategies":
            return route.strategies_info()
        if sub == "distill":
            payload = {"action": "distill", "intent": route.normalize_intent(args.intent),
                       "strategy": strategy}
            if seed is not None:
                payload["seed"] = seed
            for k in ("trace_id", "url", "route_id", "host", "path_prefix", "name", "profile"):
                v = getattr(args, k, None)
                if v is not None:
                    payload[k] = v
            verify_raw = None
            if getattr(args, "verify_file", None):
                vt, verr2 = _read_flow_text(args.verify_file)
                if verr2:
                    return {"ok": False, "code": "FILE_READ_FAILED", "error": verr2}
                try:
                    verify_raw = json.loads(vt)
                except Exception as e:  # noqa: BLE001
                    return {"ok": False, "code": "ROUTE_BAD_VERIFY", "error": f"verify 文件不是合法 JSON: {str(e)[:200]}",
                            "hint": '例：{"require_ok":true,"text_contains":["价格"]}'}
            elif getattr(args, "verify", None):
                try:
                    verify_raw = json.loads(args.verify)
                except Exception as e:  # noqa: BLE001
                    return {"ok": False, "code": "ROUTE_BAD_VERIFY", "error": f"verify 不是合法 JSON: {str(e)[:200]}",
                            "hint": '例：{"require_ok":true,"text_contains":["价格"]}'}
            if verify_raw is not None:
                payload["verify"] = verify_raw
            extra_vars, verr = _route_parse_vars(getattr(args, "var", []))
            if verr:
                return {"ok": False, "code": "ROUTE_BAD_VAR", "error": verr}
            if extra_vars:
                payload["vars"] = extra_vars
            for k in ("max_seconds", "max_steps"):
                v = getattr(args, k, None)
                if v is not None:
                    payload[k] = v
            for k in ("no_learn", "dry_run", "compact"):
                if getattr(args, k, False):
                    payload[k] = True
            return route.mark_experimental(client.api_route(payload, timeout=None), strategy)
        if sub == "list":
            doc = route.load_store()
            total_by_intent: dict[str, int] = {}
            for r in doc["routes"].values():
                key = str(r.get("intent") or "").casefold()
                total_by_intent[key] = total_by_intent.get(key, 0) + route._normalize_stats(r.get("stats"))["trials"]
            want = getattr(args, "intent", None)
            routes_out = []
            for r in sorted(doc["routes"].values(), key=lambda x: (str(x.get("intent") or ""), str(x.get("id") or ""))):
                if want and str(r.get("intent") or "").casefold() != str(want).strip().casefold():
                    continue
                total = total_by_intent.get(str(r.get("intent") or "").casefold(), 0)
                routes_out.append(route.route_summary(r, total, strategy=strategy,
                                                      context={"intent": r.get("intent") or "", "url": ""}))
            return route.mark_experimental({
                "ok": True, "mode": "route", "path": route.store_path(), "count": len(routes_out),
                "routes": routes_out, "strategy": strategy,
                "hint": ("首次用 bk route run --intent <意图> --url <url> --steps-file <steps.json> 探索；"
                         "成功后自动固化，后续直接 bk route run。全部路线学习能力为实验性功能，"
                         "可用 --strategy 切换（bk route strategies 查看）。"),
            }, strategy)
        if sub == "show":
            doc = route.load_store()
            rid = route.normalize_id(args.route_id)
            r = doc["routes"].get(rid)
            if not r:
                raise route.RouteError("ROUTE_NOT_FOUND", f"找不到路线: {rid}", "bk route list 查看已有路线。")
            total = route._domain_trials(doc, r.get("intent") or "")
            out = route.route_summary(r, total, include_steps=True, strategy=strategy,
                                      context={"intent": r.get("intent") or "", "url": ""})
            out.update({"ok": True, "mode": "route", "path": route.store_path(), "strategy": strategy})
            return route.mark_experimental(out, strategy)
        if sub == "explain":
            doc = route.load_store()
            intent = route.normalize_intent(args.intent)
            sel = route.select_route(doc, intent, args.url or "", route_id=getattr(args, "route_id", None),
                                     strategy=strategy, seed=seed)
            out = {"ok": True, "mode": "route", "intent": intent, "url": args.url,
                   "selected": sel["selected"], "candidates": sel["candidates"],
                   "strategy": strategy, "explore_choice": sel.get("explore_choice")}
            if sel.get("policy"):
                out["policy"] = sel["policy"]
            if not sel["selected"]:
                out["hint"] = "当前上下文没有匹配路线；用 bk route run --steps-file 探索一次即可固化。"
            return route.mark_experimental(out, strategy)
        if sub == "remove":
            if not getattr(args, "yes", False):
                return route.mark_experimental({"ok": False, "code": "CONFIRM_REQUIRED",
                                                "error": "route remove 会删除路线及其统计；确认请加 --yes"}, strategy)
            with route.store_lock():
                doc = route.load_store()
                removed = route.remove_route(doc, args.route_id)
                route.save_store(doc)
            return route.mark_experimental({"ok": True, "mode": "route",
                                            "removed": route.route_summary(removed, 0, strategy=strategy),
                                            "path": route.store_path()}, strategy)
        if sub == "reset":
            if not getattr(args, "yes", False):
                return route.mark_experimental({"ok": False, "code": "CONFIRM_REQUIRED",
                                                "error": "route reset 会清零该路线的学习统计；确认请加 --yes"}, strategy)
            with route.store_lock():
                doc = route.load_store()
                rid = route.normalize_id(args.route_id)
                r = doc["routes"].get(rid)
                if not r:
                    raise route.RouteError("ROUTE_NOT_FOUND", f"找不到路线: {rid}", "bk route list 查看已有路线。")
                route.reset_stats(r)
                route.save_store(doc)
            return route.mark_experimental({"ok": True, "mode": "route",
                                            "route": route.route_summary(r, route._domain_trials(doc, r.get("intent") or ""),
                                                                         strategy=strategy),
                                            "path": route.store_path()}, strategy)
        if sub != "run":
            return route.mark_experimental({"ok": False, "code": "USAGE",
                                            "error": f"未知 route 子命令: {sub}",
                                            "hint": "bk route strategies/list/show/explain/run/distill/traces/evaluate/assign/remove/reset"}, strategy)
        intent = route.normalize_intent(args.intent)
        try:
            url = validate_navigation_url(str(args.url).strip(), allow_local_file=False)
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "code": "ROUTE_INVALID_URL", "error": str(e)[:200],
                    "hint": "route run 只接受 http/https URL。"}
        extra_vars, verr = _route_parse_vars(getattr(args, "var", []))
        if verr:
            return {"ok": False, "code": "ROUTE_BAD_VAR", "error": verr,
                    "hint": "例：--var query=耳机 --var limit=20"}
        profile = getattr(args, "profile", None) or "default"
        dry_run = bool(getattr(args, "dry_run", False))
        steps_file = getattr(args, "steps_file", None)
        doc = route.load_store()
        context = {"intent": intent, "url": url}

        if steps_file:
            # 探索模式：用本次显式步骤执行；独立校验通过且非 --no-learn 时固化/更新路线。
            text, err = _read_flow_text(steps_file)
            if err:
                return {"ok": False, "code": "FILE_READ_FAILED", "error": err}
            try:
                raw = json.loads(text)
            except Exception as e:  # noqa: BLE001
                return {"ok": False, "code": "INVALID_JSON", "error": f"步骤文件不是合法 JSON: {str(e)[:200]}",
                        "hint": "步骤文件可以是步骤数组，或含 steps 的对象。"}
            steps = raw.get("steps") if isinstance(raw, dict) else raw
            try:
                verify_raw = None
                if getattr(args, "verify_file", None):
                    vt, verr2 = _read_flow_text(args.verify_file)
                    if verr2:
                        return {"ok": False, "code": "FILE_READ_FAILED", "error": verr2}
                    verify_raw = json.loads(vt)
                elif getattr(args, "verify", None):
                    verify_raw = json.loads(args.verify)
                elif isinstance(raw, dict) and raw.get("verify") is not None:
                    verify_raw = raw.get("verify")
                verify = route.normalize_verify(verify_raw or {})
            except Exception as e:  # noqa: BLE001
                if isinstance(e, route.RouteError):
                    return _route_error_dict(e)
                return {"ok": False, "code": "ROUTE_BAD_VERIFY", "error": f"verify 不是合法 JSON/对象: {str(e)[:200]}",
                        "hint": '例：--verify \'{"require_ok":true,"min_text_chars":50}\''}
            host = getattr(args, "host", None)
            if host is None:
                host = (urlsplit(url).hostname or "").lower()
            else:
                host = str(host).strip().lower()
            path_prefix = getattr(args, "path_prefix", None)
            match = route.normalize_match({"host": host} if host else {})
            if path_prefix:
                match = route.normalize_match({**match, "path_prefix": path_prefix})
            rid = (route.normalize_id(args.route_id) if getattr(args, "route_id", None)
                   else route.make_route_id(intent, host, path_prefix or ""))
            existing = doc["routes"].get(rid)
            cand = {
                "id": rid, "intent": intent, "name": getattr(args, "name", None) or (existing or {}).get("name") or f"{intent} @ {host or 'any'}",
                "match": match, "steps": steps, "verify": verify,
                "max_seconds": getattr(args, "max_seconds", None) or (existing or {}).get("max_seconds") or route.DEFAULT_MAX_SECONDS,
                "max_steps": getattr(args, "max_steps", None) or (existing or {}).get("max_steps") or route.DEFAULT_MAX_STEPS,
                "source": "learned",
            }
            route_obj = route.normalize_route(cand, existing=existing)
            spec = route.batch_spec_for_route(route_obj, profile=profile, url=url, extra_vars=extra_vars)
            if dry_run:
                v = route.validate_batch_spec(spec)
                if not v.get("ok"):
                    return route.mark_experimental({"ok": False, "code": "ROUTE_STEPS_INVALID",
                                                    "errors": v.get("errors") or []}, strategy)
                plan = dict(v["plan"])
                plan.update({"ok": True, "mode": "route", "dry_run": True, "learn": True,
                             "route": {"id": rid, "intent": intent, "match": route_obj["match"], "verify": route_obj["verify"]},
                             "would_create": existing is None, "strategy": strategy})
                return route.mark_experimental(plan, strategy)
            res, _ = _route_run_once(route_obj, url=url, profile=profile, extra_vars=extra_vars)
            verification = route.verify_result(route_obj["verify"], res)
            cost = route.compute_cost(res)
            learned = bool(verification["ok"] and not bool(getattr(args, "no_learn", False)))
            if learned:
                with route.store_lock():
                    doc = route.load_store()
                    route_obj = route.normalize_route(cand, existing=doc["routes"].get(rid))
                    route.update_stats(route_obj, verified=True, cost=cost, context=context)
                    doc["routes"][rid] = route_obj
                    route.save_store(doc)
            out = dict(res)
            total = route._domain_trials(doc, intent)
            out["mode"] = "route"
            out["strategy"] = strategy
            out["route"] = {"id": rid, "intent": intent, "name": route_obj["name"], "source": route_obj["source"],
                            "match": route_obj["match"], "verify": route_obj["verify"], "revision": route_obj["revision"],
                            "policy": route.policy_explain(route_obj, total, strategy=strategy, context=context),
                            "stats": route._normalize_stats(route_obj["stats"])}
            out["verification"] = verification
            out["cost"] = cost
            out["reward"] = cost["success_reward"] if verification["ok"] else 0.0
            out["learned"] = learned
            out["stats_updated"] = learned
            out["path"] = route.store_path()
            if not verification["ok"]:
                out["ok"] = False
                out["code"] = "ROUTE_LEARN_FAILED"
                out["batch_ok"] = res.get("ok")
                out["batch_code"] = res.get("code")
                out["error"] = f"探索步骤未通过独立校验（{verification['reason']}）；未固化路线"
                out["hint"] = "查看 verification.checks 与 batch 步骤回执，修正步骤/verify 后重新 --steps-file 探索；失败样本未写入路线库。"
            else:
                out["hint"] = (f"已学习并固化路线 {rid}；后续同上下文直接运行 bk route run --intent {intent} --url <url> 即可复用。"
                               + ("（--no-learn：本次未保存）" if getattr(args, "no_learn", False) else ""))
            return route.mark_experimental(out, strategy)

        # 复用模式：从路线库按所选策略选择（默认成本感知 UCB）
        sel, community_meta = route.select_with_community(doc, intent, url, route_id=getattr(args, "route_id", None),
                                   strategy=strategy, seed=seed, local_path=route.store_path())
        if not sel.get("route"):
            return route.mark_experimental({"ok": False, "code": "ROUTE_NOT_FOUND",
                                            "error": f"没有匹配 intent={intent!r} 且 URL 对应 host 的路线",
                                            "intent": intent, "url": url, "strategy": strategy,
                                            "hint": "首次先探索并固化：bk route run --intent <意图> --url <url> --steps-file <steps.json>；"
                                                    "或确认 --intent / --route-id / 目标 host。"}, strategy)
        route_obj = sel["route"]
        rid = route_obj["id"]
        spec = route.batch_spec_for_route(route_obj, profile=profile, url=url, extra_vars=extra_vars)
        if dry_run:
            v = route.validate_batch_spec(spec)
            if not v.get("ok"):
                return route.mark_experimental({"ok": False, "code": "ROUTE_STEPS_INVALID",
                                                "errors": v.get("errors") or []}, strategy)
            plan = dict(v["plan"])
            plan.update({"ok": True, "mode": "route", "dry_run": True, "learn": False,
                         "strategy": strategy,
                         "route": {"id": rid, "name": route_obj.get("name"), "match": route_obj.get("match"),
                                   "verify": route_obj.get("verify")},
                         "selection": {"selected": sel["selected"], "policy": sel["policy"],
                                       "candidates": sel["candidates"], "strategy": strategy, "community_used": bool(community_meta), "community": community_meta,
                                       "explore_choice": sel.get("explore_choice")}})
            return route.mark_experimental(plan, strategy)
        res, _ = _route_run_once(route_obj, url=url, profile=profile, extra_vars=extra_vars)
        verification = route.verify_result(route_obj["verify"], res)
        cost = route.compute_cost(res)
        # 会话未打开属于调用前置条件缺失，不是路线本身失败：不计学习样本、不降权。
        skip_stats = res.get("code") == "NOT_OPEN"
        if not skip_stats:
            with route.store_lock():
                doc = route.load_store()
                target = doc["routes"].get(rid)
                if target is None:
                    target = route_obj
                    doc["routes"][rid] = target
                route.update_stats(target, verified=bool(verification["ok"]), cost=cost,
                                   error=None if verification["ok"] else verification["reason"], context=context)
                route.save_store(doc)
                route_obj = target
        total = route._domain_trials(doc, intent)
        out = dict(res)
        out["mode"] = "route"
        out["strategy"] = strategy
        out["route"] = {"id": rid, "intent": route_obj["intent"], "name": route_obj["name"],
                        "source": route_obj.get("source"), "match": route_obj.get("match"),
                        "verify": route_obj.get("verify"), "revision": route_obj.get("revision"),
                        "policy_before": sel["policy"],
                        "policy_after": route.policy_explain(route_obj, total, strategy=strategy, context=context),
                        "stats": route._normalize_stats(route_obj["stats"])}
        out["selection"] = {"selected": sel["selected"], "candidates": sel["candidates"],
                            "strategy": strategy, "community_used": bool(community_meta), "community": community_meta, "explore_choice": sel.get("explore_choice")}
        out["verification"] = verification
        out["cost"] = cost
        out["reward"] = cost["success_reward"] if verification["ok"] else 0.0
        out["learned"] = False
        out["stats_updated"] = not skip_stats; out["community_used"] = bool(community_meta)
        out["path"] = route.store_path()
        if not skip_stats:
            info = route.log_run_decision(route.store_path(), intent=intent, url=url, route_id=rid,
                                          strategy=strategy, verified=bool(verification["ok"]),
                                          reward=out["reward"], cost=cost, selection=out["selection"],
                                          route_id_forced=bool(getattr(args, "route_id", None)))
            out["decision_logged"] = bool(info)
            if info:
                out["decision_log"] = {"path": info["path"], "propensity": info["propensity"],
                                       "propensity_method": info["propensity_method"]}
        if not verification["ok"]:
            out["ok"] = False
            out["code"] = "ROUTE_VERIFY_FAILED" if res.get("ok") else (res.get("code") or "ROUTE_EXEC_FAILED")
            out["batch_ok"] = res.get("ok")
            out["batch_code"] = res.get("code")
            if skip_stats:
                out["error"] = "profile 未打开（NOT_OPEN）；未执行路线，也未计入学习统计"
                out["hint"] = f"先打开 profile：bk open {profile} --headless --url about:blank，再重试 bk route run。"
            else:
                out["error"] = f"路线 {rid} 未通过独立校验（{verification['reason']}）；已记失败并降权"
                out["hint"] = ("查看 verification.checks 与 batch 步骤回执；站点变更时用 "
                               "bk route run --intent ... --url ... --steps-file 重新探索更新路线，或 bk route explain 查看候选。")
        else:
            out["hint"] = (f"路线 {rid} 执行成功并通过独立校验；已更新奖励统计"
                           f"（cost_norm={cost['cost_norm']}, reward={out['reward']}，strategy={strategy}）。")
        return route.mark_experimental(out, strategy)
    except route.RouteError as e:
        return route.mark_experimental(_route_error_dict(e))
    except Exception as e:  # noqa: BLE001
        return route.mark_experimental({"ok": False, "code": "ROUTE_CLI_ERROR", "error": f"{type(e).__name__}: {e}",
                                        "hint": "bk route list / bk route explain 排查；详见 docs/ROUTE.md"})


def _doctor():
    mode = modes.get_mode()
    res = {"ok": False, "version": __version__, "root": str(paths.ROOT),
           "runtime_mode": {"id": mode["id"], "name": mode["name"], "source": mode.get("source"),
                            "engine": mode.get("engine") or "profile",
                            "blocking": [k for k in ("block_images", "block_media", "block_fonts",
                                                     "block_webrtc", "block_webgl") if mode.get(k)]},
           "python": sys.version.split()[0], "python_exe": sys.executable, "checks": {}}
    c = res["checks"]
    c["camoufox_pkg"] = _pkg_ver("camoufox") or _pkg_ver("camoucat")
    c["patchright_pkg"] = _pkg_ver("patchright")
    c["playwright_pkg"] = _pkg_ver("playwright")
    c["chrome_exe"] = next((p for p in CHROME_CANDIDATES if Path(p).exists()), None)
    c["edge_exe"] = next((p for p in EDGE_CANDIDATES if Path(p).exists()), None)
    c["camoufox_browser_installed"] = engine_health._camoufox_browser_present()
    fpgen_ok = engine_health._fpgen_model_present()
    c["fpgen_model_ok"] = fpgen_ok
    h = client.health()
    c["daemon"] = {"running": bool(h and h.get("ok")), "pid": (h or {}).get("pid"), "sessions": (h or {}).get("sessions", [])}
    try:
        pdoc = config.load_profiles_doc()
        c["profiles"] = list(pdoc["profiles"].keys())
        c["profiles_file"] = str(paths.CONFIG_FILE)
    except Exception as e:  # noqa: BLE001
        c["profiles"] = f"ERROR: {e}"
    try:
        pdoc = proxy_pool.load_doc()
        c["proxies"] = {"count": len(pdoc["proxies"]), "rotation": pdoc.get("rotation")}
    except Exception as e:  # noqa: BLE001
        c["proxies"] = f"ERROR: {e}"
    try:
        tbx = downloader.tbx_cli()
        c["download"] = {
            "backend": "tbx" if tbx else "native",
            "tbx_cli": str(tbx) if tbx else None,
            "tools_dir": str(downloader.tools_dir()) if downloader.tools_dir() else None,
            "engines_available": [e for e in downloader.ENGINE_LAYOUT if downloader.find_engine(e)],
            "sniff": True,
            "cookies_reuse_default": False,
        }
    except Exception as e:  # noqa: BLE001
        c["download"] = f"ERROR: {e}"
    if mode["id"] in ("eco", "lite"):
        # 轻量档完全复用本机 Chrome/Edge：不要求 Camoufox 内核 / fpgen 指纹模型
        res["ok"] = bool(c["patchright_pkg"] and (c["chrome_exe"] or c["edge_exe"]))
    else:
        res["ok"] = bool(c["camoufox_pkg"] and c["patchright_pkg"] and c["camoufox_browser_installed"]
                         and fpgen_ok and (c["chrome_exe"] or c["edge_exe"]))
    return res


def _tail_view(e, full=False):
    out = {k: e.get(k) for k in ("v", "time", "ts", "source", "kind", "action", "profile", "run_id", "step",
                                 "duration_ms", "ok", "code", "error", "url", "title") if e.get(k) is not None}
    if e.get("kind") == "note":
        out["text"] = e.get("text") or (e.get("params") or {}).get("text")
    if e.get("argv"):
        out["argv"] = e.get("argv")
    if e.get("params"):
        out["params"] = e.get("params")
    if e.get("summary"):
        out["summary"] = e.get("summary")
    if e.get("result"):
        out["result"] = e.get("result")
    if e.get("kind") == "session_end":
        for k in ("reason", "started_at", "duration_s", "steps", "ok_count", "fail_count", "actions", "codes",
                  "adaptive", "captchas", "blocked"):
            if k in e:
                out[k] = e[k]
    if full and "receipt" in e:
        out["receipt"] = e.get("receipt")
    return out


def _cmd_logs(args):
    sub = args.logs_cmd or "tail"
    if sub == "path":
        jf = sorted(str(f) for f in journal.journal_root().glob("*.jsonl")) if journal.journal_root().exists() else []
        cf = sorted(str(f) for f in journal.cli_root().glob("*.jsonl")) if journal.cli_root().exists() else []
        return {"ok": True, "enabled": journal.enabled(), "retention_days": journal.retention_days(),
                "journal_dir": str(journal.journal_root()), "cli_dir": str(journal.cli_root()),
                "journal_files": jf[-10:], "cli_files": cf[-10:],
                "hint": "daemon 动作日志在 journal/，CLI 本地命令日志在 cli/；可用 BK_JOURNAL_RETENTION_DAYS 调保留天数，BK_JOURNAL=0 关闭"}
    if sub == "clear":
        if not args.all and args.older_than is None:
            return {"ok": False, "code": "MISSING_ARG",
                    "error": "logs clear 需要 --older-than N（删除 N 天前的日志文件）或 --all（清空全部）",
                    "next_action": {"action": "logs", "params": {"logs_cmd": "path"}}}
        res = journal.clear(older_than_days=args.older_than, all_=args.all)
        res["hint"] = f"已删除 {res.get('removed', 0)} 个日志文件"
        return res
    if sub == "note":
        text = " ".join(args.text or []).strip()
        if not text:
            return {"ok": False, "code": "MISSING_TEXT",
                    "error": "bk logs note -p P \"备注文字\"（写入当前任务时间线，复盘用）"}
        prof = args.profile or "default"
        return client.api_action(prof, "note", text=text)
    since = journal.parse_time(args.since) if args.since else None
    until = journal.parse_time(args.until) if args.until else None
    if args.since and since is None:
        return {"ok": False, "code": "BAD_TIME", "error": f"无法解析 --since: {args.since}",
                "hint": "支持 30m / 2h / 7d / today / yesterday / YYYY-MM-DD[ HH:MM] / ISO 时间"}
    sources = None
    if args.source == "daemon" or args.no_cli:
        sources = ["daemon"]
    elif args.source == "cli":
        sources = ["cli"]
    entries = journal.load_entries(since=since, until=until, include_cli=not args.no_cli, sources=sources)
    entries = journal.filter_entries(entries, profile=args.profile, run_id=args.run_id, action=args.action,
                                     kind=args.kind, errors=args.errors)
    if sub == "stats":
        st = journal.stats(entries)
        st.update({"since": args.since, "until": args.until, "profile": args.profile, "run": args.run_id})
        st["hint"] = "insights 是自动生成的复盘要点；完整时间线用 bk logs export --format md，或按 --run 查看单次会话"
        return st
    if sub == "tail":
        total = len(entries)
        lim = max(1, int(args.limit or 30))
        sel = entries[-lim:]
        return {"ok": True, "total": total, "returned": len(sel), "order": "oldest→newest",
                "profile": args.profile, "run": args.run_id,
                "hint": "items 为最近 N 条（默认 30）；加 --full 看截断后的完整回执；导出复盘用 bk logs export --format md",
                "items": [_tail_view(e, full=bool(args.full)) for e in sel]}
    if sub == "export":
        lim = int(args.limit or 0)
        sel = entries[-lim:] if lim and lim > 0 else entries
        fmt = args.format or "md"
        if fmt == "md":
            content = journal.export_markdown(sel, meta={"since": args.since, "until": args.until,
                                                         "profile": args.profile, "run_id": args.run_id})
            suffix = ".md"
        elif fmt == "jsonl":
            content = journal.export_jsonl(sel)
            suffix = ".jsonl"
        else:
            content = json.dumps({"ok": True, "exported_at": time.strftime("%Y-%m-%d %H:%M:%S"),
                                  "count": len(sel), "entries": sel}, ensure_ascii=False, indent=1, default=str)
            suffix = ".json"
        out_path = Path(args.out) if args.out else (paths.EXPORTS_DIR / f"logs-{time.strftime('%Y%m%d-%H%M%S')}{suffix}")
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(content, encoding="utf-8")
        return {"ok": True, "out": str(out_path), "format": fmt, "entries": len(sel),
                "bytes": len(content.encode("utf-8")),
                "hint": "复盘导出已生成：读该文件即可继续优化选择器 / profile / SKILL / 提示词；完整原始数据在 bk logs path 所示的 jsonl"}
    return {"ok": False, "error": f"未知 logs 子命令: {sub}"}


class _CLIParser(argparse.ArgumentParser):
    """v1.24.1：参数错误也输出结构化 JSON，避免 Agent 拿到 argparse 文本 usage 后无法自纠。"""

    def error(self, message):
        print(json.dumps({
            "ok": False,
            "code": "INVALID_ARGS",
            "error": message,
            "hint": "参数或子命令不合法：运行 bk <command> --help 查看必填参数；本次未执行任何动作。",
            "retryable": False,
            "next_action": {"action": "observe", "why": "查看命令用法后修正参数再调用"},
        }, ensure_ascii=False, indent=1), file=sys.stderr)
        raise SystemExit(2)


def build_parser():
    ap = _CLIParser(
        prog="bk",
        description="browserkit —— 面向 AI Agent 的受管浏览器自动化工具包：Camoufox（环境一致性 + 交互节拍）+ Patchright（Chromium）+ 代理池轮换 + 登录态导出导入 + CLI/REST/MCP",
    )
    ap.add_argument("--version", action="version", version=f"browserkit {__version__}")
    sub = ap.add_subparsers(dest="cmd", required=True)

    _register_cli_commands(sub)
    return ap


def _cmd_plugin(args):
    """v1.13 插件生态 CLI 分发。"""
    scmd = getattr(args, "plugin_cmd", None) or "status"
    if scmd == "status":
        return plugins.status()
    if scmd == "list":
        return plugins.list_plugins(include_all=bool(args.all), enabled_only=bool(args.enabled), category=args.category)
    if scmd == "search":
        return plugins.search(args.query, category=args.category, tag=args.tag, limit=args.limit,
                              include_ecosystem=not args.no_ecosystem)
    if scmd == "index":
        return plugins.marketplace_index(category=args.category, out_path=args.out)
    if scmd == "info":
        return plugins.info(args.id)
    if scmd == "install":
        return plugins.install(args.source, pid=args.pid, yes=args.yes, enable=args.enable, force=args.force)
    if scmd == "remove":
        return plugins.remove_plugin(args.id, yes=args.yes)
    if scmd == "enable":
        return plugins.enable_plugin(args.id)
    if scmd == "disable":
        return plugins.disable_plugin(args.id)
    if scmd == "run":
        argv = list(args.args or [])
        if argv and argv[0] == "--":
            argv = argv[1:]
        stdin = args.stdin
        if isinstance(stdin, str) and stdin.startswith("@"):
            try:
                stdin = Path(stdin[1:]).read_text(encoding="utf-8")
            except Exception as e:  # noqa: BLE001
                return {"ok": False, "code": "PLUGIN_BAD_STDIN", "error": f"读取 stdin 文件失败: {e}"}
        return plugins.run_plugin(args.id, args=argv, stdin=stdin, timeout=args.timeout, profile=args.profile)
    if scmd == "new":
        return plugins.scaffold(args.id, kind=args.kind, category=args.category, out=args.out,
                                description=args.description, force=args.force)
    if scmd == "validate":
        return plugins.validate(args.path)
    if scmd == "doctor":
        return plugins.doctor()
    if scmd == "hooks":
        if args.state == "on":
            return plugins.set_hooks(True)
        if args.state == "off":
            return plugins.set_hooks(False)
        cfg = plugins.load_config()
        return {"ok": True, "hooks_auto": bool(cfg.get("hooks_auto")),
                "hook_plugins": [{"id": r["id"], "hooks": r.get("hooks")} for r in plugins.installed_plugins(True, False)
                                 if r.get("hooks") and r.get("hooks_enabled", True)],
                "events": list(plugins.HOOK_EVENTS),
                "hint": "默认关闭；bk plugin hooks on 开启后，daemon 每次动作后会调用 after_action hook 插件（失败不影响动作）。"}
    if scmd == "hook":
        try:
            payload = json.loads(args.payload or "{}")
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "code": "PLUGIN_BAD_PAYLOAD", "error": f"payload 不是合法 JSON: {e}"}
        return plugins.dispatch(args.event, payload=payload, timeout=args.timeout, force=True)
    if scmd in ("extension", "ext"):
        ecmd = getattr(args, "ext_cmd", None) or "list"
        if ecmd == "list":
            return plugins.extension_list(include_browser=bool(getattr(args, "browser", False)), limit=getattr(args, "limit", 150))
        if ecmd == "discover":
            return plugins.discover_local_extensions(include_browser=not bool(getattr(args, "no_browser", False)), limit=getattr(args, "limit", 150))
        if ecmd == "inspect":
            return plugins.extension_inspect(args.source)
        if ecmd == "install":
            return plugins.extension_install(args.source, pid=args.pid, enable=bool(args.enable), force=bool(args.force), yes=bool(args.yes))
        if ecmd == "attach":
            return plugins.extension_attach(args.id, profile=args.profile, detach=False)
        if ecmd == "detach":
            return plugins.extension_attach(args.id, profile=args.profile, detach=True)
        return {"ok": False, "code": "PLUGIN_UNKNOWN_CMD", "error": f"未知 extension 子命令: {ecmd}"}
    if scmd in ("userscript", "us"):
        ucmd = getattr(args, "us_cmd", None) or "list"
        if ucmd == "list":
            return plugins.userscript_list(include_ecosystem=not bool(getattr(args, "no_ecosystem", False)))
        if ucmd == "discover":
            found = plugins.discover_ecosystem_userscripts(limit=getattr(args, "limit", 80))
            return {"ok": True, "count": len(found), "userscripts": found,
                    "hint": "用 bk plugin userscript inspect <path> 查看元数据，bk plugin userscript install <path> 安装。"}
        if ucmd == "inspect":
            return plugins.inspect_userscript(args.path)
        if ucmd == "install":
            return plugins.userscript_install(args.source, pid=args.pid, enable=bool(args.enable), force=bool(args.force), yes=bool(args.yes))
        if ucmd == "attach":
            return plugins.userscript_attach(args.id, profile=args.profile, detach=False)
        if ucmd == "detach":
            return plugins.userscript_attach(args.id, profile=args.profile, detach=True)
        return {"ok": False, "code": "PLUGIN_UNKNOWN_CMD", "error": f"未知 userscript 子命令: {ucmd}"}
    if scmd == "ecosystem":
        return plugins.ecosystem_overview()
    if scmd == "registry":
        rcmd = args.reg_cmd or "list"
        if rcmd == "add":
            res = plugins.registry_add(args.url)
            if res.get("ok") and getattr(args, "update", False):
                res["update"] = plugins.registry_update()
            return res
        if rcmd == "remove":
            return plugins.registry_remove(args.url)
        if rcmd == "update":
            return plugins.registry_update()
        return plugins.registry_list(update=bool(getattr(args, "update", False)))
    return {"ok": False, "code": "PLUGIN_UNKNOWN_CMD", "error": f"未知 plugin 子命令: {scmd}"}


def main(argv=None):
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass

    raw_argv = list(argv) if argv is not None else sys.argv[1:]
    clean_argv = _extract_output_opts(raw_argv)
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    parser = build_parser()
    args = parser.parse_args(clean_argv)
    cmd = args.cmd
    p = _profile(args) if hasattr(args, "profile") else "default"

    # v1.7.2：记录 CLI 本地命令（serve/mcp/logs 不记；动作命令由守护进程记全量日志）
    global _CLI_LOG_CTX, _CLI_LOGGED
    _CLI_LOGGED = False
    _CLI_LOG_CTX = None
    if cmd not in ("serve", "mcp", "logs", "pref", "prefs", "plugin", "plugins", "market", "marketplace",
                   "manage", "hub", "eco", "ecosystem", "site", "telemetry", "tele", "batch", "script", "spec",
                   "pipeline", "route"):
        if cmd in ("download", "dl"):
            cli_profile = getattr(args, "profile", None)
            if args.mode in ("sniff", "sniffer") and not cli_profile:
                cli_profile = "default"
        else:
            cli_profile = (p if cmd not in ("profile", "proxy", "fetch", "mode", "trust", "pref", "prefs")
                           else (p if cmd == "fetch" else None))
        _CLI_LOG_CTX = {"argv": _redact_argv(list(argv) if argv is not None else sys.argv[1:]), "profile": cli_profile,
                        "cmd": cmd, "t0": time.time(), "skip": False}

    try:
        if cmd in ("download", "dl"):
            mode = args.mode or "auto"
            urls = list(args.urls or [])
            if mode in ("caps", "list"):
                return out(downloader.caps())
            if mode == "doctor":
                return out(downloader.doctor())
            if mode in ("probe", "format", "magic"):
                res = downloader.probe_files(urls)
                return out(res, 0 if res.get("ok") else 1)
            if mode in ("sniff", "sniffer"):
                sn_profile = args.profile or "default"
                if args.download or args.pick is not None or args.candidate:
                    res = downloader.sniff_download(
                        sn_profile, kind=args.kind, pick=args.pick or 1, candidate=args.candidate,
                        include_all=args.all,
                        limit=args.limit or 30, use_cookies=args.use_cookies, cookies=args.cookies,
                        cookie=args.cookie, no_cookies=args.no_cookies, proxy=args.proxy, out=args.out,
                        format=args.format, name=args.name, quality=args.quality,
                        headers=args.header or None, insecure=args.insecure, engine=args.engine,
                        dry_run=args.dry_run, timeout=args.timeout, backend=args.backend,
                        allow_outside=args.allow_outside)
                else:
                    res = downloader.sniff(sn_profile, kind=args.kind, include_all=args.all,
                                           limit=args.limit or 30)
                res = privacy.apply_action_result(res, action="download_sniff", params={"mode": mode}, profile=sn_profile)
                return out(res, 0 if res.get("ok") else 1)
            if "://" in mode or mode.lower().startswith("magnet:"):
                urls.insert(0, mode)
                mode = "auto"
            res = downloader.run(mode, urls, profile=args.profile, cookies=args.cookies, cookie=args.cookie,
                                 proxy=args.proxy, out=args.out, format=args.format, name=args.name,
                                 quality=args.quality, headers=args.header or None, insecure=args.insecure,
                                 engine=args.engine, dry_run=args.dry_run, timeout=args.timeout,
                                 no_cookies=args.no_cookies, use_cookies=args.use_cookies, backend=args.backend,
                                 allow_outside=args.allow_outside)
            res = privacy.apply_action_result(res, action="download_" + str(mode),
                                              params={"mode": mode}, profile=args.profile)
            return out(res, 0 if res.get("ok") else 1)
        if cmd == "mode":
            mcmd = getattr(args, "mode_cmd", None) or "show"
            if mcmd == "list":
                return out(modes.list_modes())
            if mcmd == "set":
                try:
                    return out(modes.set_active_mode(args.mode_value))
                except Exception as e:  # noqa: BLE001
                    return out({"ok": False, "error": str(e), "hint": "bk mode list 查看可选模式"}, 1)
            return out(modes.describe())
        if cmd == "trust":
            tcmd = getattr(args, "trust_cmd", None) or "show"
            try:
                if tcmd == "on":
                    res = privacy.set_trust(enabled=True, hide=args.hide if args.hide is not None else [])
                    if getattr(args, "reason", ""):
                        res["reason"] = str(args.reason)[:200]
                    return out(res)
                if tcmd == "off":
                    res = privacy.set_trust(enabled=False)
                    return out(res)
                if tcmd == "set":
                    return out(privacy.set_trust(enabled=None, hide=args.hide))
                desc = privacy.describe()
                if tcmd == "list":
                    desc.pop("usage", None)
                    desc["ok"] = True
                return out(desc)
            except Exception as e:  # noqa: BLE001
                return out({"ok": False, "error": str(e),
                            "hint": f"类别可选: {', '.join(privacy.CATEGORY_ORDER)}；例：bk trust on --hide personal,payment"})
        if cmd == "privacy":
            pcmd = getattr(args, "privacy_cmd", None) or "list"
            try:
                if pcmd == "list":
                    res = privacy_vault.list_entries()
                    res["trust"] = privacy.compact()
                    return out(res)
                if pcmd == "status":
                    res = privacy_vault.status()
                    res["trust"] = privacy.compact()
                    return out(res)
                if pcmd == "add":
                    raw = None
                    src = None
                    if args.value_env:
                        raw = os.environ.get(args.value_env)
                        src = f"env:{args.value_env}"
                        if raw is None:
                            return out({"ok": False, "code": "ENV_NOT_SET",
                                        "error": f"环境变量 {args.value_env} 未设置"}, 1)
                    elif args.value_file:
                        if args.value_file == "-":
                            raw = sys.stdin.read()
                        else:
                            try:
                                raw = Path(args.value_file).read_text(encoding="utf-8-sig")
                            except Exception as e:  # noqa: BLE001
                                return out({"ok": False, "code": "FILE_READ_FAILED",
                                            "error": f"读取 --value-file 失败: {e}"}, 1)
                        raw = raw.rstrip("\r\n")
                        src = args.value_file
                    elif args.value_stdin:
                        raw = sys.stdin.read().rstrip("\r\n")
                        src = "stdin"
                    else:
                        return out({"ok": False, "code": "MISSING_VALUE",
                                    "error": "privacy add 需要 --value-env / --value-file / --value-stdin 之一",
                                    "hint": "例：bk privacy add --type api_key --value-env OPENAI_KEY --fmt sk-*** --label openai"}, 1)
                    res = privacy_vault.add(type_=args.type, value=raw, fmt=args.fmt, label=args.label)
                    res["value_source"] = src
                    res["trust"] = privacy.compact()
                    res["hint"] = f"已入库；把 {res['entry']['token']} 交给 Agent 使用，原值不会进入回执/日志。"
                    return out(res)
                if pcmd == "remove":
                    res = privacy_vault.remove(args.ref)
                    return out(res, 0 if res.get("ok") else 1)
                if pcmd == "clear":
                    if not args.yes:
                        return out({"ok": False, "code": "CONFIRM_REQUIRED",
                                    "error": "privacy clear 会删除全部隐私项；确认请加 --yes"}, 1)
                    return out(privacy_vault.clear())
                if pcmd == "inject":
                    token = privacy_vault.token_for_ref(args.ref)
                    prof = getattr(args, "profile", "default") or "default"
                    if args.mode == "type":
                        res = client.api_action(prof, "type", target=args.target, text=token)
                    else:
                        res = client.api_action(prof, "fill", target=args.target, value=token)
                    res = privacy.apply_action_result(res, action=args.mode, params={"target": args.target}, profile=prof)
                    return out(res, 0 if res.get("ok") else 1)
                return out({"ok": False, "error": f"未知 privacy 子命令: {pcmd}"}, 1)
            except privacy_vault.VaultError as e:
                return out({"ok": False, "code": e.code, "error": e.message,
                            "hint": "bk privacy list 查看可用引用；bk privacy status 查看库状态。"}, 1)
            except Exception as e:  # noqa: BLE001
                return out({"ok": False, "error": f"{type(e).__name__}: {e}"}, 1)
        if cmd in ("pref", "prefs"):
            scmd = getattr(args, "pref_cmd", None) or "status"
            try:
                if scmd == "learn":
                    doc = preferences.learn(half_life_days=args.half_life, window_days=args.window_days,
                                            max_entries=args.max_entries)
                    doc.update({"ok": True, "local_only": True, "path": str(preferences.pref_path()),
                                "hint": "已更新本地偏好画像；查看 bk pref show，应用模式建议 bk pref apply --yes（默认 dry-run）"})
                    return out(doc)
                if scmd == "show":
                    return out(preferences.show(refresh=args.refresh, include_signals=not args.no_signals))
                if scmd == "apply":
                    res = preferences.apply(mode=args.mode, yes=args.yes)
                    return out(res, 0 if res.get("ok") else 1)
                if scmd == "export":
                    res = preferences.export(args.out)
                    return out(res, 0 if res.get("ok") else 1)
                if scmd == "reset":
                    res = preferences.reset(yes=args.yes)
                    return out(res, 0 if res.get("ok") else 1)
                return out(preferences.status())
            except Exception as e:  # noqa: BLE001
                return out({"ok": False, "error": f"{type(e).__name__}: {e}",
                            "hint": "bk pref status / bk pref learn 重试；数据仅在本机 data/preferences.json"}, 1)
        if cmd in ("plugin", "plugins", "market", "marketplace"):
            try:
                res = _cmd_plugin(args)
                return out(res, 0 if res.get("ok") is not False else 1)
            except Exception as e:  # noqa: BLE001
                return out({"ok": False, "code": "PLUGIN_CLI_ERROR", "error": f"{type(e).__name__}: {e}",
                            "hint": "bk plugin status / doctor 排查；详见 docs/PLUGINS.md"}, 1)
        if cmd in ("manage", "hub", "eco", "ecosystem", "site"):
            try:
                from .ecosystem.cli import dispatch as _ecosystem_dispatch
                res = _ecosystem_dispatch(args)
                return out(res, 0 if res.get("ok") is not False else 1)
            except Exception as e:  # noqa: BLE001
                return out({"ok": False, "code": "ECOSYSTEM_CLI_ERROR", "error": f"{type(e).__name__}: {e}",
                            "hint": "bk manage overview / bk eco status / bk site list 排查；详见 docs/ECOSYSTEM.md"}, 1)
        if cmd in ("fingerprint", "fp"):
            # 需要已打开会话；daemon 自动拉起/返回 NOT_OPEN 提示；默认记录本地健康摘要
            if getattr(args, "fp_cmd", None) == "audit":
                res = client.api_action(p, "fingerprint_audit", online=bool(getattr(args, "online", False)),
                                        only=getattr(args, "only", None), timeout=getattr(args, "timeout", 20))
                return out(res, 0 if res.get("ok") else 1)
            res = client.api_action(p, "fingerprint", no_record=bool(getattr(args, "no_record", False)))
            return out(res, 0 if res.get("ok") else 1)
        if cmd in ("guard", "pg"):
            gcmd = getattr(args, "guard_cmd", None) or "status"
            if gcmd == "mode":
                try:
                    return out(prompt_guard.set_mode(getattr(args, "value", None),
                                                     profile=getattr(args, "profile", None)))
                except Exception as e:  # noqa: BLE001
                    return out({"ok": False, "error": str(e),
                                "hint": "bk guard mode off|warn|strict [-p <profile>]"}, 1)
            if gcmd == "reset":
                if not getattr(args, "yes", False):
                    return out({"ok": False, "code": "CONFIRM_YES_REQUIRED",
                                "error": "清除提示词注入 taint 需显式 --yes",
                                "hint": "bk guard reset -p <profile> --yes"}, 1)
                res = client.api_action(p, "prompt_guard_reset", yes=True)
                return out(res, 0 if res.get("ok") else 1)
            if gcmd == "scan":
                mt = getattr(args, "max_text", None)
                res = client.api_action(p, "prompt_guard_scan", **({"max_text": int(mt)} if mt is not None else {}))
            else:
                res = client.api_action(p, "prompt_guard_status")
            return out(res, 0 if res.get("ok") else 1)
        if cmd in ("context", "ctx"):
            ccmd = getattr(args, "context_cmd", None) or "status"
            if ccmd == "mode":
                res = session.set_context_mode(getattr(args, "value", None))
                return out(res, 0 if res.get("ok") else 1)
            return out(session.context_mode_status())
        if cmd in ("result", "res"):
            rcmd = getattr(args, "result_cmd", None) or "list"
            if rcmd == "get":
                res = result_store.get(args.result_id, offset=args.offset, max_chars=args.max_chars)
            else:
                res = result_store.list_results(limit=args.limit)
            return out(res, 0 if res.get("ok") else 1)
        if cmd == "data":
            dcmd = getattr(args, "data_cmd", None) or "status"
            if dcmd == "clean":
                dry = bool(getattr(args, "dry_run", False) or not getattr(args, "yes", False))
                res = data_clean.clean(what=getattr(args, "what", None), older_than_days=getattr(args, "older_than", 14),
                                       dry_run=dry, yes=bool(getattr(args, "yes", False)))
                return out(res, 0 if res.get("ok") else 1)
            return out(data_clean.status())
        if cmd in ("engine", "eng"):
            try:
                res = _cmd_engine(args)
                return out(res, 0 if res.get("ok") is not False else 1)
            except Exception as e:  # noqa: BLE001
                return out({"ok": False, "code": "ENGINE_CLI_ERROR", "error": f"{type(e).__name__}: {e}",
                            "hint": "bk engine matrix / bk engine health；详见 docs/HEALTH_SAFETY.md"}, 1)
        if cmd == "confirm":
            try:
                res = _cmd_confirm(args)
                return out(res, 0 if res.get("ok") else 1)
            except Exception as e:  # noqa: BLE001
                return out({"ok": False, "code": "CONFIRM_CLI_ERROR", "error": f"{type(e).__name__}: {e}"}, 1)
        if cmd in ("telemetry", "tele"):
            try:
                res = _cmd_telemetry(args)
                return out(res, 0 if res.get("ok") else 1)
            except Exception as e:  # noqa: BLE001
                return out({"ok": False, "code": "TELEMETRY_CLI_ERROR", "error": f"{type(e).__name__}: {e}",
                            "hint": "bk telemetry status；详见 docs/TELEMETRY.md"}, 1)
        if cmd in ("dataset", "ds"):
            try:
                res = _cmd_dataset(args)
                return out(res, 0 if res.get("ok") else 1)
            except Exception as e:  # noqa: BLE001
                return out({"ok": False, "code": "DATASET_CLI_ERROR", "error": f"{type(e).__name__}: {e}",
                            "hint": "bk dataset status；详见 docs/DATASET.md"}, 1)
        if cmd in ("textml", "tml"):
            try:
                res = _cmd_textml(args)
                return out(res, 0 if res.get("ok") else 1)
            except Exception as e:  # noqa: BLE001
                return out({"ok": False, "experimental": True, "code": "TEXTML_CLI_ERROR",
                            "error": f"{type(e).__name__}: {e}",
                            "hint": "bk textml status；详见 docs/TEXTML.md"}, 1)
        if cmd in ("humanity", "hl"):
            try:
                res = _cmd_humanity(args)
                return out(res, 0 if res.get("ok") is not False else 1)
            except Exception as e:  # noqa: BLE001
                return out({"ok": False, "experimental": True, "code": "HUMANITY_CLI_ERROR",
                            "error": f"{type(e).__name__}: {e}",
                            "hint": "bk humanity status / bk humanity score；详见 docs/HUMANITY.md"}, 1)
        if cmd == "batch":
            try:
                res = _cmd_batch(args)
                return out(res, 0 if res.get("ok") is not False else 1)
            except Exception as e:  # noqa: BLE001
                return out({"ok": False, "code": "BATCH_CLI_ERROR", "error": f"{type(e).__name__}: {e}",
                            "hint": "bk batch validate <file>；详见 docs/BATCH.md"}, 1)
        if cmd == "script":
            try:
                res = _cmd_script(args)
                return out(res, 0 if res.get("ok") is not False else 1)
            except Exception as e:  # noqa: BLE001
                return out({"ok": False, "code": "SCRIPT_CLI_ERROR", "error": f"{type(e).__name__}: {e}",
                            "hint": "bk script run flow.json --dry-run；详见 docs/BATCH.md"}, 1)
        if cmd == "crawl":
            try:
                res = _cmd_crawl(args)
                return out(res, 0 if res.get("ok") is not False else 1)
            except Exception as e:  # noqa: BLE001
                return out({"ok": False, "code": "CRAWL_CLI_ERROR", "error": f"{type(e).__name__}: {e}",
                            "hint": "bk crawl --dry-run 校验 URL 列表；先 bk open -p <profile>。"}, 1)
        if cmd == "pipeline":
            try:
                res = _cmd_pipeline(args)
                return out(res, 0 if res.get("ok") is not False else 1)
            except Exception as e:  # noqa: BLE001
                return out({"ok": False, "code": "PIPELINE_CLI_ERROR", "error": f"{type(e).__name__}: {e}",
                            "hint": "bk pipeline validate <file> 校验规格；详见 docs/ARCHITECTURE.md"}, 1)
        if cmd == "route":
            try:
                res = _cmd_route(args)
                return out(res, 0 if res.get("ok") is not False else 1)
            except Exception as e:  # noqa: BLE001
                return out({"ok": False, "code": "ROUTE_CLI_ERROR", "error": f"{type(e).__name__}: {e}",
                            "hint": "bk route list / bk route explain 查看；详见 docs/ROUTE.md"}, 1)
        if cmd == "logs":
            return out(_cmd_logs(args))
        if cmd == "serve":
            from . import daemon
            daemon.main(["--port", str(args.port)])
            return
        if cmd == "mcp":
            from .mcp_server import serve
            serve()
            return
        if cmd == "spec":
            return out(spec.build_spec(parser, command_filter=getattr(args, "command", None)))
        if cmd == "doctor":
            if getattr(args, "clean", False):
                active = set()
                try:
                    h = client.health()
                    if isinstance(h, dict):
                        active = set(h.get("sessions") or [])
                except Exception:
                    pass
                clean_res = ephemeral.clean(dry_run=not bool(getattr(args, "yes", False)),
                                            orphan=bool(getattr(args, "orphan", False)),
                                            active_names=active)
                clean_res["active_sessions"] = sorted(active)
                return out(clean_res)
            res = _doctor()
            try:
                res["ephemeral_profiles"] = ephemeral.names()
                res["ephemeral_note"] = "bk doctor --clean 可预演清理残留临时 profile；--yes 才真正删除"
            except Exception:
                pass
            return out(res)
        if cmd == "status":
            h = client.health()
            return out(h or {"ok": False, "running": False, "hint": "守护进程未运行；执行任意动作命令会自动拉起"})
        if cmd == "stop":
            try:
                return out(client.api_shutdown())
            except Exception as e:  # noqa: BLE001
                return out({"ok": False, "error": str(e)})
        if cmd == "sessions":
            client.ensure_daemon()
            return out(client.api_sessions())

        # --- 会话 ---
        if cmd == "open":
            ephemeral_flag = bool(getattr(args, "ephemeral", False))
            if ephemeral_flag:
                if args.profile_pos is not None:
                    prof = args.profile_pos
                elif args.profile is not None:
                    prof = args.profile
                else:
                    prof = None
            elif args.profile_pos is not None:
                prof = args.profile_pos
            elif args.profile is not None:
                prof = args.profile
            else:
                prof = "default"
            res = client.api_open(profile=prof, url=args.url, engine=args.engine, headless=args.headless,
                                  proxy=args.proxy, fallback=args.fallback,
                                  allow_local_file=bool(args.allow_local_file), ephemeral=ephemeral_flag)
            if args.no_snapshot:
                res.pop("refs", None)
                res.pop("text", None)
                res.pop("refs_count", None)
                res.pop("hint", None)
            return out(res)
        if cmd == "close":
            return out(client.api_close(p, force=bool(args.force)))

        # --- 页面动作 ---
        if cmd == "goto":
            return out(client.api_action(p, "goto", url=args.url, wait_until=args.wait_until, timeout=args.timeout,
                                         challenge_wait=args.challenge_wait,
                                         hydration_wait=getattr(args, "hydration_wait", 3.5),
                                         allow_local_file=bool(args.allow_local_file)))
        if cmd == "snap":
            return out(client.api_action(p, "snapshot", max_refs=args.max_refs, max_text=args.max_text,
                                         include_text=not args.no_text, ax=args.ax, max_ax_nodes=args.max_ax_nodes,
                                         text_offset=args.text_offset))

        # --- v1.7：体感 / 暂存注入 / 无障碍树 / 自适应定位 ---
        if cmd == "ack":
            return out(client.api_action(p, "ack"))
        if cmd == "inject":
            cookies, storage, scripts = {}, {}, []
            for item in args.cookie or []:
                if "=" not in item:
                    return out({"ok": False, "error": f"--cookie 需要 NAME=VALUE，收到: {item}"}, 1)
                k, v = item.split("=", 1)
                cookies[k.strip()] = v
            for item in args.storage or []:
                if "=" not in item:
                    return out({"ok": False, "error": f"--storage 需要 KEY=VALUE，收到: {item}"}, 1)
                k, v = item.split("=", 1)
                storage[k.strip()] = v
            for sc in args.init_script or []:
                if sc.startswith("@") and len(sc) > 1:
                    try:
                        scripts.append(Path(sc[1:]).read_text(encoding="utf-8-sig", errors="replace"))
                    except Exception as e:  # noqa: BLE001
                        return out({"ok": False, "error": f"读取 init-script 文件失败: {e}"}, 1)
                elif sc == "-":
                    scripts.append(sys.stdin.read())
                else:
                    scripts.append(sc)
            return out(client.api_action(p, "inject", inject_action=args.inject_action, cookies=cookies,
                                         storage=storage, init_scripts=scripts, url=args.url, domain=args.domain,
                                         cookie_url=args.cookie_url, index=args.index))
        if cmd == "ax":
            return out(client.api_action(p, "ax", max_nodes=args.max_nodes))
        if cmd == "adapt":
            return out(client.api_action(p, "adapt", adapt_action=args.adapt_action, selector=args.selector,
                                         identifier=args.identifier, kind=args.kind, percentage=args.percentage,
                                         refresh=args.refresh, limit=args.limit, all=args.all, domain=args.domain))
        if cmd == "extract":
            return out(client.api_action(p, "extract", css=args.css, xpath=args.xpath, text=args.text,
                                         regex=args.regex, similar=args.similar, threshold=args.threshold,
                                         match_text=args.match_text, limit=args.limit, include_html=args.include_html))
        if cmd == "fetch":
            headers = {}
            for item in args.header or []:
                if ":" in item:
                    k, v = item.split(":", 1)
                    headers[k.strip()] = v.strip()
            params = {}
            for item in args.param or []:
                if "=" in item:
                    k, v = item.split("=", 1)
                    params[k.strip()] = v
            queries = []
            for sel in args.extract_css or []:
                queries.append({"css": sel})
            for sel in args.extract_xpath or []:
                queries.append({"xpath": sel})
            for txt in args.extract_text or []:
                queries.append({"text": txt})
            for rx in args.extract_regex or []:
                queries.append({"regex": rx})
            json_body = None
            if args.json_body:
                try:
                    json_body = json.loads(args.json_body)
                except Exception as e:  # noqa: BLE001
                    return out({"ok": False, "error": f"--json 不是合法 JSON: {e}"}, 1)
            return out(client.api_action(
                p, "fetch", url=args.url, method=args.method, impersonate=args.impersonate, proxy=args.proxy,
                timeout=args.timeout, headers=headers or None, params=params or None, data=args.data,
                json_body=json_body, out=args.out, queries=queries, limit=args.limit,
                show_html=args.show_html, max_chars=args.max_chars, engine=args.engine,
                wait_until=args.wait_until, wait_ms=args.wait_ms, obey_robots=args.obey_robots))
        if cmd == "click":
            return out(client.api_action(p, "click", target=args.target, button=args.button, click_count=args.count,
                                         risk=args.risk, confirm_token=args.confirm_token))
        if cmd == "hover":
            return out(client.api_action(p, "hover", target=args.target))
        if cmd == "hold":
            return out(client.api_action(p, "hold", target=args.target, hold_ms=args.ms,
                                         button=args.button, jitter=not args.no_jitter,
                                         risk=args.risk, confirm_token=args.confirm_token))
        if cmd == "drag":
            return out(client.api_action(
                p, "drag", target=args.source, to_target=args.to_target or args.dest,
                to_x=args.to_x, to_y=args.to_y, from_x=args.from_x, from_y=args.from_y,
                dx=args.dx, dy=args.dy, steps=args.steps, duration_ms=args.duration_ms,
                button=args.button, jitter=not args.no_jitter,
                risk=args.risk, confirm_token=args.confirm_token))
        if cmd == "phase":
            return out(client.api_action(p, "phase"))
        if cmd == "select":
            if args.label:
                return out(client.api_action(p, "select", target=args.target, label=args.values,
                                             risk=args.risk, confirm_token=args.confirm_token))
            if args.index:
                return out(client.api_action(p, "select", target=args.target, index=[int(x) for x in args.values],
                                             risk=args.risk, confirm_token=args.confirm_token))
            return out(client.api_action(p, "select", target=args.target, values=args.values,
                                         risk=args.risk, confirm_token=args.confirm_token))
        if cmd == "upload":
            return out(client.api_action(p, "upload", target=args.target, files=args.files,
                                         risk=args.risk, confirm_token=args.confirm_token))
        if cmd == "fill":
            return out(client.api_action(p, "fill", target=args.target, value=args.value))
        if cmd == "type":
            return out(client.api_action(p, "type", target=args.target, text=args.text))
        if cmd == "press":
            return out(client.api_action(p, "press", key=args.key, risk=args.risk, confirm_token=args.confirm_token))
        if cmd == "scroll":
            return out(client.api_action(p, "scroll", direction=args.direction, amount=args.amount))
        if cmd == "text":
            return out(client.api_action(p, "text", max_chars=args.max_chars, offset=args.offset,
                                         save=bool(getattr(args, "save", True))))
        if cmd == "eval":
            script = args.script
            if args.script_file:
                if args.script_file == "-":
                    script = sys.stdin.read()
                else:
                    script = Path(args.script_file).read_text(encoding="utf-8-sig", errors="replace")
            if not script or not script.strip():
                return out({"ok": False, "error": "eval 需要位置参数 script，或用 --file <路径|-> 传入脚本"}, 1)
            return out(client.api_action(p, "eval", script=script, risk=args.risk, confirm_token=args.confirm_token))
        if cmd == "wait-clear":
            return out(client.api_action(p, "wait_clear", timeout=args.timeout, interval=args.interval))
        if cmd == "shot":
            return out(client.api_action(p, "screenshot", path=args.path, full_page=args.full))
        if cmd == "tabs":
            return out(client.api_action(p, "tabs", tab_action=args.action, index=args.index, url=args.url))
        if cmd in ("back", "forward", "reload"):
            return out(client.api_action(p, cmd))
        if cmd == "wait":
            return out(client.api_action(p, "wait", seconds=args.seconds, selector=args.selector, text=args.text, timeout=args.timeout))
        if cmd == "dialog":
            return out(client.api_action(p, "dialog", mode=args.mode, prompt_text=args.prompt_text, clear=args.clear))
        if cmd == "downloads":
            return out(client.api_action(p, "downloads", wait_seconds=args.wait))
        if cmd == "netlog":
            return out(client.api_action(p, "netlog", limit=args.limit, filter=args.filter,
                                         resource_type=args.resource_type, clear=args.clear))
        if cmd == "cookies":
            if args.cookie_action == "get":
                return out(client.api_action(p, "cookies", cookie_action="get", urls=args.urls))
            if args.cookie_action == "set":
                if not args.name:
                    return out({"ok": False, "error": "cookies set 需要 NAME VALUE"}, 1)
                if not args.urls and not args.domain:
                    return out({"ok": False, "error": "cookies set 需要 --url https://... 或 --domain ..."}, 1)
                return out(client.api_action(
                    p, "cookies", cookie_action="set", name=args.name, value=args.value or "",
                    url=(args.urls[0] if args.urls else None), domain=args.domain, path=args.cookie_path,
                    http_only=args.http_only, secure=args.secure))
            return out(client.api_action(p, "cookies", cookie_action="clear"))

        # --- 验证码（验证码辅助服务） ---
        if cmd == "captcha":
            return out(client.api_action(
                p, "captcha", action_kind=args.action, captcha_type=args.captcha_type, sitekey=args.sitekey,
                url=args.url, page_action=args.page_action, invisible=args.invisible, proxy=args.proxy,
                task_type=args.task_type, timeout=args.timeout, no_inject=args.no_inject,
                provider=args.provider, kind=args.kind,
                target=args.target, fill_target=args.fill_target))

        # --- 登录态 ---
        if cmd == "export-state":
            return out(client.api_action(p, "export_state", path=args.path))
        if cmd == "import-state":
            return out(client.api_action(p, "import_state", path=args.path))
        if cmd == "export-cookies":
            return out(client.api_action(p, "export_cookies", path=args.path, format=args.format))

        # --- profile ---
        if cmd == "profile":
            if args.action == "list":
                doc = config.load_profiles_doc()
                profs = {}
                for k, v in doc["profiles"].items():
                    merged = {**config.DEFAULT_PROFILE, **v}
                    if merged.get("proxy"):
                        merged["proxy"] = proxy_pool._mask(merged["proxy"]) if "://" in str(merged["proxy"]) else merged["proxy"]
                    profs[k] = merged
                return out({"ok": True, "default_profile": doc["default_profile"], "profiles": profs})
            if args.action == "show":
                return out({"ok": True, "profile": args.name, "config": config.get_profile(args.name)})
            if args.action == "create":
                try:
                    prof = config.create_profile(args.name, engine=args.engine, os=args.os, locale=args.locale,
                                                 timezone=args.timezone,
                                                 proxy=args.proxy, fallback=args.fallback, headless=args.headless, user_agent=args.user_agent,
                                                 extensions=_csv(args.extensions), userscripts=_csv(args.userscripts))
                except (ValueError, KeyError) as e:
                    code = "PROFILE_EXISTS" if "already exists" in str(e).lower() or "已存在" in str(e) else "INVALID_PROFILE"
                    return out(enrich_failure({"ok": False, "code": code, "profile": args.name,
                                               "error": f"{type(e).__name__}: {e}"}), 1)
                return out({"ok": True, "created": args.name, "config": prof})
            if args.action == "delete":
                return out(config.delete_profile(args.name, purge=args.purge))
            if args.action == "set":
                changes = {}
                for k in ("engine", "os", "locale", "timezone", "proxy", "fallback", "headless", "block_webrtc", "user_agent", "notes"):
                    v = getattr(args, k, None)
                    if v is not None:
                        changes[k] = v
                for k in ("extensions", "userscripts"):
                    v = getattr(args, k, None)
                    if v is not None:
                        changes[k] = _csv(v)
                if not changes:
                    return out({"ok": False, "error": "没有要修改的字段"}, 1)
                try:
                    updated = config.update_profile(args.name, **changes)
                except (ValueError, KeyError) as e:
                    return out(enrich_failure({"ok": False, "code": "INVALID_PROFILE", "profile": args.name,
                                               "error": f"{type(e).__name__}: {e}"}), 1)
                return out({"ok": True, "updated": args.name, "config": updated})

        # --- proxy ---
        if cmd == "proxy":
            if args.action == "list":
                h = True if args.healthy else (False if args.unhealthy else None)
                return out(proxy_pool.list_proxies(healthy=h, label=args.label))
            if args.action == "add":
                return out(proxy_pool.add_proxy(args.url, label=args.label, region=args.region, pid=args.id))
            if args.action == "import":
                if args.file == "-":
                    text, src = sys.stdin.read(), "stdin"
                else:
                    pth = Path(args.file)
                    text, src = pth.read_text(encoding="utf-8-sig", errors="replace"), pth.stem
                return out(proxy_pool.import_proxies(text, label=args.label, region=args.region,
                                                     prefix=args.prefix, source_name=src))
            if args.action == "remove":
                return out(proxy_pool.remove_proxy(args.id))
            if args.action == "enable":
                return out(proxy_pool.set_disabled(args.id, False))
            if args.action == "disable":
                return out(proxy_pool.set_disabled(args.id, True))
            if args.action == "test":
                return out(proxy_pool.test_all(args.id, concurrency=args.concurrency, timeout=args.timeout,
                                               only_unhealthy=args.only_unhealthy))
            if args.action == "rotate":
                return out(proxy_pool.rotate(args.profile))
            if args.action == "mode":
                return out(proxy_pool.set_mode(args.mode))
            if args.action == "pull":
                return out(proxy_sources.pull_free(args.source, limit=args.limit, timeout=args.timeout,
                                                   save=not args.dry_run, enable=bool(args.enable)))

        return out({"ok": False, "error": f"未知命令: {cmd}"}, 1)
    except SystemExit:
        raise
    except Exception as e:  # noqa: BLE001
        return out({"ok": False, "error": f"{type(e).__name__}: {e}"}, 1)
