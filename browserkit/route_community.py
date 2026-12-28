"""Geodesic 社区路线包：脱敏导出、校验导入、BM25+轻量向量检索与本地优先回退。

社区路线是本地路线库的「后备池」，不自动上传。导出时只保留可复用模板字段并做隐私清洗、
拒绝 localhost/内网地址；导入时校验 pack 格式、sha256 checksum、路线 schema 与私网引用。
选择策略默认 BM25 + 结构化字段（intent/host/path）加权，附带确定性 char n-gram hashing
向量作为可选融合基线；也可以通过 embedder 注入外部向量模型。检索结果保留分项分数，便于审计。
"""
from __future__ import annotations
from .log_utils import ignore as _log_ignore

import copy
import hashlib
import ipaddress
import json
import math
import os
import re
import tempfile
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from typing import Any, Callable
from . import paths, privacy, route

PACK_FORMAT = "geodesic.route-pack/v1"
STORE_VERSION = 1
ENV_COMMUNITY_PATH = "BK_COMMUNITY_ROUTES_PATH"
MAX_PACK_BYTES = 2 * 1024 * 1024
MAX_ROUTES_PER_PACK = 200
MAX_QUERY_CHARS = 500
VECTOR_DIM = 128
_URL_RE = re.compile(r"https?://[^\s\"'<>\\]+", re.I)
_WORD_RE = re.compile(r"[A-Za-z0-9_]+|[\u4e00-\u9fff]")
_PACK_KEEP_KEYS = (
    "id", "intent", "name", "description", "match", "steps", "verify",
    "max_seconds", "max_steps", "source",
)


def community_store_path(local_path: str | None = None) -> str:
    """社区路线库路径：环境变量覆盖 > 本地 routes 同级 community.json > 默认数据目录。"""
    env = os.environ.get(ENV_COMMUNITY_PATH)
    if env:
        return env
    base = local_path or route.store_path()
    if base:
        return os.path.join(os.path.dirname(os.path.abspath(base)), "community.json")
    return str(paths.DATA_DIR / route.STORE_SUBDIR / "community.json")


def _now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def _empty_doc() -> dict:
    return {"version": STORE_VERSION, "routes": {}, "packs": {}, "updated_at": _now_iso()}


def _canonical(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)


def _checksum(payload: dict) -> str:
    body = {k: v for k, v in payload.items() if k != "checksum"}
    return "sha256:" + hashlib.sha256(_canonical(body).encode("utf-8")).hexdigest()


