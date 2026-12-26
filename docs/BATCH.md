# Batch & Script Workflow / 批量与脚本工作流（v1.18.0）

> browserkit v1.18 adds two ways to cut the per-step round-trip and token overhead of agent-driven browser automation while keeping every existing safety pipeline intact: **Batch mode** (a fixed JSON sequence of existing actions) and **Script workflow** (a declarative JSON workflow with variables, conditions and loops). A third, strictly opt-in lane — **local Python script mode** — is available only from the CLI with `--allow-code`.
>
> browserkit v1.18 提供两种降低 Agent 浏览器自动化「一步一调用」往返与 token 开销的方式：**批量模式（Batch）**——把既有的动作写成固定 JSON 序列一次执行；**声明式脚本模式（Script workflow）**——在批量基础上增加变量、条件与循环。另有仅限 CLI `--allow-code` 显式开启的**本地 Python 脚本模式**。

## 1. 定位 / What it is

| Mode / 模式 | Entry / 入口 | What it does / 做什么 | Local code execution? / 执行本地代码？ |
|---|---|---|---|
| **Batch** (`mode=batch`) | CLI `bk batch run/validate`、MCP `browser_batch`、REST `POST /batch`、`client.api_batch()` | 按顺序执行多个既有动作（可选 `open`/`close`），默认返回 compact 回执 + 聚合结果 | No / 否 |
| **Declarative script** (`mode=script`) | 同上（MCP `browser_batch` 支持 `mode=script`） | Batch + `vars` / `${var}` 模板 / `as` 捕获 / `set` / `when` / `if` / `repeat` / `foreach`；纯 JSON，解释执行 | No / 否 |
| **Python script** (opt-in) | 仅 CLI `bk script run <file.py\|-> --allow-code` | 在独立 Python 子进程中运行你自己写的本地 Python；通过注入的 `bk`/`browser` 调用 daemon 既有 API | **Yes — explicit opt-in, not a sandbox / 是—显式开启且非沙箱** |

设计原则 / Design principles:

- **复用既有动作管线，不复制实现**：每一步都经 daemon 的 `handle_open` / `handle_close` / `handle_action` 执行，因此隐私脱敏、导出拦截、不可逆动作确认刹车、journal、遥测、站点规则与插件 hooks 全部照常生效 / every step reuses the existing daemon pipeline.
- **默认精简（compact）**：只对**已经脱敏**的回执做字段白名单裁剪，减少上下文体积；`--full` / `compact:false` 可拿回完整自解释回执 / compact only trims fields after privacy redaction.
- **不可逆动作不能被批量绕过**：`confirm`/`confirm_list` 禁止写入步骤；命中 `CONFIRMATION_REQUIRED` 时**强制停止**（即使 `on_error=continue`），必须批外独立确认 / confirmation can never be auto-approved inside a batch.
- **任意本地代码执行只走显式 opt-in**：MCP 与 daemon `/batch` **永不**执行本地 Python；反渗透/高级泄露防护仍只保留占位 / MCP and daemon never run local code.
- **有界执行**：`max_seconds`（默认 120s，上限 600s）、`max_steps`（默认 100，上限 100）、嵌套深度 ≤5、循环总迭代 ≤1000、`repeat` ≤50、静态节点 ≤500、变量数 ≤100 / all work is bounded.

## 2. Batch 模式 / Batch mode

### 2.1 最简步骤文件 / Minimal step file

```json
{
  "version": 1,
  "name": "portal-demo",
  "profile": "demo",
  "steps": [
    {"action": "open", "url": "https://example.com/", "engine": "chromium"},
    {"action": "snapshot", "id": "first", "max_text": 2000},
    {"action": "click", "target": "e1", "id": "go"},
    {"action": "note", "text": "done"}
  ],
  "final_snapshot": true
}
```

