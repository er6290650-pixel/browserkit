"""Declarative site adaptation rules / 站点适配规则引擎（v1.15）.

Design goals:
- Declarative only: rules are plain JSON metadata (wait selectors, workflow hints,
  bounded pacing, read-only probes). No JS/exec/command fields are accepted.
- Local-first: builtin starter pack in repo `site_rules/`; community packs are
  pulled only on explicit `sync(..., yes=True)`, verified by optional sha256,
  backed up and disabled by default.
- Runtime friendly: match by normalized hostname, apply bounded wait/settle and
  expose compact guidance in the per-turn auto context.
- Compliant: see `common.DISCLAIMER`; rules never bypass auth/CAPTCHA/access controls.
"""
from __future__ import annotations
from ..log_utils import ignore as _log_ignore
import asyncio
import copy
import json
import re
import shutil
import time
from pathlib import Path

from . import common as C

ALLOWED_TOP_KEYS = {
    "schema", "id", "name", "version", "updated_at", "author", "license", "description",
    "domains", "url_patterns", "category", "tags", "priority", "min_bk_version",
    "wait", "workflow", "probes", "pacing", "guidance", "disclaimer", "notes",
    "pack_id", "source",
}
ALLOWED_WAIT_KEYS = {"ready_selectors", "wait_until", "settle_ms", "timeout_ms"}
ALLOWED_WORKFLOW_KEYS = {"steps", "selectors", "pagination", "download_hint", "extraction_hint", "notes"}
ALLOWED_PROBE_KEYS = {"id", "kind", "selectors", "text_patterns", "hint", "severity"}
ALLOWED_PACING_KEYS = {"min_interval_ms", "scroll_steps"}
ALLOWED_GUIDANCE_KEYS = {"notes", "recommended_next", "prefer_tools"}
# Keys that would make rules executable: reject anywhere in a rule tree.
FORBIDDEN_KEYS = {
    "script", "scripts", "js", "javascript", "init_script", "init_scripts", "inject",
    "inject_script", "eval", "code", "exec", "command", "shell", "entry", "require",
    "resource", "userscript", "extension", "html", "css_js",
}
PROBE_KINDS = {"challenge", "login_wall", "consent", "region_block", "empty_state",
               "rate_limit", "ready", "custom"}
PACING_MAX_MS = 60000
ID_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{1,63}$")
SEMVER_RE = re.compile(r"^\d+(\.\d+){0,3}([-+][A-Za-z0-9.-]+)?$")
BAD_SELECTOR_RE = re.compile(r"(javascript:|<script|</script|expression\s*\()", re.I)

MODE_CAPS = {
    "eco": {"wait_ms": 1500, "settle_ms": 150, "hints": 1, "probes": 2},
    "lite": {"wait_ms": 5000, "settle_ms": 500, "hints": 3, "probes": 4},
    "heavy": {"wait_ms": 12000, "settle_ms": 1200, "hints": 8, "probes": 8},
}

_PROBE_JS = """
(probes) => {
  const out = [];
  const text = (document.body && document.body.innerText ? document.body.innerText : '').toLowerCase();
  for (const p of probes || []) {
    let hit = null;
    for (const sel of (p.selectors || [])) {
      try {
        const el = document.querySelector(sel);
        if (el) { hit = 'selector:' + sel; break; }
      } catch (e) {}
    }
    if (!hit) {
      for (const pat of (p.text_patterns || [])) {
        const needle = String(pat || '').toLowerCase();
        if (needle && text.includes(needle)) { hit = 'text:' + pat; break; }
      }
    }
    if (hit) out.push({id: p.id, kind: p.kind, severity: p.severity || 'info', hint: p.hint || '', matched: hit});
  }
  return out;
}
"""


# ---------------------------------------------------------------------------
# State / storage helpers
# ---------------------------------------------------------------------------
def _state_path() -> Path:
    return C.site_rules_local_dir() / "state.json"


def _rules_dir() -> Path:
    return C.site_rules_local_dir() / "rules"


def _default_state() -> dict:
    return {"schema": C.SCHEMA_VERSION, "rules": {}, "feeds": [], "packs": {}, "last_sync": None}


def load_state(force: bool = False) -> dict:
    C.ensure_eco_dirs()
    _rules_dir().mkdir(parents=True, exist_ok=True)
    data = C.read_json(_state_path(), None)
    if not isinstance(data, dict):
        return _default_state()
    out = _default_state()
    for k in out:
        if k in data:
            out[k] = data[k]
    if not isinstance(out.get("rules"), dict):
        out["rules"] = {}
    if not isinstance(out.get("feeds"), list):
        out["feeds"] = []
    if not isinstance(out.get("packs"), dict):
        out["packs"] = {}
    return out


def save_state(state: dict) -> None:
    C.atomic_write_json(_state_path(), state)


def _local_rule_path(rule_id: str) -> Path:
    return _rules_dir() / f"{rule_id}.json"


def _read_local_rule(rule_id: str) -> dict | None:
    p = _local_rule_path(rule_id)
    if not p.exists():
        return None
    data = C.read_json(p, None)
    return data if isinstance(data, dict) else None


def _write_local_rule(rule: dict) -> Path:
    p = _local_rule_path(rule["id"])
    clean = {k: v for k, v in rule.items() if not str(k).startswith("_")}
    return C.atomic_write_json(p, clean)


def _strip_internal(rule: dict) -> dict:
    return {k: v for k, v in rule.items() if not str(k).startswith("_")}


# ---------------------------------------------------------------------------
# Validation
# ---------------------------------------------------------------------------
def _check_forbidden(obj, path="rule"):
    errs = []
    if isinstance(obj, dict):
        for k, v in obj.items():
            if str(k).lower() in FORBIDDEN_KEYS:
                errs.append(f"forbidden executable field '{path}.{k}' (rules must be declarative metadata only)")
            else:
                errs.extend(_check_forbidden(v, f"{path}.{k}"))
    elif isinstance(obj, list):
        for i, v in enumerate(obj):
            errs.extend(_check_forbidden(v, f"{path}[{i}]"))
    return errs


def _as_int(v, lo, hi):
    if isinstance(v, bool) or not isinstance(v, int) or v < lo or v > hi:
        return None
    return v


def _check_str_list(value, name, errors, max_items=12, max_len=300, min_items=0):
    if value is None:
        return
    if not isinstance(value, list):
        errors.append(f"{name} must be a list of strings")
        return
    if len(value) < min_items or len(value) > max_items:
        errors.append(f"{name} must have {min_items}..{max_items} items")
    for i, item in enumerate(value):
        if not isinstance(item, str) or not item.strip():
            errors.append(f"{name}[{i}] must be a non-empty string")
        elif len(item) > max_len:
            errors.append(f"{name}[{i}] is too long (>{max_len})")


