"""v1.11 隐私引用库（Privacy Vault）。

目标很窄：不信任模式下，LLM 看不到隐私明文，只看到「格式头 + 加盐哈希」引用，例如：
    <bk:api_key:sk-***:h=9f2c1a7b3e02>
真实值保存在本地 data/privacy_vault.json：Windows 默认用 DPAPI 加密 payload；
Linux/macOS 或设置 BK_VAULT_PASSPHRASE 时用 vault_crypto 的 scrypt+HMAC-SHA256 加密（口令或 0600 密钥文件），
只有在运行时注入时（fill/type/fetch/inject/download）才由本模块换回真值。

安全边界不构成完整的高级泄露防护系统；origin 绑定 / TTL / 一次性引用 / 防提示注入等策略仅保留占位钩子
（见 `_antileak_allow` 与 `antileak_snapshot`），后续测试时再实现。
"""
from __future__ import annotations
from .log_utils import ignore as _log_ignore
import base64
import hashlib
import json
import os
import re
import secrets
import tempfile
import time
from pathlib import Path

from . import paths, vault_crypto

VAULT_VERSION = 1
HASH_HEX = 12
DEFAULT_TYPE = "secret"
_TYPE_RE = re.compile(r"[^a-z0-9_]")
_HEX_RE = re.compile(r"^[0-9a-f]{8,32}$")

# LLM 可见引用：<bk:TYPE:FMT:h=HASH>
# FMT 里不能出现空白、冒号、尖括号；保留 sk-/域名等“格式头”线索。
TOKEN_PATTERN = r"<bk:[a-z0-9_]{1,24}:[^<>\s:]{1,64}:h=[0-9a-f]{8,32}>"
TOKEN_RE = re.compile(TOKEN_PATTERN)
_TOKEN_PARTS_RE = re.compile(
    r"^<bk:(?P<type>[a-z0-9_]{1,24}):(?P<fmt>[^<>\s:]{1,64}):h=(?P<h>[0-9a-f]{8,32})>$"
)

# 类型 → v1.10 隐私类别，保证 trust 自定义 hide 时仍按类别生效。
TYPE_CATEGORY = {
    "api_key": "secrets",
    "key": "secrets",
    "apikey": "secrets",
    "token": "secrets",
    "bearer": "secrets",
    "secret": "secrets",
    "cookie": "cookies",
    "password": "credentials",
    "passwd": "credentials",
    "otp": "credentials",
    "pin": "credentials",
    "email": "personal",
    "phone": "personal",
    "personal": "personal",
    "card": "payment",
    "payment": "payment",
    "url": "url",
}


class VaultError(Exception):
    """隐私库可预期错误（找不到引用、值缺失、库被锁等）。"""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = str(code or "VAULT_ERROR")
        self.message = str(message or code or "vault error")


def _now() -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S")


def detect_type_category(type_: str) -> str:
    t = _norm_type(type_)
    if t in TYPE_CATEGORY:
        return TYPE_CATEGORY[t]
    if "cookie" in t:
        return "cookies"
    if "pass" in t or "otp" in t:
        return "credentials"
    if "mail" in t or "phone" in t or "name" in t:
        return "personal"
    if "card" in t or "pay" in t:
        return "payment"
    if "url" in t:
        return "url"
    return "secrets"


def _norm_type(type_: str | None) -> str:
    t = _TYPE_RE.sub("_", str(type_ or DEFAULT_TYPE).strip().lower()).strip("_")
    if not t:
        t = DEFAULT_TYPE
    return t[:24]


def _sanitize_fmt(fmt: str | None) -> str:
    s = re.sub(r"[<>\s:]", "", str(fmt or "").strip())
    s = s.replace("h=", "h_") if s.startswith("h=") else s
    return (s or "***")[:64]