- 顶层字段 / top-level keys：`version, name, description, profile, mode, on_error, compact, max_seconds, max_steps, vars, steps, final_snapshot`。
- 也可以直接传步骤数组（等价于 `{"steps": [...]}`）/ a bare JSON array is accepted as `{"steps": [...]}`.
- 步骤字段 / step keys：`action`（必填）、动作参数同 `/action`（另支持 `open`/`close` 的薄封装）、`id`（回执引用名）、`on_error`（`stop`/`continue`）；`script` 模式另有 `when`、`as`。
- `batch` 模式只接受固定步骤序列：拒绝 `vars`、`when`、`as` 与任何控制节点；需要变量或条件时用 `mode=script`。
- 步骤级 `profile` 不支持：请在顶层 `profile` 或 CLI `-p` 指定 / no per-step profile.
- 允许的动作来自既有 `/action`：`open, close, goto, snapshot, fingerprint, ax, adapt, extract, click, hover, hold, drag, drag_to, phase, fill, type, select, upload, dialog, downloads, netlog, cookies, press, scroll, wait, wait_clear, challenge, text, eval, screenshot, tabs, back, forward, reload, export_state, import_state, export_cookies, captcha, info, note, fetch, engine_health, engine_matrix, engine_history, ack, inject`。
- 明确禁止 / explicitly disallowed：`confirm, confirm_list, batch, batch_run, script, script_run`。

### 2.2 执行策略 / Execution policy

| 字段 / Field | 默认 / Default | 说明 / Notes |
|---|---|---|
| `compact` | `true` | 步骤回执按动作白名单裁剪（含 `ok/code/error/hint/next_action` 与动作关键字段）；`--full` / `compact:false` 返回完整回执。 |
| `on_error` | `stop` | `stop`：首个失败即停止；`continue`：失败后继续后续步骤（最终 `status=failed`、`code=BATCH_PARTIAL_FAILURE`）。步骤级 `on_error` 覆盖顶层。**命中确认刹车时始终强制停止。** |
| `max_seconds` | `120` | 流程墙钟预算，范围 `(0, 600]`；在步骤之间检查（不会打断进行中的单个动作）。超时返回 `status=timeout, code=BATCH_TIMEOUT`，之后步骤与 `final_snapshot` 不执行。 |
| `max_steps` | `100` | 实际执行步数上限（1–100）。`batch` 模式校验时即检查静态步数；`script` 模式在运行时按已执行步数（含 `set`）检查，超限返回 `code=BATCH_STEP_LIMIT`。 |
| `final_snapshot` | 无 | `true` 或对象 `{max_refs(1–500), max_text(0–20000), include_text, include_frames, ax, max_ax_nodes(1–500)}`。流程成功结束后自动追加一个 `snapshot` 步骤（`id="final_snapshot"`，计入 `executed/total/steps`，并放在顶层 `final_snapshot` 字段）；仅流程仍处于 `running` 且成功结束时执行。 |
| `dry_run` | `false` | 只校验并返回步骤计划：动作名、`id`、条件/控制计数；**不执行动作，不调用浏览器，不回显参数或变量值**。 |

### 2.3 返回结构 / Response shape

```json
{
  "ok": true,
  "code": "OK",
  "status": "completed",
  "mode": "batch",
  "profile": "demo",
  "name": "portal-demo",
  "dry_run": false,
  "compact": true,
  "on_error": "stop",
  "max_seconds": 120.0,
  "max_steps": 100,
  "total": 5,
  "executed": 5,
  "succeeded": 5,
  "failed": 0,
  "skipped": 0,
  "stopped_at": null,
  "duration_ms": 1234.5,
  "steps": [
    {"step": 1, "action": "open", "ok": true, "url": "https://example.com/", "title": "Example", "refs": [], "text": "…"},
    {"step": 2, "id": "first", "action": "snapshot", "ok": true, "refs": [], "refs_count": 0, "text": "…"}
  ],
  "summary": {
    "status": "completed",
    "executed": 5, "succeeded": 5, "failed": 0, "skipped": 0,
    "first_error": null, "duration_ms": 1234.5, "compact": true
  },
  "final_snapshot": {"step": 5, "id": "final_snapshot", "action": "snapshot", "ok": true, "refs": [], "text": "…"}
}
```