def validate_site_rule(rule) -> dict:
    """Validate a declarative site rule. Returns {ok, errors, warnings, rule}."""
    errors: list[str] = []
    warnings: list[str] = []
    if not isinstance(rule, dict):
        return {"ok": False, "errors": ["rule must be a JSON object"], "warnings": warnings, "rule": None}
    errors.extend(_check_forbidden(rule))
    for k in rule:
        if k not in ALLOWED_TOP_KEYS:
            errors.append(f"unknown top-level field '{k}'")
    rid = rule.get("id")
    if not isinstance(rid, str) or not ID_RE.match(rid):
        errors.append("id must match ^[a-z0-9][a-z0-9._-]{1,63}$")
    if not isinstance(rule.get("name"), str) or not rule.get("name", "").strip():
        errors.append("name must be a non-empty string")
    elif len(rule["name"]) > 120:
        errors.append("name too long (>120)")
    ver = rule.get("version", "1.0.0")
    if not isinstance(ver, str) or not SEMVER_RE.match(ver):
        errors.append("version must look like semver (e.g. 1.0.0)")
    desc = rule.get("description", "")
    if desc is not None and (not isinstance(desc, str) or len(desc) > 800):
        errors.append("description must be a string <=800 chars")
    domains = rule.get("domains")
    if not isinstance(domains, list) or not (1 <= len(domains) <= 20):
        errors.append("domains must be a list of 1..20 patterns")
    else:
        for i, d in enumerate(domains):
            if not isinstance(d, str) or not C.valid_domain_pattern(d):
                errors.append(f"domains[{i}] invalid hostname pattern: {d!r}")
        if any(C.normalize_domain(x) == "*" for x in domains):
            warnings.append("wildcard domain '*' is a generic fallback; keep it low priority and guidance-only")
    patterns = rule.get("url_patterns")
    if patterns is not None:
        _check_str_list(patterns, "url_patterns", errors, max_items=8, max_len=200)
        if isinstance(patterns, list):
            for i, pat in enumerate(patterns):
                if isinstance(pat, str):
                    if len(pat) > 200:
                        continue
                    try:
                        re.compile(pat)
                    except re.error as e:
                        errors.append(f"url_patterns[{i}] invalid regex: {e}")
    if "priority" in rule:
        p = rule["priority"]
        if isinstance(p, bool) or not isinstance(p, int) or p < -100 or p > 100:
            errors.append("priority must be an integer in -100..100")
    for k in ("schema",):
        if k in rule and rule[k] != C.SCHEMA_VERSION:
            errors.append(f"schema must be {C.SCHEMA_VERSION}")
    if "min_bk_version" in rule:
        if not isinstance(rule["min_bk_version"], str) or not SEMVER_RE.match(rule["min_bk_version"]):
            errors.append("min_bk_version must be semver")
    _check_str_list(rule.get("tags"), "tags", errors, max_items=15, max_len=32)

    wait = rule.get("wait")
    if wait is not None:
        if not isinstance(wait, dict):
            errors.append("wait must be an object")
        else:
            for k in wait:
                if k not in ALLOWED_WAIT_KEYS:
                    errors.append(f"unknown wait field '{k}'")
            sels = wait.get("ready_selectors")
            _check_str_list(sels, "wait.ready_selectors", errors, max_items=10, max_len=200)
            if isinstance(sels, list):
                for i, s in enumerate(sels):
                    if isinstance(s, str) and BAD_SELECTOR_RE.search(s):
                        errors.append(f"wait.ready_selectors[{i}] contains forbidden script-like selector")
            wu = wait.get("wait_until")
            if wu is not None and wu not in ("domcontentloaded", "load", "networkidle"):
                errors.append("wait.wait_until must be domcontentloaded/load/networkidle")
            if "settle_ms" in wait and _as_int(wait["settle_ms"], 0, 10000) is None:
                errors.append("wait.settle_ms must be integer 0..10000")
            if "timeout_ms" in wait and _as_int(wait["timeout_ms"], 100, 60000) is None:
                errors.append("wait.timeout_ms must be integer 100..60000")

    wf = rule.get("workflow")
    if wf is not None:
        if not isinstance(wf, dict):
            errors.append("workflow must be an object")
        else:
            for k in wf:
                if k not in ALLOWED_WORKFLOW_KEYS:
                    errors.append(f"unknown workflow field '{k}'")
            _check_str_list(wf.get("steps"), "workflow.steps", errors, max_items=12, max_len=300)
            sels = wf.get("selectors")
            if sels is not None:
                if not isinstance(sels, dict) or len(sels) > 20:
                    errors.append("workflow.selectors must be an object with <=20 entries")
                else:
                    for k, v in sels.items():
                        if not isinstance(k, str) or len(k) > 48:
                            errors.append("workflow.selectors key invalid")
                        if not isinstance(v, str) or not v.strip() or len(v) > 200:
                            errors.append(f"workflow.selectors.{k} must be a selector string <=200 chars")
                        elif BAD_SELECTOR_RE.search(v):
                            errors.append(f"workflow.selectors.{k} contains forbidden script-like selector")
            for k in ("pagination", "download_hint", "extraction_hint", "notes"):
                if k in wf and (not isinstance(wf[k], str) or len(wf[k]) > 500):
                    errors.append(f"workflow.{k} must be a string <=500 chars")

    probes = rule.get("probes")
    if probes is not None:
        if not isinstance(probes, list) or len(probes) > 10:
            errors.append("probes must be a list with <=10 entries")
        else:
            seen = set()
            for i, p in enumerate(probes):
                if not isinstance(p, dict):
                    errors.append(f"probes[{i}] must be an object")
                    continue
                for k in p:
                    if k not in ALLOWED_PROBE_KEYS:
                        errors.append(f"unknown probes[{i}] field '{k}'")
                pid = p.get("id")
                if not isinstance(pid, str) or not pid or len(pid) > 48:
                    errors.append(f"probes[{i}].id must be a short string")
                elif pid in seen:
                    errors.append(f"duplicate probe id '{pid}'")
                else:
                    seen.add(pid)
                if p.get("kind") not in PROBE_KINDS:
                    errors.append(f"probes[{i}].kind must be one of {sorted(PROBE_KINDS)}")
                _check_str_list(p.get("selectors"), f"probes[{i}].selectors", errors, max_items=5, max_len=200)
                if isinstance(p.get("selectors"), list):
                    for j, s in enumerate(p["selectors"]):
                        if isinstance(s, str) and BAD_SELECTOR_RE.search(s):
                            errors.append(f"probes[{i}].selectors[{j}] contains forbidden script-like selector")
                _check_str_list(p.get("text_patterns"), f"probes[{i}].text_patterns", errors, max_items=5, max_len=120)
                if "hint" in p and (not isinstance(p["hint"], str) or len(p["hint"]) > 400):
                    errors.append(f"probes[{i}].hint must be a string <=400 chars")
                if "severity" in p and p["severity"] not in ("info", "warn", "error"):
                    errors.append(f"probes[{i}].severity must be info/warn/error")

    pacing = rule.get("pacing")
    if pacing is not None:
        if not isinstance(pacing, dict):
            errors.append("pacing must be an object")
        else:
            for k in pacing:
                if k not in ALLOWED_PACING_KEYS:
                    errors.append(f"unknown pacing field '{k}'")
            if "min_interval_ms" in pacing and _as_int(pacing["min_interval_ms"], 0, PACING_MAX_MS) is None:
                errors.append(f"pacing.min_interval_ms must be integer 0..{PACING_MAX_MS}")
            if "scroll_steps" in pacing and _as_int(pacing["scroll_steps"], 1, 50) is None:
                errors.append("pacing.scroll_steps must be integer 1..50")

    guidance = rule.get("guidance")
    if guidance is not None:
        if not isinstance(guidance, dict):
            errors.append("guidance must be an object")
        else:
            for k in guidance:
                if k not in ALLOWED_GUIDANCE_KEYS:
                    errors.append(f"unknown guidance field '{k}'")
            if "notes" in guidance and (not isinstance(guidance["notes"], str) or len(guidance["notes"]) > 800):
                errors.append("guidance.notes must be string <=800")
            if "recommended_next" in guidance and not isinstance(guidance["recommended_next"], (str, dict)):
                errors.append("guidance.recommended_next must be string or object")
            _check_str_list(guidance.get("prefer_tools"), "guidance.prefer_tools", errors, max_items=8, max_len=80)

    if "disclaimer" in rule and (not isinstance(rule["disclaimer"], str) or len(rule["disclaimer"]) > 4000):
        errors.append("disclaimer must be a string <=4000 chars")
    elif "disclaimer" not in rule:
        warnings.append("rule has no custom disclaimer; canonical browserkit disclaimer applies")

    return {"ok": not errors, "errors": errors, "warnings": warnings, "rule": rule if not errors else None}


