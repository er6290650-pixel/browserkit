"""Offline unit tests: no browser, no network, no third-party engine import.

Run: pytest -q tests/unit
"""
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import browserkit
from browserkit import captcha, config, paths


def test_version_semver():
    parts = browserkit.__version__.split(".")
    assert len(parts) >= 2 and all(p.isdigit() for p in parts[:2])


def test_paths_live_under_root():
    assert paths.ROOT == ROOT
    assert paths.CONFIG_FILE == ROOT / "config" / "profiles.json"
    assert paths.DATA_DIR == ROOT / "data"


def test_fallback_is_forced_off():
    assert config.normalize_fallback("dallas") == "off"
    assert config.normalize_fallback(None) == "off"


def test_captcha_image_regex_covers_php_and_common_exts():
    js = captcha.DETECT_JS
    for ext in ("jpg", "jpeg", "png", "gif", "bmp", "webp", "php", "asp", "aspx", "jsp", "do"):
        assert ext in js, ext


def test_captcha_provider_paths_are_env_overridable():
    # providers are optional plugins; paths come from env or sibling dirs
    assert "BK_YESCAPTCHA_PY" in Path(captcha.__file__).read_text(encoding="utf-8")
    assert "BK_CHAOJIYING_PY" in Path(captcha.__file__).read_text(encoding="utf-8")


def test_default_profile_document_shape():
    doc = config._default_profiles_doc()
    assert doc["default_profile"] in doc["profiles"]
    for prof in doc["profiles"].values():
        assert prof["engine"] in ("camoufox", "chromium")