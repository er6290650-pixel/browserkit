"""CLI adapters for v1.15 management / ecosystem / site rules.

Kept out of ``browserkit.cli`` so the top-level CLI stays a thin router.
"""
from __future__ import annotations

import json
from pathlib import Path

from . import common as C
from . import feedback, manager, sites


def _csv(value):
    if value is None:
        return None
    if isinstance(value, list):
        return [str(x).strip() for x in value if str(x).strip()]
    return [x.strip() for x in str(value).split(",") if x.strip()]


def _sets_map(items) -> dict:
    out = {}
    for item in items or []:
        if "=" not in str(item):
            raise ValueError(f"--set 需要 key=value，收到: {item}")
        k, v = str(item).split("=", 1)
        out[k.strip()] = C.parse_value(v)
    return out


def _load_patch(path: str | None):
    if not path:
        return None
    p = Path(path).expanduser()
    data = json.loads(p.read_text(encoding="utf-8-sig"))
    if not isinstance(data, dict):
        raise ValueError("--patch 文件必须是 JSON 对象")
    return data


def _details_map(items) -> dict:
    out = {}
    for item in items or []:
        if "=" not in str(item):
            raise ValueError(f"--detail 需要 key=value，收到: {item}")
        k, v = str(item).split("=", 1)
        out[k.strip()] = C.parse_value(v)
    return out