# ---------------------------------------------------------------------------
# Builtin pack loading
# ---------------------------------------------------------------------------
def _load_pack_file(path: Path) -> dict | None:
    data = C.read_json(path, None)
    return data if isinstance(data, dict) else None


def _builtin_index() -> dict | None:
    base = C.builtin_site_rules_dir()
    idx = C.read_json(base / "index.json", None)
    return idx if isinstance(idx, dict) else None


def _builtin_rules() -> list[dict]:
    base = C.builtin_site_rules_dir()
    idx = _builtin_index()
    rules: list[dict] = []
    if isinstance(idx, dict):
        for meta in idx.get("packs") or []:
            if not isinstance(meta, dict) or not meta.get("path"):
                continue
            pack = _load_pack_file(base / str(meta["path"]))
            if not isinstance(pack, dict):
                continue
            for r in pack.get("rules") or []:
                if isinstance(r, dict) and isinstance(r.get("id"), str):
                    rr = copy.deepcopy(r)
                    rr["_builtin"] = True
                    rr["_pack"] = pack.get("id") or meta.get("id")
                    rr["_pack_version"] = pack.get("version") or meta.get("version")
                    rules.append(rr)
    return rules


def _all_active_rules() -> list[dict]:
    """Return merged rules with effective metadata: local overrides builtin; state enabled applied."""
    state = load_state()
    by_id: dict[str, dict] = {}
    for r in _builtin_rules():
        rid = r["id"]
        by_id[rid] = {**r, "_source": "builtin", "_enabled": True}
    for rid, meta in (state.get("rules") or {}).items():
        if not isinstance(meta, dict):
            continue
        local = _read_local_rule(rid)
        if local is not None:
            by_id[rid] = {**local, "_source": meta.get("source") or "local", "_enabled": bool(meta.get("enabled", False)),
                          "_installed_at": meta.get("installed_at"), "_pack_id": meta.get("pack_id")}
        elif rid in by_id and "enabled" in meta:
            by_id[rid]["_enabled"] = bool(meta.get("enabled"))
    return list(by_id.values())


# ---------------------------------------------------------------------------
# Public listing / inspection / matching
# ---------------------------------------------------------------------------
def _compact_rule(rule: dict, with_rule: bool = False) -> dict:
    out = {
        "id": rule.get("id"),
        "name": rule.get("name"),
        "version": rule.get("version"),
        "source": rule.get("_source") or rule.get("source") or "local",
        "enabled": bool(rule.get("_enabled", False)),
        "domains": list(rule.get("domains") or []),
        "category": rule.get("category") or "custom",
        "priority": rule.get("priority", 0),
        "description": C.clean_text(rule.get("description"), 200),
        "updated_at": rule.get("updated_at"),
        "pack_id": rule.get("_pack_id") or rule.get("_pack"),
    }
    if with_rule:
        out["rule"] = _strip_internal(rule)
    return out


def list_site_rules(domain: str | None = None, include_all: bool = True, enabled: str | None = None) -> dict:
    """List site rules (builtin + local/feed). `enabled` = 'true'/'false'/None."""
    host = C.hostname_of(domain) if domain else ""
    items = []
    for r in _all_active_rules():
        if not include_all and not r.get("_enabled"):
            continue
        if host:
            if not any(C.domain_specificity(p, host) > 0 for p in (r.get("domains") or [])):
                continue
        if enabled is True and not r.get("_enabled"):
            continue
        if enabled is False and r.get("_enabled"):
            continue
        items.append(_compact_rule(r, with_rule=True))
    items.sort(key=lambda x: (x["source"] != "builtin", x["id"]))
    return {"ok": True, "count": len(items), "rules": items,
            "policy": {"declarative_only": True, "remote_disabled_by_default": True,
                       "runtime_scope": "specific hostname rules only (wildcard '*' is guidance-only fallback)"},
            "disclaimer": C.disclaimer(compact=True),
            "hint": "bk site show <id> 查看完整规则；bk site match <url> 预览命中；bk eco sync --yes 拉取社区更新。"}


def inspect_site_rule(rule_id: str) -> dict:
    rid = str(rule_id or "").strip().lower()
    for r in _all_active_rules():
        if r.get("id") == rid:
            out = _compact_rule(r)
            out["ok"] = True
            out["rule"] = _strip_internal(r)
            out["builtin"] = bool(r.get("_builtin"))
            out["has_local_override"] = _local_rule_path(rid).exists()
            out["disclaimer"] = C.disclaimer(compact=True)
            return out
    return {"ok": False, "code": "SITE_RULE_NOT_FOUND", "error": f"未找到站点规则: {rid}",
            "hint": "bk site list 查看已安装规则；bk eco sync --yes 拉取社区规则。"}


def _rule_match_score(rule: dict, url: str):
    host = C.hostname_of(url)
    if not host:
        return 0, None
    best = 0
    best_pat = None
    for pat in rule.get("domains") or []:
        sc = C.domain_specificity(str(pat), host)
        if sc > best:
            best, best_pat = sc, str(pat)
    if best <= 0:
        return 0, None
    if not C.url_matches_patterns(url, rule.get("url_patterns")):
        return 0, None
    return best, best_pat


