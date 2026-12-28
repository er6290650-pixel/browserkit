"""Unified management system / 统一管理系统（v1.15）.

One management surface over:
- browserkit plugins / adapters (`plugins.py` engine; no duplicated storage)
- Chromium extensions / userscripts (same plugin engine, type=extension/userscript)
- declarative site adaptation rules (`ecosystem.sites`)
- health checks, attachment status and an offline HTML dashboard report

Design: management logic lives here; CLI (`ecosystem/cli.py`) and MCP are thin
adapters. Never prints secrets; report contains only metadata.
"""
from __future__ import annotations
from ..log_utils import ignore as _log_ignore

import html
import time
from pathlib import Path

from .. import __version__, config, paths, plugins
from . import common as C
from . import feedback, sites

TYPE_ALIASES = {
    "all": "all", "plugin": "plugin", "plugins": "plugin", "extension": "extension", "ext": "extension",
    "userscript": "userscript", "us": "userscript", "site": "site-rule", "rule": "site-rule",
    "rules": "site-rule", "site-rule": "site-rule", "site_rule": "site-rule",
}
BROAD_HOST_TOKENS = ("<all_urls>", "*://*/*", "http://*/*", "https://*/*")
SENSITIVE_PERMISSIONS = {"credentials", "clipboard", "local_files"}


def _risk_for(rec: dict) -> str:
    """Advisory risk label (not a sandbox)."""
    ptype = rec.get("type")
    if ptype == "site-rule":
        return "low"
    perms = [str(x).lower() for x in (rec.get("permissions") or [])]
    if ptype == "extension":
        ex = rec.get("extension") if isinstance(rec.get("extension"), dict) else {}
        hp = [str(x).lower() for x in (ex.get("host_permissions") or [])]
        allp = perms + hp
        if any(tok in allp for tok in BROAD_HOST_TOKENS):
            return "high"
        if any(x in allp for x in ("downloads", "webrequest", "cookies", "tabs", "history")):
            return "review"
        return "medium"
    if ptype == "userscript":
        if rec.get("warnings"):
            return "review"
        us = rec.get("userscript") if isinstance(rec.get("userscript"), dict) else {}
        if any("<all_urls>" in str(x) or "*://*/*" in str(x) for x in (us.get("matches") or []) + (us.get("includes") or [])):
            return "review"
        return "medium"
    if any(x in SENSITIVE_PERMISSIONS or x == "network" for x in perms):
        return "review"
    return "low"


def _unified_plugin_records(include_all: bool = False) -> list[dict]:
    lst = plugins.list_plugins(include_all=include_all)
    ext_map = {}
    try:
        for e in plugins.extension_list(include_browser=False).get("installed") or []:
            ext_map[e.get("id")] = e
    except Exception:
        _log_ignore(__name__, "line 65")
    us_map = {}
    try:
        for u in plugins.userscript_list(include_ecosystem=False).get("installed") or []:
            us_map[u.get("id")] = u
    except Exception:
        _log_ignore(__name__, "line 71")
    out = []
    for r in lst.get("plugins") or []:
        rid = r.get("id")
        ptype = r.get("type") or "plugin"
        rec = dict(r)
        rec["engine_type"] = ptype
        if ptype not in ("extension", "userscript"):
            rec["type"] = "plugin"
        if ptype == "extension" and rid in ext_map:
            e = ext_map[rid]
            rec["attached_to"] = list(e.get("attached_profiles") or [])
            rec["extension_dir_ok"] = e.get("extension_dir_ok")
            rec["warnings"] = list(e.get("warnings") or [])
        elif ptype == "userscript" and rid in us_map:
            u = us_map[rid]
            rec["attached_to"] = list(u.get("attached_profiles") or [])
            rec["warnings"] = list(u.get("warnings") or [])
        else:
            rec.setdefault("attached_to", [])
        rec["managed_by"] = "plugin"
        rec["risk"] = _risk_for(rec if ptype in ("extension", "userscript") else {**rec, "type": "plugin"})
        out.append(rec)
    return out