- `status`：`completed` / `failed` / `confirmation_required` / `timeout`。
- `ok`：仅当 `status=completed` 且 `failed=0` 时为 `true`。
- `stopped_at`：停止/超时所在的步骤号（从 1 开始；自动 `final_snapshot` 自身失败时为 `null` 或对应步号，按实际回执为准）。
- `steps[]`（compact）：`{step, id?, action, ok, code?, error?, hint?, next_action?, ...动作白名单字段, duration_ms}`。被 `when` 条件跳过的步骤：`{step, action, ok:true, skipped:true, reason:"when_false"}`（不计入 `executed`，计入 `total` 与 `skipped`）。
- `set` 控制节点也作为步骤记录：`{step, action:"set", ok:true, keys:[...]}`，只记录变量名，不记录值。
- 失败时返回 `errors`（校验失败 `BATCH_INVALID`）、`error`、`hint`，以及（确认刹车时）`confirmation` 与 `next_action`。

### 2.4 确认刹车 / Irreversible-action brake inside a batch

若某步返回 `CONFIRMATION_REQUIRED`（或带 `confirmation_required=true`）：

- 无论 `on_error` 是 `stop` 还是 `continue`，流程**立即停止**并返回 `status=confirmation_required`；
- `confirmation` 字段包含 `step, action, id?, confirm_id, expires_in, risk, hint`，`next_action` 给出独立确认动作；
- 修正方式：在批量**之外**执行 `bk confirm <confirm_id> --yes`（MCP `browser_confirm action=approve`）换取一次性 `confirm_token`，然后把 `confirm_token` 放进该步骤参数重新运行；
- 批量/脚本中永不自动批准，也不允许出现 `confirm` / `confirm_list` 动作。

## 3. 声明式脚本模式 / Declarative script workflow (`mode=script`)

在 Batch 基础上增加变量、模板、捕获与控制流。全部是 JSON 协议，**不编译、不 eval 本地代码**，条件求值器不使用 Python `eval`。

### 3.1 变量与模板 / Variables & templates

```json
{
  "mode": "script",
  "vars": {"q": "browser automation", "n": 2, "items": ["a", "b"], "user": {"name": "Ada"}},
  "steps": [
    {"action": "note", "text": "search ${q} by ${user.name}", "as": "n1"},
    {"action": "note", "text": "${n1.result}"},
    {"set": {"q": "updated", "n": 3}},
    {"action": "note", "text": "${q}-${n} / $${literal}"}
  ]
}
```

- 支持形式：`${name}`、`${name.path}`（对象点路径、数组用数字下标如 `${nested.list.0.k}`）。
- **整串只有一个占位符**时保留原类型（整数/布尔/数组/对象）；嵌在字符串中时按字符串拼接（布尔为 `true/false`，对象/数组为 JSON 文本）。
- 转义：`$${` 输出字面量 `${`；变量值内如果包含 `${...}` **不会递归展开**，避免把页面文本当模板执行。
- `as`：把该步骤裁剪后的回执保存到变量作用域（可读取 `${n1.result}`、`${n1.url}` 等）；用于后续步骤或最终 `result`/`final_snapshot` 之外的流程组合。
- `set`：`{"set": {"k": template_or_value, ...}}`，值支持模板解析后写入作用域；`set` 必须是非空对象。
- 变量名规则：字母/数字/下划线，首字符非数字，长度 ≤48；`vars` 最多 100 项；`vars`、`set`、`as` 仅 `script` 模式可用。

### 3.2 条件与循环 / Conditions & loops

```json
{"mode": "script",
 "steps": [
   {"if": "${n} >= 2",
    "then": [{"action": "note", "text": "big"}],
    "else": [{"action": "note", "text": "small"}]},
   {"repeat": 3, "steps": [{"action": "note", "text": "run"}]},
   {"foreach": "${items}", "var": "it", "steps": [
       {"action": "note", "text": "item-${it}", "when": "${it} != 'skip'"}]}
 ]}
```