# ---------------------------------------------------------------------------
# Parser registration
# ---------------------------------------------------------------------------
def register(sub):
    # ---------------- manage / hub ----------------
    mp = sub.add_parser("manage", aliases=["hub"],
                        help="统一管理系统：插件/扩展/用户脚本/站点规则总览、启停、健康检查与离线 HTML 仪表盘")
    mp.set_defaults(manage_cmd="overview")
    ms = mp.add_subparsers(dest="manage_cmd")
    ms.add_parser("overview", help="管理总览（默认）：按类型统计、风险项、健康分、生态闭环概览")
    ms.add_parser("status", help="同 overview")
    q = ms.add_parser("list", help="统一列出受管项（plugin/extension/userscript/site-rule）")
    q.add_argument("--type", dest="kind", default="all", help="all / plugin / extension / userscript / site")
    q.add_argument("--status", default=None, help="enabled / disabled / installed")
    q.add_argument("--query", "-q", default=None)
    q.add_argument("--all", dest="include_all", action="store_true", help="含生态适配器与市场目录项")
    q = ms.add_parser("show", aliases=["inspect", "info"], help="查看某个受管项详情")
    q.add_argument("id")
    for name, hlp in (("enable", "启用插件/扩展/用户脚本/站点规则"), ("disable", "禁用")):
        q = ms.add_parser(name, help=hlp)
        q.add_argument("id")
    q = ms.add_parser("remove", aliases=["uninstall"], help="移除本地项（需 --yes；内置项改为禁用）")
    q.add_argument("id")
    q.add_argument("--yes", action="store_true")
    q = ms.add_parser("attach", help="把扩展/用户脚本挂到 profile；站点规则按域名全局生效")
    q.add_argument("id")
    q.add_argument("--profile", "-p", default="default")
    q = ms.add_parser("detach", help="从 profile 移除扩展/用户脚本")
    q.add_argument("id")
    q.add_argument("--profile", "-p", default="default")
    ms.add_parser("health", aliases=["doctor"], help="生态健康检查：插件/站点规则/profile 挂载/风险提示")
    q = ms.add_parser("report", help="生成离线单文件 HTML 管理仪表盘（无脚本/无外链/无网络）")
    q.add_argument("--out", default=None)
    ms.add_parser("disclaimer", help="查看完整中英免责声明")

    # ---------------- eco / ecosystem ----------------
    ep = sub.add_parser("eco", aliases=["ecosystem"],
                        help="生态优化闭环：本地反馈→站点特化提案→审核→导出/社区 feed 一键同步")
    ep.set_defaults(eco_cmd="status")
    es = ep.add_subparsers(dest="eco_cmd")
    es.add_parser("status", help="查看生态闭环状态（规则/反馈/提案/feed/策略/免责声明）")
    es.add_parser("disclaimer", help="查看完整中英免责声明")

    fp = es.add_parser("feed", help="社区规则源管理：list / add / remove")
    fp.set_defaults(eco_cmd="feed", feed_cmd="list")
    fs = fp.add_subparsers(dest="feed_cmd")
    fs.add_parser("list")
    q = fs.add_parser("add", help="添加 feed index.json 地址（只保存配置，不联网不安装）")
    q.add_argument("url")
    q.add_argument("--name", default=None)
    q = fs.add_parser("remove", help="移除 feed 配置")
    q.add_argument("id_or_url")
    q.add_argument("--yes", action="store_true")

    q = es.add_parser("sync", aliases=["update", "pull"],
                      help="一键拉取并应用社区规则更新（远程需 --yes；装后默认禁用，--enable 同时启用；自动备份）")
    q.add_argument("--yes", action="store_true")
    q.add_argument("--enable", action="store_true")
    q.add_argument("--force", action="store_true")
    q.add_argument("--feed", default=None, help="一次性指定 feed index.json URL/本地路径")
    q.add_argument("--timeout", type=float, default=20.0)

    q = es.add_parser("rollback", help="回滚上次 sync 到同步前状态（需 --yes）")
    q.add_argument("--yes", action="store_true")

    q = es.add_parser("import", help="导入站点规则 pack（本地 JSON 或 URL；远程需 --yes；默认禁用）")
    q.add_argument("source")
    q.add_argument("--yes", action="store_true")
    q.add_argument("--enable", action="store_true")
    q.add_argument("--force", action="store_true")

    q = es.add_parser("export", help="导出本地/内置站点规则为社区 pack JSON")
    q.add_argument("--out", default=None)
    q.add_argument("--ids", default=None, help="逗号分隔规则 id（默认导出本地规则）")

    fp2 = es.add_parser("feedback", help="本地反馈：collect / add / summary / list")
    fp2.set_defaults(eco_cmd="feedback", feedback_cmd="summary")
    fs2 = fp2.add_subparsers(dest="feedback_cmd")
    q = fs2.add_parser("collect", help="从本地日志聚合非隐私信号（仅域名+动作成败/低置信/挑战计数）")
    q.add_argument("--days", type=int, default=14)
    q.add_argument("--dry-run", action="store_true")
    q = fs2.add_parser("add", help="添加人工反馈（站点域名/类别/备注；请勿写入凭据）")
    q.add_argument("site")
    q.add_argument("kind")
    q.add_argument("--note", default="")
    q.add_argument("--detail", action="append", default=[])
    q = fs2.add_parser("summary", help="汇总本地反馈信号")
    q.add_argument("--site", default=None)
    q.add_argument("--limit", type=int, default=20)
    q = fs2.add_parser("list", help="列出手工反馈")
    q.add_argument("--site", default=None)
    q.add_argument("--kind", default=None)
    q.add_argument("--limit", type=int, default=50)

    q = es.add_parser("propose", help="基于反馈生成站点特化规则草案（声明式 patch，不写代码）")
    q.add_argument("--site", required=True)
    q.add_argument("--base", default=None, help="基础规则 id（默认匹配已有规则）")
    q.add_argument("--patch", default=None, help="JSON patch 文件")
    q.add_argument("--set", dest="sets", action="append", default=[], help="点路径赋值，如 wait.settle_ms=300")
    q.add_argument("--title", default=None)
    q.add_argument("--note", default="")

    q = es.add_parser("proposals", help="列出站点规则提案")
    q.add_argument("--status", default=None)
    q.add_argument("--limit", type=int, default=50)
    q = es.add_parser("show", aliases=["proposal", "inspect"], help="查看提案详情")
    q.add_argument("id")

    q = es.add_parser("edit", help="编辑未结提案规则")
    q.add_argument("id")
    q.add_argument("--patch", default=None)
    q.add_argument("--set", dest="sets", action="append", default=[])
    q.add_argument("--note", default=None)

    for name, hlp in (("approve", "审核通过：校验并安装到本地规则，启用生效"), ("reject", "拒绝提案（保留历史）")):
        q = es.add_parser(name, help=hlp)
        q.add_argument("id")
        q.add_argument("--note", default="")

    q = es.add_parser("publish", aliases=["export-proposal"], help="把已通过提案导出为可投稿的社区 pack JSON")
    q.add_argument("id")
    q.add_argument("--out", default=None)

    # ---------------- site ----------------
    sp = sub.add_parser("site", help="站点适配规则：list/show/match/enable/disable/remove/validate/install/status")
    sp.set_defaults(site_cmd="list")
    ss = sp.add_subparsers(dest="site_cmd")
    q = ss.add_parser("list", help="列出站点规则（内置+本地/feed），可按域名过滤")
    q.add_argument("--domain", default=None)
    q.add_argument("--status", choices=["enabled", "disabled"], default=None)
    q = ss.add_parser("show", aliases=["inspect"], help="查看规则完整 JSON 与来源")
    q.add_argument("id")
    q = ss.add_parser("match", help="预览某个 URL 会命中哪条规则（按域名特异性+优先级）")
    q.add_argument("url")
    q.add_argument("--generic", action="store_true", help="包含通配符兜底规则")
    for name, hlp in (("enable", "启用站点规则"), ("disable", "禁用站点规则")):
        q = ss.add_parser(name, help=hlp)
        q.add_argument("id")
    q = ss.add_parser("remove", help="移除本地规则（需 --yes；内置规则恢复为内置版本）")
    q.add_argument("id")
    q.add_argument("--yes", action="store_true")
    q = ss.add_parser("validate", help="校验站点规则 JSON 或 pack 文件（声明式安全检查）")
    q.add_argument("path")
    q = ss.add_parser("install", help="安装本地站点规则 JSON 或 pack（默认禁用）")
    q.add_argument("path")
    q.add_argument("--enable", action="store_true")
    q.add_argument("--force", action="store_true")
    ss.add_parser("status", help="站点规则状态摘要")
    ss.add_parser("disclaimer", help="查看完整中英免责声明")


