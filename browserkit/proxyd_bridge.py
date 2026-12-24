"""browserkit 到 proxyd 的唯一桥接：注入路径并暴露共享客户端/纯函数。"""
import sys

from . import paths

PROXYD_ROOT = paths.ROOT.parent / "proxyd"
if PROXYD_ROOT.exists() and str(PROXYD_ROOT) not in sys.path:
    sys.path.insert(0, str(PROXYD_ROOT))

from proxyd import client as pd_client  # noqa: E402
from proxyd import pool as pd_pool  # noqa: E402
from proxyd.sources import SOURCES  # noqa: E402

__all__ = ["pd_client", "pd_pool", "SOURCES"]