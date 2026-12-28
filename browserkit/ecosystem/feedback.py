"""Local feedback -> site proposal -> review -> publish loop / 生态优化闭环（v1.15）.

Flow:
1. `collect_from_journal` aggregates **non-private** local signals per hostname
   (action ok/fail counts, low-confidence adaptive hits, challenge/error counts).
   No URL paths/queries, page text, titles, inputs or credentials are stored.
2. `feedback_add` records explicit user/agent notes about a site.
3. `propose` merges evidence + declarative patch into a candidate site rule.
4. `review_proposal(approve=True)` validates and installs locally (enabled).
   Reject keeps the proposal for history.
5. `export_proposal` emits a community pack (pack_import/pack_export/feeds).
"""
from __future__ import annotations
from ..log_utils import ignore as _log_ignore
import json
import re
import time
import uuid
from pathlib import Path

from . import common as C
from . import sites

FEEDBACK_KINDS = ("selector_broken", "layout_change", "challenge", "workflow_improvement",
                  "download_hint", "rate_limit", "other")
_ALLOWED_DETAIL_KEYS = ("selector", "action", "code", "page_kind", "rule_id", "duration_ms")
_URL_RE = re.compile(r"https?://\S+", re.I)


def _signals_path() -> Path:
    return C.feedback_dir() / "signals.json"


def _manual_path() -> Path:
    return C.feedback_dir() / "manual.jsonl"


def _proposal_path(pid: str) -> Path:
    return C.proposals_dir() / f"{pid}.json"


def _scrub_note(text, limit: int = 500) -> str:
    s = str(text or "").strip()
    s = _URL_RE.sub("[url]", s)
    s = re.sub(r"\s+", " ", s)
    return s[:limit]


def _clean_details(details) -> dict:
    out = {}
    if not isinstance(details, dict):
        return out
    for k in _ALLOWED_DETAIL_KEYS:
        if k in details and details[k] not in (None, ""):
            v = details[k]
            if isinstance(v, (int, float)) and not isinstance(v, bool):
                out[k] = v
            else:
                out[k] = C.clean_text(v, 200)
    return out


def _load_signals() -> dict:
    data = C.read_json(_signals_path(), None)
    if not isinstance(data, dict) or not isinstance(data.get("hosts"), dict):
        return {"schema": C.SCHEMA_VERSION, "updated_at": None, "hosts": {}, "privacy": _PRIVACY_NOTE}
    return data


_PRIVACY_NOTE = ("local-only aggregate by hostname: action counts / fail codes / low-confidence adaptive / "
                 "challenge signals; never stores URL paths, queries, page text, titles, inputs or credentials")