def default_format(type_: str, value: str, label: str = "") -> str:
    """按类型生成最小“正确格式头”；只保留类型/前缀，不暴露完整值。"""
    t = _norm_type(type_)
    v = str(value or "")
    if t in ("api_key", "key", "apikey"):
        for prefix in ("sk-proj-", "sk-ant-", "sk-", "ghp_", "gho_", "ghu_", "ghs_", "ghr_",
                       "github_pat_", "xoxb-", "xoxp-", "AKIA", "AIza"):
            if v.startswith(prefix):
                return _sanitize_fmt(prefix + "***")
        return "***"
    if t in ("token", "bearer", "secret"):
        if v.lower().startswith("bearer "):
            return "Bearer***"
        return "***"
    if t == "email":
        if "@" in v and not v.endswith("@"):
            return _sanitize_fmt("***@" + v.rsplit("@", 1)[1])
        return "***@***"
    if t == "cookie":
        return "***"
    if t == "password":
        return "***"
    if label:
        return _sanitize_fmt(str(label))
    return "***"


# ---------------- Windows DPAPI（stdlib ctypes，无第三方依赖） ----------------
def _dpapi(data: bytes, protect: bool = True) -> bytes | None:
    if os.name != "nt" or data is None:
        return None
    if data == b"":
        return b""
    try:
        import ctypes
        from ctypes import wintypes

        class DATA_BLOB(ctypes.Structure):
            _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]

        buf = ctypes.create_string_buffer(data, len(data))
        blob_in = DATA_BLOB(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char)))
        blob_out = DATA_BLOB()
        crypt32 = ctypes.windll.crypt32
        kernel32 = ctypes.windll.kernel32
        if protect:
            ok = crypt32.CryptProtectData(
                ctypes.byref(blob_in), "browserkit privacy vault", None, None, None,
                0x01, ctypes.byref(blob_out),  # CRYPTPROTECT_UI_FORBIDDEN
            )
        else:
            ok = crypt32.CryptUnprotectData(
                ctypes.byref(blob_in), None, None, None, None, 0x01, ctypes.byref(blob_out)
            )
        if not ok:
            return None
        try:
            return ctypes.string_at(blob_out.pbData, blob_out.cbData)
        finally:
            try:
                kernel32.LocalFree(blob_out.pbData)
            except Exception:
                _log_ignore(__name__, "line 167")
    except Exception:
        return None


def vault_path() -> Path:
    override = os.environ.get("BK_VAULT_PATH")
    return Path(override).expanduser() if override else (paths.DATA_DIR / "privacy_vault.json")


def _use_dpapi() -> bool:
    """Windows 默认 DPAPI；显式设置 BK_VAULT_PASSPHRASE 时改用跨平台口令加密（可跨系统迁移）。"""
    return os.name == "nt" and not vault_crypto.has_passphrase()


def _new_doc() -> dict:
    enc = "dpapi" if _use_dpapi() else vault_crypto.ENC
    return {
        "version": VAULT_VERSION,
        "salt": secrets.token_hex(16),
        "enc": enc,
        "payload": None,
        "entries": [],
    }


_CACHE: dict = {"key": None, "salt": None, "entries": {}, "locked": False, "enc": "none",
                "doc": {}, "lock_error": None, "lock_code": None}


def _cache_key(p: Path) -> tuple | None:
    try:
        st = p.stat()
        return (str(p), st.st_mtime_ns, st.st_size)
    except Exception:
        return None


def _read_doc() -> dict:
    p = vault_path()
    if not p.exists():
        return _new_doc()
    try:
        doc = json.loads(p.read_text(encoding="utf-8"))
    except Exception as e:  # noqa: BLE001
        raise VaultError("VAULT_CORRUPT", f"隐私库文件无法解析: {type(e).__name__}: {e}") from e
    if not isinstance(doc, dict):
        raise VaultError("VAULT_CORRUPT", "隐私库文件格式错误")
    if not doc.get("salt"):
        doc["salt"] = secrets.token_hex(16)
    doc.setdefault("version", VAULT_VERSION)
    doc.setdefault("entries", [])
    doc.setdefault("enc", "none")
    return doc


