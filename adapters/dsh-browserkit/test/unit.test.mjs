// Unit tests for dsh-browserkit: fake ctx.tools.register + real local HTTP server.
// No browserkit daemon or browser is required.
import test from 'node:test'
import assert from 'node:assert/strict'
import http from 'node:http'
import { mkdtemp, writeFile, rm } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import path from 'node:path'

// Import from built lib so the exact artifact DSH loads is what gets tested.
import * as plugin from '../lib/index.js'
import { apply, inject, resolveConfig } from '../lib/index.js'

async function listen(handler) {
  const server = http.createServer(handler)
  await new Promise(resolve => server.listen(0, '127.0.0.1', resolve))
  const { port } = server.address()
  return { server, baseUrl: `http://127.0.0.1:${port}`, close: () => new Promise(r => server.close(r)) }
}

async function readBody(req) {
  const chunks = []
  for await (const chunk of req) chunks.push(chunk)
  return Buffer.concat(chunks).toString('utf8')
}

async function makeTokenFile(dir, value = 'secret-token-1') {
  const file = path.join(dir, 'daemon.token')
  await writeFile(file, value, 'utf8')
  return file
}

function mount(config) {
  const registered = []
  const ctx = { tools: { register(tool) { registered.push(tool); return () => {} } } }
  apply(ctx, config)
  return { registered, byName: Object.fromEntries(registered.map(t => [t.name, t])) }
}

const signal = () => new AbortController().signal

test('apply registers exactly bk_open, bk_snap, bk_close and declares tools injection', () => {
  assert.equal(plugin.name, 'dsh-browserkit')
  assert.deepEqual(inject, ['tools'])
  const { registered } = mount({ baseUrl: 'http://127.0.0.1:8765', tokenFile: 'data/daemon.token', profile: 'default', timeoutMs: 120000 })
  assert.deepEqual(registered.map(t => t.name), ['bk_open', 'bk_snap', 'bk_close'])
  for (const tool of registered) {
    assert.equal(typeof tool.description, 'string')
    assert.ok(tool.description.length > 20)
    assert.equal(typeof tool.execute, 'function')
    assert.ok(tool.output?.schema)
    assert.equal(typeof tool.output?.render, 'function')
  }
})

test('Config rejects unsafe or malformed baseUrl / tokenFile / timeoutMs', () => {
  assert.throws(() => resolveConfig({ baseUrl: 'http://example.com:8765', tokenFile: 'x', profile: 'default', timeoutMs: 1000 }), /loopback/)
  assert.throws(() => resolveConfig({ baseUrl: 'http://user:pass@127.0.0.1:8765', tokenFile: 'x', profile: 'default', timeoutMs: 1000 }), /credentials/)
  assert.throws(() => resolveConfig({ baseUrl: 'http://127.0.0.1:8765/api', tokenFile: 'x', profile: 'default', timeoutMs: 1000 }), /origin/)
  assert.throws(() => resolveConfig({ baseUrl: 'ftp://127.0.0.1:8765', tokenFile: 'x', profile: 'default', timeoutMs: 1000 }), /http or https/)
  assert.throws(() => resolveConfig({ baseUrl: 'http://127.0.0.1:8765', tokenFile: '  ', profile: 'default', timeoutMs: 1000 }), /tokenFile/)
  assert.throws(() => resolveConfig({ baseUrl: 'http://127.0.0.1:8765', tokenFile: 'x', profile: 'default', timeoutMs: 0 }), /timeoutMs/)
  assert.throws(() => resolveConfig({ baseUrl: 'http://127.0.0.1:8765', tokenFile: 'x', profile: 'default', timeoutMs: Infinity }), /timeoutMs/)
  assert.equal(resolveConfig({ baseUrl: 'http://localhost:8765/', tokenFile: 'x', profile: 'p', timeoutMs: 10.9 }).timeoutMs, 10)
  assert.equal(resolveConfig({ baseUrl: 'http://[::1]:8765', tokenFile: 'x', profile: 'p', timeoutMs: 10 }).baseUrl, 'http://[::1]:8765')
})

