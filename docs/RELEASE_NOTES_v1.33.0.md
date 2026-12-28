# v1.33.0 Release Notes / 发行说明

> 主题：技术债清理、静态缺陷修复与质量门禁补齐。源码版本号 `1.33.0`；此前实验性能力保持标注与兼容。

## 变更 / Changes

1. **超长调度函数拆分**
   - `browserkit/mcp_server.py:call_tool` → `browserkit/mcp_handlers.py` 分组处理器 + 工具名映射；
   - `browserkit/cli_commands/dispatch.py:dispatch_command` → `browserkit/cli_commands/dispatch_cmds.py` 分组处理器链；
   - `browserkit/cli_commands/route.py:_cmd_route` → `browserkit/cli_commands/route_cmds.py` 小函数；
   - `browserkit/cli_commands/tools.py:register` 按 dataset/humanity、textml、workflows、route 能力域拆分；
   - `fingerprint.analyze` 拆至 `browserkit/fingerprint_analysis.py`（保留 `fingerprint` 公共导出）；
   - `pipeline.py` 路线/流水线校验器抽共享 helper 并去重；
   - `cli_commands/core.py:register` 按命令域拆分；`cli_commands/workflows.py:_cmd_crawl` 拆为 URL 解析、pipeline/batch 执行与汇总 helper；
   - 新增 `F401` 未使用导入门禁，清理过程中保留兼容 re-export（`daemon` / `mcp_server` / `route` / `humanity`）。
2. **静默吞错清理**
   - 新增 `browserkit/log_utils.py`（`ignore` 调试日志），将 `pass`/`continue` 型静默吞错改为可控 DEBUG 日志，保留 best-effort 行为与异常边界；
   - 维护性基线指标 `swallowed_except`：`290 → 0`。
3. **静态检查发现并修复的真实缺陷**
   - `agent/act_verify._evaluate_outcome` 调用 `_expect_ok` 未导入（`expect` 非空时会 `NameError`）：将 `_expect_ok` 归位到 `act_verify.py` 并在 `act.py` 引用；
   - CLI `spec` 分发缺少 `parser` 参数：分发处理器统一接收并传递 `parser`；
   - `mcp_handlers` 补齐原 `mcp_server` 使用的 `config`、`dataset` 模块引用。
4. **质量门禁与 CI**
   - `pyproject.toml`：`dev` 增加 `pytest-cov`、`ruff`；新增 `[tool.ruff]` 与 `[tool.coverage.report]` 配置；
   - CI `unit`：ruff 致命规则（E9/F63/F7/F82/F811）+ 未使用导入 F401 + 覆盖率阈值 60%；
   - CI `import-smoke`：去除重复单测，仅编译与 import 冒烟；
   - CI 新增 `textml-optional-backends`：安装 `scikit-learn`、`jieba`、`rank-bm25` 做真实可选后端回归；
   - `windows-smoke` 保留跨平台单元测试与绿色包冒烟。
5. **文档与版本**
   - `pyproject.toml`、`browserkit/__init__.py`、README、`docs/SKILL.md`、`docs/reference.md` 同步 `1.33.0`；
   - README 更新 v1.33.0 摘要与 TextML 说明；`docs/FEATURES.md` 增加维护性门禁条目；`docs/RELEASE.md` 更新 CI 四 job 说明。
6. **路线与下载器编排拆分**
   - `route.execute_request`（308 行）拆至 `browserkit/route_execute.py`，`route.py` 保留同签名薄包装与公共导出（1420 行）；
   - `downloader.run`（264 行）拆至 `browserkit/downloader_run.py`，`downloader.py` 保留同签名薄包装并清理未用导入；
   - 保留探索 dry-run/固化、复用统计、下载错误码、`next_action`、cookies 隐私展开与产物过滤行为。
7. **宽异常审计（daemon / session / downloader）**
   - 对纯本地解析、路径、环境变量、类型转换与子进程启动类 `except Exception` 收窄为具体异常（`OSError`/`ValueError`/`TypeError`/`ImportError`/`subprocess.SubprocessError` 等），保留浏览器/Playwright/HTTP 协议边界封套；
   - 维护性指标 `broad_except` 从 `757` 降至 `725`；`daemon._memory_info`、`_rss_mb`、`_same_root` 等补充 `AttributeError`/`TypeError` 兜底，`_probe_health` 明确标注为协议探测边界。

## 验证 / Verification

- `python scripts/check_maintainability.py`：OK（`lines=42069, long_funcs=35, max_nesting=10, broad_except=725, swallowed_except=0`）
- `python -m ruff check browserkit proxyd scripts`：All checks passed（含 F401）
- `python -m pytest tests/unit -q`：357 passed, 2 skipped（新增可选后端回归在本地无 sklearn/jieba 时 skip，CI 安装真实后端执行）
- `python -m pytest tests/unit -q --cov=browserkit --cov-fail-under=60`：覆盖率约 64.7%