- `when`（普通动作步骤可选）：条件为假时记录为 skipped，不执行动作。
- `if`：`{"if": expr, "then": [...], "else": [...]}`；`else` 可省略。
- `repeat`：`{"repeat": N, "steps": [...]}`，`N` 为 0–50 的整数，或引用变量的模板字符串（解析为整数后须在 0–50）。
- `foreach`：`{"foreach": <数组或模板> , "var": "item", "steps": [...]}`；数组最多 50 个元素；每次迭代把当前元素写入 `var` 变量。
- 控制节点键严格限制：`if/then/else`、`repeat/steps`、`foreach/var/steps`、`set`；多余未知字段校验失败。
- **条件表达式语法**（大小写不敏感的运算符）：truthy 值、前缀 `not`、`==` `!=` `>` `>=` `<` `<=`、`contains`（左侧字符串/容器包含右侧；左为字符串时按子串）、`in`、`not in`、`startswith`、`endswith`；操作数可为 `${var}`、带引号字符串、JSON 字面量（数字/布尔/null/数组/对象）。`>` 等大小比较要求两侧同为数字或同为字符串，否则 `BATCH_CONDITION_ERROR`。
- 上限 / limits：嵌套深度 ≤5；控制节点循环总迭代 ≤1000（`BATCH_CONTROL_LIMIT`）；`repeat`/`foreach` 单项 ≤50；静态节点 ≤500；流程仍受 `max_seconds` 与 `max_steps` 约束。

### 3.3 CLI 与 MCP / CLI and MCP

```powershell
# 批量：校验（不发任何动作）
bk batch validate flow.json

# 批量：执行（默认 compact；--full 返回完整回执）
bk batch run flow.json -p demo
bk batch run flow.json -p demo --full --on-error continue --max-seconds 180 --max-steps 30

# 声明式脚本流程（JSON）
bk script run workflow.json -p demo --arg q=hello --arg n=2
bk script run workflow.json -p demo --dry-run
```

- `--arg K=V`（可重复）：JSON 流程合并进 `vars`，值会先尝试 `json.loads`（`2`→整数、`true`→布尔、`[1,2]`→数组、`"x"`→字符串），失败则保留字符串；同名键覆盖。
- MCP：`browser_batch` 接受 `steps`（必填数组）、`mode`（`batch`/`script`）、`vars`、`name`、`profile`、`compact`、`on_error`、`max_seconds`、`max_steps`、`final_snapshot`、`dry_run`。**MCP 不暴露本地 Python 代码执行**，也没有 `browser_script`/`browser_code` 工具。
- REST：`POST http://127.0.0.1:8765/batch`，JSON body 可为 `{"spec": {...}, "profile": "...", "compact": true, ...}` 或直接给 `steps`（以及 `vars/name/final_snapshot` 等）；`dry_run=true` 只校验。客户端 `client.api_batch(spec, profile=None, mode="batch", compact=None, on_error=None, max_seconds=None, max_steps=None, dry_run=False, timeout=None)`；HTTP 等待超时自动取 `max(240, min(900, max_seconds+60))` 秒。
- daemon 对每次批量/脚本执行只在 journal/遥测写**一条安全汇总**（`action=batch_run|script_run`，mode/compact/状态/计数/耗时），**绝不把原始 spec、参数或 URL 写进汇总**；逐步骤的动作日志仍由既有管线正常记录；`dry_run` 不写日志。

### 3.4 `bk crawl` 跨站抓取便捷封装（v1.27.1）

```powershell
# 一批 URL：单进程 + 单次 /batch，完成 goto + text
bk crawl https://a.example/pricing https://b.example/pricing -p demo --out-dir out

# 从文件读 URL（每行一个，# 开头忽略），先 dry-run 看生成的流程
bk crawl --urls-file urls.txt -p demo --dry-run
```