def _load() -> dict:
    """读取并缓存（按文件 mtime/size 失效）；返回 {salt, entries:{h:entry}, locked, enc, doc}。"""
    p = vault_path()
    key = _cache_key(p)
    if key is not None and _CACHE.get("key") == key:
        return _CACHE
    if key is None:
        doc = _new_doc()
        _CACHE.update({"key": None, "salt": doc["salt"], "entries": {}, "locked": False,
                       "enc": doc["enc"], "doc": doc, "lock_error": None, "lock_code": None})
        return _CACHE
    doc = _read_doc()
    entries: dict[str, dict] = {}
    for raw in doc.get("entries") or []:
        if not isinstance(raw, dict) or not raw.get("h"):
            continue
        e = {
            "h": str(raw["h"]),
            "type": _norm_type(raw.get("type")),
            "fmt": _sanitize_fmt(raw.get("fmt")),
            "label": str(raw.get("label") or "")[:120],
            "created_at": raw.get("created_at") or "",
            "updated_at": raw.get("updated_at") or "",
            "value": None,
        }
        if doc.get("enc") == "none":
            e["value"] = raw.get("value", "")
        entries[e["h"]] = e
    locked = False
    lock_error = None
    lock_code = None
    enc = str(doc.get("enc") or "none")
    if enc == "dpapi" and doc.get("payload"):
        try:
            raw_blob = base64.b64decode(doc["payload"])
            plain = _dpapi(raw_blob, protect=False)
            if plain is None:
                locked = True
                lock_error = "隐私库被 DPAPI 锁定，无法读取原值；请用创建它的 Windows 账户运行"
                lock_code = "VAULT_LOCKED"
            else:
                vals = json.loads(plain.decode("utf-8"))
                if isinstance(vals, dict):
                    for h, v in vals.items():
                        if h in entries:
                            entries[h]["value"] = v
        except Exception:
            locked = True
            lock_error = "隐私库载荷损坏或被锁定，无法读取原值"
            lock_code = "VAULT_LOCKED"
    elif enc == "dpapi" and entries:
        locked = True
        lock_error = "隐私库存有加密条目但缺少 payload；请用创建它的 Windows 账户运行"
        lock_code = "VAULT_LOCKED"
    elif enc == vault_crypto.ENC:
        try:
            if doc.get("payload"):
                plain = vault_crypto.decrypt_payload(doc)
                vals = json.loads(plain.decode("utf-8"))
                if isinstance(vals, dict):
                    for h, v in vals.items():
                        if h in entries:
                            entries[h]["value"] = v
            elif entries:
                locked = True
                lock_error = "隐私库已加密但缺少 payload"
                lock_code = "VAULT_LOCKED"
        except vault_crypto.VaultCryptoError as e:
            locked = True
            lock_error = e.message
            lock_code = e.code
        except Exception as e:  # noqa: BLE001
            locked = True
            lock_error = f"隐私库解密失败: {type(e).__name__}"
            lock_code = "VAULT_LOCKED"
    _CACHE.update({"key": key, "salt": doc["salt"], "entries": entries, "locked": locked,
                   "enc": enc, "doc": doc, "lock_error": lock_error, "lock_code": lock_code})
    return _CACHE


def _atomic_write(path: Path, doc: dict):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(doc, f, ensure_ascii=False, indent=2)
        try:
            os.chmod(tmp, 0o600)
        except Exception:
            _log_ignore(__name__, "line 312")
        os.replace(tmp, path)
    except Exception:
        try:
            os.unlink(tmp)
        except Exception:
            _log_ignore(__name__, "line 318")
        raise


def _save(salt: str, entries: dict[str, dict]) -> None:
    metas, values = [], {}
    for h in sorted(entries.keys()):
        e = entries[h]
        meta = {
            "h": e["h"], "type": e["type"], "fmt": e["fmt"],
            "label": e.get("label") or "",
            "created_at": e.get("created_at") or _now(),
            "updated_at": e.get("updated_at") or _now(),
        }
        metas.append(meta)
        values[e["h"]] = e.get("value", "")
    payload_text = json.dumps(values, ensure_ascii=False).encode("utf-8")
    doc = None
    if _use_dpapi():
        blob = _dpapi(payload_text, protect=True)
        if blob is not None:
            doc = {
                "version": VAULT_VERSION, "salt": salt, "enc": "dpapi", "key_source": "dpapi",
                "payload": base64.b64encode(blob).decode("ascii"), "entries": metas,
            }
    if doc is None:
        try:
            enc_fields = vault_crypto.encrypt_payload(payload_text)
        except vault_crypto.VaultCryptoError as e:
            raise VaultError(e.code, e.message) from e
        except Exception as e:  # noqa: BLE001
            raise VaultError("VAULT_ENCRYPT_FAILED", f"隐私库加密失败: {type(e).__name__}: {e}") from e
        doc = {"version": VAULT_VERSION, "salt": salt, **enc_fields, "entries": metas}
    p = vault_path()
    _atomic_write(p, doc)
    # 写入后同步内存缓存（否则 key 更新但 entries 仍是旧值）
    _CACHE.update({"key": _cache_key(p), "salt": salt, "entries": {k: dict(v) for k, v in entries.items()},
                   "locked": False, "enc": doc.get("enc", "none"), "doc": doc,
                   "lock_error": None, "lock_code": None})