test('bk_open / bk_snap / bk_close map to daemon HTTP API and preserve browserkit results verbatim', async t => {
  const dir = await mkdtemp(path.join(tmpdir(), 'dsh-bk-unit-'))
  t.after(() => rm(dir, { recursive: true, force: true }))
  const tokenFile = await makeTokenFile(dir, 'tok-open-1\n')
  const calls = []
  const w = await listen(async (req, res) => {
    const body = JSON.parse(await readBody(req))
    calls.push({ method: req.method, url: req.url, token: req.headers['x-bk-token'], contentType: req.headers['content-type'], body })
    res.setHeader('content-type', 'application/json')
    if (req.url === '/open') res.end(JSON.stringify({ ok: true, profile: body.profile, url: body.url, refs: [{ ref: 'e1' }], marker: 'open-verbatim' }))
    else if (req.url === '/action') res.end(JSON.stringify({ url: 'https://example.com/', title: 'Example Domain', refs: [{ ref: 'e2', role: 'link', name: 'More' }], refs_count: 1, marker: 'snap-verbatim' }))
    else if (req.url === '/close') res.end(JSON.stringify({ ok: true, profile: body.profile, closed: true, warnings: null, marker: 'close-verbatim' }))
    else { res.statusCode = 404; res.end('{}') }
  })
  t.after(() => w.close())
  const { byName } = mount({ baseUrl: w.baseUrl, tokenFile, profile: 'work', timeoutMs: 3000 })

  const opened = await byName.bk_open.execute({ url: 'https://example.com', engine: 'chromium', headless: true }, { signal: signal() })
  assert.deepEqual(opened, { ok: true, profile: 'work', url: 'https://example.com', refs: [{ ref: 'e1' }], marker: 'open-verbatim' })
  const snap = await byName.bk_snap.execute({ max_refs: 5, include_text: false, text_offset: 2, unknownExtra: 'ignored' }, { signal: signal() })
  assert.deepEqual(snap, { url: 'https://example.com/', title: 'Example Domain', refs: [{ ref: 'e2', role: 'link', name: 'More' }], refs_count: 1, marker: 'snap-verbatim' })
  const closed = await byName.bk_close.execute({ force: true }, { signal: signal() })
  assert.deepEqual(closed, { ok: true, profile: 'work', closed: true, warnings: null, marker: 'close-verbatim' })

  assert.equal(calls.length, 3)
  assert.deepEqual(calls[0], {
    method: 'POST', url: '/open', token: 'tok-open-1', contentType: 'application/json',
    body: { profile: 'work', url: 'https://example.com', engine: 'chromium', headless: true },
  })
  assert.deepEqual(calls[1], {
    method: 'POST', url: '/action', token: 'tok-open-1', contentType: 'application/json',
    body: { profile: 'work', action: 'snapshot', max_refs: 5, include_text: false, text_offset: 2 },
  })
  assert.deepEqual(calls[2], {
    method: 'POST', url: '/close', token: 'tok-open-1', contentType: 'application/json',
    body: { profile: 'work', force: true },
  })

  assert.deepEqual(byName.bk_snap.output.render({}, snap), [{ type: 'text', text: JSON.stringify(snap) }])
})

test('explicit profile overrides config default; ephemeral omits the default profile', async t => {
  const dir = await mkdtemp(path.join(tmpdir(), 'dsh-bk-unit-'))
  t.after(() => rm(dir, { recursive: true, force: true }))
  const tokenFile = await makeTokenFile(dir)
  const bodies = []
  const w = await listen(async (req, res) => {
    bodies.push(JSON.parse(await readBody(req)))
    res.setHeader('content-type', 'application/json')
    res.end(JSON.stringify({ ok: true }))
  })
  t.after(() => w.close())
  const { byName } = mount({ baseUrl: w.baseUrl, tokenFile, profile: 'default-work', timeoutMs: 3000 })

  await byName.bk_open.execute({ profile: '  custom  ' }, { signal: signal() })
  await byName.bk_open.execute({ ephemeral: true, url: 'https://example.com' }, { signal: signal() })
  await byName.bk_open.execute({ ephemeral: true, profile: 'eph_mine' }, { signal: signal() })
  await byName.bk_close.execute({}, { signal: signal() })
  assert.deepEqual(bodies[0], { profile: 'custom' })
  assert.deepEqual(bodies[1], { ephemeral: true, url: 'https://example.com' })
  assert.deepEqual(bodies[2], { profile: 'eph_mine', ephemeral: true })
  assert.deepEqual(bodies[3], { profile: 'default-work' })
})

