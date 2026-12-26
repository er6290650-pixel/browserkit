#!/usr/bin/env node
/**
 * Static compatibility scanner for npm-published DSH plugins.
 *
 * It only downloads package metadata and tarballs, parses package.json /
 * cordis.patch.yml / JS source text, and NEVER imports or executes plugin code.
 *
 * Usage:
 *   node scripts/scan-registry.mjs --top 1000 --out compat/scan.json --out-md compat/scan.md
 */
import fs from 'node:fs/promises'
import path from 'node:path'
import os from 'node:os'
import zlib from 'node:zlib'
import crypto from 'node:crypto'
import { parse as parseYaml } from 'yaml'
import { extractRows } from '../lib/bundle.js'

const BASE_SERVICES = new Set(['tools', 'systemPrompt', 'sessionProjections', 'logger', 'fs', 'web'])
const AFTER_SETTINGS_SERVICES = new Set([...BASE_SERVICES, 'settings'])
const KNOWN_SERVICES = new Set([
  'tools', 'systemPrompt', 'sessionProjections', 'sessionPersistence', 'sessions', 'session',
  'agents', 'agent', 'fs', 'web', 'settings', 'shell', 'commands', 'llm', 'sandbox', 'logger',
  'storage', 'auth', 'client', 'workspace', 'skills', 'skill', 'mcp', 'telemetry', 'config',
  'permissions', 'attachments', 'tasks', 'jobs', 'timers', 'ui', 'theme', 'i18n', 'locale',
  'notification', 'search', 'connection', 'remote', 'terminal', 'browser', 'media', 'images',
  'database', 'cache', 'events', 'policy', 'clock', 'runtime', 'paths', 'bridge', 'computer',
  'desktop', 'documents', 'files', 'process', 'providers', 'registry', 'app', 'env', 'mobile',
])
const SOURCE_FILE_RE = /\.(?:[cm]?js|jsx|tsx?)$/i
const CLASSIFIED_BUNDLE_STATUSES = new Set(['compatible_now', 'compatible_after_settings', 'needs_services', 'needs_external_rows'])
const RELATIVE_IMPORT_RE = /(?:from\s*|import\s*\(\s*|require\s*\(\s*|import\s*)['"](\.{1,2}\/[^'"]+)['"]/g

function parseCli(argv) {
  const out = { _: [] }
  for (let i = 0; i < argv.length; i += 1) {
    const arg = argv[i]
    if (!arg.startsWith('--')) {
      out._.push(arg)
      continue
    }
    const eq = arg.indexOf('=')
    if (eq > 2) {
      out[arg.slice(2, eq)] = arg.slice(eq + 1)
      continue
    }
    const key = arg.slice(2)
    const next = argv[i + 1]
    if (next !== undefined && !next.startsWith('--')) {
      out[key] = next
      i += 1
    } else {
      out[key] = true
    }
  }
  return out
}

function toInt(value, fallback) {
  const n = Number(value)
  return Number.isFinite(n) && n > 0 ? Math.floor(n) : fallback
}

const cli = parseCli(process.argv.slice(2))
const query = typeof cli.query === 'string' ? cli.query : 'keywords:dsh-plugin'
const top = toInt(cli.top, 1000)
const pageSize = Math.min(250, Math.max(1, toInt(cli['page-size'], 250)))
const concurrency = Math.max(1, toInt(cli.concurrency, 12))
const tarballLimit = Math.max(64 * 1024, toInt(cli['tarball-limit'], 5 * 1024 * 1024))
const cacheDir = path.resolve(typeof cli['cache-dir'] === 'string' ? cli['cache-dir'] : path.join(os.tmpdir(), 'dsh-host-registry-scan-cache'))
const outJson = typeof cli.out === 'string' ? path.resolve(cli.out) : null
const outMd = typeof cli['out-md'] === 'string' ? path.resolve(cli['out-md']) : null
const metadataOnly = cli['metadata-only'] === true
const hash = (text) => crypto.createHash('sha1').update(text).digest('hex').slice(0, 16)
const sleep = (ms) => new Promise(resolve => setTimeout(resolve, ms))
const log = (...args) => console.error('[scan]', ...args)

async function fetchBuffer(url, { cacheKey, timeoutMs = 45000, maxBytes = Infinity } = {}) {
  const cachePath = cacheKey ? path.join(cacheDir, cacheKey) : null
  if (cachePath) {
    try {
      const cached = await fs.readFile(cachePath)
      if (cached.length > 0) return cached
    } catch { /* cache miss */ }
  }
  let lastError
  for (let attempt = 1; attempt <= 3; attempt += 1) {
    try {
      const response = await fetch(url, {
        headers: { 'user-agent': 'dsh-host-static-scanner/0.1', accept: '*/*' },
        signal: AbortSignal.timeout(timeoutMs),
      })
      if (response.status === 404) {
        const error = new Error('HTTP 404')
        error.httpStatus = 404
        throw error
      }
      if (!response.ok) throw new Error(`HTTP ${response.status}`)
      const declaredLength = Number(response.headers.get('content-length'))
      if (Number.isFinite(declaredLength) && declaredLength > maxBytes) {
        const error = new Error(`content-length ${declaredLength} exceeds limit ${maxBytes}`)
        error.code = 'OVERSIZED'
        throw error
      }
      const buffer = Buffer.from(await response.arrayBuffer())
      if (buffer.length > maxBytes) {
        const error = new Error(`body ${buffer.length} exceeds limit ${maxBytes}`)
        error.code = 'OVERSIZED'
        throw error
      }
      if (cachePath) await fs.writeFile(cachePath, buffer)
      return buffer
    } catch (error) {
      lastError = error
      if (error?.httpStatus === 404 || error?.code === 'OVERSIZED') break
      await sleep(200 * attempt)
    }
  }
  throw lastError
}

async function fetchJson(url, cacheKey) {
  const buffer = await fetchBuffer(url, { cacheKey })
  return JSON.parse(buffer.toString('utf8'))
}

async function mapLimit(items, limit, fn) {
  const results = new Array(items.length)
  let cursor = 0
  const workers = Array.from({ length: Math.min(limit, items.length) }, async () => {
    while (true) {
      const index = cursor
      cursor += 1
      if (index >= items.length) return
      try {
        results[index] = await fn(items[index], index)
      } catch (error) {
        results[index] = { error: error instanceof Error ? error.message : String(error), index }
      }
    }
  })
  await Promise.all(workers)
  return results
}

function readTarString(header, start, length) {
  let end = start
  while (end < start + length && header[end] !== 0) end += 1
  return header.toString('utf8', start, end)
}

function extractTarball(gzBuffer) {
  const tar = zlib.gunzipSync(gzBuffer, { maxOutputLength: 32 * 1024 * 1024 })
  const files = new Map()
  let offset = 0
  while (offset + 512 <= tar.length) {
    const header = tar.subarray(offset, offset + 512)
    let allZero = true
    for (let i = 0; i < 512; i += 1) {
      if (header[i] !== 0) { allZero = false; break }
    }
    if (allZero) break
    const name = readTarString(header, 0, 100)
    const prefix = readTarString(header, 345, 155)
    const fullName = prefix ? `${prefix}/${name}` : name
    const size = parseInt(readTarString(header, 124, 12).trim() || '0', 8)
    const type = String.fromCharCode(header[156] || 48)
    if (!Number.isFinite(size) || size < 0) break
    const dataStart = offset + 512
    if ((type === '0' || type === '7') && dataStart + size <= tar.length) {
      const normalized = fullName.replace(/^\.?\//, '').replace(/^package\//, '')
      if (normalized && !normalized.split('/').includes('..')) {
        files.set(normalized, tar.subarray(dataStart, dataStart + size))
      }
    }
    offset = dataStart + Math.ceil(size / 512) * 512
  }
  return files
}

function stringLiterals(snippet) {
  return [...snippet.matchAll(/['"`]([A-Za-z_$][\w$-]{0,48})['"`]/g)].map(match => match[1])
}

function resolveConditional(value) {
  if (typeof value === 'string') return value
  if (Array.isArray(value)) {
    for (const item of value) {
      const resolved = resolveConditional(item)
      if (resolved) return resolved
    }
    return null
  }
  if (value && typeof value === 'object') {
    for (const key of ['default', 'import', 'node', 'require', 'module']) {
      if (Object.prototype.hasOwnProperty.call(value, key)) {
        const resolved = resolveConditional(value[key])
        if (resolved) return resolved
      }
    }
  }
  return null
}

function rootEntryPath(manifest) {
  const exported = manifest.exports
  if (typeof exported === 'string') return exported.replace(/^\.\//, '')
  if (exported && typeof exported === 'object' && !Array.isArray(exported)) {
    if (Object.prototype.hasOwnProperty.call(exported, '.')) {
      const resolved = resolveConditional(exported['.'])
      if (resolved) return resolved.replace(/^\.\//, '')
    }
  }
  return (typeof manifest.main === 'string' && manifest.main.trim() ? manifest.main.trim() : 'index.js').replace(/^\.\//, '')
}

function moduleCandidates(relPath) {
  const clean = path.posix.normalize(relPath).replace(/^\/+/, '')
  if (!clean || clean.startsWith('..') || clean.split('/').includes('..')) return []
  const candidates = [clean]
  if (!/\.[A-Za-z0-9]+$/.test(clean)) {
    candidates.push(`${clean}.js`, `${clean}.mjs`, `${clean}.cjs`, `${clean}.ts`, `${clean}.tsx`)
    candidates.push(`${clean}/index.js`, `${clean}/index.mjs`, `${clean}/index.cjs`)
  } else if (clean.endsWith('.js')) {
    candidates.push(`${clean.slice(0, -3)}.ts`)
  }
  return [...new Set(candidates)]
}

function pickModuleFile(files, relPath) {
  return moduleCandidates(relPath).find(candidate => files.has(candidate)) ?? null
}

function rootEntryCandidates(manifest) {
  const candidates = []
  for (const base of [rootEntryPath(manifest), 'lib/index.js', 'dist/index.js', 'index.js', 'src/index.ts']) {
    for (const candidate of moduleCandidates(base)) {
      if (!candidates.includes(candidate)) candidates.push(candidate)
    }
  }
  return candidates
}

function isSelfRowName(rowName, packageName) {
  return rowName === packageName || rowName.startsWith(`${packageName}/`) || rowName.startsWith('./') || rowName.startsWith('../')
}

/**
 * Follow only the server entry module graph (root export + relative imports).
 * Client UI entries such as lib/client.js declare unrelated services like slots/locale.
 */
function collectModuleGraph(files, manifest, extraEntries = []) {
  const preferred = [...extraEntries, ...rootEntryCandidates(manifest)]
  let entry = null
  for (const candidate of preferred) {
    entry = pickModuleFile(files, candidate)
    if (entry) break
  }
  if (!entry) return []
  const seen = new Set()
  const queue = [entry]
  while (queue.length > 0 && seen.size < 60) {
    const current = queue.shift()
    if (seen.has(current)) continue
    seen.add(current)
    const buffer = files.get(current)
    if (!buffer || buffer.length > 1_500_000) continue
    const text = buffer.toString('utf8')
    if (text.includes('\u0000')) continue
    const directory = path.posix.dirname(current)
    for (const match of text.matchAll(RELATIVE_IMPORT_RE)) {
      const specifier = match[1]
      const resolved = pickModuleFile(files, path.posix.join(directory, specifier))
      if (resolved && !seen.has(resolved)) queue.push(resolved)
    }
  }
  return [...seen]
}

async function fetchCdnFile(name, version, relPath) {
  const clean = path.posix.normalize(relPath).replace(/^\/+/, '')
  if (!clean || clean.split('/').includes('..')) return null
  const cacheKey = `cdn-${hash(`${name}@${version}:${clean}`)}.bin`
  const namePath = name.split('/').map(encodeURIComponent).join('/')
  const versionPath = encodeURIComponent(version)
  const filePath = clean.split('/').map(encodeURIComponent).join('/')
  const urls = [
    `https://unpkg.com/${namePath}@${versionPath}/${filePath}`,
    `https://cdn.jsdelivr.net/npm/${namePath}@${versionPath}/${filePath}`,
  ]
  for (const url of urls) {
    try {
      return await fetchBuffer(url, { cacheKey, timeoutMs: 30000, maxBytes: 1_500_000 })
    } catch { /* try next CDN */ }
  }
  return null
}

/** Fallback for huge tarballs: fetch only patch + server entry module graph from CDN. */
async function fetchViaCdn(name, version, manifest, patchRel, extraEntries = []) {
  const files = new Map()
  const requested = new Set()
  async function get(rel) {
    const clean = path.posix.normalize(rel).replace(/^\/+/, '')
    if (!clean || clean.split('/').includes('..')) return null
    if (requested.has(clean)) return files.get(clean) ?? null
    requested.add(clean)
    const buffer = await fetchCdnFile(name, version, clean)
    if (buffer) files.set(clean, buffer)
    return buffer
  }
  await get(patchRel)
  const entryCandidates = []
  for (const entry of [...extraEntries, ...rootEntryCandidates(manifest)]) {
    for (const candidate of moduleCandidates(entry)) {
      if (!entryCandidates.includes(candidate)) entryCandidates.push(candidate)
    }
  }
  let entry = null
  for (const candidate of entryCandidates) {
    if (files.has(candidate) || await get(candidate)) {
      entry = candidate
      break
    }
  }
  if (!entry) return { files, entryFound: false, filesRequested: requested.size }
  const queue = [entry]
  const scanned = new Set()
  while (queue.length > 0 && scanned.size < 40) {
    const current = queue.shift()
    if (scanned.has(current)) continue
    scanned.add(current)
    const buffer = files.get(current)
    if (!buffer || buffer.length > 1_500_000) continue
    const text = buffer.toString('utf8')
    if (text.includes('\u0000')) continue
    const directory = path.posix.dirname(current)
    for (const match of text.matchAll(RELATIVE_IMPORT_RE)) {
      const base = path.posix.join(directory, match[1])
      for (const candidate of moduleCandidates(base)) {
        if (scanned.has(candidate) || files.has(candidate)) continue
        const fetched = await get(candidate)
        if (fetched) {
          queue.push(candidate)
          break
        }
      }
    }
  }
  return { files, entryFound: true, filesRequested: requested.size }
}

function analyzeSources(files, moduleFiles) {
  const declared = new Set()
  const dynamic = new Set()
  const detected = new Set()
  let toolRegister = false
  let filesScanned = 0
  let bytesScanned = 0
  for (const name of moduleFiles) {
    if (!SOURCE_FILE_RE.test(name) || /\.d\.[cm]?ts$/i.test(name)) continue
    const buffer = files.get(name)
    if (!buffer || buffer.length > 1_500_000) continue
    if (bytesScanned + buffer.length > 6_000_000) continue
    const text = buffer.toString('utf8')
    if (text.includes('\u0000')) continue
    filesScanned += 1
    bytesScanned += buffer.length
    if (/\btools\s*\.\s*register\b/.test(text)) toolRegister = true
    for (const match of text.matchAll(/\binject\s*(?::|=(?!=))\s*(\[[^\]]{0,600}\]|\{[^{}]{0,600}\})/g)) {
      const snippet = match[1]
      if (snippet.startsWith('[')) {
        for (const value of stringLiterals(snippet)) declared.add(value)
      } else {
        const required = snippet.match(/required\s*:\s*\[([^\]]*)\]/)
        if (required) for (const value of stringLiterals(required[1])) declared.add(value)
      }
    }
    for (const match of text.matchAll(/\.inject\s*\(\s*\[([^\]]{0,400})\]/g)) {
      for (const value of stringLiterals(match[1])) dynamic.add(value)
    }
    for (const match of text.matchAll(/\bctx\.([A-Za-z_$][\w$]*)/g)) {
      if (KNOWN_SERVICES.has(match[1])) detected.add(match[1])
    }
  }
  return {
    declared: [...declared].sort(),
    dynamic: [...dynamic].sort(),
    detected: [...detected].sort(),
    toolRegister,
    filesScanned,
    bytesScanned,
    moduleFiles,
  }
}

function countBy(items, keyFn) {
  const counts = {}
  for (const item of items) {
    const key = keyFn(item)
    if (key === undefined || key === null) continue
    counts[key] = (counts[key] || 0) + 1
  }
  return Object.fromEntries(Object.entries(counts).sort((a, b) => b[1] - a[1]))
}

function sortedCounts(items) {
  return Object.entries(items).sort((a, b) => b[1] - a[1])
}

async function fetchSearchResults() {
  const items = []
  const seen = new Set()
  let total = 0
  for (let from = 0; from < top; from += pageSize) {
    const url = `https://registry.npmjs.org/-/v1/search?text=${encodeURIComponent(query)}&size=${pageSize}&from=${from}`
    const cacheKey = `search-${hash(`${query}|${from}|${pageSize}`)}.json`
    const page = await fetchJson(url, cacheKey)
    total = page.total ?? total
    const objects = Array.isArray(page.objects) ? page.objects : []
    if (objects.length === 0) break
    let firstNew = null
    for (const object of objects) {
      const name = object.package?.name
      if (!name || seen.has(name)) continue
      if (firstNew === null) firstNew = name
      seen.add(name)
      items.push({
        rank: items.length + 1,
        name,
        version: object.package?.version ?? 'latest',
        description: typeof object.package?.description === 'string' ? object.package.description.slice(0, 300) : '',
        keywords: Array.isArray(object.package?.keywords) ? object.package.keywords.slice(0, 20) : [],
        date: object.package?.date ?? null,
        monthlyDownloads: Number(object.downloads?.monthly ?? 0),
        weeklyDownloads: Number(object.downloads?.weekly ?? 0),
        searchScore: Number(object.searchScore ?? object.score?.final ?? 0),
      })
      if (items.length >= top) break
    }
    log(`search page from=${from} got=${objects.length} uniqueTotal=${items.length}/${total}`)
    // npm search ignores very large offsets and repeats page 1; stop if a page added nothing.
    if (firstNew === null) break
    if (items.length >= top) break
  }
  return { total, items }
}

function safeError(error) {
  return (error instanceof Error ? error.message : String(error)).replace(/\s+/g, ' ').slice(0, 400)
}

async function scanPackage(item) {
  const base = {
    rank: item.rank,
    name: item.name,
    version: item.version,
    description: item.description,
    monthlyDownloads: item.monthlyDownloads,
    searchScore: item.searchScore,
  }
  let manifest
  try {
    const url = `https://registry.npmjs.org/${encodeURIComponent(item.name)}/${encodeURIComponent(item.version)}`
    manifest = await fetchJson(url, `manifest-${hash(`${item.name}@${item.version}`)}.json`)
  } catch (error) {
    return { ...base, status: 'manifest_error', error: safeError(error), hasDsh: null, hasBundlePatch: false, hasClient: false }
  }
  const dsh = manifest.dsh && typeof manifest.dsh === 'object' ? manifest.dsh : null
  const hasDsh = Boolean(dsh)
  const hasClient = Boolean(dsh?.client)
  const patchField = dsh?.bundle && typeof dsh.bundle === 'object' ? dsh.bundle.patch : undefined
  const hasBundlePatch = typeof patchField === 'string' && patchField.trim().length > 0
  const result = {
    ...base,
    version: manifest.version ?? item.version,
    hasDsh,
    hasBundlePatch,
    hasClient,
    clientPlatform: dsh?.client?.platform ?? null,
    hasBundle: Boolean(dsh?.bundle),
    peerDshPackages: Object.keys({ ...(manifest.peerDependencies || {}) }).filter(name => name.startsWith('@deepseek-ai/')),
  }
  if (!hasBundlePatch) {
    result.status = hasClient ? 'client_only' : (hasDsh ? 'dsh_without_bundle' : 'not_dsh')
    return result
  }
  if (metadataOnly) {
    result.status = 'bundle_not_inspected'
    return result
  }

  const patchRel = patchField.trim().replace(/^\.\//, '')
  const patchPath = path.posix.normalize(patchRel).replace(/^\/+/, '')
  const tarballUrl = manifest.dist?.tarball
  let files = null
  let sourceMode = 'tarball'
  let tarballError = null
  if (tarballUrl) {
    try {
      const gz = await fetchBuffer(tarballUrl, {
        cacheKey: `tgz-${hash(`${item.name}@${result.version}`)}.tgz`,
        maxBytes: tarballLimit,
        timeoutMs: 60000,
      })
      files = extractTarball(gz)
    } catch (error) {
      tarballError = safeError(error)
    }
  } else {
    tarballError = 'manifest has no dist.tarball'
  }
  if (!files) {
    const cdn = await fetchViaCdn(item.name, result.version, manifest, patchRel)
    if (cdn.files.size === 0) {
      return {
        ...result,
        status: tarballError?.includes('exceeds limit') ? 'tarball_too_large' : 'tarball_error',
        error: `${tarballError ?? 'tarball unavailable'}; CDN fallback fetched no files`,
      }
    }
    files = cdn.files
    sourceMode = 'cdn'
  }
  const patchBuffer = files.get(patchPath) ?? files.get(patchRel)
  if (!patchBuffer) {
    return { ...result, status: 'patch_missing', error: `patch file not found in ${sourceMode}: ${patchPath}`, sourceMode }
  }
  let rows
  try {
    const document = parseYaml(patchBuffer.toString('utf8'), { logLevel: 'silent' })
    rows = extractRows(document, item.name)
  } catch (error) {
    return { ...result, status: 'patch_error', error: safeError(error), sourceMode }
  }
  if (rows.length === 0) {
    return { ...result, status: 'empty_patch', error: 'patch contains no insert rows', sourceMode }
  }

  const enabledRows = rows.filter(row => !row.disabled)
  const disabledRows = rows.filter(row => row.disabled)
  if (enabledRows.length === 0) {
    return { ...result, status: 'empty_patch', error: 'patch has no enabled rows', sourceMode }
  }
  const selfEnabledRows = enabledRows.filter(row => isSelfRowName(row.name, item.name))
  const externalEnabledRows = [...new Set(enabledRows.filter(row => !isSelfRowName(row.name, item.name)).map(row => row.name))]
  const rowSummary = {
    total: rows.length,
    enabled: enabledRows.length,
    disabled: disabledRows.length,
    selfEnabled: selfEnabledRows.length,
    externalEnabled: externalEnabledRows,
    enabledNames: [...new Set(enabledRows.map(row => row.name))],
  }
  const baseReturn = {
    ...result,
    sourceMode,
    rows: rowSummary,
    ...(sourceMode === 'cdn' ? { fallbackReason: tarballError } : {}),
  }
  // Meta bundles (e.g. one row pointing at another package) have no server entry of their own.
  if (selfEnabledRows.length === 0) {
    return {
      ...baseReturn,
      status: 'needs_external_rows',
      toolCapable: false,
      injectSource: 'none',
      requiredServices: [],
      missingNow: [],
      missingAfterSettings: [],
    }
  }
  const extraEntries = []
  for (const row of selfEnabledRows) {
    if (row.name.startsWith(`${item.name}/`)) extraEntries.push(row.name.slice(item.name.length + 1))
    else if (row.name.startsWith('./') || row.name.startsWith('../')) extraEntries.push(row.name)
  }
  const moduleFiles = collectModuleGraph(files, manifest, extraEntries)
  if (moduleFiles.length === 0) {
    return {
      ...baseReturn,
      status: 'entry_missing',
      error: `could not resolve server entry module (root: ${rootEntryPath(manifest)}; rows: ${selfEnabledRows.map(row => row.name).join(', ')})`,
    }
  }
  const source = analyzeSources(files, moduleFiles)
  // Only the server plugin's top-level `inject` gates fiber activation.
  // `ctx.inject([...])` callbacks are optional child scopes; report them separately.
  const requiredServices = source.declared
  const injectSource = source.declared.length > 0 ? 'declared' : 'none'
  const missingNow = requiredServices.filter(service => !BASE_SERVICES.has(service))
  const missingAfterSettings = requiredServices.filter(service => !AFTER_SETTINGS_SERVICES.has(service))
  const dynamicMissingNow = source.dynamic.filter(service => !BASE_SERVICES.has(service))
  const toolCapable = source.toolRegister || requiredServices.includes('tools') || source.dynamic.includes('tools')

  let status
  if (missingAfterSettings.length > 0) status = 'needs_services'
  else if (externalEnabledRows.length > 0) status = 'needs_external_rows'
  else if (missingNow.length > 0) status = 'compatible_after_settings'
  else status = 'compatible_now'

  return {
    ...baseReturn,
    status,
    toolCapable,
    injectSource,
    requiredServices,
    declaredInject: source.declared,
    detectedCtxServices: source.detected,
    dynamicInject: source.dynamic,
    dynamicMissingNow,
    missingNow,
    missingAfterSettings,
    toolRegister: source.toolRegister,
    sourceEntryFiles: moduleFiles.slice(0, 12),
    sourceFilesScanned: source.filesScanned,
    sourceBytesScanned: source.bytesScanned,
  }
}

function buildSummary(search, scanned) {
  const statusCounts = countBy(scanned, item => item.status)
  const bundles = scanned.filter(item => item.hasBundlePatch === true)
  const bundlesAnalyzed = bundles.filter(item => CLASSIFIED_BUNDLE_STATUSES.has(item.status))
  const hasDshCount = scanned.filter(item => item.hasDsh === true).length
  const hasClientCount = scanned.filter(item => item.hasClient === true).length
  const bundleWithClient = bundles.filter(item => item.hasClient).length
  const missingServiceFreq = {}
  const missingAfterSettingsFreq = {}
  for (const item of bundlesAnalyzed) {
    for (const service of item.missingNow || []) missingServiceFreq[service] = (missingServiceFreq[service] || 0) + 1
    for (const service of item.missingAfterSettings || []) missingAfterSettingsFreq[service] = (missingAfterSettingsFreq[service] || 0) + 1
  }
  const compatibleNow = scanned.filter(item => item.status === 'compatible_now')
  const compatibleAfterSettings = scanned.filter(item => item.status === 'compatible_now' || item.status === 'compatible_after_settings')
  const segments = []
  for (const size of [100, 300, 500, 1000, 2000, 5000, 10000]) {
    if (size > scanned.length && size !== 100) continue
    const subset = scanned.slice(0, Math.min(size, scanned.length))
    const subsetBundles = subset.filter(item => item.hasBundlePatch === true)
    const subsetBundlesAnalyzed = subsetBundles.filter(item => CLASSIFIED_BUNDLE_STATUSES.has(item.status))
    const now = subset.filter(item => item.status === 'compatible_now').length
    const after = subset.filter(item => ['compatible_now', 'compatible_after_settings'].includes(item.status)).length
    segments.push({
      top: subset.length,
      bundles: subsetBundles.length,
      bundlesAnalyzed: subsetBundlesAnalyzed.length,
      compatibleNow: now,
      compatibleAfterSettings: after,
      compatibleNowPctOfSample: pct(now, subset.length),
      compatibleAfterSettingsPctOfSample: pct(after, subset.length),
      compatibleNowPctOfBundles: pct(now, subsetBundlesAnalyzed.length),
      compatibleAfterSettingsPctOfBundles: pct(after, subsetBundlesAnalyzed.length),
    })
  }
  const rankOf = item => item.rank ?? 999999
  const pick = (statuses, limit = 15, filter = () => true) => scanned
    .filter(item => statuses.includes(item.status) && filter(item))
    .sort((a, b) => rankOf(a) - rankOf(b))
    .slice(0, limit)
    .map(item => ({
      rank: item.rank,
      name: item.name,
      version: item.version,
      status: item.status,
      toolCapable: item.toolCapable,
      hasClient: item.hasClient,
      requiredServices: item.requiredServices ?? [],
      missingNow: item.missingNow ?? [],
      missingAfterSettings: item.missingAfterSettings ?? [],
      enabledRows: item.rows?.enabledNames ?? [],
      description: item.description?.slice(0, 120) ?? '',
      monthlyDownloads: item.monthlyDownloads,
    }))
  return {
    query,
    npmSearchTotal: search.total,
    sampled: scanned.length,
    metadata: {
      manifestErrors: scanned.filter(item => item.status === 'manifest_error').length,
      scanErrors: scanned.filter(item => item.status === 'scan_error').length,
      hasDsh: hasDshCount,
      notDsh: scanned.filter(item => item.status === 'not_dsh').length,
      clientOnly: scanned.filter(item => item.status === 'client_only').length,
      dshWithoutBundle: scanned.filter(item => item.status === 'dsh_without_bundle').length,
      hasClient: hasClientCount,
      bundlePatch: bundles.length,
      bundleWithClient,
      bundleWithoutClient: bundles.length - bundleWithClient,
      bundleAnalyzed: bundlesAnalyzed.length,
      bundleViaCdnFallback: bundles.filter(item => item.sourceMode === 'cdn').length,
      bundleViaCdn: bundlesAnalyzed.filter(item => item.sourceMode === 'cdn').length,
      bundleInspectionFailed: bundles.length - bundlesAnalyzed.length,
      entryMissing: scanned.filter(item => item.status === 'entry_missing').length,
      emptyPatch: scanned.filter(item => item.status === 'empty_patch').length,
      patchMissing: scanned.filter(item => item.status === 'patch_missing').length,
      patchError: scanned.filter(item => item.status === 'patch_error').length,
    },
    statusCounts,
    compatibility: {
      compatibleNowAll: compatibleNow.length,
      compatibleNowToolCapable: compatibleNow.filter(item => item.toolCapable).length,
      compatibleNowWithClient: compatibleNow.filter(item => item.hasClient).length,
      compatibleAfterSettingsAll: compatibleAfterSettings.length,
      compatibleAfterSettingsToolCapable: compatibleAfterSettings.filter(item => item.toolCapable).length,
      compatibleNowPctOfSample: pct(compatibleNow.length, scanned.length),
      compatibleAfterSettingsPctOfSample: pct(compatibleAfterSettings.length, scanned.length),
      compatibleNowPctOfBundlesAnalyzed: pct(compatibleNow.length, bundlesAnalyzed.length),
      compatibleAfterSettingsPctOfBundlesAnalyzed: pct(compatibleAfterSettings.length, bundlesAnalyzed.length),
      toolCapableBundles: bundlesAnalyzed.filter(item => item.toolCapable).length,
      toolCapableBundlesCompatibleNow: bundlesAnalyzed.filter(item => item.toolCapable && item.status === 'compatible_now').length,
      toolCapableBundlesCompatibleAfterSettings: bundlesAnalyzed.filter(item => item.toolCapable && ['compatible_now', 'compatible_after_settings'].includes(item.status)).length,
    },
    missingServiceFrequency: Object.fromEntries(sortedCounts(missingServiceFreq)),
    missingAfterSettingsFrequency: Object.fromEntries(sortedCounts(missingAfterSettingsFreq)),
    externalRowFrequency: Object.fromEntries(sortedCounts(Object.fromEntries((() => {
      const counts = {}
      for (const item of bundlesAnalyzed) for (const name of item.rows?.externalEnabled || []) counts[name] = (counts[name] || 0) + 1
      return Object.entries(counts)
    })()))),
    injectSources: countBy(bundlesAnalyzed, item => item.injectSource),
    rankSegments: segments,
    examples: {
      compatibleNow: pick(['compatible_now'], 20),
      compatibleAfterSettings: pick(['compatible_after_settings'], 20),
      needsServices: pick(['needs_services'], 20),
      compatibleNowToolCapable: pick(['compatible_now'], 20, item => item.toolCapable),
    },
  }
}

function pct(part, total) {
  return total > 0 ? Number(((part / total) * 100).toFixed(1)) : null
}

function renderMarkdown(result) {
  const s = result.summary
  const lines = []
  lines.push(`# DSH 插件静态兼容扫描报告`)
  lines.push('')
  lines.push(`- 生成时间：${result.generatedAt}`)
  lines.push(`- 数据源：npm registry search \`${s.query}\`（搜索总数 ${s.npmSearchTotal}），按 npm 搜索排名取前 **${s.sampled}** 个包`)
  lines.push(`- 方法：只下载 manifest 与 tarball（超过大小上限或下载失败时，用 unpkg/jsdelivr 按文件回退抓取），解析 \`dsh.bundle.patch / cordis.patch.yml\` 与 JS 源码中的 \`inject\` / \`ctx.<service>\` / \`tools.register\`；**不安装、不 import、不执行任何插件代码**`)
  lines.push('- 注意：npm 搜索排名不等于下载量/质量；静态识别 `inject` 是启发式，结果用于估计分布，不是运行验证')
  lines.push('- 口径：`compatible_now` 仅表示 server/bundle 行可在无界面宿主静态激活，**不代表 client UI 可渲染或工具已实测可用**；`toolCapable` 表示源码出现 `tools.register`，或顶层/动态 `inject` 含 `tools`')
  lines.push('')
  lines.push('## 样本构成')
  lines.push('')
  lines.push('| 指标 | 数量 | 占样本 |')
  lines.push('|---|---:|---:|')
  const m = s.metadata
  for (const [label, value] of [
    ['搜索排名前 N 个包（去重）', s.sampled],
    ['带 dsh 字段', m.hasDsh],
    ['非 DSH / 无 dsh 字段', m.notDsh],
    ['bundle patch 插件', m.bundlePatch],
    ['其中同时带 client UI 字段', m.bundleWithClient],
    ['仅 client UI（无 bundle patch）', m.clientOnly],
    ['有 dsh 但无 bundle patch', m.dshWithoutBundle],
    ['manifest 获取失败', m.manifestErrors],
    ['单包扫描异常', m.scanErrors],
    ['bundle 已完成分类（patch 解析 + 兼容性判定）', m.bundleAnalyzed],
    ['tarball 超限/失败，触发 CDN 单文件回退', m.bundleViaCdnFallback],
    ['其中 CDN 回退后完成分类', m.bundleViaCdn],
    ['解析失败 / 未分类', m.bundleInspectionFailed],
  ]) {
    lines.push(`| ${label} | ${value} | ${fmtPct(value, s.sampled)} |`)
  }
  lines.push('')
  lines.push(`未分类拆解：entry_missing ${m.entryMissing}、empty_patch ${m.emptyPatch}、patch_missing ${m.patchMissing}、patch_error ${m.patchError}。`)
  lines.push('')
  lines.push('## 兼容性静态估计')
  lines.push('')
  lines.push('| 指标 | 数量 | 占样本 | 占已分类 bundle |')
  lines.push('|---|---:|---:|---:|')
  const c = s.compatibility
  lines.push(`| 当前宿主运行时即可（compatible_now） | ${c.compatibleNowAll} | ${fmtNumPct(c.compatibleNowPctOfSample)} | ${fmtNumPct(c.compatibleNowPctOfBundlesAnalyzed)} |`)
  lines.push(`| 其中工具型（toolCapable） | ${c.compatibleNowToolCapable} | ${fmtPct(c.compatibleNowToolCapable, s.sampled)} | ${fmtPct(c.compatibleNowToolCapable, m.bundleAnalyzed)} |`)
  lines.push(`| 补 settings 服务后（含 compatible_now） | ${c.compatibleAfterSettingsAll} | ${fmtNumPct(c.compatibleAfterSettingsPctOfSample)} | ${fmtNumPct(c.compatibleAfterSettingsPctOfBundlesAnalyzed)} |`)
  lines.push(`| 补 settings 后其中工具型 | ${c.compatibleAfterSettingsToolCapable} | ${fmtPct(c.compatibleAfterSettingsToolCapable, s.sampled)} | ${fmtPct(c.compatibleAfterSettingsToolCapable, m.bundleAnalyzed)} |`)
  lines.push(`| 已分类 bundle 中识别为工具型 | ${c.toolCapableBundles} | — | ${fmtPct(c.toolCapableBundles, m.bundleAnalyzed)} |`)
  lines.push('')
  lines.push('## 状态分布')
  lines.push('')
  lines.push('| 状态 | 数量 |')
  lines.push('|---|---:|')
  for (const [status, count] of sortedCounts(s.statusCounts)) lines.push(`| ${status} | ${count} |`)
  lines.push('')
  lines.push('## 缺失服务频次（已分类 bundle，按插件计）')
  lines.push('')
  lines.push('| 服务 | 当前缺失该服务的插件数 | 补 settings 后仍缺 |')
  lines.push('|---|---:|---:|')
  for (const [service, count] of Object.entries(s.missingServiceFrequency).slice(0, 25)) {
    lines.push(`| ${service} | ${count} | ${s.missingAfterSettingsFrequency[service] ?? 0} |`)
  }
  lines.push('')
  lines.push('## 排名分段')
  lines.push('')
  lines.push('| 样本 Top | bundle patch | 已分类 bundle | compatible_now | 补 settings 后 | now 占样本 | 补 settings 后占样本 | now 占 bundle | 补 settings 后占 bundle |')
  lines.push('|---:|---:|---:|---:|---:|---:|---:|---:|---:|')
  for (const seg of s.rankSegments) {
    lines.push(`| ${seg.top} | ${seg.bundles} | ${seg.bundlesAnalyzed} | ${seg.compatibleNow} | ${seg.compatibleAfterSettings} | ${seg.compatibleNowPctOfSample}% | ${seg.compatibleAfterSettingsPctOfSample}% | ${seg.compatibleNowPctOfBundles ?? '—'}% | ${seg.compatibleAfterSettingsPctOfBundles ?? '—'}% |`)
  }
  lines.push('')
  lines.push('## 示例（按搜索排名）')
  lines.push('')
  for (const [title, items] of [
    ['当前可加载（compatible_now）', s.examples.compatibleNow],
    ['补 settings 后可加载（compatible_after_settings）', s.examples.compatibleAfterSettings],
    ['仍缺其他服务（needs_services）', s.examples.needsServices],
  ]) {
    lines.push(`### ${title}`)
    lines.push('')
    lines.push('| 排名 | 包 | 版本 | 工具型 | client | 缺失服务（现在） | 缺失服务（补 settings 后） | 描述 |')
    lines.push('|---:|---|---|---|---|---|---|---|')
    for (const item of items) {
      lines.push(`| ${item.rank} | \`${item.name}\` | ${item.version} | ${item.toolCapable ? 'Y' : 'N'} | ${item.hasClient ? 'Y' : 'N'} | ${item.missingNow.join(', ') || '—'} | ${item.missingAfterSettings.join(', ') || '—'} | ${String(item.description || '').replace(/\|/g, '\\|').replace(/\n/g, ' ')} |`)
    }
    lines.push('')
  }
  return `${lines.join('\n')}\n`
}

function fmtPct(value, total) {
  return total > 0 ? `${((value / total) * 100).toFixed(1)}%` : '—'
}

function fmtNumPct(value) {
  return value === null || value === undefined ? '—' : `${value}%`
}

async function main() {
  await fs.mkdir(cacheDir, { recursive: true })
  log(`query="${query}" top=${top} concurrency=${concurrency} cache=${cacheDir}`)
  const search = await fetchSearchResults()
  log(`collected ${search.items.length} unique packages (npm total ${search.total})`)
  let done = 0
  const scanned = await mapLimit(search.items, concurrency, async (item) => {
    let result
    try {
      result = await scanPackage(item)
    } catch (error) {
      result = {
        rank: item.rank,
        name: item.name,
        version: item.version,
        description: item.description,
        status: 'scan_error',
        error: safeError(error),
        hasDsh: null,
        hasBundlePatch: false,
        hasClient: false,
      }
    }
    done += 1
    if (done % 50 === 0 || done === search.items.length) log(`progress ${done}/${search.items.length}`)
    return result
  })
  const valid = scanned.filter(item => item && item.name)
  const failed = scanned.filter(item => !item || !item.name)
  const summary = buildSummary(search, valid)
  const output = {
    generatedAt: new Date().toISOString(),
    scannerVersion: '0.1.0',
    source: 'https://registry.npmjs.org/-/v1/search',
    query,
    top,
    cacheDir,
    summary,
    failedWorkers: failed.length,
    packages: valid,
  }
  if (outJson) {
    await fs.mkdir(path.dirname(outJson), { recursive: true })
    await fs.writeFile(outJson, `${JSON.stringify(output, null, 2)}\n`)
    log(`wrote ${outJson}`)
  }
  if (outMd) {
    await fs.mkdir(path.dirname(outMd), { recursive: true })
    await fs.writeFile(outMd, renderMarkdown({ ...output, summary }))
    log(`wrote ${outMd}`)
  }
  if (!outJson && !outMd) {
    process.stdout.write(`${JSON.stringify(output.summary, null, 2)}\n`)
  }
  log(`done: ${valid.length} packages, compatible_now=${summary.compatibility.compatibleNowAll}, after_settings=${summary.compatibility.compatibleAfterSettingsAll}, bundles=${summary.metadata.bundlePatch}`)
}

main().catch((error) => {
  console.error('[scan] fatal:', error)
  process.exitCode = 1
})