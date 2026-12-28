/** Official DSH runtime packages used in the headless host. */
import type { Context } from '@deepseek-ai/cordis'

export const DSH_RUNTIME_VERSION = '0.3.0-rc.5'

export const CORE_SERVICES = ['tools', 'systemPrompt', 'sessionProjections', 'logger'] as const

/** Human-readable list of service names provided by this headless host. */
export function describeHostServices(options: { fs?: boolean; web?: boolean; settings?: boolean }): string[] {
  const services: string[] = [...CORE_SERVICES]
  if (options.fs !== false) services.push('fs')
  if (options.web !== false) services.push('web')
  if (options.settings !== false) services.push('settings')
  return services
}

// Keep the Context import meaningful for type-only consumers.
export type HostContext = Context