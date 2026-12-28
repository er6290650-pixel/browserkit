import test from 'node:test'
import assert from 'node:assert/strict'
import { mkdtemp, readFile, rm } from 'node:fs/promises'
import os from 'node:os'
import path from 'node:path'
import { createHost, probePlugins } from '../lib/index.js'

const PLUGIN_CONFIG = {
  'dsh-blender-plugin': { autoStart: false, tui: false },
  'dsh-patch-edit-plus': { allowUnifiedDiff: true, allowCodexPatch: true },
  'dsh-union-search': { provider: 'bing', disabledEngines: [], bingMarket: 'zh-CN' },
}

test('four popular DSH bundles load together and selected tools execute for real', async () => {
  const workspace = await mkdtemp(path.join(os.tmpdir(), 'dsh-host-compat-'))
  const host = await createHost({
    plugins: ['dsh-blender-plugin', 'dsh-windows-mcp', 'dsh-patch-edit-plus', 'dsh-union-search'],
    pluginConfig: PLUGIN_CONFIG,
    services: { fs: true, web: true },
    fsCwd: workspace,
    settleMs: 150,
  })
  try {
    const reports = Object.fromEntries(host.reports.map(report => [report.package, report]))
    assert.equal(reports['dsh-blender-plugin'].status, 'compatible')
    assert.equal(reports['dsh-blender-plugin'].version, '3.0.6')
    assert.equal(reports['dsh-blender-plugin'].tools.length, 15)

    assert.equal(reports['dsh-windows-mcp'].status, 'compatible')
    assert.equal(reports['dsh-windows-mcp'].version, '0.2.26')
    assert.deepEqual(reports['dsh-windows-mcp'].tools, ['windows_mcp_doctor', 'windows_computer_use', 'windows_desktop'])
    assert.equal(reports['dsh-windows-mcp'].rows.find(row => row.id === 'windows-mcp-bridge').status, 'disabled')

    assert.equal(reports['dsh-patch-edit-plus'].status, 'compatible')
    assert.deepEqual(reports['dsh-patch-edit-plus'].tools, ['apply_patch'])

    assert.equal(reports['dsh-union-search'].status, 'compatible')
    assert.equal(reports['dsh-union-search'].tools.length, 6)

    const tools = host.tools()
    assert.equal(tools.length, 25)
    assert.equal(new Set(tools.map(tool => tool.name)).size, 25)
    assert.ok(tools.every(tool => tool.description.length > 0 && tool.plugin))

    // dsh-patch-edit-plus: real filesystem round-trip through ctx.fs.
    const patch = '--- /dev/null\n+++ b/demo.txt\n@@ -0,0 +1,2 @@\n+hello\n+world\n'
    const patchResult = await host.callTool('apply_patch', { patch })
    assert.equal(patchResult.isError, false, JSON.stringify(patchResult))
    assert.equal(patchResult.value.applied, true)
    assert.equal(await readFile(path.join(workspace, 'demo.txt'), 'utf8'), 'hello\nworld\n')

    // dsh-union-search: offline manual lookup (no network needed).
    const manual = await host.callTool('search_fetch_tool_manual', { topic: 'list' })
    assert.equal(manual.isError, false, JSON.stringify(manual))
    assert.match(manual.value.text, /advance_fetch/)

    // dsh-blender-plugin: local plan catalog works without a running Blender.
    const plan = await host.callTool('blender_rt_plan', { op: 'catalog' })
    assert.equal(plan.isError, false, JSON.stringify(plan))
    assert.equal(plan.value.envelope.op, 'catalog')
    assert.equal(plan.value.envelope.verdict, 'pass')
    assert.match(plan.value.text, /34 个 family \/ 228 个 op/)

    // dsh-windows-mcp: diagnostics tool executes and reports its own environment state.
    const doctor = await host.callTool('windows_mcp_doctor', {}, 30_000)
    assert.equal(doctor.isError, false, JSON.stringify(doctor))
    assert.match(doctor.value.report, /dsh-windows-mcp 0\.2\.26/)
  } finally {
    await host.close()
    await rm(workspace, { recursive: true, force: true })
  }
})

test('dsh-free-search activates with the headless settings service and runs offline cache tool', async () => {
  const dshHome = await mkdtemp(path.join(os.tmpdir(), 'dsh-host-home-'))
  const previousHome = process.env.DSH_HOME
  process.env.DSH_HOME = dshHome
  try {
    const host = await createHost({
      plugins: ['dsh-free-search'],
      services: { fs: false, web: true },
      settleMs: 50,
    })
    try {
      assert.ok(host.services.includes('settings'))
      const report = host.reports[0]
      assert.equal(report.status, 'compatible')
      assert.equal(report.rows[0].status, 'active')
      assert.equal(report.tools.length, 13)
      assert.ok(report.tools.includes('cache_search'))
      const result = await host.callTool('cache_search', { query: 'dsh-host-empty-cache-probe' }, 15_000)
      assert.equal(result.isError, false, JSON.stringify(result))
      assert.deepEqual(result.value.hits, [])
    } finally {
      await host.close()
    }
  } finally {
    if (previousHome === undefined) delete process.env.DSH_HOME
    else process.env.DSH_HOME = previousHome
    await rm(dshHome, { recursive: true, force: true })
  }
})

test('dsh-free-search is honestly reported as needing settings when that service is disabled', async () => {
  const reports = await probePlugins(['dsh-free-search'], {
    services: { fs: false, web: true, settings: false },
    settleMs: 20,
  })
  assert.equal(reports[0].status, 'needs-services')
  assert.equal(reports[0].rows[0].status, 'pending')
  assert.ok(reports[0].rows[0].missing.includes('settings'))
  assert.deepEqual(reports[0].tools, [])
})