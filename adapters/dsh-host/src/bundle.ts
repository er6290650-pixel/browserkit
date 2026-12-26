/** Read a DSH bundle package: package.json dsh.bundle.patch -> inserted Cordis rows. */
import { readFile } from 'node:fs/promises'
import { createRequire } from 'node:module'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { parse } from 'yaml'

export interface BundleRow {
  id: string
  name: string
  config?: Record<string, unknown>
  disabled?: boolean
}

export interface BundleManifest {
  packageName: string
  version?: string
  packageRoot: string
  patchPath: string
  rows: BundleRow[]
}

export class BundleError extends Error {
  readonly code: string
  constructor(code: string, message: string) {
    super(message)
    this.name = 'BundleError'
    this.code = code
  }
}

const requireFromHost = createRequire(import.meta.url)

async function readJson(file: string): Promise<Record<string, unknown>> {
  return JSON.parse(await readFile(file, 'utf8')) as Record<string, unknown>
}

async function findPackageRoot(spec: string): Promise<string> {
  // Fast path: most DSH plugins export ./package.json.
  try {
    return path.dirname(requireFromHost.resolve(`${spec}/package.json`))
  } catch {
    // Fall through to entry resolution.
  }

  let entry: string
  try {
    entry = String((import.meta as unknown as { resolve(id: string): string }).resolve(spec))
  } catch (error) {
    throw new BundleError('PLUGIN_NOT_FOUND', `cannot resolve plugin package "${spec}": ${errorMessage(error)}`)
  }
  if (!entry.startsWith('file:')) {
    throw new BundleError('PLUGIN_NOT_FOUND', `plugin "${spec}" did not resolve to a local file entry (${entry})`)
  }
  let dir = path.dirname(fileURLToPath(entry))
  for (let depth = 0; depth < 40; depth += 1) {
    const pkgPath = path.join(dir, 'package.json')
    try {
      const pkg = await readJson(pkgPath)
      if (pkg.name === spec) return dir
    } catch {
      // Keep walking up.
    }
    const parent = path.dirname(dir)
    if (parent === dir) break
    dir = parent
  }
  throw new BundleError('PLUGIN_NOT_FOUND', `could not locate package.json for "${spec}"`)
}

function errorMessage(error: unknown): string {
  return error instanceof Error ? error.message : String(error)
}

/** Extract inserted rows from a DSH cordis.patch.yml document (array of patch operations). */
export function extractRows(document: unknown, defaultName: string): BundleRow[] {
  if (!Array.isArray(document)) {
    throw new BundleError('INVALID_PATCH', 'bundle patch must be a top-level YAML array')
  }
  const rows: BundleRow[] = []
  let index = 0
  for (const op of document) {
    if (!op || typeof op !== 'object') continue
    const record = op as Record<string, unknown>
    const candidates: unknown[] = Array.isArray(record.insert)
      ? record.insert
      : (typeof record.id === 'string' && typeof record.name === 'string' ? [record] : [])
    for (const raw of candidates) {
      if (!raw || typeof raw !== 'object') continue
      const row = raw as Record<string, unknown>
      index += 1
      const name = typeof row.name === 'string' && row.name.trim() ? row.name.trim() : defaultName
      const id = typeof row.id === 'string' && row.id.trim() ? row.id.trim() : `${defaultName}:${index}`
      const config = row.config && typeof row.config === 'object' && !Array.isArray(row.config)
        ? row.config as Record<string, unknown>
        : undefined
      rows.push({ id, name, config, disabled: row.disabled === true })
    }
  }
  return rows
}

/** Resolve an installed DSH bundle package and parse its patch layer. */
export async function readBundle(spec: string): Promise<BundleManifest> {
  const packageRoot = await findPackageRoot(spec)
  const pkg = await readJson(path.join(packageRoot, 'package.json'))
  const dsh = pkg.dsh as Record<string, unknown> | undefined
  const bundle = dsh?.bundle as Record<string, unknown> | undefined
  const patchField = bundle?.patch
  if (typeof patchField !== 'string' || !patchField.trim()) {
    throw new BundleError('NO_BUNDLE_PATCH', `package "${spec}" does not declare dsh.bundle.patch`)
  }
  const patchPath = path.resolve(packageRoot, patchField)
  let text: string
  try {
    text = await readFile(patchPath, 'utf8')
  } catch (error) {
    throw new BundleError('PATCH_NOT_READABLE', `cannot read patch ${patchPath}: ${errorMessage(error)}`)
  }
  let document: unknown
  try {
    document = parse(text)
  } catch (error) {
    throw new BundleError('INVALID_PATCH', `cannot parse patch ${patchPath}: ${errorMessage(error)}`)
  }
  const rows = extractRows(document, spec)
  return {
    packageName: typeof pkg.name === 'string' ? pkg.name : spec,
    version: typeof pkg.version === 'string' ? pkg.version : undefined,
    packageRoot,
    patchPath,
    rows,
  }
}