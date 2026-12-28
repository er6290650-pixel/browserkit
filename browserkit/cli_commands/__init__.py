"""CLI 子命令参数注册模块。

每个模块只负责把一个命令域的参数挂到主 subparsers 上；命令执行与输出仍在 cli.py / 各业务模块。
"""

from . import core, plugins, settings, tools


def register_all(sub):
    core.register(sub)
    settings.register(sub)
    plugins.register(sub)
    tools.register(sub)