test('token file is re-read per request so daemon token rotation works without restart', async t => {
  const dir = await mkdtemp(path.join(tmpdir(), 'dsh-bk-unit-'))
  t.after(() => rm(dir, { recursive: true, force: true }))
  const tokenFile = await makeTokenFile(dir, 'token-v1')
  const seen = []
  const w = await listen(async (req, res) => {
    await readBody(req)
    seen.push(req.headers['x-bk-token'])
    res.setHeader('content-type', 'application/json')
    if (req.headers['x-bk-token'] === 'token-v2') res.end(JSON.stringify({ ok: true, rotated: true }))
    else { res.statusCode = 401; res.end(JSON.stringify({ ok: false, code: 'UNAUTHORIZED', hint: 'bad token', retryable: false })) }
  })
  t.after(() => w.close())
  const { byName } = mount({ baseUrl: w.baseUrl, tokenFile, profile: 'default', timeoutMs: 3000 })

  const first = await byName.bk_snap.execute({}, { signal: signal() })
  assert.equal(first.ok, false)
  assert.equal(first.code, 'UNAUTHORIZED')

  await writeFile(tokenFile, 'token-v2', 'utf8')
  const second = await byName.bk_snap.execute({}, { signal: signal() })
  assert.deepEqual(second, { ok: true, rotated: true })
  assert.deepEqual(seen, ['token-v1', 'token-v2'])
})

test('browserkit error contract (ok/code/hint/next_action/retryable) is preserved verbatim', async t => {
  const dir = await mkdtemp(path.join(tmpdir(), 'dsh-bk-unit-'))
  t.after(() => rm(dir, { recursive: true, force: true }))
  const tokenFile = await makeTokenFile(dir)
  const daemonError = {
    ok: false, code: 'SESSION_PENDING', profile: 'default', error: 'page busy',
    hint: 'wait or force', retryable: true, next_action: { action: 'wait', command: 'bk wait default' },
  }
  const w = await listen(async (req, res) => {
    await readBody(req)
    res.statusCode = 400
    res.setHeader('content-type', 'application/json')
    res.end(JSON.stringify(daemonError))
  })
  t.after(() => w.close())
  const { byName } = mount({ baseUrl: w.baseUrl, tokenFile, profile: 'default', timeoutMs: 3000 })
  const result = await byName.bk_close.execute({}, { signal: signal() })
  assert.deepEqual(result, daemonError)
})

test('network failure returns ADAPTER_DAEMON_UNREACHABLE and never leaks token or stack', async t => {
  const dir = await mkdtemp(path.join(tmpdir(), 'dsh-bk-unit-'))
  t.after(() => rm(dir, { recursive: true, force: true }))
  const secret = 'SUPER-SECRET-TOKEN-DO-NOT-LEAK'
  const tokenFile = await makeTokenFile(dir, secret)
  // Reserve an unused loopback port, then close it so connect() fails fast.
  const probe = await listen((req, res) => res.end())
  const deadUrl = probe.baseUrl
  await probe.close()

  const { byName } = mount({ baseUrl: deadUrl, tokenFile, profile: 'default', timeoutMs: 2000 })
  const result = await byName.bk_open.execute({ url: 'https://example.com' }, { signal: signal() })
  assert.equal(result.ok, false)
  assert.equal(result.code, 'ADAPTER_DAEMON_UNREACHABLE')
  assert.equal(result.retryable, true)
  assert.match(result.hint, /不会自动启停 daemon/)
  const rendered = JSON.stringify(byName.bk_open.output.render({}, result))
  assert.ok(!rendered.includes(secret), 'token must never appear in output')
  assert.ok(!rendered.includes('at fetch'), 'stack must never appear in output')
})

