from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.parse
import urllib.request
import zipfile
from datetime import datetime
from pathlib import Path

from .. import __version__, paths

from ._base import ecosystem_plugins
from ._extensions import _ecosystem_extension_candidates
from ._userscripts import discover_ecosystem_userscripts


def ecosystem_overview():
    """外部生态适配矩阵（给 Agent/用户快速判断能接什么、怎么接）。"""
    eco = ecosystem_plugins()
    ext = _ecosystem_extension_candidates()
    usf = discover_ecosystem_userscripts(limit=20)
    return {
        "ok": True, "version": __version__,
        "bridges": {
            "chromium_extensions": {
                "supported": True, "engine": "chromium", "ecosystem": "Chrome Web Store / Edge Add-ons (Manifest V2 & V3)",
                "how": "bk plugin extension install <unpacked|zip|crx|ecosystem-id|chrome:extid> → enable → attach -p <profile> → open",
                "runtime": "Chromium --load-extension/--disable-extensions-except（仅会话内加载，不写入系统 Chrome）",
                "ecosystem_candidates": len(ext),
            },
            "userscripts": {
                "supported": True, "engine": "any", "ecosystem": "Tampermonkey / Greasemonkey / Violentmonkey (.user.js)",
                "how": "bk plugin userscript install <script.user.js> → enable → attach -p <profile> → open",
                "runtime": "context.add_init_script + @match/@include/@exclude/@run-at 守卫；最小 GM_addStyle/GM_log/GM_info/unsafeWindow 兼容层",
                "ecosystem_candidates": len(usf),
            },
            "agent_gjb_cli_tools": {
                "supported": True, "count": len(eco),
                "how": "bk plugin search / bk plugin install <tool-id> / bk plugin run <tool-id> -- ...",
            },
            "playwright_patchright_native": {
                "supported": True, "how": "browserkit 自身运行在 Patchright(Chromium) / Camoufox(Firefox) 上；外部 Playwright 脚本可用 type=script 插件包装",
            },
            "mcp": {
                "supported": True, "how": "browserkit 提供 MCP stdio server (`bk mcp`)，含 browser_plugin 工具；外部 MCP server 可在 Agent 侧并行接入",
            },
            "marketplace_registry": {
                "supported": True, "how": "本地 marketplace/index.json + 远程 registry JSON（只读元数据）；zip 安装需 --yes",
            },
        },
        "known_limits": [
            "Camoufox(Firefox) 不加载 Chromium 扩展；扩展仅 chromium profile 生效（Firefox .xpi 暂无适配）",
            "不绕过 Chrome Web Store 的在线安装/账号同步；需要本地解包目录、.zip/.crx 或本机已安装扩展",
            ".crx 解包不校验发布者签名（仅安装来源可信时使用）",
            "用户脚本不自动联网加载 @require/@resource，也不实现全部 GM_* API",
        ],
        "hint": "bk plugin extension discover / userscript discover 查看本机可适配来源；bk plugin ecosystem 查看本矩阵。",
    }