def _unified_site_records() -> list[dict]:
    res = sites.list_site_rules(include_all=True)
    out = []
    for r in res.get("rules") or []:
        out.append({
            "id": r.get("id"), "name": r.get("name"), "version": r.get("version"),
            "description": r.get("description") or "", "type": "site-rule",
            "source": r.get("source"), "installed": True, "enabled": bool(r.get("enabled")),
            "permissions": [], "risk": "low", "category": r.get("category"),
            "domains": r.get("domains") or [], "attached_to": ["global-by-hostname"] if r.get("enabled") else [],
            "managed_by": "site", "warnings": [], "updated_at": r.get("updated_at"),
        })
    return out


def all_items(include_all: bool = False) -> list[dict]:
    items = _unified_plugin_records(include_all=include_all) + _unified_site_records()
    order = {"plugin": 0, "extension": 1, "userscript": 2, "site-rule": 3}
    items.sort(key=lambda x: (0 if x.get("enabled") else 1, order.get(x.get("type"), 9),
                              str(x.get("source") or ""), str(x.get("id") or "")))
    return items


def list_all(kind: str = "all", status: str | None = None, query: str | None = None,
             include_all: bool = False) -> dict:
    k = TYPE_ALIASES.get(str(kind or "all").strip().lower())
    if not k:
        return {"ok": False, "code": "BAD_TYPE", "error": f"未知类型: {kind}",
                "allowed": sorted(set(TYPE_ALIASES))}
    status = str(status or "").strip().lower() or None
    if status and status not in ("enabled", "disabled", "installed"):
        return {"ok": False, "code": "BAD_STATUS", "error": "status 只能是 enabled / disabled / installed"}
    q = str(query or "").strip().lower()
    items = all_items(include_all=include_all)
    if k != "all":
        items = [x for x in items if x.get("type") == k]
    if status == "enabled":
        items = [x for x in items if x.get("enabled")]
    elif status == "disabled":
        items = [x for x in items if not x.get("enabled")]
    elif status == "installed":
        items = [x for x in items if x.get("installed", True)]
    if q:
        items = [x for x in items if q in " ".join(str(x.get(f) or "") for f in
                                                    ("id", "name", "description", "type", "source", "category")).lower()]
    counts = {"total": len(items)}
    for t in ("plugin", "extension", "userscript", "site-rule"):
        sel = [x for x in items if x.get("type") == t]
        counts[t] = len(sel)
        counts[t + "_enabled"] = sum(1 for x in sel if x.get("enabled"))
    return {"ok": True, "count": len(items), "counts": counts, "items": items,
            "policy": {"management_only": True, "no_auto_enable": True, "risk_labels_are_advisory": True},
            "disclaimer": C.disclaimer(compact=True),
            "hint": "bk manage show <id> 查看详情；bk manage enable/disable/remove <id> 管理；bk manage report 生成离线仪表盘。"}


def _find_item(ident: str) -> dict | None:
    ident = str(ident or "").strip()
    if not ident:
        return None
    for x in all_items(include_all=False):
        if x.get("id") == ident:
            return x
    return None


def show(ident: str) -> dict:
    ident = str(ident or "").strip()
    if not ident:
        return {"ok": False, "code": "MISSING_ID", "error": "需要插件/扩展/用户脚本/站点规则 id"}
    if sites.inspect_site_rule(ident).get("ok"):
        inf = sites.inspect_site_rule(ident)
        inf["type"] = "site-rule"
        inf["managed_by"] = "site"
        inf["risk"] = "low"
        inf["can_attach"] = False
        inf["disclaimer"] = C.disclaimer(compact=True)
        return inf
    inf = plugins.info(ident)
    if isinstance(inf, dict) and inf.get("ok"):
        rec = dict(inf)
        ptype = rec.get("type") or "plugin"
        if ptype == "extension":
            lst = plugins.extension_list(include_browser=False).get("installed") or []
            hit = next((e for e in lst if e.get("id") == ident), None)
            if hit:
                rec["attached_to"] = list(hit.get("attached_profiles") or [])
                rec["extension_dir_ok"] = hit.get("extension_dir_ok")
                rec["warnings"] = list(hit.get("warnings") or [])
        elif ptype == "userscript":
            lst = plugins.userscript_list(include_ecosystem=False).get("installed") or []
            hit = next((e for e in lst if e.get("id") == ident), None)
            if hit:
                rec["attached_to"] = list(hit.get("attached_profiles") or [])
                rec["warnings"] = list(hit.get("warnings") or [])
        if ptype not in ("extension", "userscript"):
            rec["engine_type"] = ptype
            rec["type"] = "plugin"
        rec["managed_by"] = "plugin"
        rec["risk"] = _risk_for(rec if ptype in ("extension", "userscript") else {**rec, "type": "plugin"})
        rec["can_attach"] = ptype in ("extension", "userscript")
        rec["disclaimer"] = C.disclaimer(compact=True)
        return rec
    return {"ok": False, "code": "NOT_FOUND", "error": f"未找到受管项: {ident}",
            "hint": "bk manage list --all 查看已安装/生态/市场项；或 bk site list 查看站点规则。"}