# ---------------------------------------------------------------------------
# Dispatch
# ---------------------------------------------------------------------------
def _dispatch_manage(args) -> dict:
    cmd = getattr(args, "manage_cmd", None) or "overview"
    if cmd in ("overview", "status"):
        return manager.overview()
    if cmd == "list":
        return manager.list_all(kind=getattr(args, "kind", "all"), status=getattr(args, "status", None),
                                query=getattr(args, "query", None), include_all=bool(getattr(args, "include_all", False)))
    if cmd in ("show", "inspect", "info"):
        return manager.show(args.id)
    if cmd == "enable":
        return manager.enable(args.id)
    if cmd == "disable":
        return manager.disable(args.id)
    if cmd in ("remove", "uninstall"):
        return manager.remove(args.id, yes=bool(getattr(args, "yes", False)))
    if cmd == "attach":
        return manager.attach(args.id, profile=getattr(args, "profile", "default"), detach=False)
    if cmd == "detach":
        return manager.attach(args.id, profile=getattr(args, "profile", "default"), detach=True)
    if cmd in ("health", "doctor"):
        return manager.health()
    if cmd == "report":
        return manager.render_report(out=getattr(args, "out", None))
    if cmd == "disclaimer":
        return {"ok": True, "disclaimer": C.disclaimer()}
    return {"ok": False, "code": "MANAGE_UNKNOWN_CMD", "error": f"未知 manage 子命令: {cmd}"}


def _dispatch_eco(args) -> dict:
    cmd = getattr(args, "eco_cmd", None) or "status"
    if cmd == "status":
        return feedback.eco_status()
    if cmd == "disclaimer":
        return {"ok": True, "disclaimer": C.disclaimer()}
    if cmd == "feed":
        sc = getattr(args, "feed_cmd", None) or "list"
        if sc == "list":
            return sites.feed_list()
        if sc == "add":
            return sites.feed_add(args.url, name=getattr(args, "name", None))
        if sc == "remove":
            return sites.feed_remove(args.id_or_url, yes=bool(getattr(args, "yes", False)))
        return {"ok": False, "code": "ECO_UNKNOWN_FEED_CMD", "error": f"未知 feed 子命令: {sc}"}
    if cmd in ("sync", "update", "pull"):
        return sites.sync_feeds(feed_url=getattr(args, "feed", None), yes=bool(getattr(args, "yes", False)),
                                enable=bool(getattr(args, "enable", False)), force=bool(getattr(args, "force", False)),
                                timeout=float(getattr(args, "timeout", 20.0)))
    if cmd == "rollback":
        return sites.rollback_last_sync(yes=bool(getattr(args, "yes", False)))
    if cmd == "import":
        return sites.pack_import(args.source, yes=bool(getattr(args, "yes", False)),
                                 enable=bool(getattr(args, "enable", False)), force=bool(getattr(args, "force", False)))
    if cmd == "export":
        return sites.pack_export(out=getattr(args, "out", None), ids=_csv(getattr(args, "ids", None)))
    if cmd == "feedback":
        sc = getattr(args, "feedback_cmd", None) or "summary"
        if sc == "collect":
            return feedback.collect_from_journal(days=int(getattr(args, "days", 14)), dry_run=bool(getattr(args, "dry_run", False)))
        if sc == "add":
            return feedback.feedback_add(args.site, args.kind, note=getattr(args, "note", ""),
                                         details=_details_map(getattr(args, "detail", [])))
        if sc == "summary":
            return feedback.signals_summary(site=getattr(args, "site", None), limit=int(getattr(args, "limit", 20)))
        if sc == "list":
            items = feedback.list_feedback(site=getattr(args, "site", None), kind=getattr(args, "kind", None),
                                           limit=int(getattr(args, "limit", 50)))
            return {"ok": True, "count": len(items), "feedback": items}
        return {"ok": False, "code": "ECO_UNKNOWN_FEEDBACK_CMD", "error": f"未知 feedback 子命令: {sc}"}
    if cmd == "propose":
        return feedback.propose(args.site, base_rule_id=getattr(args, "base", None),
                                patch=_load_patch(getattr(args, "patch", None)),
                                sets=_sets_map(getattr(args, "sets", [])),
                                title=getattr(args, "title", None), note=getattr(args, "note", ""))
    if cmd == "proposals":
        return feedback.list_proposals(status=getattr(args, "status", None), limit=int(getattr(args, "limit", 50)))
    if cmd in ("show", "proposal", "inspect"):
        return feedback.inspect_proposal(args.id)
    if cmd == "edit":
        return feedback.edit_proposal(args.id, patch=_load_patch(getattr(args, "patch", None)),
                                      sets=_sets_map(getattr(args, "sets", [])), note=getattr(args, "note", None))
    if cmd == "approve":
        return feedback.review_proposal(args.id, approve=True, note=getattr(args, "note", ""))
    if cmd == "reject":
        return feedback.review_proposal(args.id, approve=False, note=getattr(args, "note", ""))
    if cmd in ("publish", "export-proposal"):
        return feedback.export_proposal(args.id, out=getattr(args, "out", None))
    return {"ok": False, "code": "ECO_UNKNOWN_CMD", "error": f"未知 eco 子命令: {cmd}"}


