"""CLI diagnostic and maintenance commands."""
import json, time
from pathlib import Path
from .. import client, dataset, engine_health, journal, paths, safety, telemetry


def _profile(args):
    return getattr(args, "profile", None) or "default"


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
