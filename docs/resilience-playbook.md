# browserkit Resilience Playbook / 通用韧性手册（站点无关）

> 来源：2026-12-22 在 turborouter.net 查价一役的耗时复盘（约 10 分钟里大部分耗在旧 profile 卡盾、猜分页参数、取 API Key 的"加分项"和几处命令行转义失误上）。
> 原则：**只沉淀站点无关的判断树和时间盒，不写任何单站攻略。**

## 0. 一页速查（先看这个）

| 现象 | 第一动作 | 时间盒 | 超时怎么办 |
|---|---|---|---|
| `open`/`goto`/`snap` 返回带 `challenge`（12 秒自动等待已超时） | **新建干净 profile** 重开并登录一次；不要在原 profile 刷新/重试 | 立即 | 新 profile 也被拦且页面明确有验证组件 → `captcha solve --type cloudflare --proxy ...` |
| `open`/`goto` 返回 `challenge_cleared:true` | 说明工具已自动等盾通过（`challenge_waited_s`） | — | 直接继续干活，别再手动 wait |
| 页面只渲染一部分条目（分页/懒加载） | `bk netlog -p <profile> --resource-type xhr --filter api` 找 JSON 接口 | 1–2 步 | 找不到接口再考虑点"下一页"按钮（`?page=2` 对 SPA 常无效） |
| `bk eval` 报 `missing ) after argument list` / 语法错 | 把脚本写进 `.js` → `bk eval --file 脚本.js`（或 `--file -` 走 stdin） | 立即 | 不要重试裸传；含 `(` `)` `|` `&` `{` `}` 的脚本一律走 `--file` |
| `eval` 返回空 / Promise 取不到值 | 改成 `window.__tmp = ...`，等 1–2 秒再 `eval "window.__tmp"` | 1 步 | 仍拿不到就换 `bk text` / `snippets\dump-page-secrets.js` |
| 要页面上的 API Key / 令牌 | `bk eval --file snippets\dump-page-secrets.js` | ≤2 步 | 拿不到就请用户在控制台手动复制，别自造 XHR 钩子/读剪贴板 |
| 页面脚本自加鉴权头，页面内 fetch 报 401/AUTH | 走 UI 点击（该页面自己的按钮），或从 netlog 看它真实调的接口 | ≤2 步 | 说明限制，不作为阻塞主交付的障碍 |
| `open`/`goto` 长时间无返回 | 看 `bk status` 是否守护进程活着；查 `last_nav` / `netlog` | — | `bk stop` 后重开（会话数据在 profile 目录，不丢） |

## 1. 访问挑战页（challenge page：Cloudflare 盾 / 浏览器检查 / 人机校验）

**机制**：这类页面先给你一个挑战页（标题如 "Just a moment..."、"请稍候…"、"Checking your browser"），正常浏览器 5–15 秒自动放行。**旧/脏 profile（被站点标记过、cookie 半死不活）常常永远过不去**，而且越刷新越糟；全新 profile 往往是 10 秒左右自动通过。

**判断树**（v1.5.2 起，`open`/`goto` 默认已经自动等 12 秒，模型不需要先想起调命令）：
1. `open` / `goto` 直接返回 `challenge_cleared:true, challenge_waited_s:N` → 已经自动等过去了，继续干活。
2. 返回里带 `challenge: {kind, title, url, markers}` + `hint` → 12 秒没等过去（或 `--challenge-wait 0` 关掉了自动等）。**立刻** `bk profile create <name2> --locale en-US` + `bk open <name2> --url ...`，新 profile 通过后再登录一次。**不要**对原 profile 继续 reload/goto/sleep 轮询。
3. 如果挑战页是导航之后才冒出来的（例如 `snapshot` 里带 `challenge`，或点了某个按钮后触发），手动跑一次 `bk wait-clear -p <profile> --timeout 25`（MCP：`browser_wait_clear`）；`cleared:false` 同上换新 profile。
4. 只有新 profile 也被挑战拦住、且服务端明确给了组件时，才轮到 `bk captcha -p <profile> solve --type cloudflare --proxy <公网代理>`（要扣 YesCaptcha 点数）。