def _ensure_loaded_for_write() -> tuple[str, dict[str, dict]]:
    p = vault_path()
    exists = p.exists()
    try:
        c = _load()
    except VaultError:
        if exists:
            raise
        c = _new_doc()
        _CACHE.update({"key": None, "salt": c["salt"], "entries": {}, "locked": False,
                       "enc": c["enc"], "doc": c, "lock_error": None, "lock_code": None})
    salt = c["salt"] or secrets.token_hex(16)
    entries = {}
    for h, e in (c.get("entries") or {}).items():
        ee = dict(e)
        if ee.get("value") is None and c.get("locked"):
            raise VaultError(c.get("lock_code") or "VAULT_LOCKED",
                             c.get("lock_error") or "隐私库已锁定，无法读取原值；请检查口令或密钥文件")
        entries[h] = ee
    return salt, entries


def _index(salt: str, type_: str, value: str) -> str:
    raw = bytes.fromhex(salt) + b"\0" + str(type_).encode("utf-8") + b"\0" + str(value).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()[:HASH_HEX]


def _token(entry: dict) -> str:
    return f"<bk:{entry['type']}:{entry['fmt']}:h={entry['h']}>"


def _view(entry: dict, include_value: bool = False) -> dict:
    out = {
        "type": entry["type"],
        "fmt": entry["fmt"],
        "h": entry["h"],
        "token": _token(entry),
        "category": detect_type_category(entry["type"]),
        "label": entry.get("label") or "",
        "created_at": entry.get("created_at") or "",
        "updated_at": entry.get("updated_at") or "",
    }
    if include_value:
        out["value"] = entry.get("value")
    return out


def _parse_ref(ref: str | None) -> tuple[str | None, str | None]:
    """把完整 token / h=xxx / 裸 hash 解析成 (h, type)。"""
    s = str(ref or "").strip()
    if not s:
        return None, None
    m = _TOKEN_PARTS_RE.match(s)
    if m:
        return m.group("h"), m.group("type")
    if s.startswith("h="):
        s = s[2:]
    if _HEX_RE.match(s.lower()):
        return s.lower(), None
    return None, None


def _lookup(h: str, type_: str | None = None) -> dict | None:
    c = _load()
    if c.get("locked"):
        raise VaultError(c.get("lock_code") or "VAULT_LOCKED",
                         c.get("lock_error") or "隐私库已锁定，无法读取原值；请检查口令或密钥文件")
    e = (c.get("entries") or {}).get(str(h))
    if not e:
        return None
    if type_ and e.get("type") != type_:
        return None
    return e


def antileak_snapshot() -> dict:
    """高级泄露防护占位符（v1.11 仅展示接口，不启用任何策略）。"""
    return {
        "enabled": False,
        "hooks": ["origin_binding", "ttl", "max_uses", "one_time", "session_key_rotation", "fpe_synthetic"],
        "note": "占位符：后续测试高级泄露防护时在这里接入；当前只做 LLM 不可见明文 + 运行时注入。",
    }


def _antileak_allow(entry: dict, context: dict | None = None) -> tuple[bool, str | None]:
    """v1.11 占位钩子：未来可在此实现 origin 白名单 / TTL / 次数 / 一次性 / 防提示注入。"""
    # TODO(v1.12+): if snapshot["enabled"]: check context["origin"] / entry["ttl_s"] / entry["max_uses"] ...
    return True, None