def _atomic_write_json(path: str, doc: dict) -> str:
    parent = os.path.dirname(os.path.abspath(path))
    os.makedirs(parent, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".community-", suffix=".tmp", dir=parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(doc, f, ensure_ascii=False, indent=2)
            f.write("\n")
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            try:
                os.remove(tmp)
            except OSError:
                _log_ignore(__name__, "line 82")
    return path


def load_community_store(path: str | None = None, local_path: str | None = None) -> dict:
    p = path or community_store_path(local_path)
    if not os.path.exists(p):
        return _empty_doc()
    try:
        with open(p, "r", encoding="utf-8-sig") as f:
            doc = json.load(f)
    except (OSError, ValueError, TypeError) as e:
        raise route.RouteError("ROUTE_COMMUNITY_STORE_CORRUPT",
                               f"社区路线库不是合法 JSON: {type(e).__name__}: {str(e)[:160]}",
                               f"检查或备份后删除损坏文件：{p}") from e
    if not isinstance(doc, dict) or not isinstance(doc.get("routes"), dict):
        raise route.RouteError("ROUTE_COMMUNITY_STORE_CORRUPT", "社区路线库结构无效（缺少 routes 对象）",
                               f"检查或备份后删除损坏文件：{p}")
    routes = {}
    for rid, item in doc["routes"].items():
        if isinstance(rid, str) and isinstance(item, dict):
            r = dict(item)
            r["id"] = rid
            r["stats"] = route._normalize_stats(r.get("stats"))
            routes[rid] = r
    packs = {k: v for k, v in (doc.get("packs") or {}).items() if isinstance(k, str) and isinstance(v, dict)}
    return {"version": int(doc.get("version") or STORE_VERSION), "routes": routes, "packs": packs,
            "updated_at": doc.get("updated_at") or _now_iso()}


def save_community_store(doc: dict, path: str | None = None, local_path: str | None = None) -> str:
    p = path or community_store_path(local_path)
    out = dict(doc)
    out["version"] = STORE_VERSION
    out["updated_at"] = _now_iso()
    return _atomic_write_json(p, out)


def _is_private_host(host: str) -> bool:
    h = str(host or "").strip().lower().strip("[]").rstrip(".")
    if not h:
        return False
    if h in ("localhost", "localhost.localdomain") or h.endswith((".localhost", ".local", ".internal", ".lan")):
        return True
    try:
        ip = ipaddress.ip_address(h)
    except ValueError:
        return False
    return bool(ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_unspecified)


def _private_refs(value: Any, path: str = "") -> list[str]:
    """递归查找私网/本机引用（match.host 或任意 http(s) URL 的 host）。"""
    out: list[str] = []
    if isinstance(value, dict):
        for k, v in value.items():
            key = str(k)
            if key in ("host", "hostname") and isinstance(v, str) and _is_private_host(v):
                out.append(f"{path}.{key}={v}")
            out.extend(_private_refs(v, f"{path}.{key}" if path else key))
    elif isinstance(value, list):
        for i, v in enumerate(value):
            out.extend(_private_refs(v, f"{path}[{i}]"))
    elif isinstance(value, str):
        for m in _URL_RE.finditer(value):
            try:
                u = urllib.parse.urlsplit(m.group(0))
            except ValueError:
                _log_ignore(__name__, "line 150"); continue
            if (u.hostname and _is_private_host(u.hostname)) or (u.scheme or "").lower() == "file":
                out.append(f"{path} -> {m.group(0)[:120]}")
    return out


_STRUCTURAL_KEYS = frozenset({"id", "intent", "source"})
_EXTRA_SECRET_RE = re.compile(
    r"(?i)\b(token|ticket|sign|signature|session|sid|auth|key|secret|passcode|otp|cookie)\b(\s*[:=]\s*)([^\s,;\"']+)"
)
_SHORT_SK_RE = re.compile(r"\bsk-[A-Za-z0-9_-]{8,}\b")


def _sanitize_text_extra(text: str) -> str:
    out = privacy.sanitize_text(text, privacy.DEFAULT_HIDE)
    out = _SHORT_SK_RE.sub("***", out)
    return _EXTRA_SECRET_RE.sub(lambda m: f"{m.group(1)}{m.group(2)}***", out)


def _sanitize_obj(value: Any, skip_keys: frozenset[str] = frozenset()) -> Any:
    if isinstance(value, str):
        return _sanitize_text_extra(value)
    if isinstance(value, list):
        return [_sanitize_obj(v, skip_keys) for v in value]
    if isinstance(value, dict):
        return {str(k): (copy.deepcopy(v) if str(k) in skip_keys else _sanitize_obj(v, skip_keys))
                for k, v in value.items()}
    return copy.deepcopy(value)


def _clean_route_for_pack(raw: dict) -> dict:
    if not isinstance(raw, dict):
        raise route.RouteError("ROUTE_COMMUNITY_INVALID", "路线必须是 JSON 对象")
    picked = {k: copy.deepcopy(raw[k]) for k in _PACK_KEEP_KEYS if k in raw}
    picked["source"] = "community"
    clean = _sanitize_obj(picked, _STRUCTURAL_KEYS)
    refs = _private_refs(clean)
    if refs:
        raise route.RouteError("ROUTE_COMMUNITY_PRIVATE",
                               f"路线 {raw.get('id')!r} 含本机/私网引用，拒绝导出: {refs[:2]}",
                               "移除 localhost/内网地址后再分享社区路线。")
    normalized = route.normalize_route(clean, existing=None)
    for k in ("stats", "created_at", "updated_at", "revision"):
        normalized.pop(k, None)
    normalized["source"] = "community"
    return normalized


def make_pack(routes: list[dict], *, author: str = "", license: str = "",
              name: str = "", pack_id: str | None = None, description: str = "") -> dict:
    """构造带 checksum 的社区路线包（调用方已清洗路线）。"""
    rid = route.normalize_id(pack_id) if pack_id else f"pack-{hashlib.sha256(_now_iso().encode()).hexdigest()[:10]}"
    pack = {
        "format": PACK_FORMAT,
        "pack_id": rid,
        "name": (route._clean_str(name, 80) or rid),
        "description": route._clean_str(description, 400),
        "author": route._clean_str(author, 80),
        "license": route._clean_str(license, 80),
        "created_at": _now_iso(),
        "routes": copy.deepcopy(routes),
    }
    pack["checksum"] = _checksum(pack)
    return pack


def share_pack(*, route_ids: list[str] | None = None, out: str | None = None,
               author: str = "", license: str = "", name: str = "",
               pack_id: str | None = None, local_path: str | None = None) -> dict:
    """从本地路线库导出脱敏社区路线包（本地文件，不自动上传）。"""
    doc = route.load_store(local_path)
    wanted = {str(x).strip() for x in (route_ids or []) if str(x).strip()}
    selected = []
    for rid, r in doc["routes"].items():
        if wanted and rid not in wanted:
            continue
        selected.append(r)
    if not selected:
        raise route.RouteError("ROUTE_COMMUNITY_EMPTY",
                               "没有可导出的路线" + (f": {sorted(wanted)}" if wanted else ""),
                               "先探索并固化路线，或检查 --route-id。")
    if len(selected) > MAX_ROUTES_PER_PACK:
        raise route.RouteError("ROUTE_COMMUNITY_TOO_LARGE", f"单包最多 {MAX_ROUTES_PER_PACK} 条路线")
    cleaned = [_clean_route_for_pack(r) for r in selected]
    pack = make_pack(cleaned, author=author, license=license, name=name, pack_id=pack_id)
    written = None
    if out:
        written = _atomic_write_json(os.path.abspath(out), pack)
    return {
        "ok": True, "format": PACK_FORMAT, "pack_id": pack["pack_id"], "name": pack["name"],
        "route_count": len(cleaned), "route_ids": [r["id"] for r in cleaned],
        "checksum": pack["checksum"], "path": written, "pack": pack,
        "privacy": "sanitized:DEFAULT_HIDE; private-hosts-rejected",
        "hint": "仅写到本地文件；上传到社区/仓库由用户自行决定。",
    }


def _read_pack_source(source: str) -> bytes:
    src = str(source or "").strip()
    if not src:
        raise route.RouteError("ROUTE_COMMUNITY_BAD_SOURCE", "缺少路线包来源", "传本地文件路径或 http(s) URL。")
    parsed = urllib.parse.urlsplit(src)
    is_win_path = bool(re.match(r"^[A-Za-z]:[\\/]", src))
    if src.lower().startswith(("http://", "https://")):
        req = urllib.request.Request(src, headers={"User-Agent": "geodesic-route-community/1"})
        try:
            with urllib.request.urlopen(req, timeout=15) as resp:
                data = resp.read(MAX_PACK_BYTES + 1)
        except (OSError, ValueError) as e:
            raise route.RouteError("ROUTE_COMMUNITY_FETCH_FAILED", f"下载路线包失败: {type(e).__name__}: {str(e)[:160]}") from e
    elif parsed.scheme in ("",) or is_win_path:
        try:
            with open(src, "rb") as f:
                data = f.read(MAX_PACK_BYTES + 1)
        except OSError as e:
            raise route.RouteError("ROUTE_COMMUNITY_READ_FAILED", f"读取路线包失败: {type(e).__name__}: {str(e)[:160]}") from e
    else:
        raise route.RouteError("ROUTE_COMMUNITY_BAD_SOURCE", f"不支持的来源协议: {parsed.scheme}",
                               "只支持本地文件或 http/https URL。")
    if len(data) > MAX_PACK_BYTES:
        raise route.RouteError("ROUTE_COMMUNITY_TOO_LARGE", f"路线包超过 {MAX_PACK_BYTES} 字节上限")
    return data


def validate_pack(raw: Any) -> dict:
    if not isinstance(raw, dict):
        raise route.RouteError("ROUTE_COMMUNITY_INVALID", "路线包必须是 JSON 对象")
    if raw.get("format") != PACK_FORMAT:
        raise route.RouteError("ROUTE_COMMUNITY_FORMAT", f"不支持的路线包格式: {raw.get('format')!r}",
                               f"需要 format={PACK_FORMAT}")
    want = str(raw.get("checksum") or "")
    if not want.startswith("sha256:") or want != _checksum(raw):
        raise route.RouteError("ROUTE_COMMUNITY_CHECKSUM", "路线包 checksum 校验失败（内容缺失或被篡改）")
    items = raw.get("routes")
    if not isinstance(items, list) or not items or len(items) > MAX_ROUTES_PER_PACK:
        raise route.RouteError("ROUTE_COMMUNITY_INVALID", f"routes 必须是 1–{MAX_ROUTES_PER_PACK} 条路线的数组")
    out = []
    seen = set()
    for i, item in enumerate(items):
        if not isinstance(item, dict):
            raise route.RouteError("ROUTE_COMMUNITY_INVALID", f"routes[{i}] 必须是对象")
        refs = _private_refs(item)
        if refs:
            raise route.RouteError("ROUTE_COMMUNITY_PRIVATE",
                                   f"路线包含本机/私网引用，拒绝导入: {refs[:2]}")
        clean_src = {k: copy.deepcopy(item[k]) for k in _PACK_KEEP_KEYS if k in item}
        clean_src["source"] = "community"
        r = route.normalize_route(clean_src, existing=None)
        if r["id"] in seen:
            raise route.RouteError("ROUTE_COMMUNITY_DUPLICATE_ID", f"路线包内路线 id 重复: {r['id']}")
        seen.add(r["id"])
        out.append(r)
    pack_id = route.normalize_id(raw.get("pack_id") or derive_pack_id(raw))
    meta = {
        "format": PACK_FORMAT, "pack_id": pack_id,
        "name": route._clean_str(raw.get("name"), 80) or pack_id,
        "description": route._clean_str(raw.get("description"), 400),
        "author": route._clean_str(raw.get("author"), 80),
        "license": route._clean_str(raw.get("license"), 80),
        "created_at": route._clean_str(raw.get("created_at"), 40),
        "checksum": want,
    }
    return {"pack": meta, "routes": out}


def derive_pack_id(raw: dict) -> str:
    h = hashlib.sha256(_canonical({"author": raw.get("author"), "name": raw.get("name"),
                                   "created_at": raw.get("created_at")}).encode()).hexdigest()[:10]
    return f"pack-{h}"


def _unique_route_id(rid: str, taken: set[str]) -> str:
    if rid not in taken:
        return rid
    base = rid[: max(1, route.MAX_ID_LEN - 6)]
    for n in range(2, 1000):
        cand = f"{base}-c{n}"
        if cand not in taken:
            return cand
    raise route.RouteError("ROUTE_COMMUNITY_ID_CONFLICT", f"无法为路线 {rid} 生成不冲突的 id")


def import_pack(source: str, *, replace: bool = False, path: str | None = None,
                local_path: str | None = None) -> dict:
    """导入本地/HTTP 路线包到社区库（校验 schema/checksum/私网；不改本地路线库）。"""
    raw_bytes = _read_pack_source(source)
    try:
        raw = json.loads(raw_bytes.decode("utf-8-sig"))
    except (UnicodeDecodeError, ValueError, TypeError) as e:
        raise route.RouteError("ROUTE_COMMUNITY_INVALID", f"路线包不是合法 JSON: {str(e)[:160]}") from e
    parsed = validate_pack(raw)
    local_doc = route.load_store(local_path)
    p = path or community_store_path(local_path)
    imported, skipped = [], []
    with route.store_lock(p, timeout=5.0):
        doc = load_community_store(p)
        pack_meta = parsed["pack"]
        for r in parsed["routes"]:
            orig_id = r["id"]
            existing_id = orig_id
            existing = doc["routes"].get(orig_id)
            if existing is None:
                for k, old in doc["routes"].items():
                    cm = old.get("community") or {}
                    if cm.get("original_id") == orig_id and cm.get("pack_id") == pack_meta["pack_id"]:
                        existing_id, existing = k, old
                        break
            taken = set(doc["routes"].keys()) | set(local_doc["routes"].keys())
            if existing is not None:
                if not replace:
                    skipped.append({"id": existing_id, "reason": "already_imported"})
                    continue
                target_id = existing_id
            else:
                target_id = _unique_route_id(orig_id, taken)
            r2 = copy.deepcopy(r)
            r2["id"] = target_id
            r2["source"] = "community"
            r2["stats"] = route._normalize_stats(r2.get("stats"))
            r2["community"] = {
                "pack_id": pack_meta["pack_id"], "original_id": orig_id,
                "author": pack_meta["author"], "license": pack_meta["license"],
                "checksum": pack_meta["checksum"],
                "origin": str(source)[:300], "imported_at": _now_iso(),
            }
            doc["routes"][target_id] = r2
            imported.append({"id": target_id, "original_id": orig_id})
        if imported:
            doc["packs"][pack_meta["pack_id"]] = dict(pack_meta, imported_at=_now_iso(),
                                                      origin=str(source)[:300])
        save_community_store(doc, p)
    return {"ok": True, "mode": "route_community", "action": "import", "path": p,
            "pack": parsed["pack"], "imported": imported, "imported_count": len(imported),
            "skipped": skipped, "skipped_count": len(skipped),
            "hint": "本地无匹配路线时会自动召回兼容的社区路线；首次复用成功后写入本地路线库。"}


def _tokens(text: str) -> list[str]:
    raw = _WORD_RE.findall(str(text or "").lower())[:4000]
    out: list[str] = []
    for i, tok in enumerate(raw):
        if "\u4e00" <= tok <= "\u9fff":
            out.append(tok)
            if i + 1 < len(raw) and "\u4e00" <= raw[i + 1] <= "\u9fff":
                out.append(tok + raw[i + 1])
        else:
            out.append(tok)
    return out


def _route_text(r: dict) -> str:
    m = r.get("match") or {}
    parts = [r.get("id"), r.get("intent"), r.get("name"), r.get("description"),
             m.get("host"), m.get("path_prefix")]
    return " ".join(str(x) for x in parts if x)


def _bm25(query_tokens: list[str], docs: list[list[str]]) -> list[float]:
    n = len(docs)
    if not n or not query_tokens:
        return [0.0] * n
    avgdl = sum(len(d) for d in docs) / max(1, n) or 1.0
    df: dict[str, int] = {}
    for d in docs:
        for term in set(d):
            df[term] = df.get(term, 0) + 1
    k1, b = 1.5, 0.75
    scores = []
    for d in docs:
        dl = len(d) or 1
        counts: dict[str, int] = {}
        for t in d:
            counts[t] = counts.get(t, 0) + 1
        s = 0.0
        for q in query_tokens:
            tf = counts.get(q, 0)
            if not tf:
                continue
            idf = math.log(1.0 + (n - df.get(q, 0) + 0.5) / (df.get(q, 0) + 0.5))
            s += idf * (tf * (k1 + 1.0)) / (tf + k1 * (1.0 - b + b * dl / avgdl))
        scores.append(s)
    return scores


def _hash_embed(text: str, dim: int = VECTOR_DIM) -> list[float]:
    s = " ".join(str(text or "").lower().split())
    vec = [0.0] * dim
    if not s:
        return vec
    padded = f" {s} "
    for n in (2, 3):
        for i in range(0, max(0, len(padded) - n + 1)):
            gram = padded[i:i + n]
            digest = hashlib.blake2b(gram.encode("utf-8"), digest_size=8).digest()
            idx = int.from_bytes(digest[:4], "big") % dim
            vec[idx] += 1.0 if digest[4] & 1 else -1.0
    norm = math.sqrt(sum(v * v for v in vec)) or 1.0
    return [round(v / norm, 6) for v in vec]


def _cosine(a: list[float], b: list[float]) -> float:
    if not a or not b or len(a) != len(b):
        return 0.0
    denom = math.sqrt(sum(x * x for x in a)) * math.sqrt(sum(x * x for x in b))
    if denom <= 0:
        return 0.0
    return max(0.0, min(1.0, sum(x * y for x, y in zip(a, b)) / denom))


def _compat_and_why(r: dict, intent: str | None, url: str | None) -> tuple[bool, list[str], float]:
    why: list[str] = []
    score = 0.0
    compatible = True
    if intent:
        same = str(r.get("intent") or "").strip().casefold() == str(intent).strip().casefold()
        compatible = compatible and same
        if same:
            score += 0.5
            why.append("intent 精确匹配")
        else:
            why.append("intent 不一致")
    if url:
        m = r.get("match") or {}
        host = (urllib.parse.urlsplit(url).hostname or "").lower()
        want_host = str(m.get("host") or "").lower()
        host_ok = (not want_host) or (host == want_host) or (want_host.startswith("*.") and host.endswith(want_host[1:]))
        path_ok = route.match_url(r, url)
        compatible = compatible and path_ok
        if host_ok and want_host:
            score += 0.3
            why.append(f"host 匹配 {host}")
        elif not want_host:
            score += 0.15
            why.append("任一 host 通用路线")
        else:
            why.append("host 不匹配")
        prefix = str(m.get("path_prefix") or "")
        if path_ok and prefix and (urllib.parse.urlsplit(url).path or "/").startswith(prefix):
            score += 0.2
            why.append(f"path_prefix 命中 {prefix}")
        elif path_ok:
            why.append("URL 规则匹配")
        else:
            why.append("URL 规则不匹配")
    return compatible, why, min(1.0, score)


def search_community(query: str = "", *, intent: str | None = None, url: str | None = None,
                     top_k: int = 10, path: str | None = None, local_path: str | None = None,
                     embedder: Callable[[str], list[float]] | None = None,
                     compatible_only: bool = False) -> dict:
    """检索社区路线：BM25 + 可选向量 + 结构化加分，返回分项分数与兼容性。"""
    doc = load_community_store(path, local_path=local_path)
    routes = list(doc["routes"].values())
    q = " ".join(x for x in [str(query or "")[:MAX_QUERY_CHARS], intent or "", url or ""] if x)
    q_tokens = _tokens(q)
    texts = [_route_text(r) for r in routes]
    docs_tokens = [_tokens(t) for t in texts]
    bm25_raw = _bm25(q_tokens, docs_tokens)
    bmax = max(bm25_raw) if bm25_raw else 0.0
    use_custom = embedder is not None
    try:
        qvec = list(embedder(q)) if use_custom else _hash_embed(q)
    except (TypeError, ValueError, RuntimeError) as e:
        raise route.RouteError("ROUTE_COMMUNITY_EMBED_FAILED", f"embedder 失败: {type(e).__name__}: {str(e)[:120]}") from e
    results = []
    for i, r in enumerate(routes):
        bm25_norm = (bm25_raw[i] / bmax) if bmax > 0 else 0.0
        try:
            rvec = list(embedder(texts[i])) if use_custom else _hash_embed(texts[i])
        except (TypeError, ValueError, RuntimeError):
            rvec = _hash_embed(texts[i])
        vec = round(_cosine(qvec, rvec), 6)
        compatible, why, structured = _compat_and_why(r, intent, url)
        if bm25_raw[i] > 0:
            why.append(f"BM25 命中（{bm25_raw[i]:.2f}）")
        if vec > 0.05:
            why.append(f"向量余弦 {vec:.2f}")
        final = round(0.50 * bm25_norm + 0.20 * vec + 0.30 * structured, 6)
        if compatible_only and not compatible:
            continue
        results.append({
            "id": r.get("id"), "intent": r.get("intent"), "name": r.get("name"),
            "description": r.get("description", ""), "match": r.get("match"),
            "source": r.get("source"), "community": r.get("community"),
            "bm25": round(bm25_raw[i], 6), "bm25_norm": round(bm25_norm, 6),
            "vector": vec, "structured": round(structured, 6),
            "final": final, "compatible": compatible, "why": why,
        })
    results.sort(key=lambda x: (-int(x["compatible"]), -x["final"], str(x["id"])))
    k = max(1, min(50, int(top_k or 10)))
    results = results[:k]
    return {
        "ok": True, "mode": "route_community", "action": "search", "experimental": True,
        "stability": "experimental", "query": str(query or ""), "intent": intent, "url": url,
        "backend": "custom-embedder" if use_custom else "builtin-char-ngram-hash",
        "scoring": "0.50*bm25_norm + 0.20*vector_cosine + 0.30*structured",
        "count": len(results), "path": path or community_store_path(local_path), "results": results,
        "hint": "兼容（compatible=true）路线才会被自动回退复用；可用 --compatible-only 只列可自动复用项。",
    }


def _retrieval_for(rid: str, intent: str, url: str, *, local_path: str | None = None) -> dict | None:
    try:
        res = search_community(intent, intent=intent, url=url, top_k=10, local_path=local_path)
    except route.RouteError:
        return None
    for item in res.get("results") or []:
        if item.get("id") == rid:
            return {k: item.get(k) for k in ("id", "bm25", "bm25_norm", "vector", "structured",
                                            "final", "compatible", "why", "backend")}
    return None


def fallback_select(intent: str, url: str, *, strategy: str | None = None,
                    seed: Any = None, local_path: str | None = None) -> dict | None:
    """本地无路线时，从社区库选择兼容路线（intent 精确 + URL 规则匹配）。"""
    try:
        doc = load_community_store(local_path=local_path)
    except route.RouteError:
        return None
    want = str(intent or "").strip().casefold()
    cand = {}
    for rid, r in doc["routes"].items():
        if str(r.get("intent") or "").strip().casefold() != want:
            continue
        if route.match_url(r, url):
            cand[rid] = copy.deepcopy(r)
    if not cand:
        return None
    temp_doc = {"version": route.SCHEMA_VERSION, "routes": cand}
    sel = route.select_route(temp_doc, intent, url, strategy=strategy, seed=seed)
    if not sel.get("route"):
        return None
    rid = sel["selected"]
    retrieval = _retrieval_for(rid, intent, url, local_path=local_path)
    if retrieval and not retrieval.get("backend"):
        retrieval["backend"] = "builtin-char-ngram-hash"
    return {"selection": sel, "retrieval": retrieval}


def select_with_community(doc: dict, intent: str, url: str, *, route_id: str | None = None,
                          strategy: str | None = None, seed: Any = None,
                          local_path: str | None = None) -> tuple[dict, dict | None]:
    """本地优先选择；仅在未强制 route_id 且本地无匹配时回退社区库。"""
    sel = route.select_route(doc, intent, url, route_id=route_id, strategy=strategy, seed=seed)
    if sel.get("route") or route_id:
        return sel, None
    fb = fallback_select(intent, url, strategy=strategy, seed=seed, local_path=local_path)
    if not fb:
        return sel, None
    out_sel = fb["selection"]
    out_sel["community_used"] = True
    out_sel["community_retrieval"] = fb.get("retrieval")
    return out_sel, fb.get("retrieval")


def list_community(path: str | None = None, local_path: str | None = None) -> dict:
    doc = load_community_store(path, local_path=local_path)
    items = []
    for r in sorted(doc["routes"].values(), key=lambda x: (str(x.get("intent") or ""), str(x.get("id") or ""))):
        items.append({
            "id": r.get("id"), "intent": r.get("intent"), "name": r.get("name"),
            "description": r.get("description", ""), "match": r.get("match"),
            "source": r.get("source"), "community": r.get("community"),
            "steps_count": len(r.get("steps") or []),
            "stats": route._normalize_stats(r.get("stats")),
        })
    packs = [dict(v) for v in doc["packs"].values()]
    return {"ok": True, "mode": "route_community", "action": "list", "experimental": True,
            "stability": "experimental", "path": path or community_store_path(local_path),
            "count": len(items), "routes": items, "packs": packs, "pack_count": len(packs)}


def remove_community_route(*, route_id: str | None = None, pack_id: str | None = None,
                           yes: bool = False, path: str | None = None,
                           local_path: str | None = None) -> dict:
    if yes is not True:
        return {"ok": False, "code": "CONFIRM_REQUIRED",
                "error": "community remove 会删除社区路线/包；确认请加 yes=true / --yes"}
    p = path or community_store_path(local_path)
    removed_routes: list[str] = []
    removed_pack = None
    with route.store_lock(p, timeout=5.0):
        doc = load_community_store(p)
        if route_id:
            rid = route.normalize_id(route_id)
            if rid not in doc["routes"]:
                raise route.RouteError("ROUTE_NOT_FOUND", f"社区库找不到路线: {rid}", "bk route community list 查看。")
            del doc["routes"][rid]
            removed_routes.append(rid)
        elif pack_id:
            pid = route.normalize_id(pack_id)
            for rid in list(doc["routes"].keys()):
                if (doc["routes"][rid].get("community") or {}).get("pack_id") == pid:
                    del doc["routes"][rid]
                    removed_routes.append(rid)
            removed_pack = doc["packs"].pop(pid, None)
            if removed_pack is None and not removed_routes:
                raise route.RouteError("ROUTE_NOT_FOUND", f"社区库找不到路线包: {pid}", "bk route community list 查看 packs。")
        else:
            raise route.RouteError("ROUTE_COMMUNITY_BAD_REQUEST", "需要 route_id 或 pack_id")
        save_community_store(doc, p)
    return {"ok": True, "mode": "route_community", "action": "remove", "experimental": True,
            "stability": "experimental", "path": p, "removed_routes": removed_routes,
            "removed_count": len(removed_routes), "removed_pack": (removed_pack or {}).get("pack_id")}


def handle_action(action: str, req: dict, *, local_path: str | None = None) -> dict:
    if action == "community_search":
        return search_community(
            str(req.get("query") or ""), intent=req.get("intent"), url=req.get("url"),
            top_k=req.get("top_k") or 10, local_path=local_path,
            compatible_only=bool(req.get("compatible_only")))
    if action == "community_import":
        source = req.get("file") or req.get("url") or req.get("source")
        return import_pack(str(source or ""), replace=bool(req.get("replace")), local_path=local_path)
    if action == "community_share":
        ids = req.get("route_ids")
        if not isinstance(ids, list):
            ids = [req["route_id"]] if req.get("route_id") else None
        return share_pack(route_ids=ids, out=req.get("out"), author=str(req.get("author") or ""),
                          license=str(req.get("license") or ""), name=str(req.get("name") or ""),
                          pack_id=req.get("pack_id"), local_path=local_path)
    if action == "community_list":
        return list_community(local_path=local_path)
    if action == "community_remove":
        return remove_community_route(route_id=req.get("route_id"), pack_id=req.get("pack_id"),
                                      yes=req.get("yes") is True, local_path=local_path)
    raise route.RouteError("ROUTE_COMMUNITY_BAD_ACTION", f"未知社区路线 action: {action}")
