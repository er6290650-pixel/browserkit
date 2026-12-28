import test from 'node:test'
import assert from 'node:assert/strict'
import { execFile } from 'node:child_process'
import { promisify } from 'node:util'
import { fileURLToPath } from 'node:url'
import path from 'node:path'
import { Context } from '@deepseek-ai/cordis'
import { createHost, readBundle, HeadlessSettingsService } from '../lib/index.js'

const execFileAsync = promisify(execFile)
const adapterDir = fileURLToPath(new URL('..', import.meta.url))

test('readBundle parses DSH bundle patch rows including disabled/config', async () => {
  const manifest = await readBundle('dsh-host-fixture')
  assert.equal(manifest.packageName, 'dsh-host-fixture')
  assert.equal(manifest.version, '1.0.0')
  assert.deepEqual(manifest.rows.map(row => row.id), ['fixture-hello', 'fixture-disabled'])
  assert.equal(manifest.rows[0].name, 'dsh-host-fixture')
  assert.deepEqual(manifest.rows[0].config, { greeting: 'hello' })
  assert.equal(manifest.rows[1].disabled, true)
})

test('fixture bundle loads, exposes and executes its tool; close clears registry', async () => {
  const host = await createHost({
    plugins: ['dsh-host-fixture'],
    services: { fs: false, web: false },
    settleMs: 20,
  })
  try {
    assert.equal(host.reports.length, 1)
    const report = host.reports[0]
    assert.equal(report.status, 'compatible')
    assert.equal(report.rows[0].status, 'active')
    assert.deepEqual(report.rows[0].tools, ['fixture_echo'])
    assert.equal(report.rows[1].status, 'disabled')
    assert.deepEqual(report.tools, ['fixture_echo'])

    const tools = host.tools()
    assert.equal(tools.length, 1)
    assert.equal(tools[0].name, 'fixture_echo')
    assert.equal(tools[0].plugin, 'dsh-host-fixture')
    assert.equal(tools[0].rowId, 'fixture-hello')

    const result = await host.callTool('fixture_echo', { text: 'hi' })
    assert.equal(result.isError, false)
    assert.deepEqual(result.value, { ok: true, greeting: 'hello', text: 'hi' })
  } finally {
    await host.close()
  }
  assert.deepEqual(host.tools(), [])
  const afterClose = await host.callTool('fixture_echo', { text: 'hi' })
  assert.equal(afterClose.isError, true)
  assert.equal(afterClose.value.code, 'DSH_HOST_CLOSED')
})

test('pluginConfig overrides row config by package/row key', async () => {
  const host = await createHost({
    plugins: ['dsh-host-fixture'],
    pluginConfig: { 'dsh-host-fixture': { greeting: 'hola' } },
    services: { fs: false, web: false },
    settleMs: 20,
  })
  try {
    const result = await host.callTool('fixture_echo', { text: 'x' })
    assert.equal(result.isError, false)
    assert.equal(result.value.greeting, 'hola')
  } finally {
    await host.close()
  }
})

test('plugin waiting on an unavailable service is reported as needs-services', async () => {
  const host = await createHost({
    plugins: ['dsh-host-fixture-missing'],
    services: { fs: false, web: false },
    settleMs: 20,
  })
  try {
    const report = host.reports[0]
    assert.equal(report.status, 'needs-services')
    assert.equal(report.rows[0].status, 'pending')
    assert.ok(report.rows[0].missing.includes('nonexistentHostService'))
    assert.deepEqual(report.tools, [])
    assert.deepEqual(host.tools(), [])
  } finally {
    await host.close()
  }
})

test('package without dsh.bundle.patch is reported as unsupported', async () => {
  await assert.rejects(
    () => readBundle('typescript'),
    error => error?.code === 'NO_BUNDLE_PATCH',
  )
  const host = await createHost({ plugins: ['typescript'], services: { fs: false, web: false } })
  try {
    assert.equal(host.reports[0].status, 'unsupported')
    assert.match(host.reports[0].error ?? '', /dsh\.bundle\.patch/)
  } finally {
    await host.close()
  }
})

test('disabledPlugins skips a bundle outright', async () => {
  const host = await createHost({
    plugins: ['dsh-host-fixture'],
    disabledPlugins: ['dsh-host-fixture'],
    services: { fs: false, web: false },
  })
  try {
    assert.equal(host.reports[0].status, 'disabled')
    assert.deepEqual(host.tools(), [])
  } finally {
    await host.close()
  }
})

test('CLI call keeps stdout valid JSON while plugin logs go to stderr', async () => {
  const cli = path.join(adapterDir, 'lib', 'cli.js')
  const { stdout, stderr } = await execFileAsync(
    process.execPath,
    [
      cli,
      'call',
      'fixture_echo',
      '--plugins',
      'dsh-host-fixture',
      '--no-fs',
      '--no-web',
      '--args',
      JSON.stringify({ text: 'from-cli' }),
      '--timeout',
      '30000',
    ],
    { cwd: adapterDir, maxBuffer: 1024 * 1024 },
  )
  const parsed = JSON.parse(stdout)
  assert.equal(parsed.tool, 'fixture_echo')
  assert.equal(parsed.isError, false)
  assert.equal(parsed.value.text, 'from-cli')
  assert.ok(!stdout.includes('[fixture-hello]'))
  assert.ok(stderr.includes('[fixture-hello]'))
})

test('headless settings service provides namespaces, mutate, updates and revision conflicts', async () => {
  const ctx = new Context()
  const fiber = await ctx.plugin(HeadlessSettingsService)
  try {
    assert.ok(ctx.settings)
    assert.ok(ctx.settings.writable)
    ctx.settings.registerNamespace('demo', { alpha: 1, nested: { keep: true } })
    const events = []
    ctx.on('settings/document-updated', (ns, revision) => events.push([ns, revision]))
    await ctx.settings.mutate('demo', [
      { op: 'set', path: ['beta'], value: 2 },
      { op: 'set', path: ['nested', 'added'], value: 'yes' },
      { op: 'unset', path: ['alpha'] },
    ])
    const descriptor = ctx.settings.describe({ redactSecrets: true }).find(d => d.ns === 'demo')
    assert.deepEqual(descriptor.value, { beta: 2, nested: { keep: true, added: 'yes' } })
    assert.equal(descriptor.revision, 1)
    assert.deepEqual(events, [['demo', 1]])
    await ctx.settings.update('demo', { gamma: 3 }, 1)
    assert.equal(ctx.settings.describe().find(d => d.ns === 'demo').value.gamma, 3)
    await assert.rejects(
      () => ctx.settings.mutate('demo', [{ op: 'set', path: ['late'], value: true }], 1),
      error => error.code === 'SETTINGS_CONFLICT' && error.expected === 1 && error.actual === 2,
    )
    await assert.rejects(
      () => ctx.settings.mutate('unknown', []),
      /No configurable plugin entry "unknown"/,
    )
    const dispose = ctx.settings.configure({ auto: false })
    assert.equal(typeof dispose, 'function')
    dispose()
  } finally {
    await fiber.dispose()
  }
})
