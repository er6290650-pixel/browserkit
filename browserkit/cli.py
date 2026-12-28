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


def _add_profile_opt(p):
    p.add_argument("-p", "--profile", default="default", help="profile 名称，默认 default")
    return p


def _add_confirm_opts(p):
    """v1.16：不可逆动作确认选项（--risk irreversible / --confirm-token ct-...）。"""
    p.add_argument("--risk", choices=["normal", "irreversible"], default=None,
                   help="风险标记：irreversible 强制走确认刹车（也可由目标文案启发式触发）")
    p.add_argument("--confirm-token", dest="confirm_token", default=None,
                   help="bk confirm <id> --yes 返回的一次性 confirm_token")
    return p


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
        strategy = route.normalize_strategy(getattr(args, "strategy", None))
        seed = getattr(args, "seed", None)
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
        sel = route.select_route(doc, intent, url, route_id=getattr(args, "route_id", None),
                                 strategy=strategy, seed=seed)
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
                                       "candidates": sel["candidates"], "strategy": strategy,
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
                            "strategy": strategy, "explore_choice": sel.get("explore_choice")}
        out["verification"] = verification
        out["cost"] = cost
        out["reward"] = cost["success_reward"] if verification["ok"] else 0.0
        out["learned"] = False
        out["stats_updated"] = not skip_stats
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

    # --- 会话生命周期 ---
    p = sub.add_parser("open", help="打开浏览器会话（自动拉起守护进程）")
    p.add_argument("profile_pos", nargs="?", help="profile 名称（默认 default）")
    p.add_argument("--url", help="打开后立即访问的地址")
    p.add_argument("--engine", choices=["camoufox", "chromium"], help="临时覆盖引擎")
    g = p.add_mutually_exclusive_group()
    g.add_argument("--headless", dest="headless", action="store_true", default=None, help="无头模式")
    g.add_argument("--headed", dest="headless", action="store_false", help="有头模式（默认）")
    p.add_argument("--proxy", help="代理：direct / auto / 代理池 id / 代理 URL；默认按 profile.proxy（null=直连）")
    p.add_argument("--fallback", choices=["off", "dallas"], help="已全局自动关闭 IP 回退；兼容保留该参数，传入 dallas 也会被规范化成 off")
    p.add_argument("--allow-local-file", dest="allow_local_file", action="store_true", help="显式允许打开本机 HTML 文件（file://；默认禁止，目录列举始终禁止）")
    p.add_argument("--ephemeral", action="store_true", help="临时 profile：不传名称时自动生成 eph_<随机>，close/空闲回收/daemon 重启时自动删除；显式已有持久 profile 会报 EPHEMERAL_PROFILE_EXISTS")
    p.add_argument("--no-snapshot", action="store_true", help="不返回首屏快照，只返回会话信息")
    p.add_argument("-p", "--profile", default=None, help=argparse.SUPPRESS)

    p = _add_profile_opt(sub.add_parser("close", help="关闭会话（浏览器进程退出，profile 数据保留）"))
    p.add_argument("--force", action="store_true", help="忽略验证/提交/跳转阶段保护，强制关闭会话")

    sub.add_parser("sessions", help="列出守护进程里的活动会话")
    sub.add_parser("status", help="查看守护进程状态")
    p = sub.add_parser("serve", help="前台运行守护进程（通常不需要手动执行）")
    p.add_argument("--port", type=int, default=int(os.environ.get("BK_PORT", "8765")))
    sub.add_parser("stop", help="停止守护进程并关闭所有浏览器")

    # --- 页面动作 ---
    p = _add_profile_opt(sub.add_parser("goto", help="打开网址（命中访问验证页时自动等待其通过，默认最多 12 秒）"))
    p.add_argument("url")
    p.add_argument("--wait-until", default="domcontentloaded", choices=["commit", "domcontentloaded", "load", "networkidle"])
    p.add_argument("--timeout", type=int, default=45000)
    p.add_argument("--challenge-wait", dest="challenge_wait", type=float, default=12.0,
                   help="命中访问挑战页时自动等待通过的秒数（默认 12；0=只探测不等待）")
    p.add_argument("--hydration-wait", dest="hydration_wait", type=float, default=3.5,
                   help="SPA 首屏正文为空时等待 hydration 的秒数（默认 3.5；0=不等待；普通有正文页面不额外等待）")
    p.add_argument("--allow-local-file", dest="allow_local_file", action="store_true", help="显式允许导航到本机 HTML 文件（file://；默认禁止）")

    # --- v1.9 运行模式 + 指纹自检 ---
    mp = sub.add_parser("mode", help="运行模式：eco(边缘节能) / lite(绿色轻量) / heavy(重型满配)")
    mps = mp.add_subparsers(dest="mode_cmd")
    mps.add_parser("show", help="查看当前模式与能力/取舍（默认）")
    mps.add_parser("list", help="列出三档模式")
    q = mps.add_parser("set", help="切换全局运行模式（写入 config/runtime.json）")
    q.add_argument("mode_value", choices=list(modes.MODE_ORDER))
    # v1.10 信任模式（默认关闭）：控制 Agent 可见回执/自动注入是否隐藏隐私
    tp = sub.add_parser("trust", help="信任模式（默认关闭）：不信任=隐藏全部隐私；on 后可自定义仍隐藏的类别")
    tps = tp.add_subparsers(dest="trust_cmd")
    tps.add_parser("show", help="查看当前信任模式、隐藏类别与来源（默认）")
    tps.add_parser("list", help="列出隐私类别")
    ton = tps.add_parser("on", help="开启信任模式（允许 Agent 接触密钥/隐私，便于调试）")
    ton.add_argument("--hide", default=None, help="仍要隐藏的类别，逗号分隔，如 personal,payment（默认不隐藏任何类别）")
    ton.add_argument("--reason", default="", help="开启原因（写入日志，便于审计）")
    tps.add_parser("off", help="关闭信任模式（恢复不信任：全部隐私类别隐藏）")
    tset = tps.add_parser("set", help="自定义仍要隐藏的类别（不改变开关状态）")
    tset.add_argument("--hide", required=True, help="要隐藏的类别，逗号分隔；传空字符串表示不隐藏任何类别")
    # v1.11 隐私引用库：LLM 只见 <bk:类型:格式头:h=加盐哈希>，真值只在运行时注入
    pp = sub.add_parser("privacy", help="隐私引用库：不信任时给 LLM 看「格式头+加盐哈希」，真值只在运行时注入")
    pps = pp.add_subparsers(dest="privacy_cmd")
    pps.add_parser("list", help="列出引用 token 与格式头（默认不显示原值）")
    pps.add_parser("status", help="查看隐私库状态与高级泄露防护占位钩子")
    pa = pps.add_parser("add", help="把一个隐私值加入隐私库（建议用 --value-env / --value-file / --value-stdin）")
    pa.add_argument("--type", default="secret", help="类型，如 api_key / password / email / cookie / personal（默认 secret）")
    pa.add_argument("--value-env", default=None, help="从环境变量读取原值（推荐，命令行不留明文）")
    pa.add_argument("--value-file", default=None, help="从 UTF-8 文件读取原值；'-' 表示 stdin")
    pa.add_argument("--value-stdin", action="store_true", help="从 stdin 读取原值")
    pa.add_argument("--fmt", default=None, help="LLM 可见格式头，如 sk-*** / ***@example.com（默认按类型推断）")
    pa.add_argument("--label", default="", help="备注标签，如 openai")
    pr = pps.add_parser("remove", help="按 token 或 hash 删除一个隐私项")
    pr.add_argument("ref")
    pi = pps.add_parser("inject", help="显式调用隐私库：把引用运行时注入到 fill/type 目标（不回显原值）")
    pi.add_argument("ref", help="完整 <bk:...> 引用或 hash")
    pi.add_argument("--target", required=True, help="目标元素 ref / CSS / text= / role=")
    pi.add_argument("--mode", choices=["fill", "type"], default="fill", help="注入方式：fill（默认）/ type（逐字节奏输入）")
    _add_profile_opt(pi)
    pc = pps.add_parser("clear", help="清空隐私库（需 --yes）")
    pc.add_argument("--yes", action="store_true", help="确认清空")
    # v1.12 本地偏好画像：只读本地日志白名单字段，不联网/不采集隐私
    pf = sub.add_parser("pref", aliases=["prefs"], help="本地偏好画像：从本地日志学习非隐私偏好（不联网，仅自己使用）")
    pfs = pf.add_subparsers(dest="pref_cmd")
    pfs.add_parser("status", help="查看本地偏好画像状态与免责声明（默认）")
    pfs_show = pfs.add_parser("show", help="查看本地偏好画像与建议（无画像时自动学习）")
    pfs_show.add_argument("--refresh", action="store_true", help="重新扫描本地日志后再展示")
    pfs_show.add_argument("--no-signals", action="store_true", help="不输出原始加权信号，只看偏好与建议")
    pfs_learn = pfs.add_parser("learn", help="扫描本地操作日志，生成/刷新非隐私偏好画像")
    pfs_learn.add_argument("--half-life", type=float, default=preferences.DEFAULT_HALF_LIFE_DAYS, help="frecency 半衰期（天，默认 14）")
    pfs_learn.add_argument("--window-days", type=float, default=preferences.DEFAULT_WINDOW_DAYS, help="统计窗口（天，默认 30）")
    pfs_learn.add_argument("--max-entries", type=int, default=preferences.DEFAULT_MAX_ENTRIES, help="最多扫描日志条数（默认 20000）")
    pfs_apply = pfs.add_parser("apply", help="按高置信偏好调整运行模式（默认 dry-run，加 --yes 才写入）")
    pfs_apply.add_argument("--mode", choices=list(modes.MODE_ORDER), default=None, help="显式指定要应用的运行模式")
    pfs_apply.add_argument("--yes", action="store_true", help="确认写入 config/runtime.json（仅修改运行模式）")
    pfs_export = pfs.add_parser("export", help="导出本地偏好画像 JSON（聚合计数，无隐私原文）")
    pfs_export.add_argument("--out", default=None, help="输出文件（默认 data/exports/preferences-时间.json）")
    pfs_reset = pfs.add_parser("reset", help="删除本地偏好画像文件（需 --yes）")
    pfs_reset.add_argument("--yes", action="store_true", help="确认删除 preferences.json")

    # v1.13 插件生态 + 本地优先插件市场（优先适配 agent gjb 现有工具/脚本生态）
    pl = sub.add_parser("plugin", aliases=["plugins", "market", "marketplace"],
                        help="插件生态与本地优先插件市场：搜索/安装/适配现有生态/启用/运行/钩子/社区注册表")
    pls = pl.add_subparsers(dest="plugin_cmd")
    pls.add_parser("status", help="插件生态状态：已装插件/生态适配器/市场索引/注册表/hooks 开关（默认）")
    q = pls.add_parser("list", help="列出插件（默认已安装+内置；--all 含生态适配器与市场条目）")
    q.add_argument("--all", action="store_true", help="包含现有生态适配器与市场/注册表条目")
    q.add_argument("--enabled", action="store_true", help="只看已启用")
    q.add_argument("--category", default=None, help="按分类过滤")
    q = pls.add_parser("search", help="搜索插件/生态适配器/市场（优先展示已适配的现有工具）")
    q.add_argument("query")
    q.add_argument("--category", default=None)
    q.add_argument("--tag", default=None)
    q.add_argument("--limit", type=int, default=15)
    q.add_argument("--no-ecosystem", action="store_true", help="不搜索 agent gjb 现有生态适配器")
    q = pls.add_parser("index", help="查看社区市场精选索引（本地 JSON，不联网）")
    q.add_argument("--category", default=None)
    q.add_argument("--out", default=None, help="导出索引到文件")
    q = pls.add_parser("info", help="查看插件/适配器详情、权限与入口")
    q.add_argument("id")
    q = pls.add_parser("install", help="安装/适配插件（本地目录/zip、市场 id、远程 URL；远程需 --yes；装后默认禁用）")
    q.add_argument("source", help="插件 id、本地目录/zip 或 URL")
    q.add_argument("--id", dest="pid", default=None, help="覆盖安装后的插件 id")
    q.add_argument("--yes", action="store_true", help="确认远程下载第三方代码")
    q.add_argument("--enable", action="store_true", help="安装后立即启用")
    q.add_argument("--force", action="store_true", help="覆盖已存在插件")
    q = pls.add_parser("remove", help="移除本地安装插件（需 --yes；内置示例改为禁用）")
    q.add_argument("id")
    q.add_argument("--yes", action="store_true")
    q = pls.add_parser("enable", help="启用插件/生态适配器")
    q.add_argument("id")
    q = pls.add_parser("disable", help="禁用插件/生态适配器")
    q.add_argument("id")
    q = pls.add_parser("run", help="运行已启用插件（参数放在 -- 后面；返回 JSON 包装 stdout/stderr）")
    q.add_argument("id")
    q.add_argument("--timeout", type=float, default=60)
    q.add_argument("--stdin", default=None, help="传给插件的 stdin 文本（JSON 字符串或 @文件路径）")
    q.add_argument("-p", "--profile", default=None, help="写入插件上下文的 profile 名（默认 default）")
    q.add_argument("args", nargs=argparse.REMAINDER, help="插件自己的参数（建议用 -- 分隔）")
    q = pls.add_parser("new", help="生成插件脚手架（plugin.json + main.py + README.md）")
    q.add_argument("id")
    q.add_argument("--kind", choices=["script", "hook"], default="script")
    q.add_argument("--category", default="utility")
    q.add_argument("--out", default=None, help="输出目录（默认 data/plugins/<id>）")
    q.add_argument("--description", default="")
    q.add_argument("--force", action="store_true")
    q = pls.add_parser("validate", help="校验插件目录/plugin.json（作者自检）")
    q.add_argument("path")
    pls.add_parser("doctor", help="插件健康检查（manifest/入口/权限/生态适配器）")
    q = pls.add_parser("hooks", help="hooks 自动触发总开关（默认关闭）")
    q.add_argument("state", nargs="?", choices=["show", "on", "off"], default="show")
    q = pls.add_parser("hook", help="手动触发某事件的所有 hook 插件（不依赖 hooks on）")
    q.add_argument("event", choices=list(plugins.HOOK_EVENTS))
    q.add_argument("--payload", default="{}", help="事件 JSON")
    q.add_argument("--timeout", type=float, default=5)
    q = pls.add_parser("registry", help="社区市场注册表（只拉 JSON 元数据，不执行/不安装代码）")
    q.add_argument("reg_cmd", nargs="?", choices=["list", "add", "remove", "update"], default="list")
    q.add_argument("url", nargs="?", default=None)
    q.add_argument("--update", action="store_true", help="add 后立即拉取")
    # v1.14：第三方浏览器生态（Chromium 扩展 + Userscripts）
    q = pls.add_parser("extension", aliases=["ext"], help="Chromium 扩展适配：list/discover/inspect/install/attach/detach")
    qs = q.add_subparsers(dest="ext_cmd", required=True)
    qq = qs.add_parser("list", help="已安装扩展插件 + 生态扩展；--browser 同时扫描本机 Chrome/Edge 扩展")
    qq.add_argument("--browser", action="store_true"); qq.add_argument("--limit", type=int, default=150)
    qq = qs.add_parser("discover", help="发现 agent gjb 生态扩展与本机已安装的 Chrome/Edge 扩展")
    qq.add_argument("--no-browser", action="store_true"); qq.add_argument("--limit", type=int, default=150)
    qq = qs.add_parser("inspect", help="只读查看扩展 manifest（名称/版本/权限/站点权限/内容脚本）")
    qq.add_argument("source", help="扩展目录/.zip/.crx 或扩展 id")
    qq = qs.add_parser("install", help="安装扩展为插件（本地目录/zip/crx、生态 id、chrome:extid；远程 URL 需 --yes）")
    qq.add_argument("source"); qq.add_argument("--id", dest="pid", default=None)
    qq.add_argument("--enable", action="store_true"); qq.add_argument("--force", action="store_true"); qq.add_argument("--yes", action="store_true")
    qq = qs.add_parser("attach", help="把已启用扩展挂到 profile（仅 chromium 引擎生效）")
    qq.add_argument("id"); qq.add_argument("-p", "--profile", default="default")
    qq = qs.add_parser("detach", help="从 profile 移除扩展")
    qq.add_argument("id"); qq.add_argument("-p", "--profile", default="default")
    q = pls.add_parser("userscript", aliases=["us"], help="Tampermonkey/Greasemonkey 用户脚本适配：list/discover/inspect/install/attach/detach")
    qs = q.add_subparsers(dest="us_cmd", required=True)
    qq = qs.add_parser("list", help="已安装用户脚本插件 + 生态内发现"); qq.add_argument("--no-ecosystem", action="store_true")
    qq = qs.add_parser("discover", help="扫描 agent gjb 工具目录已有 .user.js"); qq.add_argument("--limit", type=int, default=80)
    qq = qs.add_parser("inspect", help="只读解析 .user.js 元数据（@match/@run-at/@grant）"); qq.add_argument("path")
    qq = qs.add_parser("install", help="安装 .user.js 为插件（URL 需 --yes；装后默认禁用）")
    qq.add_argument("source"); qq.add_argument("--id", dest="pid", default=None)
    qq.add_argument("--enable", action="store_true"); qq.add_argument("--force", action="store_true"); qq.add_argument("--yes", action="store_true")
    qq = qs.add_parser("attach", help="把已启用用户脚本挂到 profile（打开会话时按 @match 自动注入）")
    qq.add_argument("id"); qq.add_argument("-p", "--profile", default="default")
    qq = qs.add_parser("detach", help="从 profile 移除用户脚本")
    qq.add_argument("id"); qq.add_argument("-p", "--profile", default="default")
    pls.add_parser("ecosystem", help="外部生态适配矩阵（能接什么、怎么接、已知边界）")

    # v1.15：统一管理系统 / 生态优化闭环 / 站点适配规则（解析与分发逻辑在 ecosystem/cli.py）
    from .ecosystem.cli import register as _register_ecosystem_cli
    _register_ecosystem_cli(sub)

    fp = sub.add_parser("fingerprint", aliases=["fp"], help="环境一致性自检：webdriver/UA/platform/locale/时区/Client Hints/WebGL")
    fps = fp.add_subparsers(dest="fp_cmd")
    _add_profile_opt(fps.add_parser("check", help="检查已打开会话的页面真实信号（默认）；自动记录摘要到本地健康历史")).add_argument(
        "--no-record", action="store_true", help="不写入本地指纹健康历史")
    _add_profile_opt(fps.add_parser("show", help="同 check"))
    q = _add_profile_opt(fps.add_parser("audit", help="v1.21：本机指纹检查 + 可选外部公开测试页审计（默认不联网；显式 --online 才访问）"))
    q.add_argument("--online", action="store_true", help="显式联网访问公开测试页（默认只做本地检查）")
    q.add_argument("--only", default=None, help="逗号分隔站点: sannysoft,creepjs,browserscan,browserleaks_webrtc,browserleaks_tls,deviceinfo 或 all")
    q.add_argument("--timeout", type=int, default=20, help="单站点加载超时秒数（5-60，默认 20）")

    # v1.22 提示词注入防护：不可信内容标记 + 隐藏/注入扫描 + 动作确认
    gp = sub.add_parser("guard", aliases=["pg"], help="提示词注入防护（v1.22）：不可信网页内容标记/扫描/动作确认")
    gps = gp.add_subparsers(dest="guard_cmd")
    _add_profile_opt(gps.add_parser("status", help="查看防护模式、当前页风险与会话 taint（默认）"))
    q = _add_profile_opt(gps.add_parser("scan", help="重新扫描当前页面可见/隐藏文本与注入信号"))
    q.add_argument("--max-text", type=int, default=None, help="最多扫描的可见文本字符数（缺省按运行模式：eco 1500 / lite 3000 / heavy 12000）")
    q = gps.add_parser("mode", help="设置防护模式：默认写全局 runtime.json；加 -p <profile> 只对该 profile 生效")
    q.add_argument("value", choices=list(prompt_guard.MODES))
    q.add_argument("-p", "--profile", default=None, help="只对该 profile 生效（不传则全局生效）")
    q = _add_profile_opt(gps.add_parser("reset", help="清除当前会话 taint 与历史告警（需 --yes）"))
    q.add_argument("--yes", action="store_true", help="确认清除")

    # v1.23 上下文效率：自动注入增量/全量/关闭
    cp = sub.add_parser("context", aliases=["ctx"], help="上下文效率（v1.23）：自动注入 delta（默认）/full/off")
    cps = cp.add_subparsers(dest="context_cmd")
    cps.add_parser("status", help="查看当前自动上下文注入模式（默认）")
    q = cps.add_parser("mode", help="设置自动上下文注入模式（写入 config/runtime.json）")
    q.add_argument("value", choices=list(session.CONTEXT_MODES))

    # v1.23 本机大结果句柄：读取分页文本
    rp = sub.add_parser("result", aliases=["res"], help="本地大结果句柄（v1.23）：get 分页读取 / list 列表")
    rps = rp.add_subparsers(dest="result_cmd")
    q = rps.add_parser("get", help="按 result_id 读取文本（支持 offset/max-chars 分页）")
    q.add_argument("result_id")
    q.add_argument("--offset", type=int, default=0)
    q.add_argument("--max-chars", type=int, default=8000)
    q = rps.add_parser("list", help="列出本机结果句柄（只读元数据）")
    q.add_argument("-n", "--limit", type=int, default=50)

    # v1.24：本地数据占用统计与安全清理（默认 dry-run，--yes 才删除）
    dp = sub.add_parser("data", help="本地数据占用与安全清理（v1.24）：status（默认）/ clean [--what ...] [--older-than DAYS] [--yes]")
    dps = dp.add_subparsers(dest="data_cmd")
    dps.add_parser("status", help="查看 data/ 各类数据占用（只读，不创建目录）")
    q = dps.add_parser("clean", help="清理过期的本地数据（默认 dry-run；加 --yes 才实际删除）")
    q.add_argument("--what", default="", help="清理类别，逗号分隔：results,journal,logs,screenshots,downloads,exports[,health,telemetry,dataset]；默认 results,journal,logs,screenshots,downloads,exports")
    q.add_argument("--older-than", type=float, default=14, help="只清理 N 天前的文件（默认 14；0 表示全部候选）")
    q.add_argument("--yes", action="store_true", help="确认删除（不加则仅 dry-run 预演）")
    q.add_argument("--dry-run", action="store_true", help="只预演不删除（默认行为）")

    # v1.16：引擎健康度 / 模式矩阵 / 指纹趋势（本地离线、只读摘要）
    en = sub.add_parser("engine", aliases=["eng"], help="引擎健康度与指纹趋势：health（默认）/ matrix / history")
    ens = en.add_subparsers(dest="engine_cmd")
    q = _add_profile_opt(ens.add_parser("health", help="评估当前模式/引擎可用性与指纹趋势（可 --check 现跑一次自检）"))
    q.add_argument("--check", action="store_true", help="先执行一次指纹自检并记录（需要已打开会话）")
    q.add_argument("--no-record", action="store_true", help="--check 时不写入健康历史")
    ens.add_parser("matrix", help="模式 × 引擎可用性矩阵（不伪造版本范围，以本机实测为准）")
    q = _add_profile_opt(ens.add_parser("history", help="查看本地指纹自检历史与趋势摘要"))
    q.add_argument("-n", "--limit", type=int, default=20, help="最多返回多少条（默认 20）")

    # v1.16：不可逆动作确认刹车（独立第二次确认，换取一次性 confirm_token）
    cf = sub.add_parser("confirm", help="确认不可逆动作：bk confirm <confirm_id> --yes；--list 查看待确认项")
    cf.add_argument("confirm_id", nargs="?", help="CONFIRMATION_REQUIRED 回执里的 confirm_id")
    cf.add_argument("--yes", action="store_true", help="显式确认（缺少则拒绝，不做默认同意）")
    cf.add_argument("--list", action="store_true", help="列出待确认项")
    cf.add_argument("--clear", action="store_true", help="清空本地待确认项与未使用 token")

    # v1.17：本地策略遥测（默认关闭、纯本地、无上传；显式 on 才采集）
    tp = sub.add_parser("telemetry", aliases=["tele"],
                        help="本地策略遥测（默认关闭）：status / on / off / report / clear")
    tps = tp.add_subparsers(dest="telemetry_cmd")
    tps.add_parser("status", help="查看遥测开关、隐私契约与本地文件状态（默认）")
    tps.add_parser("on", help="显式开启本地紧凑遥测（只写本机，不联网、不上传）")
    tps.add_parser("off", help="关闭遥测采集（保留已有本地遥测文件）")
    q = tps.add_parser("report", help="生成本地策略遥测报告：效率/失败码/站点规则失效候选/指纹趋势")
    q.add_argument("--days", type=int, default=telemetry.DEFAULT_DAYS,
                   help=f"统计最近多少天（默认 {telemetry.DEFAULT_DAYS}，1–{telemetry.MAX_DAYS}）")
    q = tps.add_parser("clear", help="清理本地遥测事件（必须 --yes）")
    q.add_argument("--yes", action="store_true", help="显式确认清理本地遥测事件")

    # v1.28：默认本地、捕获前隐私消除的全量采集（网络/站点技术/命令细节）
    dp = sub.add_parser("dataset", aliases=["ds"],
                        help="全量本地数据采集（v1.28）：status / on / off / probe / clean / export / upload / list / clear")
    dsps = dp.add_subparsers(dest="dataset_cmd")
    dsps.add_parser("status", help="查看采集开关、隐私契约、本地记录数与路径（默认）")
    dsps.add_parser("on", help="开启本地全量采集（仅写本机，不自动联网/上传）")
    dsps.add_parser("off", help="关闭本地全量采集（保留已有本地记录）")
    q = dsps.add_parser("probe", help="探测 URL 的网络细节（DNS/TCP/TLS/TTFB/带宽）与站点技术细节，并本地落盘")
    q.add_argument("url")
    q.add_argument("--samples", type=int, default=dataset.DEFAULT_PROBE_SAMPLES, help="TCP 连接延迟采样次数（1–5，默认 3）")
    q.add_argument("--max-bytes", type=int, default=dataset.DEFAULT_PROBE_MAX_BYTES, help="响应体最多读取字节（用于结构分析，不保存正文）")
    q.add_argument("--bandwidth-bytes", type=int, default=dataset.DEFAULT_BANDWIDTH_BYTES,
                   help="带宽采样最多读取字节（默认 131072；0=跳过带宽采样）")
    q.add_argument("--timeout", type=float, default=dataset.DEFAULT_TIMEOUT, help="单次网络超时秒数（默认 10）")
    q.add_argument("--no-record", action="store_true", help="只探测不写入本地 dataset")
    q = dsps.add_parser("clean", help="确定性清洗本地 records：时间粗化、隐私审计、生成 clean/records.jsonl 与 summary.json")
    q.add_argument("--share", action="store_true", help="同时按分享模式清洗（域名哈希化）")
    q.add_argument("--limit", type=int, default=None, help="只处理最近 N 条")
    q = dsps.add_parser("export", help="生成可上传的隐私安全分享包（默认 share 模式）")
    q.add_argument("--out", default=None, help="输出目录（默认 data/dataset/exports/dataset-<UTC时间>）")
    q.add_argument("--limit", type=int, default=None, help="只导出最近 N 条")
    q.add_argument("--local", action="store_true", help="不哈希域名（仅供本地分析，产物不可上传）")
    q.add_argument("--llm", action="store_true", help="可选：用 BK_DATASET_LLM_URL 的免费免密钥模型给已脱敏站点特征加固定词表标签")
    q.add_argument("--repo", default=None, help="附带生成 gh release 上传命令提示（不自动上传）")
    q = dsps.add_parser("upload", help="把 share_safe 导出包上传到 GitHub Release（默认 dry-run，--yes 才执行 gh）")
    q.add_argument("--file", required=True, help="bk dataset export 生成的目录")
    q.add_argument("--repo", required=True, help="GitHub 仓库 owner/name")
    q.add_argument("--tag", default=None, help="Release tag（默认用导出目录名）")
    q.add_argument("--yes", action="store_true", help="显式确认调用 gh 上传")
    q = dsps.add_parser("list", help="查看本地最近记录")
    q.add_argument("-n", "--limit", type=int, default=20)
    q.add_argument("--kind", choices=["probe", "command", "cli"], default=None)
    q = dsps.add_parser("clear", help="清理本地 dataset 记录与导出（保留 config.json；必须 --yes）")
    q.add_argument("--yes", action="store_true", help="显式确认清理")

    # v1.31：拟人度评分（实验性）：最严合集分 + 原始来源标注 + 日常操作分
    hp = sub.add_parser("humanity", aliases=["hl"],
                        help="拟人度评分【实验性】：strict 最严合集 / sources 原始来源标注 / daily 日常操作分")
    hsps = hp.add_subparsers(dest="humanity_cmd")
    hsps.add_parser("status", help="查看拟人度评分状态、阈值与隐私契约（默认）")
    q = hsps.add_parser("score", aliases=["show"], help="查看当前三组分数（本地真实事件计算；不触发告警状态）")
    q.add_argument("-p", "--profile", default=None, help="只统计该 profile 的事件")
    q.add_argument("--url", default=None, help="当前页面 URL（用于站点特化键；不落盘路径/查询串）")
    q.add_argument("--host", default=None, help="显式指定站点（如 example.com；IP/内网会哈希）")
    hsps.add_parser("on", help="开启拟人度本地事件采集/打分")
    hsps.add_parser("off", help="关闭拟人度本地事件采集/打分（保留已有数据）")
    q = hsps.add_parser("clear", help="清理本地拟人度事件与状态（必须 --yes）")
    q.add_argument("--yes", action="store_true")

    # v1.29：实验性传统机器学习文本工具链 TextML（六项能力，全部本地 CPU，可选第三方后端）
    tp = sub.add_parser("textml", aliases=["tml"],
                        help="TextML【实验性】：tfidf / fasttext / tabular / ner / bm25 / vw 传统机器学习文本工具链")
    tsps = tp.add_subparsers(dest="textml_cmd")
    tsps.add_parser("status", help="查看 TextML 状态、内置/可选后端与六项能力（默认）")
    tsps.add_parser("list", help="列出本地已训练的模型与 BM25 索引")
    q = tsps.add_parser("clear", help="清理本地 data/textml 下模型与索引（必须 --yes）")
    q.add_argument("--yes", action="store_true", help="显式确认清理")

    def _add_train_common(pp, name_default):
        pp.add_argument("--data", required=True, help="训练数据文件（JSONL；具体字段见 docs/TEXTML.md）")
        pp.add_argument("--name", default=name_default, help="模型名（默认 %s）" % name_default)

    def _add_pred_common(pp, name_default):
        pp.add_argument("--name", default=name_default, help="模型名（默认 %s）" % name_default)
        pp.add_argument("--text", action="append", default=None, help="待预测文本，可重复；- 表示从 stdin 读")
        pp.add_argument("--file", default=None, help="批量预测文件：JSONL（每行 {text,...}）或纯文本每行一条")

    # 1) TF-IDF + 线性分类
    q = tsps.add_parser("tfidf", help="【实验性】TF-IDF（词+字符 n-gram）+ 线性 softmax 分类器")
    qa = q.add_subparsers(dest="textml_action", required=True)
    qq = qa.add_parser("train", help="训练 TF-IDF 线性分类器")
    _add_train_common(qq, "tfidf")
    qq.add_argument("--backend", default="auto", choices=["auto", "builtin", "sklearn"])
    qq.add_argument("--epochs", type=int, default=30)
    qq.add_argument("--lr", type=float, default=0.5)
    qq.add_argument("--l2", type=float, default=1e-4)
    qq.add_argument("--min-df", type=int, default=1)
    qq.add_argument("--max-features", type=int, default=textml.DEFAULT_MAX_FEATURES)
    qq.add_argument("--char-ngrams", default="2,3", help="字符 n-gram 长度，逗号分隔（默认 2,3；范围 1-8）")
    qq.add_argument("--no-word", dest="include_word", action="store_false", default=True, help="只用字符 n-gram")
    qq.add_argument("--jieba", dest="use_jieba", action="store_true", help="可选 jieba 中文分词（缺失自动回退）")
    qq.add_argument("--test-ratio", type=float, default=0.0, help="留出评估比例（0=不切分，仅报训练集指标）")
    qq.add_argument("--seed", type=int, default=42)
    qq = qa.add_parser("predict", help="用 TF-IDF 模型预测文本类别")
    _add_pred_common(qq, "tfidf")

    # 2) fastText 适配器
    q = tsps.add_parser("fasttext", help="【实验性】fastText 监督分类（缺失时回退内置 hashed n-gram 线性模型）")
    qa = q.add_subparsers(dest="textml_action", required=True)
    qq = qa.add_parser("train", help="训练 fastText 或内置回退分类器")
    _add_train_common(qq, "fasttext")
    qq.add_argument("--backend", default="auto", choices=["auto", "fasttext", "builtin"])
    qq.add_argument("--epoch", type=int, default=5)
    qq.add_argument("--epochs", type=int, default=20, help="内置回退训练轮数/或 fastText epoch 参考")
    qq.add_argument("--lr", type=float, default=0.1)
    qq.add_argument("--word-ngrams", type=int, default=2)
    qq.add_argument("--dim", type=int, default=16)
    qq.add_argument("--nbits", type=int, default=14)
    qq.add_argument("--seed", type=int, default=42)
    qq = qa.add_parser("predict", help="预测文本类别")
    _add_pred_common(qq, "fasttext")

    # 3) 文本 + 结构化特征融合
    q = tsps.add_parser("tabular", help="【实验性】文本 TF-IDF + 结构化/枚举特征融合线性分类")
    qa = q.add_subparsers(dest="textml_action", required=True)
    qq = qa.add_parser("train", help="训练文本+特征融合模型")
    _add_train_common(qq, "tabular")
    qq.add_argument("--backend", default="auto", choices=["auto", "builtin", "linear", "catboost", "lightgbm"])
    qq.add_argument("--epochs", type=int, default=40)
    qq.add_argument("--lr", type=float, default=0.5)
    qq.add_argument("--l2", type=float, default=1e-4)
    qq.add_argument("--max-features", type=int, default=textml.DEFAULT_MAX_FEATURES)
    qq.add_argument("--char-ngrams", default="2,3")
    qq.add_argument("--jieba", dest="use_jieba", action="store_true")
    qq.add_argument("--test-ratio", type=float, default=0.0)
    qq.add_argument("--seed", type=int, default=42)
    qq = qa.add_parser("predict", help="用文本+特征融合模型预测")
    _add_pred_common(qq, "tabular")
    qq.add_argument("--features", default=None, help="配合单个 --text 的结构化特征 JSON 对象")

    # 4) 序列标注 / NER
    q = tsps.add_parser("ner", help="【实验性】结构化感知机序列标注/NER（BIO + Viterbi）")
    qa = q.add_subparsers(dest="textml_action", required=True)
    qq = qa.add_parser("train", help="训练 NER 序列标注器（JSONL tokens/labels）")
    _add_train_common(qq, "ner")
    qq.add_argument("--backend", default="auto", choices=["auto", "builtin", "crf"])
    qq.add_argument("--epochs", type=int, default=12)
    qq.add_argument("--seed", type=int, default=42)
    qq = qa.add_parser("tag", help="对文本做 NER 标注")
    _add_pred_common(qq, "ner")

    # 5) BM25 检索
    q = tsps.add_parser("bm25", help="【实验性】本地 BM25 索引与检索")
    qa = q.add_subparsers(dest="textml_action", required=True)
    qq = qa.add_parser("index", help="构建 BM25 索引（JSONL {id,text} 或纯文本每行一篇）")
    qq.add_argument("--data", required=True)
    qq.add_argument("--name", default="bm25")
    qq.add_argument("--k1", type=float, default=1.5)
    qq.add_argument("--b", type=float, default=0.75)
    qq.add_argument("--char-ngrams", default="2,3")
    qq.add_argument("--jieba", action="store_true")
    qq = qa.add_parser("search", help="BM25 检索")
    qq.add_argument("--name", default="bm25")
    qq.add_argument("--query", required=True)
    qq.add_argument("--top-k", type=int, default=5)

    # 6) Vowpal Wabbit 在线学习
    q = tsps.add_parser("vw", help="【实验性】Vowpal Wabbit 在线学习（缺失时回退内置 hashing-trick 线性模型）")
    qa = q.add_subparsers(dest="textml_action", required=True)
    qq = qa.add_parser("train", help="训练 VW 或内置回退在线模型")
    _add_train_common(qq, "vw")
    qq.add_argument("--backend", default="auto", choices=["auto", "vw", "vowpalwabbit", "builtin"])
    qq.add_argument("--epochs", type=int, default=10)
    qq.add_argument("--lr", type=float, default=0.1)
    qq.add_argument("--nbits", type=int, default=14)
    qq.add_argument("--seed", type=int, default=42)
    qq = qa.add_parser("predict", help="预测文本类别")
    _add_pred_common(qq, "vw")

    p = _add_profile_opt(sub.add_parser("snap", help="获取页面快照（带 ref 的可交互元素 + 正文）"))
    p.add_argument("--max-refs", type=int, default=None, help="最多返回交互元素数（默认按运行模式：eco 40 / lite 120 / heavy 400；显式传值只能收紧）")
    p.add_argument("--max-text", type=int, default=None, help="正文最大字符数（默认按运行模式：eco 1500 / lite 3000 / heavy 12000；显式传值只能收紧）")
    p.add_argument("--no-text", action="store_true")
    p.add_argument("--ax", action="store_true", help="同时附带无障碍树（role/name 语义骨架，给 AI 省 token）")
    p.add_argument("--max-ax-nodes", type=int, default=80, help="--ax 时最多返回的无障碍节点数")
    p.add_argument("--text-offset", type=int, default=0, help="正文分页起始字符偏移（v1.23；配合 next_text_offset 继续读）")

    p = _add_profile_opt(sub.add_parser("click", help="点击元素（target 支持 e1 / CSS / text= / role= / xpath=）"))
    p.add_argument("target")
    p.add_argument("--button", default="left", choices=["left", "right", "middle"])
    p.add_argument("--count", type=int, default=1)
    _add_confirm_opts(p)

    p = _add_profile_opt(sub.add_parser("hover", help="悬停元素（触发 hover 菜单/提示）"))
    p.add_argument("target")

    p = _add_profile_opt(sub.add_parser("hold", help="长按元素指定毫秒（Press and Hold 验证/长按按钮，通用动作）"))
    p.add_argument("target")
    p.add_argument("--ms", type=int, default=5000, help="按住毫秒数（默认 5000）")
    p.add_argument("--button", default="left", choices=["left", "right", "middle"])
    p.add_argument("--no-jitter", action="store_true", help="按住期间不做微抖动")
    _add_confirm_opts(p)

    p = _add_profile_opt(sub.add_parser("drag", help="通用拖拽：源元素/坐标拖到目标元素/坐标/偏移"))
    p.add_argument("source", nargs="?", help="源元素 ref/CSS/text=/role=，或配合 --from-x/--from-y 省略")
    p.add_argument("dest", nargs="?", help="目标元素 ref/CSS/text=/role=（可选）")
    p.add_argument("--to-target", dest="to_target", help="目标元素（未给位置参数 dest 时使用）")
    p.add_argument("--to-x", type=float, help="目标页面 x 坐标（与 --to-y 配对）")
    p.add_argument("--to-y", type=float, help="目标页面 y 坐标（与 --to-x 配对）")
    p.add_argument("--from-x", type=float, help="源页面 x 坐标（与 --from-y 配对，可替代 source）")
    p.add_argument("--from-y", type=float, help="源页面 y 坐标")
    p.add_argument("--dx", type=float, help="相对源点水平偏移")
    p.add_argument("--dy", type=float, help="相对源点垂直偏移")
    p.add_argument("--steps", type=int, help="移动步数（越多越平滑）")
    p.add_argument("--duration-ms", type=int, help="移动轨迹总耗时毫秒（可选）")
    p.add_argument("--button", default="left", choices=["left", "right", "middle"])
    p.add_argument("--no-jitter", action="store_true", help="关闭轻微弧线/抖动")
    _add_confirm_opts(p)

    p = _add_profile_opt(sub.add_parser("phase", help="探测当前会话阶段（challenge / submitting / navigating / downloading / idle）"))

    p = _add_profile_opt(sub.add_parser("select", help="下拉框选择：按 value / --label 可见文字 / --index 下标"))
    p.add_argument("target")
    p.add_argument("values", nargs="+")
    p.add_argument("--label", action="store_true", help="按选项可见文字选择")
    p.add_argument("--index", action="store_true", help="按选项下标选择")
    _add_confirm_opts(p)

    p = _add_profile_opt(sub.add_parser("upload", help="给 file input 设置上传文件（可多个；target 可用 ref 或 CSS）"))
    p.add_argument("target")
    p.add_argument("files", nargs="+")
    _add_confirm_opts(p)

    p = _add_profile_opt(sub.add_parser("fill", help="直接填充输入框（快）"))
    p.add_argument("target")
    p.add_argument("value")

    p = _add_profile_opt(sub.add_parser("type", help="逐字节奏输入（较慢，适合登录/安全校验步骤）"))
    p.add_argument("target")
    p.add_argument("text")

    p = _add_profile_opt(sub.add_parser("press", help="按键，如 Enter / Control+A"))
    p.add_argument("key")
    _add_confirm_opts(p)

    p = _add_profile_opt(sub.add_parser("scroll", help="平滑滚动"))
    p.add_argument("--direction", default="down", choices=["down", "up"])
    p.add_argument("--amount", type=int, default=600)

    p = _add_profile_opt(sub.add_parser("text", help="读取页面正文文本（支持 --offset 分页；大文本自动存 result_id）"))
    p.add_argument("--max-chars", type=int, default=8000)
    p.add_argument("--offset", type=int, default=0, help="起始字符偏移（配合 next_offset 翻页）")
    p.add_argument("--no-save", dest="save", action="store_false", help="不把完整正文写入本机 data/results 结果句柄")

    p = _add_profile_opt(sub.add_parser("eval", help="执行 JS 表达式；脚本含括号/竖线等特殊字符时用 --file 或 - 从 stdin 读，避免 Windows 命令行转义"))
    p.add_argument("script", nargs="?", help="JS 表达式（与 --file 二选一）")
    p.add_argument("--file", "-f", dest="script_file", help="从 UTF-8 文件读取 JS 脚本；'-' 表示从标准输入读")
    _add_confirm_opts(p)

    p = _add_profile_opt(sub.add_parser("wait-clear", help="等待访问验证页（Cloudflare 盾等）自动通过；超时会建议换新 profile"))
    p.add_argument("--timeout", type=float, default=25, help="最长等待秒数（默认 25，上限 120）")
    p.add_argument("--interval", type=float, default=2.0, help="轮询间隔秒数（默认 2）")

    p = _add_profile_opt(sub.add_parser("shot", help="截图"))
    p.add_argument("path", nargs="?")
    p.add_argument("--full", action="store_true", help="整页截图")

    p = _add_profile_opt(sub.add_parser("tabs", help="标签页管理：list / new / switch / close"))
    p.add_argument("action", nargs="?", default="list", choices=["list", "new", "switch", "close"])
    p.add_argument("--index", type=int, default=0)
    p.add_argument("--url")

    p = _add_profile_opt(sub.add_parser("back", help="后退"))
    p = _add_profile_opt(sub.add_parser("forward", help="前进"))
    p = _add_profile_opt(sub.add_parser("reload", help="刷新"))

    p = _add_profile_opt(sub.add_parser("wait", help="等待：秒数 / 选择器 / 文本"))
    p.add_argument("--seconds", type=float)
    p.add_argument("--selector")
    p.add_argument("--text")
    p.add_argument("--timeout", type=int, default=30000)

    p = _add_profile_opt(sub.add_parser("dialog", help="弹窗策略与记录：--mode accept|dismiss、--prompt-text、--clear"))
    p.add_argument("--mode", choices=["accept", "dismiss"])
    p.add_argument("--prompt-text")
    p.add_argument("--clear", action="store_true")

    p = _add_profile_opt(sub.add_parser("downloads", help="查看下载记录（落盘在 data\\downloads\\<profile>\\）"))
    p.add_argument("--wait", type=float, default=0, help="等待进行中的下载完成的最长秒数")

    p = _add_profile_opt(sub.add_parser("netlog", help="查看本会话的网络请求记录"))
    p.add_argument("--limit", type=int, default=100)
    p.add_argument("--filter", help="URL 子串过滤")
    p.add_argument("--resource-type", dest="resource_type", help="资源类型过滤：document/script/xhr/fetch/image/stylesheet...")
    p.add_argument("--clear", action="store_true", help="读取后清空记录")

    p = _add_profile_opt(sub.add_parser("cookies", help="Cookie：get（默认）/ set NAME VALUE --url URL / clear"))
    p.add_argument("cookie_action", nargs="?", default="get", choices=["get", "set", "clear"])
    p.add_argument("name", nargs="?")
    p.add_argument("value", nargs="?")
    p.add_argument("--url", action="append", dest="urls", help="URL（get 可多次过滤；set 用 --url 指定归属，如 https://example.com）")
    p.add_argument("--domain", help="set 时按 domain 设置（path 默认 /）")
    p.add_argument("--path", dest="cookie_path")
    p.add_argument("--http-only", action="store_true", default=None)
    p.add_argument("--secure", action="store_true", default=None)

    # --- 验证码（验证码辅助服务：超级鹰免费 + YesCaptcha） ---
    p = _add_profile_opt(sub.add_parser("captcha", help="验证码辅助服务：scan 检测（不扣点）/ solve 出 token 并注入（YesCaptcha）/ image 图片识别并可选填入（默认先试超级鹰免费接口，失败回退 YesCaptcha）"))
    p.add_argument("action", nargs="?", default="scan", choices=["scan", "solve", "image"])
    p.add_argument("--type", dest="captcha_type", default="auto",
                   choices=["auto", "recaptcha_v2", "recaptcha_v2_enterprise", "recaptcha_v3", "recaptcha_v3_enterprise", "hcaptcha", "turnstile", "cloudflare"])
    p.add_argument("--provider", default="auto", choices=["auto", "chaojiying", "yescaptcha"],
                   help="验证码辅助服务选择：auto（默认，image 先试超级鹰免费再回退 YesCaptcha）/ chaojiying（只用超级鹰免费）/ yescaptcha（只用 YesCaptcha）")
    p.add_argument("--kind", default="8", choices=["8", "6", "9"],
                   help="超级鹰免费接口类型：8 中英数（默认）/ 6 计算题 / 9 字块图形块定位")
    p.add_argument("--sitekey")
    p.add_argument("--url", help="覆盖 websiteURL（默认当前页面 URL）")
    p.add_argument("--page-action", dest="page_action", help="reCAPTCHA v3 的 action")
    p.add_argument("--invisible", action="store_true", default=None)
    p.add_argument("--proxy", help="Cloudflare 5 秒盾任务用的公网代理 URL（不填则尝试会话代理）")
    p.add_argument("--task-type", dest="task_type", help="直接指定 YesCaptcha 原始任务类型，如 TurnstileTaskProxylessLite")
    p.add_argument("--timeout", type=float, default=170, help="识别/轮询超时秒数（YesCaptcha 上限 210）")
    p.add_argument("--no-inject", dest="no_inject", action="store_true", help="只返回结果不注入页面")
    p.add_argument("--target", help="image 动作：图片元素的 ref 或 CSS 选择器")
    p.add_argument("--fill", dest="fill_target", help="image 动作：识别后填入的输入框 ref 或选择器")

    # --- 登录态 ---
    p = _add_profile_opt(sub.add_parser("export-state", help="导出登录态（cookies + localStorage）为 JSON"))
    p.add_argument("path", nargs="?")
    p = _add_profile_opt(sub.add_parser("import-state", help="导入登录态 JSON 到当前 profile"))
    p.add_argument("path")
    p = _add_profile_opt(sub.add_parser("export-cookies", help="导出 cookies：netscape(cookies.txt) 或 header"))
    p.add_argument("path", nargs="?")
    p.add_argument("--format", default="netscape", choices=["netscape", "header"])

    # --- v1.7：体感 / 注入 / 无障碍树 / 自适应定位 ---
    _add_profile_opt(sub.add_parser("ack", help="确认环境关键变更并解除自动刹车（恢复会话，刷新环境基线）"))

    p = _add_profile_opt(sub.add_parser("inject", help="暂存注入：stage 暂存 cookie/localStorage/init_script → 下一动作自动应用；list/drop/clear 管理"))
    p.add_argument("inject_action", nargs="?", default="stage", choices=["stage", "list", "drop", "clear"])
    p.add_argument("--cookie", action="append", default=[], metavar="NAME=VALUE", help="可多次；值写 env:变量名 表示运行时从环境变量取（密钥不落回执）")
    p.add_argument("--storage", action="append", default=[], metavar="KEY=VALUE", help="localStorage 键值，可多次")
    p.add_argument("--init-script", action="append", default=[], metavar="JS|@文件", help="文档启动即执行的脚本；@路径 从文件读")
    p.add_argument("--url", default=None, help="cookie 绑定 URL（默认当前页面 URL）")
    p.add_argument("--domain", default=None, help="cookie 绑定域名（替代 --url）")
    p.add_argument("--cookie-url", default=None, help="仅 cookie 用 URL")
    p.add_argument("--index", type=int, default=None, help="drop 时删除第几条（0 起，负数从后数）")

    p = _add_profile_opt(sub.add_parser("ax", help="读取无障碍树（Chromium 走 CDP Accessibility.getFullAXTree；其他引擎回退 DOM/ARIA 语义树）"))
    p.add_argument("--max-nodes", type=int, default=200)

    p = _add_profile_opt(sub.add_parser("adapt", help="Scrapling 自适应定位：save 存元素特征 / relocate 按特征找回（带评分与置信度）/ list / forget 管理特征库"))
    p.add_argument("adapt_action", choices=["save", "relocate", "list", "forget"])
    p.add_argument("selector", nargs="?", default=None, help="CSS（'#login-btn'）或 XPath（'xpath=//button'）；可省略：list 不需要，forget 可用 --all/--domain")
    p.add_argument("--id", dest="identifier", default=None, help="特征存档 ID（默认同 selector）")
    p.add_argument("--kind", choices=["css", "xpath"], default=None, help="选择器类型（默认按 selector 前缀自动判断）")
    p.add_argument("--percentage", type=int, default=30, help="relocate 匹配阈值百分比（默认 30）")
    p.add_argument("--refresh", action="store_true", help="relocate 成功后顺便刷新特征库（存回新元素特征）")
    p.add_argument("--limit", type=int, default=50, help="list 最多返回条数")
    p.add_argument("--all", action="store_true", help="forget 时清空整个特征库")
    p.add_argument("--domain", default=None, help="forget 时按域名（如 127.0.0.1 或 example.com）删除")

    p = _add_profile_opt(sub.add_parser("extract", help="Scrapling 结构化提取（当前打开页面）：--css / --xpath / --text / --regex / --similar"))
    p.add_argument("--css", default=None, help="CSS 选择器，如 '#list li'")
    p.add_argument("--xpath", default=None, help="XPath 选择器")
    p.add_argument("--text", default=None, help="按可见文本找元素（partial 包含匹配）")
    p.add_argument("--regex", default=None, help="按文本正则找元素，如 '¥\\d+'")
    p.add_argument("--similar", default=None, help="以首个匹配该 CSS 的元素为样本，找结构相似的元素（适合列表/卡片）")
    p.add_argument("--threshold", type=float, default=0.3, help="--similar 的相似度阈值（0~1，默认 0.3）")
    p.add_argument("--match-text", action="store_true", help="--similar 时同时比较文本")
    p.add_argument("--limit", type=int, default=50, help="最多返回条数（上限 200）")
    p.add_argument("--include-html", action="store_true", help="每项附带 html 片段（默认只给 tag/text/attrs/css/xpath）")

    p = sub.add_parser("fetch", help="抓取（无需 open）：默认 Scrapling Fetcher 纯 HTTP；--engine lightpanda 用外部 Lightpanda 执行 JS 后抓 HTML（只读/无渲染，不随包分发）")
    p.add_argument("url")
    p.add_argument("--engine", choices=["http", "lightpanda"], default="http",
                   help="抓取后端：http=默认 Scrapling Fetcher(curl_cffi)；lightpanda=外部 Lightpanda（仅 GET 只读、执行 JS、无渲染/截图/登录态；需自行安装并设 BK_LIGHTPANDA_BIN）")
    p.add_argument("--method", default="GET", choices=["GET", "POST", "PUT", "DELETE"], help="默认 GET（lightpanda 仅支持 GET）")
    p.add_argument("--impersonate", default="chrome", help="TLS/UA 指纹（默认 chrome；可 chrome124 / safari 等；仅 http 引擎）")
    p.add_argument("--proxy", default=None, help="单个代理 URL，如 http://user:pass@host:port")
    p.add_argument("--timeout", type=float, default=25, help="请求/子进程超时秒数")
    p.add_argument("--wait-until", choices=["load", "domcontentloaded", "networkidle", "done"], default=None,
                   help="仅 lightpanda：等待事件，默认 done")
    p.add_argument("--wait-ms", type=int, default=None, help="仅 lightpanda：最长等待毫秒（默认 5000，范围 100-60000）")
    p.add_argument("--obey-robots", action="store_true", help="仅 lightpanda：抓取前读取并遵守目标站 robots.txt（默认关）")
    p.add_argument("--header", action="append", default=[], metavar="K: V", help="附加请求头，可多次")
    p.add_argument("--param", action="append", default=[], metavar="K=V", help="URL 查询参数，可多次")
    p.add_argument("--data", default=None, help="POST/PUT 表单 body（字符串，如 a=1&b=2）")
    p.add_argument("--json", dest="json_body", default=None, help="POST/PUT JSON body（JSON 字符串）")
    p.add_argument("--out", default=None, help="把 HTML 存到该文件")
    p.add_argument("--extract-css", action="append", default=[], help="抓完顺手提取（可多次）")
    p.add_argument("--extract-xpath", action="append", default=[], help="抓完顺手按 XPath 提取（可多次）")
    p.add_argument("--extract-text", action="append", default=[], help="抓完顺手按文本提取（可多次）")
    p.add_argument("--extract-regex", action="append", default=[], help="抓完顺手按正则提取（可多次）")
    p.add_argument("--limit", type=int, default=30, help="每项提取最多返回条数")
    p.add_argument("--show-html", action="store_true", help="回执里带 html 预览（默认不返回，避免刷屏）")
    p.add_argument("--max-chars", type=int, default=20000, help="--show-html 时最多返回字符数")

    # --- v1.8.0 下载工具（包装 agent gjb 的 yt-dlp/bbdown/lux/gallery-dl/xhs/N_m3u8DL-RE/streamlink/aria2） ---
    p = sub.add_parser("download", aliases=["dl"],
                       help="下载：视频/图库/小红书/流/直播/直链磁力（agent gjb 下载工具统一包装；auto 按 URL 路由；sniff 嗅探已打开页面资源）")
    p.add_argument("mode", nargs="?", default="auto",
                   help="auto（默认，按 URL 路由）/ video(media) / info / gallery / xhs / stream / record / watch / file / sniff / probe（本地文件格式探测）/ caps / doctor")
    p.add_argument("urls", nargs="*", help="下载链接（xhs 可多个；其余一次一个；也可省略 url 直接 bk download <url>）")
    p.add_argument("-p", "--profile", default=None, help="借用该 profile 的代理/日志标记（sniff 时默认 default）；登录态复用默认关闭，加 --use-cookies 才导出该已打开会话的 cookies")
    p.add_argument("--use-cookies", action="store_true", help="配合 -p：从该已打开的浏览器会话导出 cookies 复用登录态（默认关闭；需先 bk open -p P）")
    p.add_argument("--cookies", default=None, help="Netscape cookies.txt 路径（显式传入优先于 --use-cookies）")
    p.add_argument("--cookie", default=None, help="Cookie 字符串（BBDown / 小红书 / stream / file 用），如 SESSDATA=...; bili_jct=...")
    p.add_argument("--no-cookies", action="store_true", help="配合 -p：强制不复用 cookies（默认即关闭；与 --use-cookies 同给时以 --no-cookies 为准）")
    p.add_argument("--kind", default=None, help="sniff 过滤资源类型：stream / video / audio / image / file / page / media / any")
    p.add_argument("--all", action="store_true", help="sniff：包含低置信/失败/分片/小图等默认被过滤的项")
    p.add_argument("--limit", type=int, default=None, help="sniff：最多返回 N 个候选（默认 30）")
    p.add_argument("--download", action="store_true", help="sniff：嗅探后直接下载候选资源（默认第 1 个，可配 --pick / --candidate）")
    p.add_argument("--pick", type=int, default=None, help="sniff：选择第 N 个候选下载（rank 从 1 开始；隐含 --download）")
    p.add_argument("--candidate", default=None, help="sniff：按候选 id（8 位）或前缀下载（比 --pick 稳定；隐含 --download）")
    p.add_argument("--proxy", default=None, help="代理：direct / auto / label:渠道 / id:节点 / 显式 URL（默认：带 -p 且 profile 配了代理则按 profile，否则直连）")
    p.add_argument("--out", default=None, help="输出目录（默认 data\\downloads\\tool\\<时间戳>；默认禁止越出下载目录）")
    p.add_argument("--allow-outside", action="store_true", help="显式允许 --out 写到 data\\downloads 之外（默认拒绝）")
    p.add_argument("--format", default=None, help="视频格式选择器（media/stream，默认 bv*+ba/b）")
    p.add_argument("--name", default=None, help="保存文件名（stream/record 不含扩展名；file 含扩展名）")
    p.add_argument("--quality", default=None, help="直播录制画质（record，默认 best）")
    p.add_argument("--header", action="append", default=[], metavar="Key: Value", help="附加请求头，可重复（file 支持多个；stream 只用第一个）")
    p.add_argument("--insecure", action="store_true", help="file：跳过 TLS 证书校验")
    p.add_argument("--engine", default=None, help="强制引擎：ytdlp / bbdown / lux / gallery-dl / xhs / n-m3u8dl-re / streamlink / aria2")
    p.add_argument("--backend", choices=["tbx", "native"], default=None, help="后端：tbx（默认优先）/ native（直调本地引擎）")
    p.add_argument("--dry-run", action="store_true", help="只返回将要执行的引擎与参数，不实际下载")
    p.add_argument("--timeout", type=float, default=None, help="超时秒数（默认不限；record/watch 阻塞到流结束或停进程）")

    # --- v1.7.2 全量操作日志（本地 JSONL 落盘 + 复盘） ---
    p = sub.add_parser("logs", help="全量操作日志（本地 JSONL）：tail 查看 / stats 统计 / export 导出复盘 / note 写备注 / path 路径 / clear 清理")
    p.add_argument("logs_cmd", nargs="?", default="tail", choices=["tail", "stats", "export", "note", "path", "clear"],
                   help="子命令，默认 tail")
    p.add_argument("-p", "--profile", default=None, help="按 profile 过滤（note 时默认 default）")
    p.add_argument("--run", dest="run_id", default=None, help="按会话 run_id 过滤（open 时生成，回执/日志里有）")
    p.add_argument("--action", default=None, help="按 action 过滤（click/goto/fetch/adapt...）")
    p.add_argument("--kind", default=None, help="按记录类型过滤（action/open/close/session_end/v1/note/cli/error/daemon）")
    p.add_argument("--errors", action="store_true", help="只看失败/被拦截（ok=false）")
    p.add_argument("--source", choices=["daemon", "cli", "all"], default="all", help="daemon=动作日志，cli=本地命令日志")
    p.add_argument("--since", default=None, help="起始时间：30m / 2h / 7d / today / YYYY-MM-DD[ HH:MM] / ISO")
    p.add_argument("--until", default=None, help="结束时间（同上格式）")
    p.add_argument("--limit", type=int, default=None, help="tail 默认 30 条；export 默认全部，填 N 只导出最近 N 条")
    p.add_argument("--format", choices=["md", "jsonl", "json"], default="md", help="export 格式（默认 md 复盘报告）")
    p.add_argument("--out", default=None, help="export 输出文件（默认 data\\exports\\logs-时间.md）")
    p.add_argument("--full", action="store_true", help="tail 时附带截断后的完整回执 receipt")
    p.add_argument("--older-than", type=int, default=None, help="clear：删除 N 天前的日志文件")
    p.add_argument("--all", action="store_true", help="clear：清空全部日志（配 --older-than 不用）")
    p.add_argument("--no-cli", action="store_true", help="统计/查询时不包含 CLI 本地命令日志")
    p.add_argument("text", nargs="*", help="note 的备注文字")

    # --- profile 管理 ---
    p = sub.add_parser("profile", help="指纹档案管理：list / show / create / delete / set")
    psub = p.add_subparsers(dest="action", required=True)
    psub.add_parser("list")
    q = psub.add_parser("show"); q.add_argument("name")
    q = psub.add_parser("create"); q.add_argument("name"); q.add_argument("--engine", choices=["camoufox", "chromium"], default=None); q.add_argument("--os", default=None); q.add_argument("--locale", default=None); q.add_argument("--timezone", default=None); q.add_argument("--proxy", default=None); q.add_argument("--fallback", choices=["off", "dallas"], default=None); q.add_argument("--headless", dest="headless", action="store_true", default=None); q.add_argument("--user-agent", default=None); q.add_argument("--extensions", default=None, help="逗号分隔的扩展插件 id"); q.add_argument("--userscripts", default=None, help="逗号分隔的用户脚本插件 id")
    q = psub.add_parser("delete"); q.add_argument("name"); q.add_argument("--purge", action="store_true", help="同时删除该 profile 的浏览器数据目录")
    q = psub.add_parser("set"); q.add_argument("name"); q.add_argument("--engine", choices=["camoufox", "chromium"]); q.add_argument("--os"); q.add_argument("--locale"); q.add_argument("--timezone"); q.add_argument("--proxy"); q.add_argument("--fallback", choices=["off", "dallas"]); q.add_argument("--headless", dest="headless", action="store_true", default=None); q.add_argument("--headed", dest="headless", action="store_false"); q.add_argument("--block-webrtc", dest="block_webrtc", action="store_true", default=None); q.add_argument("--user-agent"); q.add_argument("--notes"); q.add_argument("--extensions", default=None, help="逗号分隔的扩展插件 id（空字符串清空）"); q.add_argument("--userscripts", default=None, help="逗号分隔的用户脚本插件 id（空字符串清空）")

    # --- 代理池 ---
    p = sub.add_parser("proxy", help="代理池：list / add / import / remove / enable / disable / test / rotate / mode / pull")
    psub = p.add_subparsers(dest="action", required=True)
    q = psub.add_parser("list", help="列出代理与健康统计")
    q.add_argument("--healthy", action="store_true", help="只列健康节点")
    q.add_argument("--unhealthy", action="store_true", help="只列不健康/停用节点")
    q.add_argument("--label", help="按 label 子串过滤（如渠道名）")
    q = psub.add_parser("add"); q.add_argument("url"); q.add_argument("--id"); q.add_argument("--label", default=""); q.add_argument("--region", default="")
    q = psub.add_parser("import", help="批量导入代理：文件路径（- 表示从标准输入读）；每行 [scheme://][user:pass@]host:port [标签]")
    q.add_argument("file")
    q.add_argument("--label", default="", help="该批代理的默认标签（如渠道名 UDeal / cliproxy）")
    q.add_argument("--region", default="", help="默认地区标记，如 US")
    q.add_argument("--prefix", default="p", help="id 前缀（默认 p → p1,p2…）")
    q = psub.add_parser("remove"); q.add_argument("id")
    q = psub.add_parser("enable"); q.add_argument("id")
    q = psub.add_parser("disable"); q.add_argument("id")
    q = psub.add_parser("test"); q.add_argument("id", nargs="?")
    q.add_argument("--concurrency", type=int, default=8, help="并发数（默认 8）")
    q.add_argument("--timeout", type=int, default=12, help="单条超时秒数（默认 12）")
    q.add_argument("--only-unhealthy", dest="only_unhealthy", action="store_true", help="只复测未通过/未测的")
    q = psub.add_parser("rotate"); q.add_argument("profile", nargs="?")
    q = psub.add_parser("mode"); q.add_argument("mode", choices=list(proxy_pool.MODES))
    q = psub.add_parser("pull", help="从免登录免费代理源抓取、验活并加入代理池（直连优先，不通自动走达拉斯中转）")
    q.add_argument("--source", choices=["auto"] + list(proxy_sources.SOURCES), default="auto")
    q.add_argument("--limit", type=int, default=10, help="目标可用代理数（默认 10）")
    q.add_argument("--timeout", type=int, default=8, help="单个代理验活超时秒数（默认 8）")
    q.add_argument("--enable", action="store_true", help="入池后立即启用（v1.25 起免费源默认 disabled，避免坏代理被自动选中）")
    q.add_argument("--dry-run", dest="dry_run", action="store_true", help="只验活不写入代理池")

    # v1.18：批量模式 & 声明式脚本工作流 + 显式 opt-in 本地 Python 脚本
    bp = sub.add_parser("batch", help="批量模式：一次调用按顺序执行多个既有动作（默认 compact 聚合回执）")
    bps = bp.add_subparsers(dest="batch_cmd")
    q = bps.add_parser("run", help="读取 JSON 批量步骤文件并一次执行（- 从 stdin 读）")
    q.add_argument("file", help="步骤 JSON 文件路径；- 表示从 stdin 读取")
    q.add_argument("-p", "--profile", default=None, help="profile 名称（缺省取 spec.profile 或 default）")
    q.add_argument("--compact", dest="compact", action="store_true", default=None, help="精简回执（默认）")
    q.add_argument("--full", dest="compact", action="store_false", help="返回完整自解释回执")
    q.set_defaults(compact=None)
    q.add_argument("--on-error", choices=["stop", "continue"], default=None, help="失败策略（缺省取 spec.on_error，默认 stop）")
    q.add_argument("--max-seconds", type=float, default=None, help="流程预算秒数（缺省取 spec.max_seconds，默认 120，上限 600）")
    q.add_argument("--max-steps", type=int, default=None, help="最多执行步数（缺省取 spec.max_steps，默认 100）")
    q.add_argument("--dry-run", action="store_true", help="只校验并返回不含参数值的计划，不执行")
    q = bps.add_parser("validate", help="只校验 JSON 批量步骤，不执行、不调用浏览器")
    q.add_argument("file", help="步骤 JSON 文件路径；- 表示从 stdin 读取")
    q.add_argument("-p", "--profile", default=None, help="覆盖 spec.profile 校验")

    sp = sub.add_parser("script", help="脚本模式：JSON 声明式流程（vars/if/repeat/foreach）或显式 opt-in 本地 Python（--allow-code）")
    sps = sp.add_subparsers(dest="script_cmd")
    q = sps.add_parser("run", help="运行声明式 JSON 流程脚本；.py 本地 Python 必须显式 --allow-code（非沙箱）")
    q.add_argument("file", help="脚本文件路径（.json 声明式流程 / .py 需 --allow-code）；- 从 stdin 读")
    q.add_argument("-p", "--profile", default=None, help="profile 名称（缺省取流程 vars/profile 或 default）")
    q.add_argument("--allow-code", action="store_true", help="显式 opt-in：允许执行本地 Python 代码（只运行你信任的脚本；非沙箱，MCP 不暴露）")
    q.add_argument("--arg", action="append", default=[], metavar="K=V", help="变量/参数（可重复）：JSON 流程合并进 vars；Python 脚本写入 args 字典")
    q.add_argument("--compact", dest="compact", action="store_true", default=None, help="精简回执（默认）")
    q.add_argument("--full", dest="compact", action="store_false", help="返回完整自解释回执")
    q.set_defaults(compact=None)
    q.add_argument("--on-error", choices=["stop", "continue"], default=None, help="JSON 流程失败策略（默认 stop）")
    q.add_argument("--max-seconds", type=float, default=None, help="JSON 流程预算秒数（默认 120，上限 600）")
    q.add_argument("--max-steps", type=int, default=None, help="JSON 流程最多执行步数（默认 100）")
    q.add_argument("--dry-run", action="store_true", help="只校验：JSON 返回计划；Python 只做语法检查，不执行")
    q.add_argument("--timeout", type=float, default=120.0, help="Python 子进程总超时秒数（默认 120，上限 900）")
    q = sps.add_parser("validate", help="校验 JSON 流程脚本；.py 配 --allow-code 仅做语法检查，不执行")
    q.add_argument("file", help="脚本文件路径；- 表示从 stdin 读取")
    q.add_argument("-p", "--profile", default=None, help="覆盖流程 profile 校验")
    q.add_argument("--allow-code", action="store_true", help="对 .py 仅做语法编译检查（不执行任何代码）")

    # v1.27.1：跨站抓取便捷封装（单个 CLI/daemon 请求内 foreach goto+text，错误页返回 ok=false）
    p = _add_profile_opt(sub.add_parser("crawl", help="批量抓取多个 URL 正文：单进程/单次 daemon 请求内 goto+text（最多 50 个 URL）"))
    p.add_argument("urls", nargs="*", help="要抓取的 http/https URL（最多 50 个）")
    p.add_argument("--urls-file", dest="urls_file", default=None, help="从 UTF-8 文件逐行读取 URL（# 开头为注释；- 表示 stdin）")
    p.add_argument("--max-chars", type=int, default=4000, help="每个站点最多返回的正文长度（默认 4000，上限 50000）")
    p.add_argument("--hydration-wait", dest="hydration_wait", type=float, default=3.5, help="SPA 空正文时等待 hydration 秒数（默认 3.5；0=不等待）")
    p.add_argument("--out-dir", default=None, help="把每个站点正文写入该目录（<序号>_<host>.txt），JSON 只保留摘要与 text_file")
    p.add_argument("--no-text", action="store_true", help="JSON 摘要不内联正文（仍可用 --out-dir 保存）")
    p.add_argument("--no-save", dest="save", action="store_false", help="不把完整正文写入本机结果句柄")
    p.add_argument("--compact", dest="compact", action="store_true", default=None, help="内部步骤用精简回执（默认）")
    p.add_argument("--full", dest="compact", action="store_false", help="内部步骤用完整回执")
    p.set_defaults(compact=None)
    p.add_argument("--on-error", choices=["stop", "continue"], default="continue", help="失败策略（默认 continue：单站失败不阻断后续 URL）")
    p.add_argument("--max-seconds", type=float, default=None, help="总预算秒数（默认 600，上限 600）")
    p.add_argument("--workers", type=int, default=1, help="并行 worker 数（默认 1 串行；2–8 走 Geodesic Pipeline 并发，每 worker 独立临时 profile）")
    p.add_argument("--dry-run", action="store_true", help="只校验并返回计划，不执行")

    # Geodesic Pipeline：一次请求内多隔离 worker 并发执行多个 job
    pp = sub.add_parser("pipeline", help="Geodesic Pipeline：一次请求内多 worker 并发执行 jobs（复用 batch/script 步骤）")
    pps = pp.add_subparsers(dest="pipeline_cmd")
    q = pps.add_parser("run", help="读取 pipeline JSON 规格并执行")
    q.add_argument("file", help="pipeline 规格 JSON 文件路径；- 表示从 stdin 读")
    q.add_argument("--workers", type=int, default=None, help="覆盖规格中的 workers（1–8）")
    q.add_argument("--dry-run", action="store_true", help="只校验并返回计划，不执行")
    q = pps.add_parser("validate", help="只校验 pipeline JSON 规格，不调用浏览器")
    q.add_argument("file", help="pipeline 规格 JSON 文件路径；- 表示从 stdin 读")

    # Geodesic Route Memory（实验性功能）：把成功交互炼成参数化最短路线，多种策略在线选择
    rp = sub.add_parser("route", help="Geodesic 路线记忆【实验性功能】：探索一次→独立校验→固化路线；后续按策略选择最短路径")
    rps = rp.add_subparsers(dest="route_cmd")
    rps.add_parser("strategies", help="列出实验性路线学习策略（ucb/thompson/epsilon_greedy/linucb/greedy）与推荐项")
    q = rps.add_parser("list", help="列出路线库与学习统计（含 policy 分数）")
    q.add_argument("--intent", default=None, help="只列该 intent 的路线")
    q.add_argument("--strategy", default=None, help="实验性评分策略：ucb（默认）/thompson/epsilon_greedy/linucb/greedy")
    q = rps.add_parser("show", help="查看单条路线的完整步骤、校验器与统计")
    q.add_argument("route_id")
    q.add_argument("--strategy", default=None, help="实验性评分策略（默认 ucb）")
    q = rps.add_parser("explain", help="只解释路线选择与策略分数，不执行浏览器")
    q.add_argument("--strategy", default=None, help="实验性策略：ucb（默认，最推荐）/thompson/epsilon_greedy/linucb/greedy")
    q.add_argument("--seed", type=int, default=None, help="随机整数种子（thompson/epsilon_greedy 可复现）")
    q.add_argument("--intent", required=True, help="任务意图（如 pricecrawl / read-text）")
    q.add_argument("--url", required=True, help="目标 URL（用于 host/path 匹配与上下文）")
    q.add_argument("--route-id", default=None, help="强制查看指定路线")
    q = rps.add_parser("run", help="运行路线【实验性】：不带 --steps-file 时复用学习到的最佳路线；带 --steps-file 时探索并在成功后固化")
    q.add_argument("--intent", required=True, help="任务意图（如 pricecrawl / read-text）")
    q.add_argument("--url", required=True, help="目标 http/https URL")
    q.add_argument("--strategy", default=None, help="实验性选择策略：ucb（默认，最推荐）/thompson/epsilon_greedy/linucb/greedy")
    q.add_argument("--seed", type=int, default=None, help="随机整数种子（thompson/epsilon_greedy 可复现）")
    q = _add_profile_opt(q)
    q.add_argument("--steps-file", default=None, help="探索步骤 JSON（数组或 {steps} 对象；- 从 stdin 读）；成功后自动固化路线")
    q.add_argument("--route-id", default=None, help="指定路线 id（复用或更新）；省略时自动生成或由 UCB 选择")
    q.add_argument("--host", default=None, help="路线匹配 host（省略=从 URL 推导；传空字符串=任意 host）")
    q.add_argument("--path-prefix", default=None, help="路线匹配 path 前缀（如 /pricing）")
    q.add_argument("--name", default=None, help="路线展示名（≤80 字符）")
    q.add_argument("--verify", default=None, help="独立校验器 JSON，如 '{\"require_ok\":true,\"text_contains\":[\"价格\"]}'")
    q.add_argument("--verify-file", default=None, help="从 JSON 文件读取独立校验器（- 从 stdin 读）")
    q.add_argument("--var", action="append", default=[], metavar="K=V", help="运行时变量（可重复；不落盘；不可覆盖 u/url/id/index）")
    q.add_argument("--max-seconds", type=float, default=None, help="单次路线执行预算秒数（默认 60，上限 600）")
    q.add_argument("--max-steps", type=int, default=None, help="单条路线最多执行步数（默认 20，上限 100）")
    q.add_argument("--no-learn", action="store_true", help="配合 --steps-file：只试跑，成功后也不固化路线")
    q.add_argument("--dry-run", action="store_true", help="只校验并返回路线/执行计划，不调用浏览器")
    q = rps.add_parser("remove", help="删除一条路线（需 --yes）")
    q.add_argument("route_id")
    q.add_argument("--yes", action="store_true")
    q = rps.add_parser("reset", help="清零一条路线的学习统计（需 --yes）")
    q.add_argument("route_id")
    q.add_argument("--yes", action="store_true")
    q = rps.add_parser("traces", help="列出 daemon 内存中最近成功的 batch/script 轨迹（仅元数据；供 distill 使用）")
    q.add_argument("-p", "--profile", default=None, help="只列该 profile 的轨迹")
    q.add_argument("--limit", type=int, default=20, help="最多返回条数（默认 20）")
    q = rps.add_parser("evaluate", help="离线/模拟评估路线策略【实验性】：DM/IPS/SNIPS/DR 或候选回放 + 95%% CI + 相对基线显著性")
    q.add_argument("--dataset", default=None, help="评估数据 JSON/JSONL（模拟样本带 candidates[]；日志样本带 propensity/reward）；省略=读取自动记录的 decisions.jsonl")
    q.add_argument("--strategies", default=None, help="逗号分隔策略列表（默认全部 5 种；如 ucb,greedy,linucb）")
    q.add_argument("--baseline", default=None, help="对照基线策略（默认 ucb）")
    q.add_argument("--bootstrap", type=int, default=None, help="bootstrap 次数 0–2000（默认 500）")
    q.add_argument("--seed", type=int, default=None, help="评估随机种子（默认 42）")
    q = rps.add_parser("assign", help="在线 A/B 确定性分流【实验性】：按 unit 哈希稳定分配到策略")
    q.add_argument("--unit", required=True, help="分流单元（如 host / 任务 id）")
    q.add_argument("--variants", default="ucb,greedy", help="变体：ucb,greedy 或 ucb:50,greedy:50")
    q.add_argument("--salt", default=None, help="分流盐值（默认 default）")
    q = rps.add_parser("distill", help="把最近一次成功轨迹自动参数化并独立重放校验，通过后固化为路线【实验性】")
    q.add_argument("--intent", required=True, help="要固化的任务意图（如 pricecrawl）")
    q.add_argument("--strategy", default=None, help="实验性策略（随蒸馏后的重放/统计回写透传）")
    q.add_argument("--seed", type=int, default=None, help="随机整数种子（thompson/epsilon_greedy 可复现）")
    q.add_argument("--trace-id", default="last", help="轨迹 id（默认 last=该 profile 最近一次成功轨迹）")
    q.add_argument("--url", default=None, help="目标 URL（省略时用轨迹起始 URL）")
    q = _add_profile_opt(q)
    q.add_argument("--route-id", default=None, help="指定固化后的路线 id（省略自动生成）")
    q.add_argument("--path-prefix", default=None, help="路线匹配 path 前缀（省略由执行 URL 推导 host）")
    q.add_argument("--host", default=None, help="路线匹配 host（省略=轨迹 URL 的 host；传空字符串=任意 host）")
    q.add_argument("--name", default=None, help="路线展示名")
    q.add_argument("--verify", default=None, help="显式独立校验器 JSON（省略则自动生成弱校验并在 distill.warnings 标注）")
    q.add_argument("--verify-file", default=None, help="从 JSON 文件读取独立校验器")
    q.add_argument("--var", action="append", default=[], metavar="K=V", help="覆盖/补齐轨迹运行时变量（不落盘）")
    q.add_argument("--max-seconds", type=float, default=None, help="单次重放预算秒数（默认 60）")
    q.add_argument("--max-steps", type=int, default=None, help="重放最多执行步数（默认 20）")
    q.add_argument("--no-learn", action="store_true", help="只重放校验，不固化路线")
    q.add_argument("--dry-run", action="store_true", help="不执行浏览器，只返回蒸馏候选的校验计划")
    q.add_argument("--compact", action="store_true", help="使用精简 batch 回执（默认）")

    # --- 其他 ---
    p = sub.add_parser("doctor", help="环境自检（--clean 可预演/清理残留临时与孤儿 profile）")
    p.add_argument("--clean", action="store_true", help="清理残留的临时 profile（eph_*）与孤儿 profile 目录；默认预演，加 --yes 才删除")
    p.add_argument("--orphan", action="store_true", help="配合 --clean：同时清理 profiles.json 中不存在且不活跃的 data/profiles 目录")
    p.add_argument("--yes", action="store_true", help="配合 --clean：确认真正删除（不加时仅 dry-run 预演）")
    p = sub.add_parser("spec", help="输出机器可读能力目录（命令/选项/错误码/输出与诊断契约；v1.26）")
    p.add_argument("--json", action="store_true", help="JSON 输出（默认即 JSON）")
    p.add_argument("--command", default=None, help="只保留匹配的命令/别名（模糊匹配）")
    sub.add_parser("mcp", help="以 MCP stdio 服务器运行（给 Agent 客户端接入）")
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