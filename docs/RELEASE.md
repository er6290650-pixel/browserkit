# Release Tooling & Bundle Smoke / 发布编排与绿色包冒烟（v1.20）

> 定位：把 v1.19 之前手工串行的发布步骤固化为**本地、可预演、可重复**的脚本。它只负责校验、测试、构建、冒烟、同步、提交、带重试推送与 CI 等待；**不是**签名系统、发布审批流或沙箱，也不会自动把绿色包上传到任何第三方。

## 1. 快速开始 / Quick start

```bash
# 1) 本地配置（不提交；release.local.json 已加入 .gitignore）
copy release.local.example.json release.local.json      # Windows
# cp release.local.example.json release.local.json      # Linux/macOS
# 按自己的路径与 GitHub 仓库名编辑 release.local.json

# 2) 先预演：只读检查 + 打印计划，不执行测试/构建/写入/提交/推送/联网
python scripts/release.py --dry-run

# 3) 正式发布（按需去掉步骤开关）
python scripts/release.py --commit --push --wait-ci --note-file release_note.md

# 4) 只跑绿色包冒烟（不发布）
python scripts/smoke_bundle.py --bundle dist/browserkit-lite-<version>.zip
python scripts/smoke_bundle.py --bundle dist/browserkit-lite-<version>.zip --browser

# 5) 只构建（沿用既有脚本）
python scripts/build_lite.py --out dist/browserkit-lite-<version>.zip
python scripts/build_lite.py --no-embed --out dist/browserkit-lite-ci.zip
```

`release.local.example.json` 只含占位符；`release.local.json` 保存个人机器路径、GH CLI 路径与仓库名，已被 git 忽略，不要提交。

## 2. 配置 / `release.local.json`

| Key | 说明 |
|---|---|
| `github_repo` | GitHub 仓库 `owner/name`（仅 `--push` / `--wait-ci` 需要） |
| `branch` | 发布分支，默认 `main` |
| `gh_cli` | `gh` 可执行文件路径或命令名（默认 PATH 里的 `gh`） |
| `truth_dir` | 真身工具目录（如 `tools/browserkit`）；只覆盖仓库跟踪文件，保留 `data/`、`config/`、`.venv/`、根目录 launcher 等运行时文件 |
| `release_dir` | release 镜像目录 |
| `skill_dir` | Skill 目录；写入 `SKILL.md` 与平铺的 `references/*.md` |
| `board` | 留言板 Markdown 文件；只有提供 `--note-file` 时才追加 |
| `build_site_packages` | 传给 `build_lite.py` 的 `BK_BUILD_SITE_PACKAGES` |
| `ci_workflow` | 等待 CI 时筛选的 workflow 名称，默认 `ci` |

相对路径按 `release.local.json` 所在目录解析；命令行参数（`--truth-dir` 等）优先于配置文件。路径以**逻辑绝对路径**处理，不解析 junction/符号链接，避免改写你看到的路径。

## 3. `scripts/release.py` 步骤

| 步骤 | 行为 | 失败/跳过 |
|---|---|---|
| preflight | 校验 `browserkit/__init__.py` 与 `pyproject.toml` 版本一致、必要文件存在、git 仓库、配置目标存在；`--push`/`--wait-ci` 时检查 `gh` 可用与登录（dry-run 不检查登录） | 版本不一致、目标目录不存在等直接报错退出 |
| tests | `python -m compileall -q browserkit proxyd scripts` + `pytest -q tests/unit` | `--skip-tests` 跳过 |
| build | `scripts/build_lite.py --out dist/browserkit-lite-<version>.zip` | `--skip-build` 要求 zip 已存在 |
| smoke | `scripts/smoke_bundle.py --expect-version <version> [--browser]`；默认含真实浏览器冒烟 | `--skip-smoke` / `--skip-browser-smoke` |
| sync | 复制仓库跟踪 + 未忽略的新文件到 `truth_dir`/`release_dir`；渲染 Skill；平铺复制 docs 到 `references/`；按标题去重追加留言板 | `--skip-sync`；不删除目标目录里的额外运行时文件 |
| commit | `git add -A` + `git commit -m <message>`（默认 `release: v<version>`） | 需显式 `--commit` |
| push | 通过 `gh` 的 Git Data API 上传改动 blob → 建 tree → 建 commit → PATCH 分支 ref；带重试；随后 `git fetch` 校验 tree 并 `git reset --soft` 对齐本地 hash | 需显式 `--push`；要求工作区干净、处于配置分支、本地包含远端（不强制推送） |
| ci | 轮询 GitHub Actions `head_sha` 的 workflow runs，直到全部完成或超时（默认 900s） | 需显式 `--wait-ci`；失败或超时返回非零 |

