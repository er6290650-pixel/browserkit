// Integration test: real @deepseek-ai/cordis Context + real DSH ToolsService +
// real DSH NativeToolRegistry, mounting the built dsh-browserkit plugin.
// A local HTTP stub stands in for browserkit daemon so the test needs no browser.
import test from 'node:test'
import assert from 'node:assert/strict'
import http from 'node:http'
import { mkdtemp, writeFile, rm } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import path from 'node:path'

import { Context, Service } from '@deepseek-ai/cordis'
import SystemPrompt from '@deepseek-ai/dsh-system-prompt'
import ToolsService from '@deepseek-ai/dsh-tools'
import * as NativeToolRegistry from '@deepseek-ai/dsh-tool-registry-native'
import * as plugin from '../lib/index.js'

class SessionProjectionsStub extends Service {
  constructor(ctx) { super(ctx, 'sessionProjections') }
  async register() { return { stateOf() { return { needsRebuild: false, committed: [] } } } }
}

async function readBody(req) {
  const chunks = []
  for await (const chunk of req) chunks.push(chunk)
  return Buffer.concat(chunks).toString('utf8')
}

async function listen(handler) {
  const server = http.createServer(handler)
  await new Promise(resolve => server.listen(0, '127.0.0.1', resolve))
  const { port } = server.address()
  return { server, baseUrl: `http://127.0.0.1:${port}`, close: () => new Promise(r => server.close(r)) }
}

async function mountDsh(pluginConfig) {
  const ctx = new Context()
  const projections = await ctx.plugin(SessionProjectionsStub)
  const systemPrompt = await ctx.plugin(SystemPrompt)
  const tools = await ctx.plugin(ToolsService)
  const registry = await ctx.plugin(NativeToolRegistry)
  const fiber = await ctx.plugin(plugin, pluginConfig)
  return { ctx, fiber, fibers: [projections, systemPrompt, tools, registry] }
}

let callSeq = 0
async function callTool(ctx, name, args) {
  const id = `dsh-it-${++callSeq}`
  const batch = await ctx.tools.execute({
    calls: [{ type: 'tool-call', id, name, arguments: JSON.stringify(args) }],
    signal: new AbortController().signal,
  })
  return batch.results[0].result
}

