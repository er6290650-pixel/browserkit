import test from 'node:test'
import assert from 'node:assert/strict'
import { execFile } from 'node:child_process'
import { promisify } from 'node:util'
import { fileURLToPath } from 'node:url'
import path from 'node:path'
import { createHost, readBundle } from '../lib/index.js'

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