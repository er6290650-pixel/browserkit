# browserkit v1.9 · 三档运行模式 + 绿色轻量包 + 指纹自检

同一套 browserkit 按机器能力和交付形态切换三档预设，不再二选一（轻量 vs 满配）。

## 1. 三档模式

| 维度 | `eco` 边缘设备/节能 | `lite` 绿色轻量（便携包默认） | `heavy` 重型武器/满配 |
|---|---|---|---|
| 引擎 | 强制 Chromium（本机 Chrome/Edge） | 强制 Chromium（本机 Chrome/Edge） | 保留 profile 引擎（默认 Camoufox） |
| 窗口 | 强制 headless | 跟随 profile（默认有头） | 跟随 profile |
| 拟人输入 humanize | 关闭（省 CPU） | 开启 | 跟随 profile |
| 页面资源 | 禁图片/媒体/字体/WebRTC/WebGL | 不拦截 | 不拦截（profile 若显式开 block_* 仍生效） |
| Chromium 启动参数 | `--disable-gpu`、`--disable-background-networking`、`--renderer-process-limit=1`、`--js-flags=--max-old-space-size=384` 等 | 仅通用反检测参数 | 仅通用反检测参数（可按 profile 扩展） |
| `snap` 默认上限 | 40 refs / 1500 字 / 无 iframe | 120 refs / 3000 字 / 6 frames | 400 refs / 12000 字 / 20 frames |
| 媒体嗅探 `media_sniff` | top 1 / ttl 8s | top 3 / ttl 2.5s | top 6 / ttl 1.2s |
| 网络日志 `netlog` 容量 | 200 | 500 | 1500 |
| 日志上限 str/list/receipt | 1500 / 30 / 6000 | 3000 / 80 / 14000 | 8000 / 200 / 32000 |
| `doctor` 判定 `ok` | 只要求 patchright + Chrome/Edge | 只要求 patchright + Chrome/Edge | 额外要求 Camoufox 内核 + fpgen 模型 |

显式传给 CLI/MCP 的 `--max-refs/--max-text` 只会**收紧**上限，不会突破模式上限；不传时按模式默认取。

## 2. 切换与优先级

```
显式参数（open --engine/--headless） > BK_MODE 环境变量 > config/runtime.json > 便携包默认 lite（BK_PORTABLE=1） > heavy
```

- `bk mode show` / `bk mode list`：查看当前模式、来源、能力、取舍与建议。
- `bk mode set eco|lite|heavy`：写 `config/runtime.json`；新 `open` 生效。
- 已打开会话的处理：
  - 模式切换后再 `open` 同一 profile → 返回 `code:"MODE_CHANGED"`（`session_mode` / `active_mode` / `next_action: close`），避免误以为已按新模式启动。
  - 不 close 直接发动作 → `runtime.build_env` 发现 `runtime_mode` 变化，按 critical 环境变更刹车 `HALTED_ENV_CHANGED`（reason `identity.mode_changed`）；`bk ack` 可继续旧会话，但启动参数/资源拦截不会改变。
- 模式是启动期预设；profile 继续保存 locale/timezone/proxy/os 等身份信息，不被模式覆盖。

## 3. 绿色免安装包

构建：`python scripts/build_lite.py [--out D:/dist/browserkit-lite-1.9.0.zip] [--no-embed]`

默认内嵌 Windows 嵌入式 Python 3.12.9 + `patchright`、`greenlet`、`pyee`、`requests`、`urllib3`、`certifi`、`charset_normalizer`、`idna`、`puremagic`、`magic`（python-magic-bin / libmagic）+ 源码与启动器，**不含浏览器内核**：

- 解压后运行 `bk.cmd --version` / `bk.cmd doctor`；无需安装 Python、无需 pip、不下载 Camoufox，直接驱动本机 Chrome/Edge。
- 启动器设置 `BK_PORTABLE=1`：未设 `BK_MODE` 且无 `config/runtime.json` 时默认 `lite`；`bk.cmd mode set eco|lite|heavy` 可正常覆盖（不会因环境变量锁死）。
- 体积约 50MB（zip，含 Node 版 Patchright 驱动 94MB 的压缩）；`--no-embed` 版本约 200KB，但要求目标机器有 Python 3.10+ 与依赖。
- 包内 `LITE.md` 带快速开始、模式表、依赖说明。

## 4. 指纹一致性自检与标准 Chrome persona

- `bk fp check -p <profile>`（MCP `browser_fingerprint`，需先 open）：页面真实信号 vs profile 声明/当前模式。
- 检查项：`webdriver`、`ua_not_headless`、`platform`（os→Win32/MacIntel/Linux）、`ua_os`、手动 UA 生效、`language`/`languages`、`timezone`（profile.timezone > 代理出口时区）、`client_hints`（Chromium 应存在且 brands 含 Chromium/Chrome；Camoufox 应无）、`screen`/`color_depth`/`hardware_concurrency`/`device_memory`、`webgl`（eco 主动禁用记 pass；SwiftShader/llvmpipe 等软件渲染记 warn）、`canvas`。
- 输出 `score(0-100)/grade(A-D)/failed/warned/checks[]/hints[]/signals{...}`；无 fail 即 `ok:true`。
- 标准 Chrome persona：不随机 UA，默认复用本机真实 Chrome/Edge 身份；v1.9 起无头 Chromium 会按本机 Chrome/Edge 版本自动把 UA 的 `HeadlessChrome/<ver>` 替换为标准 `Chrome/<major>.0.0.0`，避免 eco/无头会话被一眼识别。
- 未引入 nokk / Obscura（均为 Alpha 0.1.x 的独立无头引擎，需要新适配整套会话协议）；当前优先把现有双引擎的指纹自洽性与三档资源策略做扎实。后续可作为 `fetch` 快引擎单独评估，不进主链路。

## 5. 关键代码位置

- `browserkit/modes.py`：三档预设、优先级、`effective_profile`、CLI/MCP 描述。
- `browserkit/fingerprint.py`：`SIGNALS_JS` + 纯函数 `analyze()`。
- `browserkit/engines.py`：eco Chromium 启动参数、Route 级图片/媒体/字体拦截、无头 UA 修正。
- `browserkit/session.py`：`mode_cfg`、`media_sniff`/`snapshot` 上限、`fingerprint_check()`。
- `browserkit/runtime.py`：`runtime_mode` 环境指纹 + `identity.mode_changed` 刹车。
- `browserkit/daemon.py`：`fingerprint` 动作、`MODE_CHANGED` 检测。
- `browserkit/journal.py`：按模式取日志上限。
- `scripts/build_lite.py`：绿色包构建。
- `tests/unit/test_modes_fp.py`、`D:/tmp/bk_e2e/mode_e2e.py`：离线单测 + 三档真实 Chrome E2E（60 项断言）。