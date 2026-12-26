"""统一路径定义。ROOT 即 browserkit 目录。"""
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CONFIG_DIR = ROOT / "config"
DATA_DIR = ROOT / "data"
PROFILES_DIR = DATA_DIR / "profiles"
EXPORTS_DIR = DATA_DIR / "exports"
SHOTS_DIR = DATA_DIR / "screenshots"
DOWNLOADS_DIR = DATA_DIR / "downloads"
RESULTS_DIR = DATA_DIR / "results"   # v1.23 上下文结果句柄（本机落盘，供分页/压缩后恢复）
LOGS_DIR = DATA_DIR / "logs"

CONFIG_FILE = CONFIG_DIR / "profiles.json"
RUNTIME_FILE = CONFIG_DIR / "runtime.json"   # 全局运行设置（当前运行模式 eco/lite/heavy 等）
PID_FILE = DATA_DIR / "daemon.pid"
DAEMON_LOG = LOGS_DIR / "daemon.log"


def ensure_dirs():
    for d in (CONFIG_DIR, DATA_DIR, PROFILES_DIR, EXPORTS_DIR, SHOTS_DIR, DOWNLOADS_DIR, RESULTS_DIR, LOGS_DIR):
        d.mkdir(parents=True, exist_ok=True)