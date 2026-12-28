"""v1.26：机器可读能力目录（bk spec --json）。"""
from __future__ import annotations
from .log_utils import ignore as _log_ignore

import argparse

from . import __version__
from .agent import contract


def _type_name(tp):
    if tp is None:
        return "string"
    if isinstance(tp, str):
        return tp
    return getattr(tp, "__name__", str(tp))


def _arg_entry(a: argparse.Action) -> dict | None:
    if isinstance(a, (argparse._HelpAction, argparse._SubParsersAction, argparse._VersionAction)):
        return None
    if getattr(a, "dest", None) == "help":
        return None
    item = {
        "name": a.dest,
        "flags": list(getattr(a, "option_strings", []) or []),
        "required": bool(getattr(a, "required", False)),
    }
    if not item["flags"]:
        nargs = getattr(a, "nargs", None)
        item["positional"] = True
        item["required"] = nargs not in ("?", "*")
    else:
        item["positional"] = False
    nargs = getattr(a, "nargs", None)
    if nargs is not None:
        item["nargs"] = nargs if isinstance(nargs, (str, int)) else "list"
    if isinstance(a, argparse._AppendAction):
        item["multiple"] = True
    if isinstance(a, argparse._StoreTrueAction) or isinstance(a, argparse._StoreFalseAction):
        item["type"] = "boolean"
        item["default"] = bool(a.default)
    else:
        item["type"] = _type_name(getattr(a, "type", None))
        if getattr(a, "default", None) is not None and a.default is not argparse.SUPPRESS:
            d = a.default
            if isinstance(d, (str, int, float, bool)) or d is None:
                item["default"] = d
            elif isinstance(d, (list, tuple)):
                item["default"] = list(d)
    if getattr(a, "choices", None) is not None:
        try:
            item["choices"] = list(a.choices)
        except Exception:
            _log_ignore(__name__, "line 54")
    helptext = getattr(a, "help", None)
    if isinstance(helptext, str) and helptext and helptext is not argparse.SUPPRESS:
        item["help"] = helptext
    return item


def _iter_subparsers_action(parser):
    for a in parser._actions:
        if isinstance(a, argparse._SubParsersAction):
            return a
    return None


def _collect_nodes(parser, path=(), help_text="", aliases=(), seen=None):
    """递归收集 argparse 树；返回 nodes 列表（含中间命令组）。"""
    seen = seen if seen is not None else set()
    nodes = []
    cmd = " ".join(path)
    node = {
        "command": cmd,
        "aliases": sorted(set(aliases)),
        "summary": help_text or "",
        "args": [e for e in (_arg_entry(a) for a in parser._actions) if e],
        "subcommands": [],
    }
    nodes.append(node)
    sub_action = _iter_subparsers_action(parser)
    if not sub_action:
        return nodes
    # 同一子 parser 可能因 aliases 被多次放进 choices，需要按对象 id 合并
    grouped = []
    by_id = {}
    for name, child in sub_action.choices.items():
        cid = id(child)
        if cid in by_id or cid in seen:
            # 已作为 alias 记录过（通常在 first-seen 节点里）
            continue
        by_id[cid] = True
        grouped.append((name, child, []))
    # 收集 aliases（同一对象）
    for idx, (canon, child, al) in enumerate(grouped):
        for name, cand in sub_action.choices.items():
            if cand is child and name != canon:
                al.append(name)
        sub_help = getattr(canon and child, "description", "") or ""
        # argparse 在 _choices_actions 里保存了每个子命令的 help
        try:
            for ca in sub_action._choices_actions:
                if ca.dest == canon:
                    sub_help = ca.help or sub_help
                    break
        except Exception:
            _log_ignore(__name__, "line 107")
        child_nodes = _collect_nodes(child, path + (canon,), sub_help, tuple(al), seen)
        node["subcommands"].append(canon)
        nodes.extend(child_nodes)
    return nodes


def build_spec(parser: argparse.ArgumentParser, command_filter: str | None = None) -> dict:
    nodes = _collect_nodes(parser)
    # 根 parser 的 help 为空；根的命令列表取 children
    root = nodes[0] if nodes else {"subcommands": []}
    commands = [n for n in nodes[1:] if n["command"]]
    if command_filter:
        q = str(command_filter).strip().lower()
        commands = [n for n in commands if n["command"].lower() == q or q in n["command"].lower()
                    or any(q == a.lower() for a in n.get("aliases", []))]
    errors = []
    for code in contract.KNOWN_ERROR_CODES:
        g = contract.guidance_for(code)
        item = {
            "code": code,
            "retryable": bool(g.get("retryable")),
            "hint": g.get("hint"),
            "next_action": contract.attach_next_command({"next_action": g.get("next_action")})["next_action"],
        }
        try:
            from . import diagnostics
            item["failure_class"], item["env_related"] = diagnostics.classify_failure(code, "")
        except Exception:
            _log_ignore(__name__, "line 136")
        errors.append(item)
    mcp_tools = []
    try:
        from . import mcp_server
        mcp_tools = [t.get("name") for t in mcp_server.TOOLS if t.get("name")]
    except Exception:
        _log_ignore(__name__, "line 143")
    return {
        "ok": True,
        "schema_version": "browserkit-spec/v1",
        "version": __version__,
        "agent_protocol": contract.SCHEMA_VERSION,
        "commands": commands,
        "command_groups": sorted(root.get("subcommands") or []),
        "output_contract": {
            "json": True,
            "global_flags": ["--brief", "--fields a,b,c", "--est-tokens"],
            "views": ["full", "brief", "fields"],
            "brief_drops": ["mode_name", "mode_features", "session_clock", "media_sniff",
                            "auto_delta", "auto_meta", "fallback", "fallback_active", "trust", "ax"],
            "fields_always_keep": ["ok"] + ["code", "error", "hint", "next_action", "retryable", "diagnostics"],
            "meta": {"_meta": {"view": "brief|fields|full", "est_tokens": "int", "raw_est_tokens": "int"}},
            "fields_syntax": "逗号分隔，支持点路径（如 page_state.url）",
        },
        "next_action_contract": {
            "fields": ["action", "params", "command", "why"],
            "command": "可直接复制执行的 bk CLI 命令；无法安全推导时为 null/缺失",
            "failure_fields": ["code", "error", "hint", "retryable", "next_action",
                               "failure_class", "env_related", "diagnostics"],
        },
        "diagnostics_contract": {
            "enabled": True,
            "dir": "data/diagnostics/<profile>/",
            "fields": ["class", "env_related", "action", "target", "page", "screenshots",
                       "element", "candidates"],
            "candidates_limit": 3,
            "local_only": True,
            "note": "失败时自动采集视口/元素截图、outerHTML 摘要与 Top3 候选；截图可能含页面内容。",
        },
        "ephemeral_profile_contract": {
            "flag": "bk open --ephemeral / MCP browser_open(ephemeral=true)",
            "name_prefix": "eph_",
            "cleanup_on": ["close", "idle_gc", "daemon_start", "bk doctor --clean"],
            "cleanup_command": "bk doctor --clean --orphan [--yes]",
        },
        "errors": errors,
        "mcp_tools": mcp_tools,
        "mcp_tool_count": len(mcp_tools),
    }
