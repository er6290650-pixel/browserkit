import { Service, type Context, type Fiber } from '@deepseek-ai/cordis'

export interface SettingsDescriptor {
  ns: string
  autoGenerate: boolean
  schema: { uid?: string }
  value: unknown
  revision: number
  base?: unknown
  user?: unknown
  applies: 'live'
  secrets?: { path: string[]; set: boolean }[]
}

interface SettingsEntry {
  ns: string
  value: Record<string, unknown>
  user: Record<string, unknown>
  revision: number
  schema: { uid?: string }
}

function isPlainObject(value: unknown): value is Record<string, unknown> {
  if (typeof value !== 'object' || value === null || Array.isArray(value)) return false
  const proto: unknown = Object.getPrototypeOf(value)
  return proto === Object.prototype || proto === null
}

function cloneJson(value: unknown): unknown {
  if (value === undefined) return undefined
  const text = JSON.stringify(value)
  if (text === undefined) throw new TypeError('settings value is not JSON-serializable')
  return JSON.parse(text) as unknown
}

function assertJsonValue(value: unknown, path: string): void {
  if (value === null || typeof value === 'string' || typeof value === 'boolean') return
  if (typeof value === 'number') {
    if (!Number.isFinite(value)) throw new TypeError(`settings value at ${path} must be finite`)
    return
  }
  if (Array.isArray(value)) {
    value.forEach((item, index) => assertJsonValue(item, `${path}[${index}]`))
    return
  }
  if (isPlainObject(value)) {
    for (const [key, item] of Object.entries(value)) {
      if (item !== undefined) assertJsonValue(item, `${path}.${key}`)
    }
    return
  }
  throw new TypeError(`settings value at ${path} is not JSON data`)
}

function setPath(root: Record<string, unknown>, path: readonly string[], value: unknown): Record<string, unknown> {
  if (path.length === 0) {
    if (!isPlainObject(value)) throw new TypeError('settings root must be a plain object')
    return cloneJson(value) as Record<string, unknown>
  }
  const [head, ...rest] = path
  const next = { ...root }
  if (rest.length === 0) {
    if (value === undefined) Reflect.deleteProperty(next, head)
    else next[head] = cloneJson(value)
    return next
  }
  const existing = next[head]
  const child = isPlainObject(existing) ? existing : {}
  next[head] = setPath(child, rest, value)
  return next
}

function unsetPath(root: Record<string, unknown>, path: readonly string[]): Record<string, unknown> {
  if (path.length === 0) return {}
  const [head, ...rest] = path
  if (!Object.hasOwn(root, head)) return { ...root }
  const next = { ...root }
  if (rest.length === 0) {
    Reflect.deleteProperty(next, head)
    return next
  }
  const existing = next[head]
  if (isPlainObject(existing)) next[head] = unsetPath(existing, rest)
  return next
}

function conflictError(ns: string, expected: number, actual: number): Error {
  const error = new Error(`settings namespace "${ns}" changed since it was read (expected revision ${expected}, now ${actual})`)
  error.name = 'SettingsConflictError'
  Object.assign(error, { code: 'SETTINGS_CONFLICT', expected, actual })
  return error
}

/**
 * Minimal in-memory `ctx.settings` implementation for the headless host.
 *
 * The official @deepseek-ai/dsh-settings package depends on a profile
 * config-editor and Loader document. This sidecar does not own a profile, so
 * we expose the same read/write surface over session-local namespaces. Writes
 * are intentionally ephemeral; plugins that only require the service to be
 * present (e.g. dsh-free-search) can activate and take over web providers.
 */
export class HeadlessSettingsService extends Service {
  readonly writable = true
  private readonly entries = new Map<string, SettingsEntry>()
  private readonly presentations = new Map<Fiber, { auto?: boolean }>()

  constructor(ctx: Context) {
    super(ctx, 'settings')
  }

