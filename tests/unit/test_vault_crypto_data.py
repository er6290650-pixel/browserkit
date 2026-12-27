"""v1.24 跨平台隐私库加密与本地数据清理单测（纯离线）。"""
import json
import os
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from browserkit import data_clean, paths, privacy_vault as pv, vault_crypto  # noqa: E402


@pytest.fixture
def isolated_vault(monkeypatch, tmp_path):
    vp = tmp_path / "privacy_vault.json"
    kp = tmp_path / "privacy_vault.key"
    monkeypatch.setattr(pv, "vault_path", lambda: vp)
    monkeypatch.setattr(vault_crypto, "key_file_path", lambda: kp)
    monkeypatch.setattr(pv, "_use_dpapi", lambda: False)
    monkeypatch.delenv(vault_crypto.ENV_PASSPHRASE, raising=False)
    monkeypatch.delenv(vault_crypto.ENV_KEY_FILE, raising=False)
    pv._CACHE.update({"key": None, "salt": None, "entries": {}, "locked": False, "enc": "none",
                      "doc": {}, "lock_error": None, "lock_code": None})
    yield vp, kp
    pv._CACHE.update({"key": None, "salt": None, "entries": {}, "locked": False, "enc": "none",
                      "doc": {}, "lock_error": None, "lock_code": None})


def test_vault_crypto_roundtrip_tamper_and_wrong_key(monkeypatch):
    monkeypatch.setenv(vault_crypto.ENV_PASSPHRASE, "correct horse battery staple")
    fields = vault_crypto.encrypt_payload(b"secret payload \xe4\xb8\xad")
    assert fields["enc"] == vault_crypto.ENC and fields["key_source"] == "passphrase"
    assert b"secret payload" not in __import__("base64").b64decode(fields["payload"])
    assert vault_crypto.decrypt_payload(fields) == b"secret payload \xe4\xb8\xad"
    # 篡改密文触发 MAC 校验失败
    bad = dict(fields)
    raw = bytearray(__import__("base64").b64decode(bad["payload"]))
    raw[0] ^= 0x01
    bad["payload"] = __import__("base64").b64encode(bytes(raw)).decode("ascii")
    with pytest.raises(vault_crypto.VaultCryptoError) as ei:
        vault_crypto.decrypt_payload(bad)
    assert ei.value.code == "VAULT_LOCKED"
    # 错误口令
    monkeypatch.setenv(vault_crypto.ENV_PASSPHRASE, "wrong passphrase")
    with pytest.raises(vault_crypto.VaultCryptoError) as ei:
        vault_crypto.decrypt_payload(fields)
    assert ei.value.code == "VAULT_LOCKED"


def test_vault_passphrase_mode_hides_plaintext_and_locks_without_env(isolated_vault, monkeypatch):
    vp, _ = isolated_vault
    monkeypatch.setenv(vault_crypto.ENV_PASSPHRASE, "unit-test-passphrase")
    raw = "sk-" + "test-vault-secret-123456"
    r = pv.add("api_key", raw, label="unit")
    assert r["ok"] and r["entry"]["token"].startswith("<bk:api_key:")
    disk = json.loads(vp.read_text(encoding="utf-8"))
    assert disk["enc"] == vault_crypto.ENC and disk["key_source"] == "passphrase"
    assert raw not in vp.read_text(encoding="utf-8")
    assert pv.status()["encrypted"] is True and pv.status()["enc"] == vault_crypto.ENC
    # 同进程缓存失效后，无口令应进入 locked，而不是明文回退
    pv._CACHE.update({"key": None, "salt": None, "entries": {}, "locked": False, "enc": "none",
                      "doc": {}, "lock_error": None, "lock_code": None})
    monkeypatch.delenv(vault_crypto.ENV_PASSPHRASE, raising=False)
    st = pv.status()
    assert st["locked"] is True and "BK_VAULT_PASSPHRASE" in (st.get("lock_reason") or "")
    with pytest.raises(pv.VaultError) as ei:
        pv.expand(r["entry"]["token"])
    assert ei.value.code == "VAULT_LOCKED"
    # 恢复口令后仍可解开
    monkeypatch.setenv(vault_crypto.ENV_PASSPHRASE, "unit-test-passphrase")
    pv._CACHE.update({"key": None, "salt": None, "entries": {}, "locked": False, "enc": "none",
                      "doc": {}, "lock_error": None, "lock_code": None})
    assert pv.expand(r["entry"]["token"]) == raw