def _dispatch_site(args) -> dict:
    cmd = getattr(args, "site_cmd", None) or "list"
    if cmd == "list":
        st = getattr(args, "status", None)
        en = True if st == "enabled" else (False if st == "disabled" else None)
        return sites.list_site_rules(domain=getattr(args, "domain", None), enabled=en)
    if cmd in ("show", "inspect"):
        return sites.inspect_site_rule(args.id)
    if cmd == "match":
        matches = sites.match_site_rules(args.url, include_generic=bool(getattr(args, "generic", False)))
        items = []
        for m in matches:
            r = m["rule"]
            items.append({"id": r.get("id"), "name": r.get("name"), "version": r.get("version"),
                          "source": r.get("_source") or "local", "enabled": bool(r.get("_enabled")),
                          "category": r.get("category"), "matched_domain": m["matched_domain"],
                          "specificity": m["specificity"], "priority": r.get("priority", 0),
                          "wait": r.get("wait"), "pacing": r.get("pacing")})
        primary = sites.site_context(args.url, mode="lite") if items else None
        return {"ok": True, "url": args.url, "matched": len(items), "matches": items,
                "primary": primary,
                "hint": "运行时仅自动应用启用的具体域名规则；通配符 '*' 仅作兜底说明。" if not items else
                        "open/goto 后自动应用有界等待/settle 与只读探测，并在自动上下文中返回流程提示。"}
    if cmd == "enable":
        return sites.enable_rule(args.id, enabled=True)
    if cmd == "disable":
        return sites.disable_rule(args.id)
    if cmd == "remove":
        return sites.remove_rule(args.id, yes=bool(getattr(args, "yes", False)))
    if cmd == "validate":
        p = Path(args.path).expanduser()
        if not p.exists():
            return {"ok": False, "code": "SITE_RULE_FILE_NOT_FOUND", "error": f"文件不存在: {p}"}
        try:
            data = json.loads(p.read_text(encoding="utf-8-sig"))
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "code": "SITE_RULE_BAD_JSON", "error": str(e)}
        if isinstance(data, dict) and data.get("kind") == "browserkit-site-pack":
            return sites.validate_pack(data)
        rules = data.get("rules") if isinstance(data, dict) and isinstance(data.get("rules"), list) else [data]
        results = [sites.validate_site_rule(r) for r in rules]
        return {"ok": all(x["ok"] for x in results), "count": len(results),
                "results": [{"ok": x["ok"], "errors": x["errors"], "warnings": x["warnings"],
                             "id": (x.get("rule") or {}).get("id") if x.get("rule") else None} for x in results],
                "disclaimer": C.disclaimer(compact=True)}
    if cmd == "install":
        return sites.install_site_rules_from_file(args.path, enable=bool(getattr(args, "enable", False)),
                                                  force=bool(getattr(args, "force", False)))
    if cmd == "status":
        return sites.site_status()
    if cmd == "disclaimer":
        return {"ok": True, "disclaimer": C.disclaimer()}
    return {"ok": False, "code": "SITE_UNKNOWN_CMD", "error": f"未知 site 子命令: {cmd}"}


def dispatch(args) -> dict:
    cmd = getattr(args, "cmd", None)
    if cmd in ("manage", "hub"):
        return _dispatch_manage(args)
    if cmd in ("eco", "ecosystem"):
        return _dispatch_eco(args)
    if cmd == "site":
        return _dispatch_site(args)
    return {"ok": False, "code": "ECO_UNKNOWN_CMD", "error": f"未知命令: {cmd}"}