常用开关：`--dry-run`、`--config`、`--truth-dir/--release-dir/--skill-dir/--board`、`--note-file`、`--github-repo`、`--branch`、`--gh-cli`、`--skip-tests`、`--skip-build`、`--skip-smoke`、`--skip-browser-smoke`、`--skip-sync`、`--commit`、`--message`、`--push`、`--wait-ci`、`--ci-timeout`。

输出为单个 JSON 对象（进度/重试日志写到 stderr），关键字段：`ok, version, dry_run, plan, preflight, steps{tests, build, smoke, sync, commit, push, ci}, error?`。步骤失败会提前停止并返回非零退出码。

### 同步与 Skill 渲染

- 同步文件集合来自 `git ls-files` + `git ls-files --others --exclude-standard`，排除 `release.local.json`、`.git`、`dist`、`.pytest_cache`、`__pycache__`、`.venv`、`data`。
- 真身/release：只做文件覆盖，不删除 `data/`、`config/runtime.json`、`.venv/`、根目录 `bk.cmd`/`browserkit-mcp.cmd` 等本地运行时内容。
- Skill：读取 `docs/SKILL.md`；仅将 `description:` 行里的 `docs/` 映射为 `references/`；把 `- 工具本体：` 行写成本次版本、源码仓与绿色包的实际路径；`docs/*.md`（不含 `SKILL.md`）平铺复制到 `references/`。
- 留言板：`--note-file` 必需一个 Markdown 文件（或 `-` 读 stdin）；使用第一个 `## ` 标题去重，已存在则跳过，避免重复记录。

## 4. `scripts/smoke_bundle.py` 绿色包冒烟

支持 zip 或已解压目录，解压时拒绝绝对路径/盘符/`..` 穿越成员；默认解压到临时目录并在结束时清理（`--keep` 保留）。每次运行分配一个**独立 `BK_PORT`** 临时 daemon，避免连接或污染你正在使用的 daemon 会话/数据。

检查项：

1. `version`：`--version` 输出匹配期望版本（默认取仓库版本，可用 `--expect-version` 覆盖）；
2. `help`：`--help` 正常且含 `fetch`；
3. `fetch_help`：`fetch --help` 含 `--engine`、`--obey-robots`、`lightpanda`；
4. `batch_validate`：本地临时 JSON 流程通过 `bk batch validate`（不启动浏览器）；
5. `lightpanda_missing`：强制 `BK_LIGHTPANDA_BIN=__bk_smoke_missing__`，确认缺失时返回 `LIGHTPANDA_MISSING`，不崩溃、不下载、不联网；
6. `--browser` 可选真实浏览器链路：`profile create`（chromium/headless）→ 打开临时本地 HTML 页（`file://`，不访问外网）→ `snap`（无错误且带 `refs`/`text`）→ `close`。

输出 JSON：`ok, bundle, root, version, browser, port, checks[], seconds, note`；任何检查失败则退出码非零。失败时尽量执行 `close` 与 `stop` 清理临时会话/daemon。

## 5. CI 接入

`.github/workflows/ci.yml` 现有四个 job（v1.33.0 调整）：

- `unit`：维护性门禁 + `ruff` 致命错误门禁（E9/F63/F7/F82/F811/F401）+ 覆盖率门禁单测（`pytest-cov`，`--cov-fail-under=60`）；
- `import-smoke`：仅全模块 `compileall` + 入口 import 冒烟（不再重复跑单测）；
- `windows-smoke`：Windows runner 上构建 **`--no-embed`** 源码绿色包、执行 `smoke_bundle.py` 冒烟与跨平台单元测试；
- `textml-optional-backends`：安装 `scikit-learn` / `jieba` / `rank-bm25` 跑 TextML 真实可选后端回归（对应测试本地缺失时自动 skip）。

真实浏览器冒烟默认在本地 `release.py` 中执行（需要本机 Chrome/Edge）；CI 的 `windows-smoke` 为保持快速、离线，不默认跑浏览器。若需要网页端验证，可在本地单独运行 `smoke_bundle.py --browser`。

## 6. 安全边界与已知限制 / Boundaries & limitations