**反例（别做）**：同一 profile 上 `wait 4s → snap → goto → wait → solve` 连续折腾 6–8 轮。实测这样白烧 2 分钟以上，而新 profile 12 秒就过了。

## 2. 数据提取：接口优先，DOM 兜底

- 要「全量列表 / 价格 / 配置」这类结构化数据时，先翻 `netlog`：`bk netlog -p <profile> --resource-type xhr --filter api`（或 `--filter pricing`），找到 JSON 接口后在页面上下文里调：
  ```js
  // fetch-json.js
  async () => {
    const r = await fetch('/api/xxx', { credentials: 'include', headers: { Accept: 'application/json' } });
    const j = await r.json();
    window.__tmp = j;
    return { status: r.status, keys: Object.keys(j || {}), count: Array.isArray(j) ? j.length : undefined };
  }
  ```
  然后 `bk eval -p <profile> "window.__tmp"` 取结果（或直接 `curl`+ 导出的 cookies 读）。
- 页面只渲染第一页（"第 1 / 2 页"）时，不要猜 `?page=2` 这类查询参数——SPA 常见是不认的。要么找接口，要么用快照定位"下一页"按钮点一次。
- 页面 fetch 如果被「App 自己挂的鉴权头」拦住（返回 AUTH_UNAUTHORIZED / 401，而 cookie 看起来是带着的）：不要在页面里逆向它的请求签名，直接走 UI 操作，或接受"需要登录态接口拿不到"的限制并说明。

## 3. Windows 命令行 + `bk.cmd` 的转义坑（根因与根治）

- `bk.cmd` 是 `.cmd` 批处理，PowerShell 传参给 `.cmd` 时，**不含空格**的实参不会被 PowerShell 额外加引号，于是 `cmd.exe` 会把 `(` `)` `|` `&` `<` `>` 当自己的语法吃掉。症状：
  `SyntaxError: missing ) after argument list`、`The system cannot find the path specified`、脚本被截断。
- **根治**：脚本含上述字符、或超过一两行 → 写进文件，用 `bk eval -p X --file script.js`（`--file -` 从 stdin 读）。
  内置片段目录：`snippets\`（如 `dump-page-secrets.js`）。
- v1.5.2 起，`bk eval` 遇到 JS 语法类错误会在返回里自带 `hint`（直接提示改用 `--file`）——看到 `hint` 照做即可，不用去翻文档。
- 一定要裸传时：整体加双引号，并在符号前后留空格（如 `"() => (arr || []) .length"`）——这只是权宜，`--file` 才是正解。
- PowerShell 读 JSON 输出后做字符串切片前先判长度/空值，否则 `Substring` 会越界；大输出落盘再 `Read`。

## 4. 页面里的密钥 / 令牌 / 一次性值

按性价比排序：
1. **DOM 内值**：很多"掩码显示 + 复制按钮"的 key，页面上某个 input/textarea 的 `value` 已是完整值。`bk eval --file snippets\dump-page-secrets.js` 一次列出所有 input/textarea 值、`data-clipboard-text`/`data-copy` 属性、正文里的 `sk-…`/JWT 形态。
2. **网络响应**：`netlog` 里找返回 key 的响应（netlog 只记元数据不记 body；找不到就回去看接口）。
3. **官方导出/下载入口**：`bk downloads --wait 10` 拿落盘文件。
4. **不要**：读系统剪贴板（`Get-Clipboard` 常为空；`navigator.clipboard.readText()` 被浏览器以「Document is not focused / 缺少用户手势」拒绝）；自造 XHR/fetch 钩子从头逆向（App 可能在更底层加头，钩子抓不到）。
5. **止损**：2 步内拿不到 → 直接请用户在控制台手动复制，把结果写进交付说明里；别把"顺手验证"当主线。

## 5. 止损与汇报

- 非用户明确要求的"加分项"（顺手建个 key、顺便测个调用、顺便截个图）最多 1–2 步预算；卡住就停，并在一句话里说明"没做/没拿到 + 需要你做什么"。
- 主线是「用户问的问题」：先把可验证的事实答完整，再考虑锦上添花。
- 如果某个环节确实慢了，复盘时按"环境摩擦 / 自造绕路 / 自身失误"三类说清楚，并落成上面的规则或工具改动，而不是只说"下次注意"。