  registerNamespace(ns: string, initial: Record<string, unknown> = {}): void {
    if (this.entries.has(ns)) return
    const value = cloneJson(initial) as Record<string, unknown>
    this.entries.set(ns, { ns, value, user: {}, revision: 0, schema: { uid: ns } })
  }

  getNamespaceValue(ns: string): Record<string, unknown> | undefined {
    const entry = this.entries.get(ns)
    return entry ? cloneJson(entry.value) as Record<string, unknown> : undefined
  }

  configure(presentation: { auto?: boolean }, owner?: Fiber): () => void {
    const fiber = owner ?? (this.ctx as unknown as { fiber?: Fiber }).fiber
    if (fiber === undefined) return () => {}
    if (this.presentations.has(fiber)) {
      throw new Error('Settings presentation is already configured for this plugin instance')
    }
    const policy = { ...presentation }
    this.presentations.set(fiber, policy)
    return () => {
      if (this.presentations.get(fiber) === policy) this.presentations.delete(fiber)
    }
  }

  describe(options?: { redactSecrets?: boolean }): SettingsDescriptor[] {
    return [...this.entries.values()].map((entry) => ({
      ns: entry.ns,
      autoGenerate: true,
      schema: { uid: entry.schema.uid },
      value: cloneJson(entry.value),
      revision: entry.revision,
      base: {},
      user: cloneJson(entry.user),
      applies: 'live' as const,
      ...(options?.redactSecrets ? { secrets: [] } : {}),
    }))
  }

  async update(ns: string, patch: object, expectedRevision?: number): Promise<void> {
    if (!isPlainObject(patch)) throw new TypeError('settings update requires a plain object')
    await this.write(ns, (current) => ({ ...current, ...cloneJson(patch) as Record<string, unknown> }), expectedRevision)
  }

  async replace(ns: string, section: object, expectedRevision?: number): Promise<void> {
    if (!isPlainObject(section)) throw new TypeError('settings replace requires a plain object')
    await this.write(ns, () => cloneJson(section) as Record<string, unknown>, expectedRevision)
  }

  async mutate(
    ns: string,
    ops: readonly { op: string; path: readonly string[]; value?: unknown }[],
    expectedRevision?: number,
  ): Promise<void> {
    if (!Array.isArray(ops)) throw new TypeError('settings mutate requires an ops array')
    for (const op of ops) {
      if (!op || typeof op !== 'object' || typeof op.op !== 'string' || !Array.isArray(op.path)) {
        throw new TypeError('malformed settings path operation')
      }
      if (op.op === 'set') assertJsonValue(op.value, op.path.join('.'))
      else if (op.op !== 'unset') throw new TypeError(`unknown settings path operation "${op.op}"`)
    }
    await this.write(ns, (current) => {
      let next = current
      for (const op of ops) {
        next = op.op === 'set' ? setPath(next, op.path, op.value) : unsetPath(next, op.path)
      }
      return next
    }, expectedRevision)
  }

  private async write(
    ns: string,
    change: (current: Record<string, unknown>, user: Record<string, unknown>) => Record<string, unknown>,
    expectedRevision?: number,
  ): Promise<void> {
    const entry = this.entries.get(ns)
    if (!entry) throw new Error(`No configurable plugin entry "${ns}"`)
    if (expectedRevision !== undefined && entry.revision !== expectedRevision) {
      throw conflictError(ns, expectedRevision, entry.revision)
    }
    const next = cloneJson(change(entry.value, entry.user)) as Record<string, unknown>
    if (!isPlainObject(next)) throw new TypeError('settings root must be a plain object')
    entry.value = next
    entry.user = cloneJson({ ...entry.user, ...next }) as Record<string, unknown>
    entry.revision += 1
    ;(this.ctx as unknown as { emit(name: string, ...args: unknown[]): void }).emit(
      'settings/document-updated',
      ns,
      entry.revision,
    )
  }
}

declare module '@deepseek-ai/cordis' {
  interface Context {
    settings: HeadlessSettingsService
  }
}