test('missing or empty token file returns ADAPTER_TOKEN_UNAVAILABLE without contacting network', async t => {
  const dir = await mkdtemp(path.join(tmpdir(), 'dsh-bk-unit-'))
  t.after(() => rm(dir, { recursive: true, force: true }))
  let hit = false
  const w = await listen((req, res) => { hit = true; res.end('{}') })
  t.after(() => w.close())
  const { byName } = mount({ baseUrl: w.baseUrl, tokenFile: path.join(dir, 'missing.token'), profile: 'default', timeoutMs: 1000 })
  const missing = await byName.bk_snap.execute({}, { signal: signal() })
  assert.equal(missing.code, 'ADAPTER_TOKEN_UNAVAILABLE')
  assert.equal(missing.ok, false)
  assert.equal(missing.retryable, true)
  assert.equal(hit, false)

  const emptyFile = path.join(dir, 'empty.token')
  await writeFile(emptyFile, '   \n', 'utf8')
  const { byName: byName2 } = mount({ baseUrl: w.baseUrl, tokenFile: emptyFile, profile: 'default', timeoutMs: 1000 })
  const empty = await byName2.bk_snap.execute({}, { signal: signal() })
  assert.equal(empty.code, 'ADAPTER_TOKEN_UNAVAILABLE')
  assert.equal(hit, false)
})

test('non-JSON 200 and plain-text HTTP errors normalize to stable adapter codes', async t => {
  const dir = await mkdtemp(path.join(tmpdir(), 'dsh-bk-unit-'))
  t.after(() => rm(dir, { recursive: true, force: true }))
  const tokenFile = await makeTokenFile(dir)
  let mode = 'html200'
  const w = await listen(async (req, res) => {
    await readBody(req)
    if (mode === 'html200') { res.setHeader('content-type', 'text/html'); res.end('<html>oops</html>') }
    else { res.statusCode = 502; res.setHeader('content-type', 'text/plain'); res.end('bad gateway') }
  })
  t.after(() => w.close())
  const { byName } = mount({ baseUrl: w.baseUrl, tokenFile, profile: 'default', timeoutMs: 2000 })

  const bad200 = await byName.bk_snap.execute({}, { signal: signal() })
  assert.equal(bad200.code, 'ADAPTER_BAD_RESPONSE')
  assert.equal(bad200.ok, false)

  mode = '502'
  const bad502 = await byName.bk_snap.execute({}, { signal: signal() })
  assert.equal(bad502.code, 'ADAPTER_HTTP_ERROR')
  assert.equal(bad502.ok, false)
  assert.equal(bad502.retryable, true)
  assert.match(bad502.hint, /502/)
})

test('timeout maps to ADAPTER_DAEMON_UNREACHABLE and hides the token', async t => {
  const dir = await mkdtemp(path.join(tmpdir(), 'dsh-bk-unit-'))
  t.after(() => rm(dir, { recursive: true, force: true }))
  const secret = 'TIMEOUT-SECRET-TOKEN'
  const tokenFile = await makeTokenFile(dir, secret)
  const w = await listen(async (req, res) => {
    await readBody(req)
    await new Promise(r => setTimeout(r, 400))
    res.setHeader('content-type', 'application/json')
    res.end(JSON.stringify({ ok: true }))
  })
  t.after(() => { w.server.closeAllConnections?.(); return w.close() })
  const { byName } = mount({ baseUrl: w.baseUrl, tokenFile, profile: 'default', timeoutMs: 80 })
  const result = await byName.bk_open.execute({ url: 'https://example.com' }, { signal: signal() })
  assert.equal(result.ok, false)
  assert.equal(result.code, 'ADAPTER_DAEMON_UNREACHABLE')
  assert.equal(result.retryable, true)
  assert.match(result.hint, /超时/)
  assert.ok(!JSON.stringify(result).includes(secret))
})

test('caller abort propagates instead of being wrapped as a daemon failure', async t => {
  const dir = await mkdtemp(path.join(tmpdir(), 'dsh-bk-unit-'))
  t.after(() => rm(dir, { recursive: true, force: true }))
  const tokenFile = await makeTokenFile(dir)
  const w = await listen(async (req, res) => {
    await readBody(req)
    await new Promise(r => setTimeout(r, 300))
    res.end('{"ok":true}')
  })
  t.after(() => { w.server.closeAllConnections?.(); return w.close() })
  const { byName } = mount({ baseUrl: w.baseUrl, tokenFile, profile: 'default', timeoutMs: 3000 })
  const controller = new AbortController()
  setTimeout(() => controller.abort(new DOMException('caller cancelled', 'AbortError')), 50)
  await assert.rejects(
    () => byName.bk_snap.execute({}, { signal: controller.signal }),
    err => err?.name === 'AbortError',
  )
})