def match_site_rules(url: str, include_generic: bool = False) -> list[dict]:
    """Return matching rules sorted by specificity then priority (highest first)."""
    matched = []
    for r in _all_active_rules():
        if not r.get("_enabled"):
            continue
        sc, pat = _rule_match_score(r, url)
        if sc <= 0:
            continue
        if not include_generic and sc <= 1:
            continue
        matched.append({"rule": r, "specificity": sc, "matched_domain": pat})
    matched.sort(key=lambda x: (-x["specificity"], -int(x["rule"].get("priority") or 0), x["rule"].get("id") or ""))
    return matched


def match_site_rule(url: str, include_generic: bool = False) -> dict | None:
    m = match_site_rules(url, include_generic=include_generic)
    if not m:
        return None
    return m[0]


# ---------------------------------------------------------------------------
# Runtime helpers (called by Session / daemon auto context)
# ---------------------------------------------------------------------------
def _mode_caps(mode: str | None) -> dict:
    return MODE_CAPS.get(str(mode or "lite"), MODE_CAPS["lite"])


def _compact_rule_for_session(rule: dict, mode: str, specificity: int, matched_domain: str) -> dict:
    caps = _mode_caps(mode)
    wf = rule.get("workflow") or {}
    pacing = rule.get("pacing") or {}
    guidance = rule.get("guidance") or {}
    steps = [C.clean_text(s, 240) for s in (wf.get("steps") or []) if isinstance(s, str)][:caps["hints"]]
    probes = []
    for p in (rule.get("probes") or [])[:caps["probes"]]:
        if isinstance(p, dict):
            probes.append({"id": p.get("id"), "kind": p.get("kind"), "severity": p.get("severity") or "info",
                           "hint": C.clean_text(p.get("hint"), 240)})
    out = {
        "id": rule.get("id"), "name": rule.get("name"), "version": rule.get("version"),
        "source": rule.get("_source") or rule.get("source") or "local",
        "category": rule.get("category") or "custom",
        "matched_domain": matched_domain, "specificity": specificity,
        "hints": steps,
    }
    if wf.get("selectors"):
        out["selectors"] = dict(list(wf["selectors"].items())[:8])
    for k in ("pagination", "download_hint", "extraction_hint", "notes"):
        if wf.get(k):
            out[k] = C.clean_text(wf[k], 300)
    if guidance.get("notes"):
        out["notes"] = C.clean_text(guidance["notes"], 300)
    if guidance.get("recommended_next") is not None:
        rn = guidance["recommended_next"]
        out["recommended_next"] = rn if isinstance(rn, dict) else C.clean_text(rn, 240)
    if guidance.get("prefer_tools"):
        out["prefer_tools"] = list(guidance["prefer_tools"])[:5]
    if pacing:
        out["pacing"] = {k: pacing[k] for k in ALLOWED_PACING_KEYS if k in pacing}
    if probes:
        out["probes"] = probes
    out["disclaimer"] = "仅用于已授权访问与界面兼容提示，不绕过登录/验证码/访问控制；详见 bk eco disclaimer"
    return out


def site_context(url: str, mode: str = "lite", applied: dict | None = None) -> dict | None:
    """Static, side-effect free context for `context_summary` (no page I/O)."""
    m = match_site_rule(url)
    if not m:
        return None
    rule = m["rule"]
    info = _compact_rule_for_session(rule, mode, m["specificity"], m["matched_domain"])
    if applied and applied.get("id") == info.get("id"):
        for k in ("wait", "applied", "matched_probes"):
            if applied.get(k) is not None:
                info[k] = applied[k]
    return info


async def apply_after_nav(session, url: str) -> dict | None:
    """Apply a matching rule after navigation: bounded wait + settle + read-only probes.

    Never throws for rule issues; returns compact info (or None when no specific rule).
    """
    m = match_site_rule(url)
    if not m:
        return None
    rule = m["rule"]
    mode = getattr(session, "runtime_mode", None) or "lite"
    caps = _mode_caps(mode)
    info = _compact_rule_for_session(rule, mode, m["specificity"], m["matched_domain"])
    wait = rule.get("wait") or {}
    page = getattr(session, "page", None)
    wait_info = {"configured": bool(wait.get("ready_selectors") or wait.get("wait_until") or wait.get("settle_ms"))}
    t0 = time.perf_counter()
    try:
        if page is not None and wait:
            timeout_cap = min(int(wait.get("timeout_ms") or caps["wait_ms"]), caps["wait_ms"])
            deadline = time.monotonic() + timeout_cap / 1000.0
            wu = wait.get("wait_until")
            if wu and wu != "domcontentloaded":
                remain_ms = max(100, int((deadline - time.monotonic()) * 1000))
                try:
                    await page.wait_for_load_state(wu, timeout=min(remain_ms, 3000))
                    wait_info["load_state"] = {"ok": True, "state": wu}
                except Exception:  # noqa: BLE001
                    wait_info["load_state"] = {"ok": False, "state": wu}
            sels = wait.get("ready_selectors") or []
            if sels:
                hit = None
                last_err = None
                for sel in sels[:10]:
                    remain_ms = int((deadline - time.monotonic()) * 1000)
                    if remain_ms <= 60:
                        break
                    try:
                        await page.wait_for_selector(sel, state="attached", timeout=remain_ms)
                        hit = sel
                        break
                    except Exception as e:  # noqa: BLE001
                        last_err = f"{type(e).__name__}: {e}"[:160]
                wait_info["selector"] = hit
                wait_info["ok"] = bool(hit)
                if not hit and last_err:
                    wait_info["error"] = last_err
                wait_info["waited_ms"] = round((time.perf_counter() - t0) * 1000, 1)
            settle = min(int(wait.get("settle_ms") or 0), caps["settle_ms"])
            if settle > 0:
                await asyncio.sleep(settle / 1000.0)
                wait_info["settle_ms"] = settle
    except Exception as e:  # noqa: BLE001
        wait_info["error"] = f"{type(e).__name__}: {e}"[:160]
    wait_info["elapsed_ms"] = round((time.perf_counter() - t0) * 1000, 1)
    info["wait"] = wait_info
    info["applied"] = {"wait": wait_info}

    probes = (rule.get("probes") or [])[:caps["probes"]]
    if page is not None and probes:
        payload = []
        for p in probes:
            if not isinstance(p, dict):
                continue
            payload.append({"id": p.get("id"), "kind": p.get("kind"), "selectors": p.get("selectors") or [],
                            "text_patterns": p.get("text_patterns") or [], "hint": p.get("hint") or "",
                            "severity": p.get("severity") or "info"})
        if payload:
            try:
                hit = await page.evaluate(_PROBE_JS, payload)
                if isinstance(hit, list) and hit:
                    info["matched_probes"] = hit[:caps["probes"]]
            except Exception:  # noqa: BLE001
                _log_ignore(__name__, "line 634")
    return info