- 参数：位置参数 `urls...` 或 `--urls-file FILE`（最多 50 个 URL）；`-p/--profile`（默认 default）、`--max-chars 4000`、`--hydration-wait 3.5`、`--out-dir DIR`、`--no-text`、`--no-save`、`--compact/--full`、`--on-error continue|stop`（默认 continue）、`--max-seconds 600`、`--dry-run`。
- 实现：生成 `mode=script` 的 `foreach` 流程，`goto` 步骤 `as:"nav"`，`text` 步骤带 `when:"${nav.ok}"`（导航失败或 `PAGE_LOAD_ERROR` 不再取正文），一次 `client.api_batch` 调 daemon `/batch`；不会为每个站再起进程。
- 回执：`sites[]` 每项含 `url / ok / code / title / hydrated / hydration_waited_ms / page_error / text_ok / total_chars / result_id` 以及 `text` 或 `text_file`；`--out-dir` 写 `<序号>_<host>.txt`；默认受 guard、确认刹车、隐私脱敏和结果目录策略约束，不绕过任何安全机制；`--max-seconds` 到期后未跑站点标 `skipped`。
- 边界：批量编排非沙箱/反封禁工具，不保证目标站点可访问或抓取成功；仅用于合法授权页面，遵守站点条款与适用法律。

## 4. 显式 opt-in 本地 Python 脚本 / Opt-in local Python (`--allow-code`)

```powershell
bk script run my_flow.py --allow-code -p demo --arg tag=daily --timeout 180
```

```python
# my_flow.py — runs in a separate Python subprocess with YOUR OS user privileges
print("start")
r = bk.open("https://example.com", engine="chromium")
bk.click("e1")                    # target/action use the same API as daemon
r2 = bk.eval("document.title")
bk.batch([{"action": "note", "text": "done"}])  # call a nested batch through daemon
result = {"title": r2.get("result"), "calls": len(bk.calls)}
```

- **只从 CLI 可用**：`bk script run <file.py|-> --allow-code`；缺 `--allow-code` 直接返回 `code=CODE_EXECUTION_NOT_ALLOWED`（退出码 1，不执行代码）；`.json` 流程带 `--allow-code` 返回 `code=SCRIPT_FLAG_CONFLICT`；`.py --dry-run`/`bk script validate <file.py> --allow-code` 只做 `compile()` 语法检查，不执行。
- **在独立子进程运行**：命令为 `python -W ignore -m browserkit.script --child`，stdin 只传入 JSON 载荷（code/file_name/profile/args）；总超时默认 120s、可用 `--timeout` 设置为 1–900s，父进程超时会终止子进程并返回 `code=SCRIPT_TIMEOUT`。脚本内不要读取 stdin。
- **注入对象**：`bk` 与 `browser`（同一个 `Browser` 实例）、`args`（`--arg K=V` 的字符串字典）、`result`（初始 `None`，结束时取该变量作为返回结果）、`ScriptActionError`。
- `Browser(profile="default", stop_on_error=True)` 方法：`open(url, **params)`、`close(force=False)`、`action(action, **params)`、`batch(steps|spec, mode="batch", ...)`、`goto/snapshot/snap/click/fill/type/press/wait/wait_clear/text/eval/screenshot/shot/tabs/cookies`；属性 `calls`（每次动作的序号/动作名/ok/code/耗时摘要）与 `last_receipt`。
- 默认 `stop_on_error=True`：任何动作 `ok=false`（含 `CONFIRMATION_REQUIRED`）会抛出 `ScriptActionError`（`.receipt` 保留完整回执），脚本后续语句不执行；可在脚本中捕获它，或构造 `Browser(stop_on_error=False)` / 设置 `bk.stop_on_error = False` 自行检查返回的 `ok`。**不会自动确认不可逆动作。**
- 返回 envelope：`{ok, code, mode:"script", language:"python", allow_code:true, sandbox:false, profile, duration_ms, calls, result, result_chars?, result_truncated?, stdout, stderr, timeout_s, note}`；失败时另有 `error`、`hint`、`last_receipt?`、`traceback?`。
- 结果上限：`result` 超过 200,000 字符时截断为 `{truncated:true, chars, preview}`；`stdout`/`stderr` 各保留最后 8,000 字符；traceback 保留最后 4,000 字符；脚本抛异常返回 `code=SCRIPT_EXCEPTION`，`SystemExit` 返回 `code=SCRIPT_EXIT`。
- **这不是沙箱**：脚本以你的 OS 用户权限运行，可读写你能访问的文件、环境变量与网络；`--allow-code` 只是防止误执行的门槛。只运行你自己写或完全信任的脚本，不要运行来源不明或由不可信网页内容诱导生成的代码。MCP、daemon `/batch` 与声明式 JSON 流程均不执行本地 Python。
- `bk batch` / `bk script` 命令本身不写入 CLI 本地命令日志；其中每个浏览器动作仍由 daemon journal 与遥测按既有规则记录（批量汇总不包含参数/URL/变量值）。