- **默认本地**：不显式传 `--push` / `--wait-ci` 时不访问 GitHub；`--dry-run` 不执行测试/构建/写入/提交/推送/联网。
- **不处理凭据**：脚本不读取、不保存、不打印任何 token，只调用本机已登录的 `gh`；`gh` 的登录状态与权限由你自行管理。
- **不代替人工审阅**：不检查提交内容是否合规、不生成或修改版本号、不自动写更新日志、不签名/校验发布产物、不上传绿色包到第三方、不发布到市场/插件仓库。
- **同步不删除**：只覆盖同名文件，不会清理目标目录里残留的旧文件；如需彻底一致请人工核对。
- **推送依赖 GitHub 网络与 API**：TLS/连接超时可能多次重试后仍失败；GitHub 会归一化 commit message 末尾换行，脚本会 `fetch` 后校验 tree 并 `reset --soft` 对齐 hash。遇到远端新提交（非快进）会拒绝强制推送，需要先合并。
- **冒烟范围有限**：基础冒烟不验证真实网页/登录/验证码/下载/扩展；`--browser` 只验证 chromium 引擎打开本地 HTML 的 `profile → open → snap → close` 最小链路，依赖本机已安装的 Chrome/Edge。CI Windows job 使用源码包，不验证内嵌 Python 的 50MB 完整包。
- **非沙箱**：脚本以你的 OS 用户权限运行本地命令、构建与浏览器，不会隔离；只在可信仓库与本机环境使用，不要对来源不明的仓库/配置执行发布脚本。
- **非绕过工具**：本工具只用于自有或明确授权项目的构建发布与验证，不提供任何绕过登录、验证码、访问控制、付费墙、风控或限流的能力。

## 7. 验收 / Verification

- `tests/unit/test_release_tooling.py` 离线单测覆盖：版本一致性/不一致报错、配置合并与相对路径、Skill 渲染映射、文件同步保留额外文件、留言板去重、JSON 解析与 zip 路径穿越拒绝、假绿色包全流程冒烟（含 `--browser` 的 profile/open/snap/close 与版本不匹配）、GitHub Git Data API tree 构建/删除/对齐逻辑、示例配置与 `.gitignore` 边界。
- 全量 `pytest -q tests/unit` 通过；`smoke_bundle.py` 对真实轻量包基础与 `--browser` 冒烟通过；`release.py --dry-run` 可预演完整计划。

## 8. 完整免责声明 / Full Disclaimer

### 中文

本发布编排与绿色包冒烟脚本按“现状”提供，不附带任何明示或默示担保，包括但不限于适销性、特定用途适用性、不侵权及无错误。脚本会在本机执行编译、单测、构建、解压、文件同步、子进程与（启用 `--browser` 时）本机浏览器；当显式开启 `--push` 或 `--wait-ci` 时，会通过你本机已登录的 `gh` CLI 访问 GitHub，并按其规则更新你配置的分支。脚本不读取、保存或传输你的 GitHub 凭据，不提供沙箱、隔离、代码签名、发布审批或合规审查；你应自行确认提交与同步内容、目标目录、分支权限、第三方依赖与许可证义务，并对任何发布、覆盖、误推送、数据丢失、服务中断或第三方申索承担全部责任。请仅在自有或明确授权的项目、账号与站点环境中使用本工具，遵守适用法律、GitHub 条款及所有第三方许可；不得将其用于未经授权的访问、规避安全控制或任何违法用途。作者与贡献者不对因使用或无法使用本脚本产生的任何直接、间接、附带或后果性损失承担责任。

### English

This release orchestrator and bundle smoke tooling is provided “AS IS”, without warranty of any kind, express or implied, including but not limited to merchantability, fitness for a particular purpose, non-infringement and error-free operation. It runs local compilation, unit tests, builds, archive extraction, file synchronization, subprocesses and (when `--browser` is enabled) a local browser. When `--push` or `--wait-ci` is explicitly enabled, it contacts GitHub through your already-authenticated `gh` CLI and updates the configured branch according to GitHub's rules. The scripts do not read, store or transmit your GitHub credentials and provide no sandboxing, isolation, code signing, release approval or compliance review. You are solely responsible for reviewing committed and synchronized content, target directories, branch permissions, third-party dependencies and license obligations, and for any publication, overwrite, mis-push, data loss, service interruption or third-party claim. Use this tooling only for projects, accounts and sites that you own or are explicitly authorized to use, and comply with applicable law, GitHub terms and all third-party licenses; do not use it for unauthorized access, circumvention of security controls or any unlawful purpose. The authors and contributors are not liable for any direct, indirect, incidental or consequential damages arising from the use of or inability to use these scripts.