# ---------------------------------------------------------------------------
# Install / enable / disable / remove / backup
# ---------------------------------------------------------------------------
def _backup_rule_ids(rule_ids, tag: str = "manual", allow_empty: bool = False) -> Path | None:
    ids = [rid for rid in rule_ids if rid]
    if not ids and not allow_empty:
        return None
    bdir = C.backups_dir() / f"{tag}-{time.strftime('%Y%m%d-%H%M%S')}-{int(time.time() * 1000) % 100000}"
    bdir.mkdir(parents=True, exist_ok=True)
    state = load_state()
    prev = {}
    for rid in ids:
        local = _read_local_rule(rid)
        prev[rid] = {"local": local, "state": (state.get("rules") or {}).get(rid)}
    C.atomic_write_json(bdir / "manifest.json", {"schema": C.SCHEMA_VERSION, "created_at": C.now_iso(),
                                                  "kind": "site_rules_backup", "rules": prev})
    return bdir


def restore_backup(backup_dir: str | Path | None, yes: bool = False) -> dict:
    if not backup_dir:
        return {"ok": False, "code": "NO_BACKUP", "error": "没有可用备份"}
    if not yes:
        return {"ok": False, "code": "CONFIRM_REQUIRED", "error": "恢复备份会覆盖当前本地规则，需显式 --yes",
                "hint": "bk eco rollback --yes"}
    bdir = Path(backup_dir)
    man = C.read_json(bdir / "manifest.json", None)
    if not isinstance(man, dict) or not isinstance(man.get("rules"), dict):
        return {"ok": False, "code": "BAD_BACKUP", "error": f"备份清单无效: {bdir}"}
    state = load_state()
    if isinstance(man.get("packs"), dict):
        state["packs"] = man["packs"]
    restored = []
    for rid, item in man["rules"].items():
        local = item.get("local") if isinstance(item, dict) else None
        st = item.get("state") if isinstance(item, dict) else None
        target = _local_rule_path(rid)
        if local:
            C.atomic_write_json(target, local)
        elif target.exists():
            target.unlink()
        if st:
            state["rules"][rid] = st
        else:
            state["rules"].pop(rid, None)
        restored.append(rid)
    save_state(state)
    return {"ok": True, "restored": restored, "backup_dir": str(bdir), "count": len(restored)}


def rollback_last_sync(yes: bool = False) -> dict:
    state = load_state()
    last = state.get("last_sync") or {}
    bdir = last.get("backup_dir") if isinstance(last, dict) else None
    if not bdir:
        return {"ok": False, "code": "NO_SYNC_BACKUP", "error": "没有上次同步备份可回滚"}
    res = restore_backup(bdir, yes=yes)
    if res.get("ok"):
        state = load_state()
        state["last_sync"] = {**last, "rolled_back_at": C.now_iso()}
        save_state(state)
    return res


def install_site_rule(rule: dict, enabled: bool = False, source: str = "local", pack_id: str | None = None,
                      force: bool = False) -> dict:
    val = validate_site_rule(rule)
    if not val["ok"]:
        return {"ok": False, "code": "SITE_RULE_INVALID", "errors": val["errors"], "warnings": val["warnings"],
                "hint": "规则必须是纯声明式 JSON；禁止 script/eval/inject/command 等可执行字段。"}
    clean = _strip_internal(copy.deepcopy(rule))
    rid = clean["id"]
    existing = _local_rule_path(rid)
    if existing.exists() and not force:
        old = _read_local_rule(rid) or {}
        if old.get("version") == clean.get("version"):
            return {"ok": True, "rule": rid, "installed": False, "unchanged": True, "enabled": enabled,
                    "version": clean.get("version"), "hint": "同版本已安装；需覆盖用 --force"}
    backup = _backup_rule_ids([rid], tag="install") if existing.exists() else None
    clean.setdefault("schema", C.SCHEMA_VERSION)
    clean.setdefault("updated_at", C.today_str())
    _write_local_rule(clean)
    state = load_state()
    state["rules"][rid] = {
        "enabled": bool(enabled), "source": source, "pack_id": pack_id,
        "version": clean.get("version"), "installed_at": C.now_iso(), "updated_at": clean.get("updated_at"),
    }
    save_state(state)
    return {"ok": True, "rule": rid, "installed": True, "enabled": bool(enabled),
            "version": clean.get("version"), "source": source, "pack_id": pack_id,
            "warnings": val["warnings"], "backup_dir": str(backup) if backup else None,
            "disclaimer": C.disclaimer(compact=True)}


def install_site_rules_from_file(path: str | Path, enable: bool = False, force: bool = False) -> dict:
    p = Path(path).expanduser()
    if not p.exists():
        return {"ok": False, "code": "SITE_RULE_FILE_NOT_FOUND", "error": f"文件不存在: {p}"}
    data = C.read_json(p, None)
    if not isinstance(data, dict):
        return {"ok": False, "code": "SITE_RULE_FILE_INVALID", "error": "不是合法 JSON 对象"}
    rules = data.get("rules") if isinstance(data.get("rules"), list) else ([data] if "id" in data else None)
    if not rules:
        return {"ok": False, "code": "SITE_RULE_FILE_INVALID", "error": "文件中没有 rules 列表或单个规则 id"}
    results = []
    ok_all = True
    for r in rules:
        res = install_site_rule(r, enabled=enable, source="local", force=force)
        results.append(res)
        ok_all = ok_all and bool(res.get("ok"))
    return {"ok": ok_all, "count": len(results), "installed": [r for r in results if r.get("ok")],
            "failed": [r for r in results if not r.get("ok")], "disclaimer": C.disclaimer(compact=True)}


def enable_rule(rule_id: str, enabled: bool = True) -> dict:
    rid = str(rule_id or "").strip().lower()
    state = load_state()
    if rid not in {r["id"] for r in _all_active_rules()}:
        return {"ok": False, "code": "SITE_RULE_NOT_FOUND", "error": f"未找到站点规则: {rid}"}
    meta = state["rules"].get(rid) if isinstance(state["rules"].get(rid), dict) else {}
    meta = {**meta, "enabled": bool(enabled)}
    if not _local_rule_path(rid).exists() and "source" not in meta:
        meta["source"] = "builtin"
    state["rules"][rid] = meta
    save_state(state)
    return {"ok": True, "rule": rid, "enabled": bool(enabled),
            "hint": "站点规则在下次 open/goto 或下一次自动上下文刷新时生效。" if enabled else "已禁用，运行时不再匹配该规则。"}


def disable_rule(rule_id: str) -> dict:
    return enable_rule(rule_id, enabled=False)


def remove_rule(rule_id: str, yes: bool = False) -> dict:
    rid = str(rule_id or "").strip().lower()
    if not yes:
        return {"ok": False, "code": "CONFIRM_REQUIRED", "error": "移除本地规则需显式 --yes",
                "hint": f"bk site remove {rid} --yes"}
    local = _local_rule_path(rid)
    state = load_state()
    builtin_ids = {r["id"] for r in _builtin_rules()}
    existed = local.exists() or rid in (state.get("rules") or {})
    if not existed:
        return {"ok": False, "code": "SITE_RULE_NOT_FOUND", "error": f"未找到本地规则: {rid}"}
    backup = _backup_rule_ids([rid], tag="remove")
    if local.exists():
        local.unlink()
    state["rules"].pop(rid, None)
    save_state(state)
    return {"ok": True, "removed": rid, "restored_builtin": rid in builtin_ids, "backup_dir": str(backup)}