def enable(ident: str) -> dict:
    if sites.inspect_site_rule(ident).get("ok"):
        return sites.enable_rule(ident, enabled=True)
    return plugins.enable_plugin(ident)


def disable(ident: str) -> dict:
    if sites.inspect_site_rule(ident).get("ok"):
        return sites.disable_rule(ident)
    return plugins.disable_plugin(ident)


def remove(ident: str, yes: bool = False) -> dict:
    if sites.inspect_site_rule(ident).get("ok"):
        return sites.remove_rule(ident, yes=yes)
    return plugins.remove_plugin(ident, yes=yes)


def attach(ident: str, profile: str = "default", detach: bool = False) -> dict:
    if sites.inspect_site_rule(ident).get("ok"):
        return {"ok": False, "code": "SITE_RULE_GLOBAL", "error": "站点规则按域名全局匹配，不需要 attach 到 profile",
                "hint": f"bk site enable {ident} 启用 / bk site disable {ident} 禁用"}
    inf = plugins.info(ident)
    if not isinstance(inf, dict) or not inf.get("ok"):
        return {"ok": False, "code": "NOT_FOUND", "error": f"未找到受管项: {ident}"}
    ptype = inf.get("type") or "plugin"
    if ptype == "extension":
        return plugins.extension_attach(ident, profile=profile, detach=detach)
    if ptype == "userscript":
        return plugins.userscript_attach(ident, profile=profile, detach=detach)
    return {"ok": False, "code": "NOT_ATTACHABLE", "error": f"类型 {ptype} 不支持 attach 到 profile",
            "hint": "只有扩展/用户脚本需要 attach；CLI 插件用 bk plugin run <id> -- ..."}


