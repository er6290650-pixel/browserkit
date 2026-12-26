/**
 * dsh-browserkit — a Cordis plugin for DeepSeek Harness (DSH).
 *
 * Registers only three tools (bk_open, bk_snap, bk_close) against an already
 * running local browserkit daemon. Disposal of the plugin fiber unregisters all
 * three tools through DSH's effect-scoped tool registry.
 */
import type { Context } from '@deepseek-ai/cordis'
import { Config, resolveConfig, type Config as AdapterConfig } from './config.js'
import { createBrowserkitTools } from './tools.js'

export const name = 'dsh-browserkit'
export const inject = ['tools']

export { Config, resolveConfig } from './config.js'
export type { Config as BrowserkitAdapterConfig } from './config.js'

export function apply(ctx: Context, config: AdapterConfig): void {
  const resolved = resolveConfig(config)
  for (const tool of createBrowserkitTools(resolved)) {
    ctx.tools.register(tool)
  }
}