# ---------------------------------------------------------------------------
# Feeds & sync
# ---------------------------------------------------------------------------
def feed_list() -> dict:
    state = load_state()
    idx = _builtin_index() or {}
    builtin = {"id": "builtin", "kind": "local-builtin", "url": str(C.builtin_site_rules_dir()),
               "version": idx.get("version"), "packs": len(idx.get("packs") or []),
               "note": "随仓库分发的离线起步规则，不需要联网"}
    return {"ok": True, "builtin": builtin, "feeds": list(state.get("feeds") or []),
            "last_sync": state.get("last_sync"), "packs_installed": state.get("packs") or {},
            "disclaimer": C.disclaimer(compact=True),
            "hint": "bk eco feed add <index.json 的 URL 或本地路径>；bk eco sync --yes 一键更新所有已启用 feed。"}


def feed_add(url_or_path: str, name: str | None = None) -> dict:
    raw = str(url_or_path or "").strip()
    if not raw:
        return {"ok": False, "code": "FEED_BAD_URL", "error": "需要 feed index.json 的 URL 或本地路径"}
    low = raw.lower()
    if low.startswith(("http://", "https://")):
        scheme_ok = True
    elif low.startswith("file://") or Path(raw).expanduser().exists():
        scheme_ok = True
    else:
        return {"ok": False, "code": "FEED_BAD_URL",
                "error": "feed 必须是 http(s) URL、file:// 或已存在的本地文件路径"}
    state = load_state()
    for f in state["feeds"]:
        if isinstance(f, dict) and f.get("url") == raw:
            return {"ok": True, "added": False, "feed": f, "note": "该 feed 已存在"}
    fid = C.slug(name or (Path(raw).stem if not low.startswith(("http://", "https://", "file://")) else
                          (C.hostname_of(raw) or "feed") + "-" + C.sha256_text(raw)[:6]))
    existing_ids = {f.get("id") for f in state["feeds"] if isinstance(f, dict)}
    if fid in existing_ids:
        fid = f"{fid[:40]}-{C.sha256_text(raw)[:4]}"
    rec = {"id": fid, "url": raw, "name": C.clean_text(name or fid, 80), "enabled": True, "added_at": C.now_iso()}
    state["feeds"].append(rec)
    save_state(state)
    return {"ok": True, "added": True, "feed": rec,
            "note": "仅保存 feed 地址，未联网、未安装规则；bk eco sync --yes 才会拉取并校验。"}


def feed_remove(id_or_url: str, yes: bool = False) -> dict:
    ref = str(id_or_url or "").strip()
    state = load_state()
    hit = [f for f in state["feeds"] if isinstance(f, dict) and ref in (f.get("id"), f.get("url"))]
    if not hit:
        return {"ok": False, "code": "FEED_NOT_FOUND", "error": f"未找到 feed: {ref}"}
    state["feeds"] = [f for f in state["feeds"] if f not in hit]
    save_state(state)
    return {"ok": True, "removed": hit[0].get("id"), "count": len(state["feeds"])}


def _validate_index(idx) -> tuple[bool, list[str], list[dict]]:
    errors: list[str] = []
    packs: list[dict] = []
    if not isinstance(idx, dict):
        return False, ["index must be a JSON object"], []
    if idx.get("kind") not in (None, "browserkit-site-index"):
        errors.append("kind must be 'browserkit-site-index'")
    if idx.get("schema") != C.SCHEMA_VERSION:
        errors.append(f"schema must be {C.SCHEMA_VERSION}")
    raw_packs = idx.get("packs")
    if not isinstance(raw_packs, list) or not raw_packs or len(raw_packs) > 50:
        errors.append("packs must be a list with 1..50 entries")
    else:
        for i, p in enumerate(raw_packs):
            if not isinstance(p, dict):
                errors.append(f"packs[{i}] must be an object")
                continue
            pid = p.get("id")
            if not isinstance(pid, str) or not ID_RE.match(pid):
                errors.append(f"packs[{i}].id invalid")
            if not isinstance(p.get("version"), str) or not SEMVER_RE.match(p.get("version", "")):
                errors.append(f"packs[{i}].version invalid")
            if not isinstance(p.get("path"), str) or not p.get("path"):
                errors.append(f"packs[{i}].path missing")
            else:
                rel = str(p["path"])
                bad_rel = (
                    not rel.strip()
                    or "\\" in rel
                    or rel.startswith("/")
                    or bool(re.match(r"^[A-Za-z][A-Za-z0-9+.-]*:", rel))
                    or any(part == ".." for part in rel.split("/"))
                )
                if bad_rel:
                    errors.append(f"packs[{i}].path must be a relative path without '..', drive or scheme")
            if p.get("sha256") is not None and (not isinstance(p["sha256"], str) or not re.fullmatch(r"[0-9a-fA-F]{64}", p["sha256"])):
                errors.append(f"packs[{i}].sha256 must be a 64-char hex digest")
            packs.append(p)
    return not errors, errors, packs


def validate_pack(pack, expected_id: str | None = None) -> dict:
    errors: list[str] = []
    warnings: list[str] = []
    if not isinstance(pack, dict):
        return {"ok": False, "errors": ["pack must be a JSON object"], "warnings": warnings, "rules": []}
    if pack.get("kind") != "browserkit-site-pack":
        errors.append("pack.kind must be 'browserkit-site-pack'")
    if pack.get("schema") != C.SCHEMA_VERSION:
        errors.append(f"pack.schema must be {C.SCHEMA_VERSION}")
    pid = pack.get("id")
    if not isinstance(pid, str) or not ID_RE.match(pid):
        errors.append("pack.id invalid")
    elif expected_id and pid != expected_id:
        errors.append(f"pack.id '{pid}' does not match index id '{expected_id}'")
    if not isinstance(pack.get("version"), str) or not SEMVER_RE.match(pack.get("version", "")):
        errors.append("pack.version invalid")
    rules = pack.get("rules")
    if not isinstance(rules, list) or not rules or len(rules) > C.MAX_RULES_PER_PACK:
        errors.append(f"pack.rules must be a list with 1..{C.MAX_RULES_PER_PACK} entries")
        rules = []
    seen = set()
    valid_rules = []
    for i, r in enumerate(rules):
        val = validate_site_rule(r)
        if not val["ok"]:
            errors.extend([f"rules[{i}] ({r.get('id') if isinstance(r, dict) else '?'}): {e}" for e in val["errors"]])
            continue
        rid = r["id"]
        if rid in seen:
            errors.append(f"duplicate rule id '{rid}' in pack")
            continue
        seen.add(rid)
        valid_rules.append(r)
    if not pack.get("disclaimer"):
        warnings.append("pack has no disclaimer field; canonical disclaimer applies")
    return {"ok": not errors, "errors": errors, "warnings": warnings, "rules": valid_rules,
            "id": pid, "version": pack.get("version")}