test('real Cordis/DSH mount: registers 3 tools, executes via pipeline, rotates token, unregisters on unload', async t => {
  const dir = await mkdtemp(path.join(tmpdir(), 'dsh-bk-integration-'))
  t.after(() => rm(dir, { recursive: true, force: true }))
  const tokenFile = path.join(dir, 'daemon.token')
  await writeFile(tokenFile, 'token-v1', 'utf8')

  const calls = []
  const w = await listen(async (req, res) => {
    const body = JSON.parse(await readBody(req))
    calls.push({ path: req.url, token: req.headers['x-bk-token'], body })
    res.setHeader('content-type', 'application/json')
    if (req.headers['x-bk-token'] !== 'token-v1' && req.headers['x-bk-token'] !== 'token-v2') {
      res.statusCode = 401
      res.end(JSON.stringify({ ok: false, code: 'UNAUTHORIZED', hint: 'bad token', retryable: false }))
      return
    }
    if (req.url === '/open') {
      res.end(JSON.stringify({ ok: true, profile: body.profile, url: body.url, title: 'Example Domain', refs: [{ ref: 'e1', role: 'link', name: 'More' }], marker: 'dsh-open' }))
    } else if (req.url === '/action') {
      res.end(JSON.stringify({ url: 'https://example.com/', title: 'Example Domain', refs: [{ ref: 'e2', role: 'link', name: 'More' }], refs_count: 1, marker: 'dsh-snap' }))
    } else if (req.url === '/close') {
      res.end(JSON.stringify({ ok: true, profile: body.profile, closed: true, warnings: null, marker: 'dsh-close' }))
    } else {
      res.statusCode = 404
      res.end('{}')
    }
  })
  t.after(() => w.close())

  const { ctx, fiber, fibers } = await mountDsh({
    baseUrl: w.baseUrl,
    tokenFile,
    profile: 'dsh-test',
    timeoutMs: 5000,
  })
  t.after(async () => { try { await fiber.dispose() } catch {} })

  // Real ToolsService now serves exactly our three tools through the native root.
  assert.deepEqual(ctx.tools.getAll().map(t => t.name).sort(), ['bk_close', 'bk_open', 'bk_snap'])
  assert.ok(ctx.tools.get('bk_open'))
  assert.ok(ctx.tools.get('bk_snap'))
  assert.ok(ctx.tools.get('bk_close'))

  const opened = await callTool(ctx, 'bk_open', { url: 'https://example.com', engine: 'chromium', headless: true })
  assert.equal(opened.isError, false)
  assert.equal(opened.value.marker, 'dsh-open')
  assert.equal(opened.value.profile, 'dsh-test')
  assert.equal(opened.content[0].type, 'text')
  assert.deepEqual(JSON.parse(opened.content[0].text), opened.value)

  // Rotate the token file on disk; the already-mounted plugin must pick it up per request.
  await writeFile(tokenFile, 'token-v2\n', 'utf8')
  const snapped = await callTool(ctx, 'bk_snap', { max_refs: 3, include_text: false })
  assert.equal(snapped.isError, false)
  assert.equal(snapped.value.marker, 'dsh-snap')

  const closed = await callTool(ctx, 'bk_close', { force: true })
  assert.equal(closed.isError, false)
  assert.equal(closed.value.marker, 'dsh-close')

  assert.deepEqual(calls, [
    { path: '/open', token: 'token-v1', body: { profile: 'dsh-test', url: 'https://example.com', engine: 'chromium', headless: true } },
    { path: '/action', token: 'token-v2', body: { profile: 'dsh-test', action: 'snapshot', max_refs: 3, include_text: false } },
    { path: '/close', token: 'token-v2', body: { profile: 'dsh-test', force: true } },
  ])

  // Unload the plugin fiber: all three registrations must disappear from the real registry.
  await fiber.dispose()
  assert.deepEqual(ctx.tools.getAll().filter(t => t.name.startsWith('bk_')), [])
  assert.equal(ctx.tools.get('bk_open'), undefined)
  assert.equal(ctx.tools.get('bk_snap'), undefined)
  assert.equal(ctx.tools.get('bk_close'), undefined)

  // A disposed tool call must now fail through the real pipeline instead of reaching the daemon.
  const before = calls.length
  const afterUnload = await callTool(ctx, 'bk_close', {})
  assert.equal(afterUnload.isError, true)
  assert.equal(calls.length, before)

  for (const f of [...fibers].reverse()) await f.dispose().catch(() => {})
})

test('real DSH pipeline surfaces structured ADAPTER_DAEMON_UNREACHABLE as a canonical value without leaking token', async t => {
  const dir = await mkdtemp(path.join(tmpdir(), 'dsh-bk-integration-'))
  t.after(() => rm(dir, { recursive: true, force: true }))
  const secret = 'DSH-SECRET-TOKEN-NEVER-LEAK'
  const tokenFile = path.join(dir, 'daemon.token')
  await writeFile(tokenFile, secret, 'utf8')
  const probe = await listen((req, res) => res.end())
  const deadUrl = probe.baseUrl
  await probe.close()

  const { ctx, fiber, fibers } = await mountDsh({ baseUrl: deadUrl, tokenFile, profile: 'dsh-test', timeoutMs: 2000 })
  t.after(async () => { try { await fiber.dispose() } catch {} })

  const result = await callTool(ctx, 'bk_open', { url: 'https://example.com' })
  assert.equal(result.isError, false)
  assert.equal(result.value.ok, false)
  assert.equal(result.value.code, 'ADAPTER_DAEMON_UNREACHABLE')
  assert.equal(result.value.retryable, true)
  const rendered = JSON.stringify(result.content)
  assert.ok(!rendered.includes(secret))
  assert.ok(!rendered.includes('stack'))

  await fiber.dispose()
  for (const f of [...fibers].reverse()) await f.dispose().catch(() => {})
})