def test_vault_keyfile_fallback_on_non_windows(isolated_vault):
    vp, kp = isolated_vault
    raw = "sk-" + "test-keyfile-secret-abcdef"
    r = pv.add("api_key", raw)
    assert r["ok"]
    assert kp.exists() and len(kp.read_text(encoding="utf-8").strip()) >= 64
    disk = json.loads(vp.read_text(encoding="utf-8"))
    assert disk["enc"] == vault_crypto.ENC and disk["key_source"] == "keyfile"
    assert raw not in vp.read_text(encoding="utf-8")
    assert pv.expand(r["entry"]["token"]) == raw
    # 切回新进程缓存也能用密钥文件解密
    pv._CACHE.update({"key": None, "salt": None, "entries": {}, "locked": False, "enc": "none",
                      "doc": {}, "lock_error": None, "lock_code": None})
    assert pv.expand(r["entry"]["token"]) == raw
    # 密钥文件丢失时锁定，不返回明文
    kp.unlink()
    pv._CACHE.update({"key": None, "salt": None, "entries": {}, "locked": False, "enc": "none",
                      "doc": {}, "lock_error": None, "lock_code": None})
    st = pv.status()
    assert st["locked"] is True
    with pytest.raises(pv.VaultError):
        pv.expand(r["entry"]["token"])


def test_vault_migrates_legacy_plaintext_on_next_write(isolated_vault):
    vp, _ = isolated_vault
    legacy = {
        "version": 1, "salt": "00" * 16, "enc": "none", "payload": None,
        "entries": [{"h": "abcdef123456", "type": "api_key", "fmt": "sk-***", "label": "",
                     "created_at": "2026-01-01 00:00:00", "updated_at": "2026-01-01 00:00:00",
                     "value": "legacy-secret-value"}],
    }
    vp.write_text(json.dumps(legacy), encoding="utf-8")
    ls = pv.list_entries()
    assert ls["count"] == 1 and ls["encrypted"] is False and "security_warning" in ls
    assert pv.expand("<bk:api_key:sk-***:h=abcdef123456>") == "legacy-secret-value"
    pv.add("email", "a@example.com")
    disk = json.loads(vp.read_text(encoding="utf-8"))
    text = vp.read_text(encoding="utf-8")
    assert disk["enc"] == vault_crypto.ENC
    assert "legacy-secret-value" not in text and "a@example.com" not in text
    assert pv.list_entries()["encrypted"] is True


def _touch(p: Path, old_days: float, body: bytes = b"x" * 10):
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(body)
    t = time.time() - old_days * 86400
    os.utime(p, (t, t))


def test_data_clean_status_dry_run_and_confirmed_delete(monkeypatch, tmp_path):
    data = tmp_path / "data"
    logs = data / "logs"
    monkeypatch.setattr(paths, "DATA_DIR", data)
    monkeypatch.setattr(paths, "RESULTS_DIR", data / "results")
    monkeypatch.setattr(paths, "LOGS_DIR", logs)
    monkeypatch.setattr(paths, "SHOTS_DIR", data / "screenshots")
    monkeypatch.setattr(paths, "DOWNLOADS_DIR", data / "downloads")
    monkeypatch.setattr(paths, "EXPORTS_DIR", data / "exports")
    old_result = data / "results" / "res-old.json"
    new_result = data / "results" / "res-new.json"
    old_journal = logs / "journal" / "2020-01-01.jsonl"
    old_shot = data / "screenshots" / "old.png"
    old_dl = data / "downloads" / "p" / "old.bin"
    protected_vault = data / "privacy_vault.json"
    protected_profile = data / "profiles" / "p" / "Cookies"
    for p, days in ((old_result, 30), (old_journal, 30), (old_shot, 30), (old_dl, 30), (protected_vault, 30), (protected_profile, 30)):
        _touch(p, days)
    _touch(new_result, 0)

    st = data_clean.status()
    assert st["ok"] is True and st["total_files"] >= 5
    names = {c["name"]: c for c in st["categories"]}
    assert names["results"]["files"] == 2 and names["results"]["bytes"] >= 20
    assert "never_touch" in st["policies"]

    dry = data_clean.clean(what="results,journal,screenshots,downloads", older_than_days=14, dry_run=True, yes=False)
    assert dry["ok"] and dry["dry_run"] is True
    assert dry["matched_files"] == 4 and dry["deleted_files"] == 0
    assert old_result.exists() and old_journal.exists() and old_shot.exists() and old_dl.exists()

    refused = data_clean.clean(what="results", older_than_days=14, dry_run=False, yes=False)
    assert refused["ok"] is False and refused["code"] == "CONFIRM_REQUIRED"
    assert old_result.exists()

    done = data_clean.clean(what="results,journal,screenshots,downloads", older_than_days=14, dry_run=False, yes=True)
    assert done["ok"] and done["dry_run"] is False and done["deleted_files"] == 4
    assert not old_result.exists() and not old_journal.exists() and not old_shot.exists() and not old_dl.exists()
    assert new_result.exists()
    assert protected_vault.exists() and protected_profile.exists()

    bad = data_clean.clean(what="vault,profiles", older_than_days=0, dry_run=True)
    assert bad["ok"] is False and bad["code"] == "BAD_CATEGORY"
    assert protected_vault.exists() and protected_profile.exists()