def health() -> dict:
    errors: list[dict] = []
    warnings: list[dict] = []
    # 1) plugin engine health
    try:
        pd = plugins.doctor()
        for it in pd.get("issues") or []:
            errors.append({"scope": "plugin", "id": it.get("id"), "message": "; ".join(it.get("errors") or [])})
    except Exception as e:  # noqa: BLE001
        errors.append({"scope": "plugin", "id": None, "message": f"plugin doctor failed: {type(e).__name__}: {e}"})
    # 2) site rule health
    state = sites.load_state()
    for p in sorted(sites._rules_dir().glob("*.json")):
        rid = p.stem
        rule = C.read_json(p, None)
        val = sites.validate_site_rule(rule)
        if not val.get("ok"):
            errors.append({"scope": "site-rule", "id": rid,
                           "message": "; ".join((val.get("errors") or [])[:4])})
        meta = (state.get("rules") or {}).get(rid)
        if not isinstance(meta, dict):
            warnings.append({"scope": "site-rule", "id": rid, "message": "本地规则未在 state.json 登记（按禁用处理）"})
    # 3) attachments & advisory risk
    try:
        doc = config.load_profiles_doc()
        profs = doc.get("profiles") or {}
        plugin_by_id = {x.get("id"): x for x in all_items(include_all=False) if x.get("managed_by") == "plugin"}
        for pname, pconf in profs.items():
            if not isinstance(pconf, dict):
                continue
            merged = {**config.DEFAULT_PROFILE, **pconf}
            engine = merged.get("engine") or "camoufox"
            for eid in merged.get("extensions") or []:
                rec = plugin_by_id.get(eid)
                if not rec or rec.get("type") != "extension":
                    warnings.append({"scope": "profile", "id": pname,
                                     "message": f"attached extension '{eid}' not installed"})
                elif not rec.get("enabled"):
                    warnings.append({"scope": "profile", "id": pname,
                                     "message": f"attached extension '{eid}' is disabled; it will not load"})
                elif engine != "chromium":
                    warnings.append({"scope": "profile", "id": pname,
                                     "message": f"profile engine is {engine}; Chromium extension '{eid}' will not load"})
                elif rec.get("risk") == "high":
                    warnings.append({"scope": "profile", "id": pname,
                                     "message": f"enabled extension '{eid}' requests broad host access; review source/trust"})
            for uid in merged.get("userscripts") or []:
                rec = plugin_by_id.get(uid)
                if not rec or rec.get("type") != "userscript":
                    warnings.append({"scope": "profile", "id": pname,
                                     "message": f"attached userscript '{uid}' not installed"})
                elif not rec.get("enabled"):
                    warnings.append({"scope": "profile", "id": pname,
                                     "message": f"attached userscript '{uid}' is disabled; it will not inject"})
    except Exception as e:  # noqa: BLE001
        warnings.append({"scope": "profiles", "id": None, "message": f"profile check failed: {type(e).__name__}: {e}"})
    # 4) feeds stale hint (not an error)
    last = state.get("last_sync")
    if state.get("feeds") and not last:
        warnings.append({"scope": "feeds", "id": None, "message": "已配置社区 feed 但尚未 sync；bk eco sync --yes --enable"})
    score = max(0, 100 - 15 * len(errors) - 5 * len(warnings))
    return {"ok": not errors, "score": score, "errors": errors, "warnings": warnings,
            "checks": {"plugins": "ok" if not any(e["scope"] == "plugin" for e in errors) else "error",
                       "site_rules": "ok" if not any(e["scope"] == "site-rule" for e in errors) else "error",
                       "profiles": "ok" if not any(w["scope"] in ("profile", "profiles") for w in warnings) else "warn"},
            "policy": "risk labels are advisory, not a sandbox; review third-party code/rules before enabling",
            "disclaimer": C.disclaimer(compact=True)}


def overview() -> dict:
    items = all_items(include_all=False)
    try:
        pst = plugins.status()
        pc = pst.get("counts") or {}
    except Exception:  # noqa: BLE001
        pst, pc = {}, {}
    ss = sites.site_status()
    es = feedback.eco_status()
    efb = es.get("feedback") if isinstance(es.get("feedback"), dict) else {}
    try:
        doc = config.load_profiles_doc()
        profs = doc.get("profiles") or {}
        attached_ext = sum(len((v or {}).get("extensions") or []) for v in profs.values() if isinstance(v, dict))
        attached_us = sum(len((v or {}).get("userscripts") or []) for v in profs.values() if isinstance(v, dict))
        prof_count = len(profs)
    except Exception:  # noqa: BLE001
        prof_count, attached_ext, attached_us = 0, 0, 0
    h = health()
    return {
        "ok": True, "version": __version__, "generated_at": C.now_iso(),
        "management": {
            "total_items": len(items),
            "by_type": {t: sum(1 for x in items if x.get("type") == t) for t in ("plugin", "extension", "userscript", "site-rule")},
            "enabled": sum(1 for x in items if x.get("enabled")),
            "disabled": sum(1 for x in items if not x.get("enabled")),
            "risk_high": [x["id"] for x in items if x.get("risk") == "high"],
            "risk_review": [x["id"] for x in items if x.get("risk") == "review"],
        },
        "plugins": {"counts": pc, "hooks_auto": pst.get("hooks_auto"), "marketplace": pst.get("marketplace_index")},
        "site_rules": {"total": ss["rules_total"], "enabled": ss["rules_enabled"],
                       "builtin": ss["builtin_rules"], "local": ss["local_rules"],
                       "feeds": ss["feeds"], "packs": ss["packs"], "last_sync": ss["last_sync"]},
        "feedback": {"hosts_tracked": efb.get("hosts_tracked", 0), "manual": efb.get("manual", 0),
                     "last_collect": efb.get("last_collect"), "proposals": es.get("proposals") or {}},
        "profiles": {"count": prof_count, "attached_extensions": attached_ext, "attached_userscripts": attached_us},
        "health": {"ok": h["ok"], "score": h["score"], "errors": len(h["errors"]), "warnings": len(h["warnings"])},
        "policy": {"local_first": True, "auto_download": False, "auto_execute": False,
                   "remote_requires_yes": True, "remote_rules_disabled_by_default": True,
                   "risk_labels_advisory": True},
        "disclaimer": C.disclaimer(compact=True),
        "hint": "bk manage list --all / bk manage health / bk manage report；bk eco status 查看生态优化闭环。",
    }


