"""browserkit ecosystem shared infrastructure.

Single place for paths, atomic JSON, hashing, remote fetch, validation helpers
and the bilingual disclaimer used by site rules, feedback and management.

所有生态子模块（站点规则 / 反馈闭环 / 统一管理）共用这里的路径、原子写入、
哈希、远程拉取与免责声明，避免各写一套。
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

from .. import __version__, paths
from urllib.parse import urlsplit

SCHEMA_VERSION = 1
ECO_VERSION = __version__
MAX_FETCH_BYTES = 2 * 1024 * 1024  # 2 MB per feed/pack file
MAX_RULES_PER_PACK = 120
ALLOWED_FEED_SCHEMES = ("http://", "https://", "file://")
USER_AGENT = f"browserkit-eco/{ECO_VERSION}"

# ---------------------------------------------------------------------------
# Disclaimer / 免责声明
# ---------------------------------------------------------------------------
DISCLAIMER_ZH = (
    "免责声明：browserkit 站点适配规则（Site Adaptation Rules）是本地优先的声明式兼容配置，"
    "仅用于用户本人拥有或已获得明确授权的站点访问、可访问性适配与自动化测试。"
    "规则只提供等待选择器、页面就绪提示、流程建议、节奏上限与只读探测提示，"
    "不包含、不提供也不得用于绕过登录认证、访问控制、付费墙、验证码、反滥用/风控机制或限流；"
    "不得用于批量注册、撞库、抢购、刷量、抓取个人隐私、规避版权保护或任何违反适用法律、"
    "网站服务条款与 robots 约定的行为。社区规则属于第三方数据，仅经结构校验，"
    "不构成安全、法律或可用性担保；使用前请自行审阅，远程同步需显式确认，远程规则默认禁用。"
    "站点选择器与页面结构随时可能变化，规则可能过期或产生误操作，请先在测试账号与测试环境验证。"
    "反馈与统计默认只保存在本机，不自动上传、不包含 URL 路径/查询串/页面正文/凭据；"
    "用户主动导出或分享规则即表示其确认内容不含隐私、凭据或受版权保护的素材。"
    "使用本工具即表示您理解并自行承担全部责任。"
)

DISCLAIMER_EN = (
    "DISCLAIMER: browserkit Site Adaptation Rules are local-first, declarative compatibility "
    "metadata intended only for sites you own or are explicitly authorized to access, for "
    "accessibility adaptation and authorized automation testing. Rules only describe wait "
    "selectors, readiness hints, workflow suggestions, polite pacing caps and read-only probe "
    "hints. They do NOT include or enable bypassing authentication, access controls, paywalls, "
    "CAPTCHAs, anti-abuse/risk-control systems or rate limits; they must not be used for mass "
    "registration, credential stuffing, scalping, engagement manipulation, harvesting personal "
    "data, circumventing copyright protection, or any activity that violates applicable law, "
    "site terms of service or robots directives. Community rules are third-party data validated "
    "for structure only and come with no security, legal or availability warranty; review them "
    "before use. Remote sync requires explicit confirmation and remote rules are disabled by "
    "default. Selectors and page layouts change frequently; rules may become stale or cause "
    "mis-clicks; verify in a test account first. Feedback and statistics stay local by default, "
    "are never uploaded automatically and exclude URL paths/queries, page text and credentials. "
    "By using this software you accept full responsibility for your own use."
)

DISCLAIMER = {
    "zh": DISCLAIMER_ZH,
    "en": DISCLAIMER_EN,
    "version": SCHEMA_VERSION,
    "scope": "declarative UI compatibility & authorized automation workflow hints only",
    "prohibited": [
        "bypassing login, paywalls, access controls, CAPTCHA or anti-abuse systems",
        "mass registration, credential stuffing, scalping, engagement manipulation",
        "harvesting personal data, circumventing copyright protection",
        "violating applicable law, terms of service or robots directives",
    ],
    "privacy": "local-first; no automatic upload; feedback excludes URL paths/queries, page text and credentials",
    "remote_policy": "explicit --yes required; downloaded rules disabled by default",
    "warranty": "third-party rules provided as-is; structure validation is not a security audit",
}


def disclaimer(compact: bool = False) -> dict:
    """Return the canonical bilingual disclaimer."""
    if compact:
        return {
            "zh": DISCLAIMER_ZH,
            "en": DISCLAIMER_EN,
            "prohibited": list(DISCLAIMER["prohibited"]),
            "remote_policy": DISCLAIMER["remote_policy"],
        }
    return dict(DISCLAIMER)


def disclaimer_text() -> str:
    return f"{DISCLAIMER_ZH}\n\n{DISCLAIMER_EN}"


# ---------------------------------------------------------------------------
# Paths / 路径（全部可用环境变量覆盖，便于测试与多实例隔离）
# ---------------------------------------------------------------------------
def _env_path(name: str) -> Path | None:
    raw = os.environ.get(name)
    return Path(raw).expanduser() if raw else None


def eco_home() -> Path:
    """Writable local ecosystem state: rules cache, feeds, feedback, proposals, reports."""
    return _env_path("BK_ECO_HOME") or (paths.DATA_DIR / "ecosystem")


def site_rules_local_dir() -> Path:
    return _env_path("BK_SITE_RULES_DIR") or (eco_home() / "site_rules")


def builtin_site_rules_dir() -> Path:
    """Repository/user supplied builtin starter pack (read-only)."""
    return _env_path("BK_BUILTIN_SITE_RULES") or (paths.ROOT / "site_rules")


def feeds_cache_dir() -> Path:
    return eco_home() / "feeds_cache"


def feedback_dir() -> Path:
    return eco_home() / "feedback"


def proposals_dir() -> Path:
    return eco_home() / "proposals"


def backups_dir() -> Path:
    return eco_home() / "backups"


def reports_dir() -> Path:
    return eco_home() / "reports"


def ensure_eco_dirs() -> None:
    for d in (eco_home(), site_rules_local_dir(), feeds_cache_dir(), feedback_dir(),
              proposals_dir(), backups_dir(), reports_dir()):
        d.mkdir(parents=True, exist_ok=True)


# ---------------------------------------------------------------------------
# JSON / hashing / time helpers
# ---------------------------------------------------------------------------
def now_ts() -> float:
    return round(time.time(), 3)


def now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def today_str() -> str:
    return time.strftime("%Y-%m-%d")


def read_json(path: str | Path, default=None):
    p = Path(path)
    if not p.exists():
        return default
    try:
        with open(p, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def atomic_write_json(path: str | Path, obj) -> Path:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(p.parent), suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            json.dump(obj, f, ensure_ascii=False, indent=2)
            f.write("\n")
        os.replace(tmp, p)
    finally:
        try:
            if os.path.exists(tmp):
                os.remove(tmp)
        except Exception:
            pass
    return p


def canonical_json(obj) -> str:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_text(text: str) -> str:
    return sha256_bytes(text.encode("utf-8"))


def sha256_file(path: str | Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def clean_text(value, limit: int = 300) -> str:
    s = re.sub(r"\s+", " ", str(value or "")).strip()
    return s[:limit]


def slug(value: str, maxlen: int = 48) -> str:
    raw = str(value or "").strip().lower()
    raw = re.sub(r"^https?://", "", raw)
    raw = re.sub(r"[^a-z0-9._-]+", "-", raw).strip("-._")
    raw = re.sub(r"-{2,}", "-", raw)
    return (raw or "rule")[:maxlen]


# ---------------------------------------------------------------------------
# URL / domain helpers
# ---------------------------------------------------------------------------
_HOST_RE = re.compile(r"^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?(\.[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?)*$")


def hostname_of(url: str) -> str:
    """Return lowercased hostname (no port / userinfo); strips leading www. for matching."""
    raw = str(url or "").strip()
    if not raw:
        return ""
    if "://" not in raw:
        raw = "https://" + raw
    try:
        u = urllib.parse.urlsplit(raw)
        host = (u.hostname or "").lower().strip(".")
    except Exception:
        return ""
    if host.startswith("www."):
        host = host[4:]
    return host


def normalize_domain(value: str) -> str:
    """Normalize a domain pattern; supports exact host and '*.example.com' wildcard."""
    d = str(value or "").strip().lower().strip(".")
    d = re.sub(r"^https?://", "", d).split("/", 1)[0]
    if ":" in d and not d.startswith("*."):
        d = d.split(":", 1)[0]
    if d.startswith("www."):
        d = d[4:]
    return d


def valid_domain_pattern(pattern: str) -> bool:
    p = normalize_domain(pattern)
    if p == "*":
        return True
    if p.startswith("*."):
        p = p[2:]
    if not p or len(p) > 253:
        return False
    return bool(_HOST_RE.match(p))


def domain_specificity(pattern: str, host: str) -> int:
    """Score how specifically a rule domain pattern matches host (0 = no match)."""
    host = hostname_of(host) if "://" in str(host) else normalize_domain(host)
    p = normalize_domain(pattern)
    if not host or not p:
        return 0
    if p == "*":
        return 1
    if p.startswith("*."):
        suffix = p[2:]
        if host == suffix or host.endswith("." + suffix):
            return 20 + len(suffix)
        return 0
    if host == p:
        return 100 + len(p)
    return 0


def url_matches_patterns(url: str, patterns) -> bool:
    """Optional URL regex filters matched against URL path(+query), never the host.

    Matching only the path avoids accidental matches on hostnames such as
    ``docs.example.com`` for pattern ``/docs``. Patterns that start with
    ``http://`` or ``https://`` are matched against the full URL instead.
    """
    if not patterns:
        return True
    raw = str(url or "")
    try:
        sp = urlsplit(raw)
        path_q = (sp.path or "/") + (("?" + sp.query) if sp.query else "")
    except Exception:
        path_q = raw
    for pat in patterns:
        if not isinstance(pat, str) or not pat:
            continue
        target = raw if pat.lower().startswith(("http://", "https://")) else path_q
        try:
            if re.search(pat, target):
                return True
        except re.error:
            continue
    return False


# ---------------------------------------------------------------------------
# HTTP / local source fetch (metadata & packs only, never executes content)
# ---------------------------------------------------------------------------
class EcoFetchError(RuntimeError):
    pass


def is_remote_source(source: str) -> bool:
    s = str(source or "").strip().lower()
    return s.startswith("http://") or s.startswith("https://")


def fetch_bytes(source: str, timeout: float = 20.0, max_bytes: int = MAX_FETCH_BYTES) -> tuple[bytes, str]:
    """Fetch bytes from local path / file:// / http(s):// with size cap.

    Returns (bytes, final_source_hint). Raises EcoFetchError on any failure.
    """
    s = str(source or "").strip()
    if not s:
        raise EcoFetchError("empty source")
    if s.startswith("file://"):
        s = urllib.parse.unquote(urllib.parse.urlsplit(s).path)
    if not is_remote_source(s):
        p = Path(s).expanduser()
        if not p.exists() or not p.is_file():
            raise EcoFetchError(f"local file not found: {p}")
        if p.stat().st_size > max_bytes:
            raise EcoFetchError(f"file too large (> {max_bytes} bytes): {p}")
        return p.read_bytes(), str(p)
    if not s.lower().startswith(("http://", "https://")):
        raise EcoFetchError("unsupported URL scheme (only http/https/file/local path)")
    req = urllib.request.Request(s, headers={"User-Agent": USER_AGENT, "Accept": "application/json, text/plain, */*"})
    try:
        with urllib.request.urlopen(req, timeout=float(timeout)) as resp:
            status = getattr(resp, "status", 200)
            if status and int(status) >= 400:
                raise EcoFetchError(f"HTTP {status} for {s}")
            data = resp.read(max_bytes + 1)
    except EcoFetchError:
        raise
    except urllib.error.HTTPError as e:
        raise EcoFetchError(f"HTTP {e.code} for {s}") from e
    except Exception as e:  # noqa: BLE001
        raise EcoFetchError(f"{type(e).__name__}: {e}") from e
    if len(data) > max_bytes:
        raise EcoFetchError(f"remote content too large (> {max_bytes} bytes): {s}")
    return data, s


def fetch_json(source: str, timeout: float = 20.0, max_bytes: int = MAX_FETCH_BYTES):
    data, _ = fetch_bytes(source, timeout=timeout, max_bytes=max_bytes)
    try:
        return json.loads(data.decode("utf-8-sig"))
    except Exception as e:  # noqa: BLE001
        raise EcoFetchError(f"invalid JSON from {source}: {e}") from e


def resolve_relative(source: str, rel: str) -> str:
    """Resolve a pack/index relative path against a local or remote feed source."""
    rel = str(rel or "").strip()
    if not rel:
        return source
    if is_remote_source(rel) or rel.startswith("file://"):
        return rel
    if is_remote_source(source):
        return urllib.parse.urljoin(source, rel)
    base = Path(source).expanduser()
    if base.exists() and base.is_file():
        base = base.parent
    return str((base / rel).resolve())


# ---------------------------------------------------------------------------
# Generic merge / set helpers used by feedback proposals
# ---------------------------------------------------------------------------
def deep_merge(base, patch):
    """Recursively merge dict/list/scalar patch into base (returns new object)."""
    if isinstance(base, dict) and isinstance(patch, dict):
        out = dict(base)
        for k, v in patch.items():
            out[k] = deep_merge(out[k], v) if k in out else v
        return out
    if isinstance(patch, list):
        return list(patch)
    return patch


def deep_set(obj: dict, dotted_key: str, value):
    """Set a nested dict key from 'a.b.c' path; creates intermediate dicts."""
    parts = [p for p in str(dotted_key or "").split(".") if p]
    if not parts:
        raise ValueError("empty key")
    cur = obj
    for p in parts[:-1]:
        nxt = cur.get(p)
        if not isinstance(nxt, dict):
            nxt = {}
            cur[p] = nxt
        cur = nxt
    cur[parts[-1]] = value
    return obj


def parse_value(raw: str):
    """Parse CLI --set values as JSON when possible, else keep as string."""
    s = str(raw)
    try:
        return json.loads(s)
    except Exception:
        return s
