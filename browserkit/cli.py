"""browserkit 命令行（bk）。所有动作命令输出 JSON，方便 Agent 直接解析。"""
from .log_utils import ignore as _log_ignore
import argparse
import json
import sys
import time
import warnings
from pathlib import Path

warnings.filterwarnings("ignore")
from . import __version__, client, config, downloader, engine_health, journal, modes, output, paths, proxy_pool
from .engines import CHROME_CANDIDATES, EDGE_CANDIDATES  # noqa: E402
from .agent.contract import attach_next_command  # noqa: E402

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
        _log_ignore(__name__, "line 62")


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
        _log_ignore(__name__, "line 93")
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


def _profile(args):
    return getattr(args, "profile", None) or "default"


from .cli_commands import register_all as _register_cli_commands  # noqa: E402
from .cli_commands.common import add_confirm_opts as _add_confirm_opts, add_profile_opt as _add_profile_opt  # noqa: E402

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


from .cli_commands.workflows import _cmd_batch, _cmd_crawl, _cmd_pipeline, _cmd_script, _read_flow_text  # noqa: E402,F401
from .cli_commands.route import _cmd_route, _route_error_dict, _route_parse_vars, _route_run_once  # noqa: E402,F401
from .cli_commands.plugin import _cmd_plugin  # noqa: E402,F401
from .cli_commands.dispatch import dispatch_command as _dispatch_command  # noqa: E402,F401
from .cli_commands.ml import _cmd_humanity, _cmd_textml, _read_pred_inputs  # noqa: E402,F401
from .cli_commands.diag import _cmd_confirm, _cmd_dataset, _cmd_engine, _cmd_logs, _cmd_telemetry, _tail_view  # noqa: E402,F401


def main(argv=None):
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            _log_ignore(__name__, "line 206")

    raw_argv = list(argv) if argv is not None else sys.argv[1:]
    clean_argv = _extract_output_opts(raw_argv)
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            _log_ignore(__name__, "line 214")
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
        return _dispatch_command(cmd, args, parser, p, out, doctor_fn=_doctor)
    except SystemExit:
        raise
    except Exception as e:  # noqa: BLE001
        return out({"ok": False, "error": f"{type(e).__name__}: {e}"}, 1)