# ---------------------------------------------------------------------------
# Offline HTML dashboard
# ---------------------------------------------------------------------------
def _esc(v) -> str:
    return html.escape("" if v is None else str(v), quote=True)


def render_report(out: str | None = None) -> dict:
    """Render a self-contained offline HTML dashboard (metadata only, no scripts)."""
    ov = overview()
    h = health()
    items = all_items(include_all=False)
    site_list = sites.list_site_rules(include_all=True).get("rules") or []
    props = feedback.list_proposals(limit=50).get("proposals") or []
    feeds = sites.feed_list()
    gen = C.now_iso()

    def badge(ok, yes="yes", no="no"):
        cls = "ok" if ok else "warn"
        return f'<span class="badge {cls}">{_esc(yes if ok else no)}</span>'

    rows_items = "".join(
        f"<tr><td><code>{_esc(x.get('id'))}</code></td><td>{_esc(x.get('type'))}</td>"
        f"<td>{_esc(x.get('name'))}</td><td>{_esc(x.get('version'))}</td><td>{_esc(x.get('source'))}</td>"
        f"<td>{badge(x.get('enabled'), 'enabled', 'disabled')}</td>"
        f"<td>{_esc(x.get('risk'))}</td><td>{_esc(', '.join(x.get('attached_to') or []) or '-')}</td></tr>"
        for x in items
    ) or '<tr><td colspan="8">No items / 暂无受管项</td></tr>'

    rows_sites = "".join(
        f"<tr><td><code>{_esc(r.get('id'))}</code></td><td>{_esc(r.get('name'))}</td>"
        f"<td>{_esc(r.get('version'))}</td><td>{_esc(r.get('source'))}</td>"
        f"<td>{badge(r.get('enabled'), 'enabled', 'disabled')}</td>"
        f"<td>{_esc(', '.join(r.get('domains') or []))}</td><td>{_esc(r.get('category'))}</td></tr>"
        for r in site_list
    ) or '<tr><td colspan="7">No site rules / 暂无站点规则</td></tr>'

    rows_props = "".join(
        f"<tr><td><code>{_esc(p.get('id'))}</code></td><td>{_esc(p.get('site'))}</td>"
        f"<td>{_esc(p.get('status'))}</td><td>{_esc(p.get('rule_id'))}</td>"
        f"<td>{_esc(p.get('created_at'))}</td></tr>"
        for p in props
    ) or '<tr><td colspan="5">No proposals / 暂无提案</td></tr>'

    issues = ""
    for e in h.get("errors") or []:
        issues += f'<li class="err">[{_esc(e.get("scope"))}] {_esc(e.get("id"))}: {_esc(e.get("message"))}</li>'
    for w in h.get("warnings") or []:
        issues += f'<li class="warn">[{_esc(w.get("scope"))}] {_esc(w.get("id"))}: {_esc(w.get("message"))}</li>'
    if not issues:
        issues = '<li class="ok">All checks passed / 全部检查通过</li>'

    feed_rows = "".join(
        f"<tr><td><code>{_esc(f.get('id'))}</code></td><td>{_esc(f.get('url'))}</td><td>{_esc(f.get('enabled'))}</td></tr>"
        for f in feeds.get("feeds") or []
    ) or '<tr><td colspan="3">No community feeds configured / 尚未配置社区 feed</td></tr>'

    page = f"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>browserkit Manage Dashboard</title>