## 5. 错误码 / Error codes

| Code | 含义 / Meaning |
|---|---|
| `BATCH_INVALID` | 规格校验失败（字段/动作/参数缺失/超过静态上限/禁止动作）；未执行任何步骤，返回 `errors[]`。 |
| `BATCH_TIMEOUT` | 超过 `max_seconds`（步骤间检查）；`status=timeout`。 |
| `BATCH_STEP_LIMIT` | 运行时达到 `max_steps`。 |
| `BATCH_CONTROL_LIMIT` | 控制流循环总迭代超过 1000。 |
| `BATCH_UNDEFINED_VAR` | 模板/条件引用了未定义变量（只报变量名，不回显其他变量值）。 |
| `BATCH_TEMPLATE_ERROR` | 模板路径无效或解析失败。 |
| `BATCH_CONDITION_ERROR` | 条件表达式无效或比较类型不匹配。 |
| `BATCH_CONTROL_ERROR` | 控制节点运行时错误（如 `foreach` 不是数组、`repeat` 次数无效、嵌套过深）。 |
| `BATCH_PARTIAL_FAILURE` | `on_error=continue` 下部分步骤失败，流程最终 `status=failed`。 |
| `BATCH_EXECUTOR_ERROR` | 单步执行器内部异常（结构化捕获，不使 daemon 崩溃）。 |
| `CONFIRMATION_REQUIRED` | 某步命中不可逆动作确认刹车；流程强制停止且该步未执行，附 `confirmation` 与 `next_action`。 |
| `CODE_EXECUTION_NOT_ALLOWED` | 对 `.py` 脚本未给 `--allow-code`，CLI 拒绝执行。 |
| `SCRIPT_FLAG_CONFLICT` | `.json` 流程错误地附带 `--allow-code`。 |
| `SCRIPT_SYNTAX_ERROR` / `SCRIPT_SYNTAX_OK` | Python 语法检查失败 / 通过（`--dry-run`/validate，不执行）。 |
| `SCRIPT_OK` / `SCRIPT_EXCEPTION` / `SCRIPT_EXIT` / `SCRIPT_ACTION_FAILED` | Python 脚本成功 / 运行异常 / 调用了 `SystemExit` / 动作失败。 |
| `SCRIPT_TIMEOUT` / `SCRIPT_START_FAILED` / `SCRIPT_PROCESS_FAILED` / `SCRIPT_CHILD_ERROR` / `SCRIPT_INVALID` | Python 子进程超时 / 无法启动 / 未返回有效 JSON / 子进程协议失败 / 超时参数无效。 |

## 6. 安全与边界 / Safety and boundaries