# ---------------- 公开操作 ----------------
def add(type_: str = DEFAULT_TYPE, value: str | None = None, fmt: str | None = None,
        label: str = "") -> dict:
    if value is None or str(value) == "":
        raise VaultError("MISSING_VALUE", "隐私库 add 需要非空 value（CLI 可用 --value-env / --value-file / --value-stdin）")
    t = _norm_type(type_)
    text = str(value)
    salt, entries = _ensure_loaded_for_write()
    h = _index(salt, t, text)
    now = _now()
    existing = entries.get(h)
    if existing is not None:
        if existing.get("value") != text:
            raise VaultError("HASH_COLLISION", f"哈希前缀冲突: {h}；请重试或换一个值")
        if fmt is not None:
            existing["fmt"] = _sanitize_fmt(fmt)
        if label:
            existing["label"] = str(label)[:120]
        existing["updated_at"] = now
        entry = existing
    else:
        entry = {
            "h": h, "type": t,
            "fmt": _sanitize_fmt(fmt) if fmt is not None else default_format(t, text, label),
            "label": str(label or "")[:120],
            "created_at": now, "updated_at": now, "value": text,
        }
        entries[h] = entry
    _save(salt, entries)
    out = {"ok": True, "added": True, "count": len(entries), "entry": _view(entry)}
    out["antileak"] = antileak_snapshot()
    return out


def list_entries(reveal: bool = False) -> dict:
    c = _load()
    entries = c.get("entries") or {}
    items = [_view(e, include_value=bool(reveal)) for e in sorted(entries.values(), key=lambda x: (x["type"], x["created_at"], x["h"]))]
    enc = str(c.get("enc") or "none")
    encrypted = enc in ("dpapi", vault_crypto.ENC)
    key_source = (c.get("doc") or {}).get("key_source")
    if not key_source:
        key_source = "dpapi" if enc == "dpapi" else ("passphrase" if vault_crypto.has_passphrase() else "keyfile")
    out = {
        "ok": True,
        "count": len(items),
        "vault_path": str(vault_path()),
        "encrypted": encrypted,
        "enc": enc,
        "key_source": key_source if encrypted else None,
        "locked": bool(c.get("locked")),
        "items": items,
        "antileak": antileak_snapshot(),
        "hint": "items[].token 即 LLM 可见引用（格式头+加盐哈希）；原值只在 fill/type/fetch/inject 运行时注入。",
    }
    if enc == "none":
        out["security_warning"] = "旧版明文隐私库：下次写入会自动迁移为加密格式（Windows DPAPI / 跨平台 scrypt-hmac）。"
    if c.get("locked"):
        out["lock_reason"] = c.get("lock_error")
    return out


def status() -> dict:
    c = _load()
    entries = c.get("entries") or {}
    by_type: dict[str, int] = {}
    for e in entries.values():
        by_type[e["type"]] = by_type.get(e["type"], 0) + 1
    enc = str(c.get("enc") or "none")
    encrypted = enc in ("dpapi", vault_crypto.ENC)
    key_source = (c.get("doc") or {}).get("key_source")
    if not key_source:
        key_source = "dpapi" if enc == "dpapi" else ("passphrase" if vault_crypto.has_passphrase() else "keyfile")
    out = {
        "ok": True,
        "count": len(entries),
        "by_type": by_type,
        "vault_path": str(vault_path()),
        "exists": vault_path().exists(),
        "encrypted": encrypted,
        "enc": enc,
        "key_source": key_source if encrypted else None,
        "locked": bool(c.get("locked")),
        "crypto": vault_crypto.backend_status(),
        "antileak": antileak_snapshot(),
    }
    if enc == "none":
        out["security_warning"] = "旧版明文隐私库：下次写入会自动迁移为加密格式（Windows DPAPI / 跨平台 scrypt-hmac）。"
    if c.get("locked"):
        out["lock_reason"] = c.get("lock_error")
    return out


def remove(ref: str) -> dict:
    h, type_ = _parse_ref(ref)
    if not h:
        raise VaultError("BAD_REF", "remove 需要完整 <bk:...> 引用或 12 位 hash")
    salt, entries = _ensure_loaded_for_write()
    e = entries.get(h)
    if e is None:
        return {"ok": False, "code": "UNKNOWN_REF", "error": f"隐私库中没有引用: {ref}"}
    if type_ and e.get("type") != type_:
        return {"ok": False, "code": "TYPE_MISMATCH", "error": f"引用类型不匹配: {ref}"}
    entries.pop(h, None)
    _save(salt, entries)
    return {"ok": True, "removed": _view(e), "count": len(entries)}