def _fetch_pack(feed_source: str, meta: dict, timeout: float) -> tuple[dict | None, str | None, list[str]]:
    warnings: list[str] = []
    remote = C.is_remote_source(feed_source)
    try:
        resolved = C.resolve_relative(feed_source, str(meta["path"]), allow_local=not remote)
        data, _ = C.fetch_bytes(resolved, timeout=timeout, max_bytes=C.MAX_FETCH_BYTES,
                                allow_local=not remote)
    except C.EcoFetchError as e:
        return None, f"fetch pack failed: {e}", warnings
    digest = C.sha256_bytes(data)
    expected = meta.get("sha256")
    if expected:
        if str(expected).lower() != digest:
            return None, f"sha256 mismatch for pack {meta.get('id')}: expected {expected}, got {digest}", warnings
    else:
        warnings.append(f"pack {meta.get('id')} has no sha256 in index; integrity could not be verified")
    try:
        pack = json.loads(data.decode("utf-8-sig"))
    except Exception as e:  # noqa: BLE001
        return None, f"pack JSON invalid: {e}", warnings
    return pack, None, warnings


def _sync_one_feed(source: str, yes: bool, enable: bool, force: bool, timeout: float, backup_ids: set) -> dict:
    res = {"feed": source, "updated": [], "skipped": [], "errors": [], "warnings": [], "dry_run": not yes}
    remote = C.is_remote_source(source)
    if remote and not yes:
        # Never touch the network for a remote feed without explicit confirmation.
        return {"feed": source, "code": "CONFIRM_REQUIRED",
                "error": "拉取远程 feed 需要显式 --yes（先确认来源可信）",
                "hint": "bk eco sync --yes 或 bk eco sync --feed <url> --yes"}
    try:
        idx = C.fetch_json(source, timeout=timeout, max_bytes=C.MAX_FETCH_BYTES, allow_local=not remote)
    except C.EcoFetchError as e:
        res["errors"].append(f"index fetch failed: {e}")
        return res
    ok, errs, packs = _validate_index(idx)
    if not ok:
        res["errors"].extend(errs)
        return res
    state = load_state()
    installed_packs = state.get("packs") or {}
    plan = []
    for meta in packs:
        pid, ver = meta["id"], meta["version"]
        cur = installed_packs.get(pid) if isinstance(installed_packs.get(pid), dict) else {}
        if cur.get("version") == ver and not force:
            res["skipped"].append({"pack": pid, "version": ver, "reason": "already installed"})
            continue
        plan.append(meta)
    if not yes:
        res["plan"] = [{"pack": p["id"], "version": p.get("version"), "path": p.get("path"),
                        "description": C.clean_text(p.get("description"), 200)} for p in plan]
        if remote:
            res["code"] = "CONFIRM_REQUIRED"
            res["error"] = "远程 feed 需要显式 --yes 才会下载并应用"
            res["hint"] = "bk eco sync --yes --enable（--enable 同时启用新规则）"
            return res
        res["hint"] = "本地 feed 预览完成；加 --yes 应用更新"
        return res
    # Apply
    for meta in plan:
        pid, ver = meta["id"], meta["version"]
        pack, err, warns = _fetch_pack(source, meta, timeout)
        res["warnings"].extend(warns)
        if err:
            res["errors"].append(f"{pid}: {err}")
            continue
        vp = validate_pack(pack, expected_id=pid)
        if not vp["ok"]:
            res["errors"].extend([f"{pid}: {e}" for e in vp["errors"]])
            continue
        res["warnings"].extend([f"{pid}: {w}" for w in vp["warnings"]])
        new_rules = vp["rules"]
        affected = [r["id"] for r in new_rules]
        backup_ids.update(affected)
        # preserve existing enabled state for updated rules; new/remote default disabled unless enable=True
        for r in new_rules:
            rid = r["id"]
            prev_meta = (load_state().get("rules") or {}).get(rid) if isinstance((load_state().get("rules") or {}).get(rid), dict) else {}
            prev_enabled = bool(prev_meta.get("enabled"))
            rule_enabled = bool(enable) or prev_enabled
            inst = install_site_rule(r, enabled=rule_enabled, source="feed", pack_id=pid, force=True)
            if not inst.get("ok"):
                res["errors"].append(f"{pid}/{rid}: install failed: {inst.get('errors') or inst.get('error')}")
                continue
            res["updated"].append({"rule": rid, "version": r.get("version"), "enabled": rule_enabled, "pack": pid})
        cache_dir = C.feeds_cache_dir() / C.slug(C.hostname_of(source) if remote else Path(source).stem)
        cache_dir.mkdir(parents=True, exist_ok=True)
        C.atomic_write_json(cache_dir / f"{pid}-{ver}.json", pack)
        state = load_state()
        state["packs"][pid] = {"version": ver, "feed": source, "sha256": meta.get("sha256"),
                               "installed_at": C.now_iso(), "rules": affected, "enable": bool(enable)}
        save_state(state)
    return res


def sync_feeds(feed_url: str | None = None, yes: bool = False, enable: bool = False,
               force: bool = False, timeout: float = 20.0) -> dict:
    """One-click pull/update community site packs from configured (or one-off) feeds."""
    state = load_state()
    sources = []
    if feed_url:
        sources.append(str(feed_url))
    else:
        for f in state.get("feeds") or []:
            if isinstance(f, dict) and f.get("enabled", True) and f.get("url"):
                sources.append(str(f["url"]))
    if not sources:
        return {"ok": True, "updated": [], "feeds": [], "dry_run": not yes,
                "code": "NO_FEEDS", "hint": "尚未配置社区 feed：bk eco feed add <index.json URL>；"
                "或一次性 bk eco sync --feed <url> --yes --enable。内置起步规则已在 site_rules/ 中，可直接 bk site list 查看。",
                "disclaimer": C.disclaimer(compact=True)}
    # Backup once for all affected local rules
    backup_dir = None
    local_ids_before: list[str] = []
    if yes:
        local_ids_before = [p.stem for p in _rules_dir().glob("*.json")] if _rules_dir().exists() else []
        state_before = load_state()
        backup_dir = _backup_rule_ids(local_ids_before, tag="sync", allow_empty=True)
        if backup_dir:
            man_path = Path(backup_dir) / "manifest.json"
            man = C.read_json(man_path, None)
            if isinstance(man, dict):
                man["packs"] = state_before.get("packs") or {}
                C.atomic_write_json(man_path, man)
    results = []
    any_confirm = False
    for src in sources:
        r = _sync_one_feed(src, yes=yes, enable=enable, force=force, timeout=timeout, backup_ids=set())
        if r.get("code") == "CONFIRM_REQUIRED":
            any_confirm = True
        results.append(r)
    updated = [u for r in results for u in r.get("updated", [])]
    errors = [e for r in results for e in r.get("errors", [])]
    warnings = [w for r in results for w in r.get("warnings", [])]
    if yes:
        state = load_state()
        if backup_dir:
            # Make rollback also remove rules newly added by this sync.
            man_path = Path(backup_dir) / "manifest.json"
            man = C.read_json(man_path, None)
            if isinstance(man, dict) and isinstance(man.get("rules"), dict):
                for p in _rules_dir().glob("*.json"):
                    rid = p.stem
                    if rid not in man["rules"] and rid not in local_ids_before:
                        man["rules"][rid] = {"local": None, "state": None}
                C.atomic_write_json(man_path, man)
        state["last_sync"] = {"at": C.now_iso(), "feeds": sources, "updated": len(updated),
                              "errors": len(errors), "backup_dir": str(backup_dir) if backup_dir else None}
        save_state(state)
    out = {"ok": not errors and not any_confirm, "dry_run": not yes, "feeds": results,
           "updated": updated, "updated_count": len(updated), "errors": errors, "warnings": warnings,
           "backup_dir": str(backup_dir) if backup_dir else None,
           "disclaimer": C.disclaimer(compact=True)}
    if any_confirm:
        out["code"] = "CONFIRM_REQUIRED"
        out["hint"] = "检测到远程 feed：先 bk eco sync 预览（本地 feed），再 bk eco sync --yes --enable 应用。"
    elif yes and not updated and not errors:
        out["hint"] = "所有 feed 均已是最新版本（或没有可安装规则）；--force 可强制重装。"
    elif errors:
        out["hint"] = "同步存在错误，已跳过无效 pack；可用 bk eco rollback --yes 恢复上次同步前状态。"
    else:
        out["hint"] = "同步完成；远程/feed 规则默认禁用，--enable 可同时启用。"
    return out


