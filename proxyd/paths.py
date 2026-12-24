"""proxyd 路径与端口。"""
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CONFIG_DIR = ROOT / "config"
DATA_DIR = ROOT / "data"
LOGS_DIR = DATA_DIR / "logs"
PROXY_FILE = CONFIG_DIR / "proxies.json"
RUNTIME_FILE = DATA_DIR / "runtime.json"
PID_FILE = DATA_DIR / "proxyd.pid"
SERVER_LOG = LOGS_DIR / "server.log"
PORT = int(os.environ.get("PROXYD_PORT", "8766"))

# 首次启动时从旧位置迁移（之后只认 proxyd 自己的文件）
BROWSERKIT_ROOT = ROOT.parent / "browserkit"
LEGACY_PROXY_FILE = BROWSERKIT_ROOT / "config" / "proxies.json"
LEGACY_RUNTIME_FILE = BROWSERKIT_ROOT / "data" / "runtime.json"
DALLAS_DOC = ROOT.parent.parent / "docs" / "2026-12-21-达拉斯中转代理.md"


def ensure_dirs():
    for d in (CONFIG_DIR, DATA_DIR, LOGS_DIR):
        d.mkdir(parents=True, exist_ok=True)