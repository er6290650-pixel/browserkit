/**
 * Thin HTTP client for an already-running browserkit daemon.
 *
 * Design constraints:
 * - Never starts/stops the user's daemon; only talks to the configured loopback origin.
 * - Reads the token file freshly for every request so daemon token rotation works
 *   without restarting DSH.
 * - Never includes the token, raw exception stacks or raw response bodies in errors.
 */
import { readFile } from 'node:fs/promises'
import type { JsonValue } from '@deepseek-ai/dsh-util-values'
import type { ResolvedConfig } from './config.js'

export const CODES = {
  unreachable: 'ADAPTER_DAEMON_UNREACHABLE',
  tokenUnavailable: 'ADAPTER_TOKEN_UNAVAILABLE',
  badResponse: 'ADAPTER_BAD_RESPONSE',
  httpError: 'ADAPTER_HTTP_ERROR',
} as const

function failure(code: string, hint: string, retryable: boolean): JsonValue {
  return { ok: false, code, hint, retryable }
}

function isPlainObject(value: unknown): value is Record<string, JsonValue> {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

export async function postDaemon(
  config: ResolvedConfig,
  path: '/open' | '/action' | '/close',
  payload: Record<string, unknown>,
  signal: AbortSignal,
): Promise<JsonValue> {
  if (signal.aborted) {
    throw signal.reason ?? new DOMException('The operation was aborted', 'AbortError')
  }

  let token: string
  try {
    token = (await readFile(config.tokenFile, 'utf8')).trim()
  } catch {
    return failure(
      CODES.tokenUnavailable,
      '无法读取 browserkit daemon token 文件；请确认 tokenFile 指向 browserkit 的 data/daemon.token',
      true,
    )
  }
  if (!token) {
    return failure(
      CODES.tokenUnavailable,
      'browserkit daemon token 文件为空；请等待 daemon 完成启动后重试',
      true,
    )
  }

  const controller = new AbortController()
  let timedOut = false
  const onCallerAbort = () => controller.abort(signal.reason)
  signal.addEventListener('abort', onCallerAbort, { once: true })
  const timer = setTimeout(() => {
    timedOut = true
    controller.abort(new DOMException('Request timed out', 'TimeoutError'))
  }, config.timeoutMs)

  try {
    let response: Response
    try {
      response = await fetch(config.baseUrl + path, {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
          'X-BK-Token': token,
        },
        body: JSON.stringify(payload),
        signal: controller.signal,
      })
    } catch {
      if (signal.aborted) {
        throw signal.reason ?? new DOMException('The operation was aborted', 'AbortError')
      }
      if (timedOut) {
        return failure(
          CODES.unreachable,
          `连接 browserkit daemon 超时（${config.timeoutMs} ms）；请确认 daemon 仍在运行（本插件不会自动启停 daemon）`,
          true,
        )
      }
      return failure(
        CODES.unreachable,
        `无法连接 browserkit daemon（${config.baseUrl}）；请确认 daemon 已启动（本插件不会自动启停 daemon）`,
        true,
      )
    }

    let text: string
    try {
      text = await response.text()
    } catch {
      if (signal.aborted) {
        throw signal.reason ?? new DOMException('The operation was aborted', 'AbortError')
      }
      return failure(
        timedOut ? CODES.unreachable : CODES.badResponse,
        timedOut ? `读取 browserkit daemon 响应超时（${config.timeoutMs} ms）` : '读取 browserkit daemon 响应失败',
        true,
      )
    }

    let parsed: unknown
    let parsedOk = false
    try {
      parsed = JSON.parse(text)
      parsedOk = true
    } catch {
      parsedOk = false
    }

    if (!response.ok) {
      // browserkit's own 401/403/4xx bodies already carry {ok:false, code, hint, ...};
      // keep them verbatim so the model sees the real UNAUTHORIZED / FORBIDDEN_* contract.
      if (parsedOk && isPlainObject(parsed)) return parsed
      return failure(
        CODES.httpError,
        `browserkit daemon 返回 HTTP ${response.status}`,
        response.status >= 500 || response.status === 429,
      )
    }
    if (!parsedOk || !isPlainObject(parsed)) {
      return failure(
        CODES.badResponse,
        'browserkit daemon 返回了非对象 JSON 响应',
        true,
      )
    }
    return parsed
  } finally {
    clearTimeout(timer)
    signal.removeEventListener('abort', onCallerAbort)
  }
}