def collect_from_journal(days: int = 14, dry_run: bool = False) -> dict:
    """Aggregate local journal signals by hostname (non-private counters only)."""
    from .. import journal

    root = journal.journal_root()
    now = time.time()
    cutoff = now - max(1, int(days)) * 86400
    prev_state = _load_signals()
    prev_last_ts = float(((prev_state.get("last_collect") or {}).get("last_ts") or 0))
    effective_cutoff = max(cutoff, prev_last_ts)
    files = sorted(root.glob("????-??-??.jsonl")) if root.exists() else []
    agg: dict[str, dict] = {}
    scanned = 0
    max_ts = prev_last_ts
    for fp in files:
        try:
            if fp.stat().st_mtime < cutoff - 86400:
                continue
            with open(fp, "r", encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        e = json.loads(line)
                    except Exception:
                        _log_ignore(__name__, "line 100"); continue
                    if not isinstance(e, dict):
                        continue
                    ts = float(e.get("ts") or 0)
                    if ts and ts <= effective_cutoff:
                        continue
                    if ts and ts > max_ts:
                        max_ts = ts
                    url = e.get("url")
                    if not url:
                        params = e.get("params") if isinstance(e.get("params"), dict) else {}
                        url = params.get("url")
                    host = C.hostname_of(url) if isinstance(url, str) else ""
                    if not host:
                        continue
                    scanned += 1
                    h = agg.setdefault(host, {
                        "host": host, "samples": 0, "actions": {}, "fail_codes": {},
                        "low_adaptive": 0, "challenge_signals": 0, "captcha_signals": 0,
                        "first_seen": ts or None, "last_seen": ts or None,
                    })
                    h["samples"] += 1
                    if ts:
                        h["last_seen"] = max(h["last_seen"] or ts, ts)
                        h["first_seen"] = min(h["first_seen"] or ts, ts)
                    act = str(e.get("action") or e.get("kind") or "unknown")
                    slot = h["actions"].setdefault(act, {"count": 0, "ok": 0, "fail": 0})
                    slot["count"] += 1
                    ok = e.get("ok")
                    if ok is True:
                        slot["ok"] += 1
                    elif ok is False:
                        slot["fail"] += 1
                    code = e.get("code")
                    if code:
                        if ok is False or "ERROR" in str(code) or "LOW" in str(code):
                            h["fail_codes"][str(code)] = h["fail_codes"].get(str(code), 0) + 1
                        if code == "ADAPTIVE_LOW_CONFIDENCE":
                            h["low_adaptive"] += 1
                        if "CHALLENGE" in str(code) or "CAPTCHA" in str(code):
                            h["challenge_signals"] += 1
                    err = str(e.get("error") or "").lower()
                    if "challenge" in err or "验证" in err:
                        h["challenge_signals"] += 1
                    summ = e.get("summary") if isinstance(e.get("summary"), dict) else {}
                    if summ.get("captcha_alert") or summ.get("challenge"):
                        h["challenge_signals"] += 1
                    if act in ("wait_clear", "captcha") and ok is False:
                        h["challenge_signals"] += 1
        except Exception:
            _log_ignore(__name__, "line 150"); continue
    if dry_run:
        return {"ok": True, "dry_run": True, "scanned_entries": scanned, "hosts": len(agg),
                "top": _top_hosts(agg)[:10], "privacy": _PRIVACY_NOTE}

    state = prev_state
    hosts = state["hosts"]
    for host, add in agg.items():
        cur = hosts.get(host)
        if not isinstance(cur, dict):
            cur = {"host": host, "samples": 0, "actions": {}, "fail_codes": {},
                   "low_adaptive": 0, "challenge_signals": 0, "captcha_signals": 0,
                   "first_seen": None, "last_seen": None}
        cur["samples"] = int(cur.get("samples") or 0) + add["samples"]
        cur["low_adaptive"] = int(cur.get("low_adaptive") or 0) + add["low_adaptive"]
        cur["challenge_signals"] = int(cur.get("challenge_signals") or 0) + add["challenge_signals"]
        cur["captcha_signals"] = int(cur.get("captcha_signals") or 0) + add["captcha_signals"]
        for a, slot in add["actions"].items():
            d = cur["actions"].setdefault(a, {"count": 0, "ok": 0, "fail": 0})
            for k in ("count", "ok", "fail"):
                d[k] = int(d.get(k) or 0) + int(slot.get(k) or 0)
        for code, n in add["fail_codes"].items():
            cur["fail_codes"][code] = int(cur["fail_codes"].get(code) or 0) + n
        if add.get("first_seen"):
            cur["first_seen"] = min(cur["first_seen"] or add["first_seen"], add["first_seen"])
        if add.get("last_seen"):
            cur["last_seen"] = max(cur["last_seen"] or add["last_seen"], add["last_seen"])
        hosts[host] = cur
    state["schema"] = C.SCHEMA_VERSION
    state["updated_at"] = C.now_iso()
    state["privacy"] = _PRIVACY_NOTE
    state["last_collect"] = {"at": C.now_iso(), "days": int(days), "scanned_entries": scanned,
                             "hosts_in_batch": len(agg), "last_ts": max_ts}
    C.atomic_write_json(_signals_path(), state)
    return {"ok": True, "dry_run": False, "scanned_entries": scanned, "hosts": len(agg),
            "total_hosts": len(hosts), "top": _top_hosts(agg)[:10], "privacy": _PRIVACY_NOTE,
            "hint": "仅本机聚合；不含 URL 路径/查询串/正文/凭据。bk eco propose --site <host> 可生成站点规则草案。"}


def _host_issue_score(h: dict) -> float:
    actions = h.get("actions") or {}
    fails = sum(int(v.get("fail") or 0) for v in actions.values() if isinstance(v, dict))
    total = sum(int(v.get("count") or 0) for v in actions.values() if isinstance(v, dict))
    score = fails * 3 + int(h.get("low_adaptive") or 0) * 2 + int(h.get("challenge_signals") or 0) * 2
    if total and fails:
        score += (fails / total) * 2
    return round(score, 2)


def _top_hosts(hosts: dict) -> list[dict]:
    items = []
    for host, h in (hosts or {}).items():
        if not isinstance(h, dict):
            continue
        actions = h.get("actions") or {}
        fails = sum(int(v.get("fail") or 0) for v in actions.values() if isinstance(v, dict))
        items.append({"host": host, "samples": int(h.get("samples") or 0), "fails": fails,
                      "low_adaptive": int(h.get("low_adaptive") or 0),
                      "challenge_signals": int(h.get("challenge_signals") or 0),
                      "issue_score": _host_issue_score(h), "last_seen": h.get("last_seen")})
    items.sort(key=lambda x: (-x["issue_score"], -x["samples"], x["host"]))
    return items


def feedback_add(site: str, kind: str, note: str = "", details: dict | None = None) -> dict:
    host = C.hostname_of(site) or C.normalize_domain(site)
    if not host or not C.valid_domain_pattern(host) or host == "*":
        return {"ok": False, "code": "BAD_SITE", "error": f"需要具体域名（不支持通配符）: {site!r}"}
    kind = str(kind or "").strip().lower()
    if kind not in FEEDBACK_KINDS:
        return {"ok": False, "code": "BAD_FEEDBACK_KIND", "error": f"kind 只能是: {', '.join(FEEDBACK_KINDS)}"}
    rec = {"schema": C.SCHEMA_VERSION, "ts": C.now_ts(), "time": C.now_iso(), "site": host, "kind": kind,
           "note": _scrub_note(note), "details": _clean_details(details)}
    C.feedback_dir().mkdir(parents=True, exist_ok=True)
    with open(_manual_path(), "a", encoding="utf-8", newline="\n") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    return {"ok": True, "recorded": rec, "privacy": "仅保存站点域名/类别/经过截断的备注；请勿写入凭据或隐私。"}


def list_feedback(site: str | None = None, kind: str | None = None, limit: int = 50) -> list[dict]:
    p = _manual_path()
    if not p.exists():
        return []
    host = C.hostname_of(site) if site else None
    out = []
    try:
        with open(p, "r", encoding="utf-8") as f:
            for line in f:
                try:
                    rec = json.loads(line)
                except Exception:
                    _log_ignore(__name__, "line 241"); continue
                if not isinstance(rec, dict):
                    continue
                if host and rec.get("site") != host:
                    continue
                if kind and rec.get("kind") != kind:
                    continue
                out.append(rec)
    except Exception:
        return []
    return out[-max(1, int(limit)):][::-1]


def signals_summary(site: str | None = None, limit: int = 20) -> dict:
    state = _load_signals()
    hosts = state.get("hosts") or {}
    manual = list_feedback(site=site, limit=100) if site else []
    if site:
        host = C.hostname_of(site) or C.normalize_domain(site)
        h = hosts.get(host)
        top = [{"host": host, **{k: v for k, v in (h or {}).items() if k != "host"},
                "issue_score": _host_issue_score(h or {}), "fails": sum(int(x.get("fail") or 0) for x in ((h or {}).get("actions") or {}).values() if isinstance(x, dict))}] if h else []
        return {"ok": True, "site": host, "signal": h, "top": top, "manual_feedback": manual,
                "privacy": _PRIVACY_NOTE, "disclaimer": C.disclaimer(compact=True)}
    return {"ok": True, "updated_at": state.get("updated_at"), "hosts_tracked": len(hosts),
            "top": _top_hosts(hosts)[:max(1, int(limit))],
            "manual_feedback_count": len(list_feedback(limit=10000)),
            "privacy": _PRIVACY_NOTE, "disclaimer": C.disclaimer(compact=True),
            "hint": "bk eco feedback collect 从本地日志聚合（仅域名+计数）；bk eco feedback add 记录人工反馈。"}


# ---------------------------------------------------------------------------
# Proposals / review
# ---------------------------------------------------------------------------
def _bump_patch(version: str) -> str:
    m = re.match(r"^(\d+)\.(\d+)\.(\d+)", str(version or "1.0.0"))
    if not m:
        return "1.0.1"
    return f"{m.group(1)}.{m.group(2)}.{int(m.group(3)) + 1}"


def _new_proposal_id() -> str:
    return f"prop-{time.strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:6]}"


def inspect_proposal(pid: str) -> dict:
    p = _proposal_path(str(pid or "").strip())
    data = C.read_json(p, None)
    if not isinstance(data, dict):
        return {"ok": False, "code": "PROPOSAL_NOT_FOUND", "error": f"未找到提案: {pid}"}
    out = dict(data)
    out["ok"] = True
    return out


def list_proposals(status: str | None = None, limit: int = 50) -> dict:
    C.ensure_eco_dirs()
    items = []
    for p in sorted(C.proposals_dir().glob("*.json")):
        d = C.read_json(p, None)
        if not isinstance(d, dict):
            continue
        if status and d.get("status") != status:
            continue
        r = d.get("rule") if isinstance(d.get("rule"), dict) else {}
        items.append({"id": d.get("id") or p.stem, "title": d.get("title"), "site": d.get("site"),
                      "status": d.get("status"), "valid": bool(d.get("valid")),
                      "rule_id": d.get("rule_id") or r.get("id"), "version": r.get("version"),
                      "created_at": d.get("created_at"), "updated_at": d.get("updated_at"),
                      "note": d.get("note")})
    items.sort(key=lambda x: x.get("created_at") or "", reverse=True)
    return {"ok": True, "count": len(items), "proposals": items[:max(1, int(limit))],
            "hint": "bk eco show <id> 查看详情；bk eco approve <id> 审核通过并启用；bk eco reject <id> 拒绝。"}


def _build_base_rule(site: str, base_rule_id: str | None = None) -> dict | None:
    if base_rule_id:
        inf = sites.inspect_site_rule(base_rule_id)
        if inf.get("ok"):
            return C.deep_merge({}, inf["rule"])
    m = sites.match_site_rule(f"https://{site}/")
    if m:
        return {k: v for k, v in m["rule"].items() if not str(k).startswith("_")}
    return None


def propose(site: str, base_rule_id: str | None = None, patch: dict | None = None,
            sets: dict | None = None, title: str | None = None, note: str = "") -> dict:
    host = C.hostname_of(site) or C.normalize_domain(site)
    if not host or not C.valid_domain_pattern(host) or host == "*":
        return {"ok": False, "code": "BAD_SITE", "error": f"需要具体域名（不支持通配符）: {site!r}"}
    if patch is not None and not isinstance(patch, dict):
        return {"ok": False, "code": "BAD_PATCH", "error": "patch 必须是 JSON 对象"}
    base = _build_base_rule(host, base_rule_id)
    existed = base is not None
    if base is None:
        base = {
            "schema": C.SCHEMA_VERSION, "id": "site-" + C.slug(host, 48), "name": host,
            "version": "1.0.0", "updated_at": C.today_str(), "author": "local-proposal",
            "license": "declarative metadata; see disclaimer", "domains": [host],
            "category": "custom", "description": "", "workflow": {"steps": []},
        }
    rule_id = base.get("id")
    if isinstance(patch, dict):
        p = C.deep_merge({}, patch)
        p.pop("id", None)
        base = C.deep_merge(base, p)
    if sets:
        for k, v in sets.items():
            try:
                C.deep_set(base, k, v)
            except Exception as e:  # noqa: BLE001
                return {"ok": False, "code": "BAD_SET", "error": f"set {k}: {e}"}
    base["id"] = rule_id
    if existed:
        # ensure domains still include the site
        doms = list(base.get("domains") or [])
        if not any(C.domain_specificity(d, host) > 0 for d in doms):
            doms.append(host)
        base["domains"] = doms
    else:
        base["domains"] = list(base.get("domains") or [host])
    if not sets or "version" not in (sets or {}):
        if existed and base.get("version") == (_build_base_rule(host, base_rule_id) or {}).get("version"):
            base["version"] = _bump_patch(base.get("version") or "1.0.0")
    base["updated_at"] = C.today_str()
    base["disclaimer"] = C.DISCLAIMER_ZH
    val = sites.validate_site_rule(base)
    sig = signals_summary(host)
    pid = _new_proposal_id()
    proposal = {
        "schema": C.SCHEMA_VERSION, "id": pid, "kind": "site-rule-proposal",
        "title": C.clean_text(title or f"{host} site adaptation proposal", 160),
        "site": host, "rule_id": rule_id, "base_rule_id": base_rule_id or (rule_id if existed else None),
        "base_was_builtin": bool(existed and _local_rule_path_missing(rule_id)),
        "status": "draft" if val["ok"] else "needs_fix", "valid": val["ok"],
        "errors": val["errors"], "warnings": val["warnings"], "note": _scrub_note(note, 600),
        "created_at": C.now_iso(), "updated_at": C.now_iso(),
        "evidence": {"signal": sig.get("signal"), "manual_feedback": sig.get("manual_feedback") or []},
        "rule": {k: v for k, v in base.items() if not str(k).startswith("_")},
        "disclaimer": C.disclaimer(compact=True),
    }
    C.atomic_write_json(_proposal_path(pid), proposal)
    if not val["ok"]:
        return {"ok": False, "code": "PROPOSAL_INVALID", "proposal": pid, "errors": val["errors"],
                "warnings": val["warnings"], "status": proposal["status"],
                "hint": "bk eco edit <proposal> --set key=value 修正，或 bk eco reject <proposal> 丢弃；"
                        "规则禁止 script/eval/inject/command 等可执行字段。"}
    return {"ok": True, "proposal": pid, "rule": rule_id, "site": host, "version": base.get("version"),
            "status": proposal["status"], "warnings": val["warnings"],
            "next": f"bk eco approve {pid}（安装并启用）或 bk eco reject {pid}",
            "disclaimer": C.disclaimer(compact=True)}


def _local_rule_path_missing(rule_id: str) -> bool:
    return not sites._local_rule_path(rule_id).exists()


def edit_proposal(pid: str, patch: dict | None = None, sets: dict | None = None, note: str | None = None) -> dict:
    inf = inspect_proposal(pid)
    if not inf.get("ok"):
        return inf
    proposal = {k: v for k, v in inf.items() if k != "ok"}
    if proposal.get("status") in ("approved", "rejected"):
        return {"ok": False, "code": "PROPOSAL_CLOSED", "error": f"提案已 {proposal['status']}，不能再编辑；可新建提案。"}
    rule = C.deep_merge({}, proposal.get("rule") or {})
    if isinstance(patch, dict):
        p = C.deep_merge({}, patch)
        p.pop("id", None)
        rule = C.deep_merge(rule, p)
    for k, v in (sets or {}).items():
        C.deep_set(rule, k, v)
    rule["id"] = proposal.get("rule_id")
    val = sites.validate_site_rule(rule)
    proposal["rule"] = {k: v for k, v in rule.items() if not str(k).startswith("_")}
    proposal["valid"] = val["ok"]
    proposal["errors"] = val["errors"]
    proposal["warnings"] = val["warnings"]
    proposal["status"] = "draft" if val["ok"] else "needs_fix"
    if note is not None:
        proposal["note"] = _scrub_note(note, 600)
    proposal["updated_at"] = C.now_iso()
    C.atomic_write_json(_proposal_path(pid), proposal)
    return {"ok": val["ok"], "proposal": pid, "status": proposal["status"], "errors": val["errors"],
            "warnings": val["warnings"], "rule": proposal["rule"]}


def review_proposal(pid: str, approve: bool = True, note: str = "") -> dict:
    inf = inspect_proposal(pid)
    if not inf.get("ok"):
        return inf
    proposal = {k: v for k, v in inf.items() if k != "ok"}
    if proposal.get("status") == "approved" and approve:
        return {"ok": True, "proposal": pid, "status": "approved", "already": True,
                "rule": proposal.get("rule_id"), "note": "提案已通过并安装"}
    if not approve:
        proposal["status"] = "rejected"
        proposal["reviewed_at"] = C.now_iso()
        proposal["review_note"] = _scrub_note(note, 300)
        proposal["updated_at"] = C.now_iso()
        C.atomic_write_json(_proposal_path(pid), proposal)
        return {"ok": True, "proposal": pid, "status": "rejected", "rule": proposal.get("rule_id")}
    rule = proposal.get("rule")
    val = sites.validate_site_rule(rule)
    if not val["ok"]:
        return {"ok": False, "code": "PROPOSAL_INVALID", "error": "提案规则未通过校验，先 bk eco edit 修正",
                "errors": val["errors"], "proposal": pid}
    inst = sites.install_site_rule(rule, enabled=True, source="proposal", pack_id=proposal.get("id"), force=True)
    if not inst.get("ok"):
        return {"ok": False, "code": inst.get("code") or "APPLY_FAILED", "error": inst.get("error") or "安装失败",
                "details": inst, "proposal": pid}
    proposal["status"] = "approved"
    proposal["reviewed_at"] = C.now_iso()
    proposal["review_note"] = _scrub_note(note, 300)
    proposal["updated_at"] = C.now_iso()
    proposal["installed"] = {"rule": inst.get("rule"), "version": inst.get("version"),
                             "enabled": True, "source": "proposal"}
    C.atomic_write_json(_proposal_path(pid), proposal)
    return {"ok": True, "proposal": pid, "status": "approved", "rule": inst.get("rule"),
            "version": inst.get("version"), "enabled": True, "backup_dir": inst.get("backup_dir"),
            "hint": "已应用到本地规则并启用；下次 open/goto 命中域名即生效。可 bk eco export --out pack.json 分享社区。",
            "disclaimer": C.disclaimer(compact=True)}


def export_proposal(pid: str, out: str | None = None) -> dict:
    inf = inspect_proposal(pid)
    if not inf.get("ok"):
        return inf
    if inf.get("status") != "approved":
        return {"ok": False, "code": "PROPOSAL_NOT_APPROVED", "error": "仅审核通过（approved）的提案可导出投稿",
                "hint": f"bk eco approve {pid} 后再导出"}
    rid = inf.get("rule_id") or (inf.get("rule") or {}).get("id")
    res = sites.pack_export(out=out, ids=[rid])
    if res.get("ok"):
        proposal = {k: v for k, v in inf.items() if k != "ok"}
        proposal["exported_at"] = C.now_iso()
        proposal["export_pack"] = res.get("pack")
        C.atomic_write_json(_proposal_path(pid), proposal)
    return res


def export_status() -> dict:
    C.ensure_eco_dirs()
    counts = {"draft": 0, "needs_fix": 0, "approved": 0, "rejected": 0, "other": 0}
    for p in C.proposals_dir().glob("*.json"):
        d = C.read_json(p, None)
        st = (d or {}).get("status") if isinstance(d, dict) else "other"
        counts[st if st in counts else "other"] += 1
    manual = len(list_feedback(limit=100000))
    sig = _load_signals()
    return {"proposals": counts, "manual_feedback": manual, "hosts_tracked": len(sig.get("hosts") or {}),
            "last_collect": sig.get("last_collect")}


def eco_status() -> dict:
    s = sites.site_status()
    e = export_status()
    return {"ok": True, "schema": C.SCHEMA_VERSION,
            "site_rules": {"total": s["rules_total"], "enabled": s["rules_enabled"],
                           "builtin": s["builtin_rules"], "local": s["local_rules"]},
            "feeds": s["feeds"], "packs": s["packs"], "last_sync": s["last_sync"],
            "feedback": {"hosts_tracked": e["hosts_tracked"], "manual": e["manual_feedback"],
                         "last_collect": e["last_collect"]},
            "proposals": e["proposals"],
            "workflow": ["feedback collect/add", "eco propose", "eco edit", "eco approve/reject",
                         "site enable + runtime apply", "eco export -> community feed", "eco sync --yes"],
            "policy": s["policy"], "disclaimer": C.disclaimer(compact=True),
            "hint": "bk eco feedback collect → bk eco propose --site <domain> --set wait.settle_ms=300 → "
                    "bk eco approve <id> → bk eco export --out pack.json；订阅方 bk eco feed add <index> + bk eco sync --yes --enable。"}