<style>
:root {{ color-scheme: light dark; }}
body {{ font-family: system-ui, -apple-system, "Segoe UI", sans-serif; margin: 24px; line-height: 1.5; }}
h1 {{ font-size: 22px; margin: 0 0 4px; }} h2 {{ font-size: 16px; margin: 22px 0 8px; }}
.meta {{ opacity: .75; font-size: 13px; }}
.grid {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(160px, 1fr)); gap: 10px; margin-top: 14px; }}
.card {{ border: 1px solid #8884; border-radius: 8px; padding: 10px 12px; }}
.card b {{ font-size: 20px; display: block; }}
table {{ border-collapse: collapse; width: 100%; font-size: 13px; }}
th, td {{ border-bottom: 1px solid #8883; padding: 6px 8px; text-align: left; vertical-align: top; }}
code {{ font-size: 12px; }}
.badge {{ border-radius: 10px; padding: 1px 8px; font-size: 12px; }}
.badge.ok {{ background: #2e7d3233; }} .badge.warn {{ background: #b26a0033; }}
ul.issues {{ padding-left: 18px; }} li.err {{ color: #c62828; }} li.warn {{ color: #b26a00; }} li.ok {{ color: #2e7d32; }}
details {{ margin-top: 10px; }} pre {{ white-space: pre-wrap; font-size: 12px; }}
footer {{ margin-top: 26px; font-size: 12px; opacity: .8; border-top: 1px solid #8884; padding-top: 10px; }}
</style></head><body>
<h1>browserkit Manage Dashboard</h1>
<div class="meta">v{_esc(ov.get('version'))} · generated {_esc(gen)} · offline report (no scripts, no network, metadata only)</div>
<div class="grid">
<div class="card"><b>{_esc(ov['management']['total_items'])}</b>managed items / 受管项</div>
<div class="card"><b>{_esc(ov['plugins']['counts'].get('ecosystem_adapters', 0))}</b>ecosystem adapters / 生态适配器</div>
<div class="card"><b>{_esc(ov['site_rules']['enabled'])}/{_esc(ov['site_rules']['total'])}</b>site rules enabled / 启用站点规则</div>
<div class="card"><b>{_esc(ov['feedback']['hosts_tracked'])}</b>feedback hosts (local) / 本地反馈站点</div>
<div class="card"><b>{_esc(ov['health']['score'])}</b>health score / 健康分</div>
<div class="card"><b>{_esc(ov['profiles']['count'])}</b>profiles / 指纹档案</div>
</div>
<h2>Health / 健康检查</h2>
<ul class="issues">{issues}</ul>
<h2>Managed items / 受管项（插件 · 扩展 · 用户脚本 · 站点规则）</h2>
<table><thead><tr><th>ID</th><th>Type</th><th>Name</th><th>Ver</th><th>Source</th><th>State</th><th>Risk*</th><th>Attached</th></tr></thead>
<tbody>{rows_items}</tbody></table>
<h2>Site adaptation rules / 站点适配规则</h2>
<table><thead><tr><th>ID</th><th>Name</th><th>Ver</th><th>Source</th><th>State</th><th>Domains</th><th>Category</th></tr></thead>
<tbody>{rows_sites}</tbody></table>
<h2>Optimization proposals / 优化提案</h2>
<table><thead><tr><th>ID</th><th>Site</th><th>Status</th><th>Rule</th><th>Created</th></tr></thead>
<tbody>{rows_props}</tbody></table>
<h2>Community feeds / 社区规则源</h2>
<table><thead><tr><th>ID</th><th>Source</th><th>Enabled</th></tr></thead>
<tbody>{feed_rows}</tbody></table>
<footer>
<p>* Risk labels are advisory, not a sandbox. / 风险标签仅为提示，不是沙箱隔离。</p>
<p>{_esc(C.DISCLAIMER_ZH)}</p>
<p>{_esc(C.DISCLAIMER_EN)}</p>
</footer>
</body></html>
"""
    out_path = Path(out).expanduser() if out else (C.reports_dir() / f"manage-{time.strftime('%Y%m%d-%H%M%S')}.html")
    if out_path.exists() and out_path.is_dir():
        out_path = out_path / f"manage-{time.strftime('%Y%m%d-%H%M%S')}.html"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(page, encoding="utf-8", newline="\n")
    return {"ok": True, "report": str(out_path.resolve()), "bytes": len(page.encode("utf-8")),
            "items": len(items), "site_rules": len(site_list), "proposals": len(props),
            "offline": True, "hint": "离线单文件 HTML（无脚本、无外链、无网络请求）；可直接用浏览器打开或归档。"}
