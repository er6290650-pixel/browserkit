"""browserkit 插件生态与本地优先插件市场（Plugin Ecosystem & Local-first Marketplace）。

设计原则：
- 本地优先：插件安装在本机 data/plugins/，注册表/市场索引只读 JSON，不会自动下载或执行任何代码。
- 优先适配已有生态：自动发现 agent gjb registry.json 里的 tools（tbx 下载引擎、cat-catch、trafilatura、
  chaojiying/yescaptcha 等），直接包装为 adapter 插件；无需复制代码。
- 显式授权：install 的远程 zip / 社区注册表条目必须加 --yes；安装后默认禁用，enable 后才可 run；
  hooks 默认全局关闭（config/plugins.json hooks_auto=false），显式 `bk plugin hooks on` 才随动作触发。
- 可审计：plugin run / hook 结果写 data/plugins/runs.jsonl 与 hooks.jsonl（不落参数明文）。

实现已按职责拆分为私有子模块（_base/_install/_registry/_extensions/_userscripts/_overview），
本文件仅做公共 API 的统一重导出，保持 `browserkit.plugins.<name>` 旧用法兼容。
"""
from __future__ import annotations

from . import _base, _extensions, _install, _overview, _registry, _userscripts

# 统一重导出：包含单下划线共享助手与缓存对象（外部代码/测试仍可按旧模块路径访问）
for _mod in (_base, _install, _registry, _extensions, _userscripts, _overview):
    for _k, _v in vars(_mod).items():
        if not _k.startswith("__"):
            globals()[_k] = _v


# 兼容测试/调用方对 plugins.<name> 的 monkeypatch：写回所有持有该名字的子模块，
# 保证模块内部调用（绑定在子模块全局命名空间）也能看到被替换的实现。
import sys as _sys
import types as _types


class _PluginsModule(_types.ModuleType):
    def __setattr__(self, name, value):
        super().__setattr__(name, value)
        for _m in (_base, _install, _registry, _extensions, _userscripts, _overview):
            if name in vars(_m):
                setattr(_m, name, value)


_sys.modules[__name__].__class__ = _PluginsModule