- **不绕过既有保护**：批量/脚本的每一步都走 `handle_action`/`handle_open`/`handle_close`；隐私脱敏（`privacy.apply_action_result`）、导出拦截（`export-state`/`export-cookies` 在未信任模式返回 `TRUST_REQUIRED`）、不可逆确认刹车、journal 脱敏、遥测白名单、站点规则与插件 hooks 均照常执行。compact 只裁剪已脱敏回执的字段，不会重新引入被隐藏的明文。
- **不自我批准确认**：`confirm`/`confirm_list` 禁止出现在步骤内；命中确认刹车即停止，需批外独立 `bk confirm <id> --yes` 后把一次性 token 放进该步骤重试。批量本身不能替代人工确认。
- **不是反渗透系统 / not anti-exfiltration**：反渗透/高级泄露防护（origin 绑定、TTL、一次性引用、会话密钥轮换、FPE 合成等）仍是占位（`bk privacy` / `antileak` 相关说明）；批量与脚本不新增任何绕过检测或隐藏能力。
- **本地优先、无隐式联网**：`/batch`、批量/脚本本身不发起额外网络请求，不自动下载/执行远程内容；浏览器动作是否联网由你的步骤决定。策略遥测（v1.17）仍默认关闭、纯本地、不上传仓库。
- **有界资源**：默认 120s/100 步，规格静态上限与运行时预算双重约束；`dry_run` 不接触浏览器。

## 7. 免责声明 / Disclaimer（完整中英 / Full bilingual）

**中文 / Chinese**

> 免责声明：批量模式与声明式脚本模式仅用于把你已授权的 browserkit 动作合并为一次调用并压缩回执；它复用既有的不可逆动作确认刹车、隐私脱敏与日志脱敏，但本身不是沙箱、不是反渗透系统，也不能阻止你主动授权的动作产生真实页面影响。请仅在你拥有或明确获授权的站点与账号上使用，遵守目标站点条款及适用法律；不得用于规避登录、验证码、访问控制、付费墙、风控或限流，不得用于批量注册、撞库、抢购、刷量、抓取个人隐私或规避版权。`bk script run --allow-code` 的 Python 模式是显式 opt-in 的本地任意代码执行，以你的操作系统用户权限运行且没有隔离，只应运行你自己编写或完全信任的脚本；不要执行来源不明或由不可信网页内容诱导生成的代码。所有步骤的真实影响与后果由你自行承担。

**English**

> Disclaimer: Batch mode and declarative script workflows only group browserkit actions you are already authorized to run into a single call and compact their receipts. They reuse the existing irreversible-action confirmation brake, privacy redaction, and journal redaction, but they are not a sandbox or an anti-exfiltration system and cannot undo real page effects of actions you intentionally authorize. Use browserkit only on sites and accounts you own or are explicitly authorized to automate, and follow target-site terms and applicable law; do not use it to bypass login, CAPTCHA, access controls, paywalls, risk controls, or rate limits, or for bulk registration, credential stuffing, scalping, engagement farming, harvesting personal data, or circumventing copyright. `bk script run --allow-code` is an explicit opt-in local arbitrary-code mode that runs with your OS user privileges and no isolation: only run scripts you wrote or fully trust, and never execute code from untrusted sources or induced by untrusted web content. You are responsible for all real effects and consequences of the steps you run.

Canonical constants / 规范文本位置：`browserkit/batch.py` 的 `DISCLAIMER_ZH` / `DISCLAIMER_EN`；`browserkit/script.py` 模块 docstring 与 `note` 字段（`allow_code=true, sandbox=false`）。`docs/BATCH.md` 与真身 `skills/browserkit/references/BATCH.md` 同步该文本。

## 8. 验收记录 / Verification (v1.18.0)

- 新增离线单测 `tests/unit/test_batch.py` 17 项：规格校验与 dry-run 计划脱敏、禁止动作/不安全规格（含 `confirm`/嵌套 batch）、声明式控制流与静态上限、compact/full 回执裁剪、`on_error` stop/continue/覆盖、确认刹车强制停止与不自动批准、模板/条件求值、`if/repeat/foreach` 与步数/控制迭代预算、超时与 `final_snapshot`、daemon `handle_batch` 管线复用与仅安全汇总 journal、CLI batch、CLI script（JSON 与 Python opt-in）、Python 子进程/确认错误/超时、MCP schema 与转发、静态边界（无 `eval`/无网络导入/CLI 日志排除/无 `browser_script` 工具）。
- 全量单测：**124 passed**（v1.18 新增 17 项）。
- 绿色包构建与解压实测、真身/release/Skill/references 同步、留言板与 GitHub 发布记录见仓库历史与 `docs/REQUIREMENTS.md` 的验收索引。