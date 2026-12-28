"""v1.24 跨平台隐私库载荷加密（纯标准库）。

后端选择（由 privacy_vault 调用）：
- Windows 默认继续使用 DPAPI（系统账户绑定，无需口令）。
- 其它平台 / 设置 `BK_VAULT_PASSPHRASE` 时使用 `scrypt-hmac`：
  * 密钥来源 1：`BK_VAULT_PASSPHRASE` 口令（不落盘）；
  * 密钥来源 2：本机密钥文件 `BK_VAULT_KEY_FILE` 或 `data/privacy_vault.key`（0600，首次写入自动生成）。
  * KDF：scrypt(n=2^14, r=8, p=1)（不可用时回退 PBKDF2-HMAC-SHA256 200k）。
  * 加密：HMAC-SHA256 计数器密钥流派 XOR；认证：Encrypt-then-MAC（HMAC-SHA256）+ 常量时间比较。

边界：这是本地静态数据保护，不是硬件密钥库/HSM；密钥文件模式能防止隐私库 JSON 被直接读取，
但能同时读取密钥文件的同机攻击者仍可解密，生产环境优先使用 `BK_VAULT_PASSPHRASE` 或系统密钥库托管。
"""
from __future__ import annotations
from .log_utils import ignore as _log_ignore

import base64
import hashlib
import hmac
import os
import secrets
from pathlib import Path

from . import paths

ENC = "scrypt-hmac"
ENV_PASSPHRASE = "BK_VAULT_PASSPHRASE"
ENV_KEY_FILE = "BK_VAULT_KEY_FILE"
KEY_BYTES = 32
NONCE_BYTES = 16
KDF_SALT_BYTES = 16


class VaultCryptoError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = str(code or "VAULT_CRYPTO_ERROR")
        self.message = str(message or code)


def key_file_path() -> Path:
    override = os.environ.get(ENV_KEY_FILE)
    return Path(override).expanduser() if override else (paths.DATA_DIR / "privacy_vault.key")


def has_passphrase() -> bool:
    return bool(str(os.environ.get(ENV_PASSPHRASE) or ""))


def _chmod_private(p: Path):
    try:
        os.chmod(p, 0o600)
    except Exception:
        _log_ignore(__name__, "line 53")


def _read_key_file(p: Path) -> bytes:
    try:
        text = p.read_text(encoding="utf-8").strip()
    except Exception as e:  # noqa: BLE001
        raise VaultCryptoError("VAULT_LOCKED", f"无法读取隐私库密钥文件: {p} ({type(e).__name__})") from e
    try:
        raw = bytes.fromhex(text)
    except ValueError:
        try:
            raw = base64.b64decode(text, validate=True)
        except Exception as e:  # noqa: BLE001
            raise VaultCryptoError("VAULT_CORRUPT", f"隐私库密钥文件格式错误: {p}") from e
    if len(raw) < KEY_BYTES:
        raise VaultCryptoError("VAULT_CORRUPT", f"隐私库密钥长度不足: {p}")
    return raw[:KEY_BYTES]