# ---------------------------------------------------------------------------
# Pack import / export
# ---------------------------------------------------------------------------
def pack_export(out: str | None = None, ids: list[str] | None = None, approved_only: bool = False) -> dict:
    wanted = {str(x).strip().lower() for x in (ids or []) if str(x).strip()}
    rules = []
    for r in _all_active_rules():
        rid = r.get("id")
        if wanted and rid not in wanted:
            continue
        if not wanted and not _local_rule_path(rid).exists() and r.get("_source") != "builtin":
            continue
        if approved_only and r.get("_source") != "proposal":
            continue
        rules.append(_strip_internal(r))
    if not rules:
        return {"ok": False, "code": "NO_RULES_TO_EXPORT", "error": "没有可导出的规则（指定 ids 或先安装/审核本地规则）"}
    now = time.time()
    pack_id = "community-" + time.strftime("%Y%m%d-%H%M%S", time.localtime(now))
    pack = {
        "schema": C.SCHEMA_VERSION, "kind": "browserkit-site-pack", "id": pack_id,
        "name": "browserkit community site pack", "version": "1.0.0", "updated_at": C.now_iso(),
        "author": "community", "license": "declarative metadata; see disclaimer",
        "description": "Exported declarative site adaptation rules. Review before sharing; never include secrets or private data.",
        "disclaimer": C.disclaimer(compact=True), "rules": rules,
    }
    payload = (json.dumps(pack, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    digest = C.sha256_bytes(payload)
    out_path = Path(out).expanduser() if out else (C.backups_dir() / f"site-pack-{pack_id}.json")
    if out_path.suffix.lower() != ".json":
        out_path = out_path / "site-pack.json"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_bytes(payload)
    return {"ok": True, "pack": str(out_path), "pack_id": pack_id, "rules": len(rules),
            "sha256": digest, "bytes": len(payload), "disclaimer": C.disclaimer(compact=True),
            "hint": "分享前请人工审阅并删除任何隐私/内部信息；投稿规范见 site_rules/CONTRIBUTING.md。"}


def pack_import(source: str, yes: bool = False, enable: bool = False, force: bool = False,
                timeout: float = 20.0) -> dict:
    src = str(source or "").strip()
    if not src:
        return {"ok": False, "code": "BAD_SOURCE", "error": "需要 pack JSON 本地路径或 URL"}
    remote = C.is_remote_source(src)
    if remote and not yes:
        return {"ok": False, "code": "CONFIRM_REQUIRED", "error": "导入远程 pack 需要显式 --yes",
                "hint": f"bk eco import {src} --yes [--enable]"}
    try:
        data, _ = C.fetch_bytes(src, timeout=timeout, max_bytes=C.MAX_FETCH_BYTES, allow_local=not remote)
    except C.EcoFetchError as e:
        return {"ok": False, "code": "PACK_FETCH_FAILED", "error": str(e)}
    digest = C.sha256_bytes(data)
    if digest and remote:
        pass
    try:
        pack = json.loads(data.decode("utf-8-sig"))
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "code": "PACK_INVALID_JSON", "error": str(e)}
    vp = validate_pack(pack)
    if not vp["ok"]:
        return {"ok": False, "code": "PACK_INVALID", "errors": vp["errors"], "warnings": vp["warnings"]}
    affected = [r["id"] for r in vp["rules"]]
    backup = _backup_rule_ids(affected, tag="import") if any(_local_rule_path(rid).exists() for rid in affected) else None
    results = []
    for r in vp["rules"]:
        rid = r["id"]
        prev_meta = (load_state().get("rules") or {}).get(rid)
        prev_enabled = bool(prev_meta.get("enabled")) if isinstance(prev_meta, dict) else False
        rule_enabled = bool(enable) or prev_enabled
        results.append(install_site_rule(r, enabled=rule_enabled, source="import", pack_id=vp.get("id"), force=True))
    failed = [x for x in results if not x.get("ok")]
    state = load_state()
    state["packs"][vp.get("id")] = {"version": vp.get("version"), "feed": src, "sha256": digest,
                                    "installed_at": C.now_iso(), "rules": affected, "enable": bool(enable)}
    save_state(state)
    return {"ok": not failed, "pack_id": vp.get("id"), "version": vp.get("version"), "rules": len(results),
            "failed": failed, "warnings": vp.get("warnings") or [], "sha256": digest,
            "enabled": bool(enable), "backup_dir": str(backup) if backup else None,
            "disclaimer": C.disclaimer(compact=True),
            "hint": ("已导入并启用" if enable else "已导入但默认禁用；审阅后 bk site enable <id> 或重新 --enable")}


# ---------------------------------------------------------------------------
# Status summary
# ---------------------------------------------------------------------------
def site_status() -> dict:
    state = load_state()
    rules = _all_active_rules()
    local_rules = [r for r in rules if _local_rule_path(r["id"]).exists()]
    builtin_rules = [r for r in rules if r.get("_builtin")]
    en = sum(1 for r in rules if r.get("_enabled"))
    return {"ok": True, "schema": C.SCHEMA_VERSION, "rules_total": len(rules), "rules_enabled": en,
            "local_rules": len(local_rules), "builtin_rules": len(builtin_rules),
            "feeds": len(state.get("feeds") or []), "packs": len(state.get("packs") or {}),
            "last_sync": state.get("last_sync"),
            "builtin_dir": str(C.builtin_site_rules_dir()), "local_dir": str(C.site_rules_local_dir()),
            "policy": {"declarative_only": True, "remote_requires_yes": True,
                       "remote_rules_disabled_by_default": True, "backup_before_overwrite": True},
            "disclaimer": C.disclaimer(compact=True)}