def clear() -> dict:
    salt, entries = _ensure_loaded_for_write()
    n = len(entries)
    _save(salt, {})
    return {"ok": True, "cleared": n, "count": 0}


def token_for_ref(ref: str) -> str:
    """把完整 token / h 规范化为 token；找不到抛 UNKNOWN_REF。"""
    h, type_ = _parse_ref(ref)
    if not h:
        raise VaultError("BAD_REF", f"无法解析隐私引用: {ref}")
    e = _lookup(h, type_)
    if not e:
        raise VaultError("UNKNOWN_REF", f"隐私库中没有引用: {ref}")
    return _token(e)


def token_for_value(value: str, hide=None) -> str | None:
    """如果 value 精确匹配某个隐私库项（且类别在 hide 中），返回 token。"""
    if not isinstance(value, str) or not value:
        return None
    c = _load()
    if c.get("locked"):
        return None
    hides = set(hide) if hide is not None else None
    for e in (c.get("entries") or {}).values():
        if e.get("value") is None:
            continue
        if hides is not None and detect_type_category(e["type"]) not in hides:
            continue
        if e["value"] == value:
            return _token(e)
    return None


def tokenize_text(text: str, hide=None) -> str:
    """把文本里出现的已入库原值替换成 token（按值长度降序，避免短值抢先）。"""
    if not isinstance(text, str) or not text:
        return text
    c = _load()
    if c.get("locked"):
        return text
    entries = list((c.get("entries") or {}).values())
    hides = set(hide) if hide is not None else None
    use = []
    for e in entries:
        v = e.get("value")
        if not isinstance(v, str) or len(v) < 3:
            continue
        if hides is not None and detect_type_category(e["type"]) not in hides:
            continue
        use.append((v, _token(e)))
    if not use:
        return text
    for v, tok in sorted(use, key=lambda x: len(x[0]), reverse=True):
        if v and v in text:
            text = text.replace(v, tok)
    return text


def map_outside_tokens(text: str, fn) -> str:
    """只对 token 之外的文本段执行 fn，避免脱敏正则把 <bk:...> 引用破坏掉。"""
    if not isinstance(text, str) or not text:
        return text
    out, pos = [], 0
    for m in TOKEN_RE.finditer(text):
        if m.start() > pos:
            out.append(fn(text[pos:m.start()]))
        out.append(m.group(0))
        pos = m.end()
    if pos < len(text):
        out.append(fn(text[pos:]))
    return "".join(out) if out else text


def expand(text: str, strict: bool = True, context: dict | None = None) -> str:
    """运行时把文本里的 <bk:...> 换回真值；只在注入边界调用，结果不要回给 LLM。"""
    if not isinstance(text, str) or "<bk:" not in text:
        return text

    def repl(m):
        p = _TOKEN_PARTS_RE.match(m.group(0))
        if not p:
            return m.group(0)
        e = _lookup(p.group("h"), p.group("type"))
        if not e or e.get("value") is None:
            if strict:
                raise VaultError("UNKNOWN_REF", f"隐私库中没有引用: {m.group(0)}")
            return m.group(0)
        ok, code = _antileak_allow(e, context)
        if not ok:
            raise VaultError(code or "ANTILEAK_DENIED", f"高级泄露防护占位钩子拒绝了引用: {m.group(0)}")
        return str(e["value"])

    return TOKEN_RE.sub(repl, text)


def expand_deep(obj, strict: bool = True, context: dict | None = None):
    """递归展开 dict/list 里的 token（用于 fetch headers/params/json_body）。"""
    if isinstance(obj, str):
        return expand(obj, strict=strict, context=context)
    if isinstance(obj, list):
        return [expand_deep(x, strict=strict, context=context) for x in obj]
    if isinstance(obj, dict):
        return {k: expand_deep(v, strict=strict, context=context) for k, v in obj.items()}
    return obj


def has_token(text) -> bool:
    return isinstance(text, str) and bool(TOKEN_RE.search(text))


def is_token(text) -> bool:
    return isinstance(text, str) and bool(_TOKEN_PARTS_RE.match(text.strip()))