def load_or_create_key_file(create: bool = True) -> bytes:
    p = key_file_path()
    if p.exists():
        return _read_key_file(p)
    if not create:
        raise VaultCryptoError(
            "VAULT_LOCKED",
            f"缺少隐私库密钥文件 {p}；请恢复该文件，或设置 {ENV_PASSPHRASE} 使用口令模式",
        )
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        raw = secrets.token_bytes(KEY_BYTES)
        fd = os.open(str(p), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            os.write(fd, (raw.hex() + "\n").encode("ascii"))
        finally:
            os.close(fd)
        _chmod_private(p)
        return raw
    except FileExistsError:
        return _read_key_file(p)
    except VaultCryptoError:
        raise
    except Exception as e:  # noqa: BLE001
        raise VaultCryptoError("VAULT_KEY_FAILED", f"创建隐私库密钥文件失败: {type(e).__name__}: {e}") from e


def _derive_master(material: bytes, salt: bytes, source: str, kdf: str) -> bytes:
    if source == "keyfile":
        if len(material) < KEY_BYTES:
            raise VaultCryptoError("VAULT_CORRUPT", "隐私库密钥长度不足")
        return material[:KEY_BYTES]
    if kdf == "pbkdf2-sha256":
        return hashlib.pbkdf2_hmac("sha256", material, salt, 200_000, dklen=KEY_BYTES)
    try:
        return hashlib.scrypt(material, salt=salt, n=16384, r=8, p=1, dklen=KEY_BYTES)
    except (AttributeError, ValueError):
        return hashlib.pbkdf2_hmac("sha256", material, salt, 200_000, dklen=KEY_BYTES)


def _subkeys(master: bytes) -> tuple[bytes, bytes]:
    enc_key = hmac.new(master, b"bk-vault-v1/enc", hashlib.sha256).digest()
    mac_key = hmac.new(master, b"bk-vault-v1/mac", hashlib.sha256).digest()
    return enc_key, mac_key


def _keystream(enc_key: bytes, nonce: bytes, length: int) -> bytes:
    out = bytearray()
    counter = 0
    while len(out) < length:
        out.extend(hmac.new(enc_key, nonce + counter.to_bytes(8, "big"), hashlib.sha256).digest())
        counter += 1
    return bytes(out[:length])


def _tag(mac_key: bytes, kdf_salt: bytes, nonce: bytes, ciphertext: bytes) -> bytes:
    return hmac.new(mac_key, b"bk-vault-v1\0" + kdf_salt + nonce + ciphertext, hashlib.sha256).digest()


def encrypt_payload(plain: bytes, source: str | None = None) -> dict:
    """加密载荷并返回可直接合并进 vault JSON 的字段。source: passphrase | keyfile。"""
    src = source or ("passphrase" if has_passphrase() else "keyfile")
    if src == "passphrase":
        passphrase = str(os.environ.get(ENV_PASSPHRASE) or "")
        if not passphrase:
            raise VaultCryptoError("VAULT_LOCKED", f"需要设置 {ENV_PASSPHRASE} 才能使用口令加密")
        material = passphrase.encode("utf-8")
    elif src == "keyfile":
        material = load_or_create_key_file(create=True)
    else:
        raise VaultCryptoError("VAULT_BAD_KEY_SOURCE", f"不支持的隐私库密钥来源: {src}")
    kdf_salt = secrets.token_bytes(KDF_SALT_BYTES)
    nonce = secrets.token_bytes(NONCE_BYTES)
    kdf = "keyfile" if src == "keyfile" else "scrypt"
    master = _derive_master(material, kdf_salt, src, kdf)
    enc_key, mac_key = _subkeys(master)
    stream = _keystream(enc_key, nonce, len(plain))
    ciphertext = bytes(a ^ b for a, b in zip(plain, stream))
    tag = _tag(mac_key, kdf_salt, nonce, ciphertext)
    return {
        "enc": ENC,
        "key_source": src,
        "kdf": kdf,
        "kdf_salt": kdf_salt.hex(),
        "nonce": nonce.hex(),
        "payload": base64.b64encode(ciphertext).decode("ascii"),
        "mac": tag.hex(),
    }


def decrypt_payload(doc: dict) -> bytes:
    """按文档字段解密；失败抛出 VaultCryptoError（VAULT_LOCKED / VAULT_CORRUPT）。"""
    enc = str(doc.get("enc") or "")
    if enc != ENC:
        raise VaultCryptoError("VAULT_CORRUPT", f"不支持的隐私库加密格式: {enc or 'none'}")
    src = str(doc.get("key_source") or "keyfile")
    kdf = str(doc.get("kdf") or ("keyfile" if src == "keyfile" else "scrypt"))
    try:
        kdf_salt = bytes.fromhex(str(doc.get("kdf_salt") or ""))
        nonce = bytes.fromhex(str(doc.get("nonce") or ""))
        ciphertext = base64.b64decode(str(doc.get("payload") or ""), validate=True)
        tag = bytes.fromhex(str(doc.get("mac") or ""))
    except Exception as e:  # noqa: BLE001
        raise VaultCryptoError("VAULT_CORRUPT", f"隐私库密文字段损坏: {type(e).__name__}") from e
    if len(nonce) != NONCE_BYTES or len(tag) != 32:
        raise VaultCryptoError("VAULT_CORRUPT", "隐私库密文字段长度错误")
    if src == "passphrase":
        passphrase = str(os.environ.get(ENV_PASSPHRASE) or "")
        if not passphrase:
            raise VaultCryptoError("VAULT_LOCKED", f"隐私库已用口令加密；请先设置 {ENV_PASSPHRASE}")
        material = passphrase.encode("utf-8")
    elif src == "keyfile":
        material = load_or_create_key_file(create=False)
    else:
        raise VaultCryptoError("VAULT_CORRUPT", f"不支持的隐私库密钥来源: {src}")
    master = _derive_master(material, kdf_salt, src, kdf)
    enc_key, mac_key = _subkeys(master)
    expected = _tag(mac_key, kdf_salt, nonce, ciphertext)
    if not hmac.compare_digest(tag, expected):
        raise VaultCryptoError("VAULT_LOCKED", "隐私库解密失败：口令/密钥不匹配，或文件被篡改")
    stream = _keystream(enc_key, nonce, len(ciphertext))
    return bytes(a ^ b for a, b in zip(ciphertext, stream))


def backend_status() -> dict:
    """只读状态：说明当前会优先使用哪种后端与密钥来源（不创建密钥文件、不读取明文）。"""
    p = key_file_path()
    return {
        "backend": "passphrase" if has_passphrase() else ("dpapi" if os.name == "nt" else "keyfile"),
        "passphrase_env": ENV_PASSPHRASE,
        "passphrase_set": has_passphrase(),
        "key_file": str(p),
        "key_file_exists": p.exists(),
    }
