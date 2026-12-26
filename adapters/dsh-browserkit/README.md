# dsh-browserkit

DeepSeek Harness (DSH) Cordis plugin that exposes a minimal browserkit toolset over the local browserkit daemon HTTP API:

- `bk_open` → `POST /open`
- `bk_snap` → `POST /action` (`action: "snapshot"`)
- `bk_close` → `POST /close`

Requires a **running** browserkit daemon (`bk status` / `python -m browserkit.daemon`). The plugin never starts or stops the daemon, never uploads data, and only talks to a loopback `baseUrl`.

完整接入说明（含 MCP 备选方案、配置覆盖、错误契约与验证记录）见 [`docs/DSH.md`](../../docs/DSH.md)。

## Build & test

```powershell
cd adapters\dsh-browserkit
pnpm install
pnpm run build
pnpm test
```

- `test/unit.test.mjs`: 11 tests against a local stub daemon (registration, validation, payload mapping, token rotation, error normalization, timeout, abort).
- `test/integration.dsh.test.mjs`: 2 tests mounting the built plugin into the real `@deepseek-ai/cordis` Context with real DSH `ToolsService` + `NativeToolRegistry`, executing through `ctx.tools.execute`, rotating the token file, and checking unload cleanup.
- Also verified against a real browserkit 1.27.0 daemon (`bk_open → bk_snap → bk_close` on example.com), and installed/booted through the DSH 0.3.0-rc.5 CLI (`dsh plugin --profile web add`, `--dump-config`, Web profile listening on `127.0.0.1:3080`).

Tested with DSH `0.3.0-rc.5`, Cordis `4.2.1`, Node `22.23.2` (DSH itself declares Node `^24.22.3`; Node 24 is recommended in production).

## Install into DSH

```powershell
dsh plugin --profile web add D:\repos\browserkit\adapters\dsh-browserkit
```

Then override config in the profile's `cordis.patch.yml` (or a `--patch` file):

```yaml
- id: dsh-browserkit
  config:
    baseUrl: http://127.0.0.1:8765
    tokenFile: D:/repos/browserkit/data/daemon.token
    profile: default
    timeoutMs: 120000
```

| Key | Default | Notes |
|---|---|---|
| `baseUrl` | `http://127.0.0.1:8765` | `http(s)` loopback origin only (`127.0.0.1` / `localhost` / `[::1]` / `::1`); no credentials, path, query or hash. |
| `tokenFile` | `data/daemon.token` | Use an **absolute path**: relative paths resolve against the DSH process cwd. Re-read and trimmed before every request, so daemon token rotation needs no DSH restart. |
| `profile` | `default` | browserkit profile used when a tool call omits `profile`. |
| `timeoutMs` | `120000` | Per-request HTTP timeout; tool timeout is this plus 5s. |

## Tools

| Tool | Optional parameters | Notes |
|---|---|---|
| `bk_open` | `profile`, `url`, `engine` (`camoufox` \| `chromium`), `headless`, `ephemeral` | Non-ephemeral calls always send `profile` (argument or configured default). `ephemeral: true` sends `profile` only when explicitly passed, plus `ephemeral: true`. |
| `bk_snap` | `profile`, `max_refs`, `max_text`, `include_text`, `text_offset` | Sends `{ profile, action: "snapshot", ...provided fields }`. |
| `bk_close` | `profile`, `force` | Sends `force: true` only when requested; stage protections stay on by default. |

Each tool returns the daemon's original JSON as a single text content block; on success `result.value` equals the parsed JSON. Registration is bound to the Cordis Fiber and disappears on dispose.

## Error contract

browserkit errors (`ok: false`, `code`, `hint`, `next_action`, `retryable` — e.g. `UNAUTHORIZED`, `SESSION_PENDING`, `PROXY_UNREACHABLE`) are passed through unchanged. Adapter-level failures use the same shape:

| `code` | When | `retryable` |
|---|---|---|
| `ADAPTER_TOKEN_UNAVAILABLE` | token file missing, unreadable or empty (no network request is made) | `true` |
| `ADAPTER_DAEMON_UNREACHABLE` | connection refused, DNS/socket failure, timeout, or aborted by system; `hint` says the daemon is not auto-started and timeout includes ms | `true` |
| `ADAPTER_BAD_RESPONSE` | HTTP 200 with non-JSON / non-object body | `false` |
| `ADAPTER_HTTP_ERROR` | non-2xx with non-object body; `hint` includes status | `true` for 5xx / 429, otherwise `false` |

Caller cancellation via `exec.signal` propagates as `AbortError`. Errors never include the token, stack traces or raw response bodies.

## Security & scope

- Loopback-only `baseUrl`; token comes solely from `tokenFile` and is sent only as `X-BK-Token` to that loopback origin.
- No daemon lifecycle management, no telemetry, no remote fetch.
- The plugin only forwards browser actions. It does not bypass login, CAPTCHA, access controls, paywalls, risk controls or rate limits, and makes no guarantee of 100% protection. Use responsibly and in compliance with applicable laws and site terms.

## License

MIT