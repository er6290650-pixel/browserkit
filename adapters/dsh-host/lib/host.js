/** Headless DSH host: official Cordis/DSH runtime + bundle loader + shared tool registry. */
import path from 'node:path';
import { Context, Service } from '@deepseek-ai/cordis';
import SystemPrompt from '@deepseek-ai/dsh-system-prompt';
import ToolsService from '@deepseek-ai/dsh-tools';
import * as NativeToolRegistry from '@deepseek-ai/dsh-tool-registry-native';
import FsLocal from '@deepseek-ai/dsh-fs-local';
import WebRuntime from '@deepseek-ai/dsh-web';
import { HeadlessSettingsService } from './settings.js';
import { readBundle } from './bundle.js';
import { describeHostServices } from './services.js';
/**
 * Minimal SessionProjections stub required by SystemPrompt's Service.init.
 * It exposes the same surface the real SystemPrompt needs while keeping the
 * host headless (no session log / agent loop).
 */
class SessionProjectionsStub extends Service {
    constructor(ctx) {
        super(ctx, 'sessionProjections');
    }
    async register() {
        return { stateOf() { return { needsRebuild: false, committed: [] }; } };
    }
}
const FIBER_PENDING = 0;
const FIBER_ACTIVE = 2;
const FIBER_FAILED = 3;
function errorMessage(error) {
    const text = error instanceof Error ? error.message : String(error);
    return text.replace(/\s+/g, ' ').trim().slice(0, 600);
}
function toolsOf(ctx) {
    return ctx.tools.getAll();
}
function pickPluginModule(mod) {
    if (typeof mod?.apply === 'function')
        return mod;
    const candidate = mod?.default;
    if (typeof candidate === 'function' || typeof candidate?.apply === 'function')
        return candidate;
    return mod;
}
function requiredInject(inject) {
    if (Array.isArray(inject))
        return inject.filter((x) => typeof x === 'string');
    if (inject && typeof inject === 'object') {
        const record = inject;
        if (Array.isArray(record.required))
            return record.required.filter((x) => typeof x === 'string');
        return Object.entries(record)
            .filter(([, value]) => {
            if (value === false || value === null || value === undefined)
                return false;
            if (typeof value === 'object' && value.required === false)
                return false;
            return true;
        })
            .map(([key]) => key);
    }
    return [];
}
function mergeConfig(options, spec, row) {
    const table = options.pluginConfig ?? {};
    return {
        ...(row.config ?? {}),
        ...(table[spec] ?? {}),
        ...(table[row.name] ?? {}),
        ...(table[row.id] ?? {}),
    };
}
function summarizeStatus(rows) {
    const active = rows.filter(r => r.status === 'active').length;
    const pending = rows.filter(r => r.status === 'pending').length;
    const failed = rows.filter(r => r.status === 'failed').length;
    const skipped = rows.filter(r => r.status === 'skipped').length;
    if (active > 0)
        return pending > 0 || failed > 0 || skipped > 0 ? 'partial' : 'compatible';
    if (pending > 0)
        return 'needs-services';
    if (failed > 0)
        return 'failed';
    if (rows.length > 0 && rows.every(r => r.status === 'disabled'))
        return 'disabled';
    return 'unsupported';
}
async function mountBase(ctx, options) {
    const stack = [];
    const mount = async (plugin, config) => {
        const fiber = await ctx.plugin(plugin, config);
        stack.push(fiber);
        return fiber;
    };
    await mount(SessionProjectionsStub);
    await mount(SystemPrompt);
    await mount(ToolsService);
    await mount(NativeToolRegistry);
    let settings;
    if (options.services?.settings !== false) {
        await mount(HeadlessSettingsService);
        settings = ctx.settings;
    }
    if (options.services?.fs !== false) {
        const cwd = path.resolve(options.fsCwd ?? process.cwd());
        await mount(FsLocal, { cwd });
    }
    if (options.services?.web !== false) {
        await mount(WebRuntime, {});
        if (settings) {
            const initial = {};
            if (process.env.DSH_WEB_SEARCH_PROVIDER)
                initial.searchProvider = process.env.DSH_WEB_SEARCH_PROVIDER;
            if (process.env.DSH_WEB_FETCH_PROVIDER)
                initial.fetchProvider = process.env.DSH_WEB_FETCH_PROVIDER;
            settings.registerNamespace('web', initial);
            ctx.web.config = {
                searchProvider: { get: () => settings?.getNamespaceValue('web')?.searchProvider },
                fetchProvider: { get: () => settings?.getNamespaceValue('web')?.fetchProvider },
            };
        }
    }
    return {
        services: describeHostServices({
            fs: options.services?.fs,
            web: options.services?.web,
            settings: options.services?.settings,
        }),
        fibers: stack,
    };
}
async function loadPluginInto(ctx, spec, options, available, pluginFibers, owners) {
    const report = { package: spec, status: 'failed', rows: [], tools: [] };
    if (options.disabledPlugins?.includes(spec)) {
        report.status = 'disabled';
        report.error = 'disabled by host config';
        return report;
    }
    let manifest;
    try {
        manifest = await readBundle(spec);
    }
    catch (error) {
        const code = error?.code;
        report.status = code === 'NO_BUNDLE_PATCH' ? 'unsupported' : 'failed';
        report.error = errorMessage(error);
        return report;
    }
    report.version = manifest.version;
    for (const row of manifest.rows) {
        const rowReport = { id: row.id, name: row.name, status: 'skipped', tools: [], missing: [] };
        report.rows.push(rowReport);
        if (row.disabled) {
            rowReport.status = 'disabled';
            rowReport.error = 'disabled in bundle patch';
            continue;
        }
        let imported;
        try {
            imported = await import(row.name);
        }
        catch (error) {
            rowReport.status = 'skipped';
            rowReport.error = `cannot import row package "${row.name}": ${errorMessage(error)}`;
            continue;
        }
        const plugin = pickPluginModule(imported);
        if (typeof plugin !== 'function' && typeof plugin?.apply !== 'function') {
            rowReport.status = 'failed';
            rowReport.error = `row module "${row.name}" exports neither a plugin function nor an apply(ctx) object`;
            continue;
        }
        const inject = requiredInject(plugin.inject);
        const missing = inject.filter(service => !available.has(service));
        const before = new Set(toolsOf(ctx).map(t => t.name));
        const rowConfig = mergeConfig(options, spec, row);
        if (options.services?.settings !== false)
            ctx.settings?.registerNamespace(row.id, rowConfig);
        let fiber;
        try {
            fiber = await ctx.plugin(plugin, rowConfig);
        }
        catch (error) {
            rowReport.status = 'failed';
            rowReport.error = errorMessage(error);
            continue;
        }
        pluginFibers.push(fiber);
        await new Promise(resolve => setTimeout(resolve, Math.max(0, options.settleMs ?? 100)));
        const state = Number(fiber?.state);
        if (state === FIBER_ACTIVE) {
            const added = toolsOf(ctx).filter(t => !before.has(t.name));
            rowReport.status = 'active';
            rowReport.tools = added.map(t => String(t.name));
            for (const tool of added)
                owners.set(String(tool.name), { plugin: spec, rowId: row.id });
        }
        else if (state === FIBER_PENDING) {
            rowReport.status = 'pending';
            rowReport.missing = missing.length > 0 ? missing : [...inject];
            rowReport.error = `waiting for missing service(s): ${(rowReport.missing.join(', ') || 'unknown')}`;
        }
        else if (state === FIBER_FAILED) {
            rowReport.status = 'failed';
            rowReport.error = errorMessage(fiber?.error ?? 'plugin fiber failed during apply');
        }
        else {
            rowReport.status = 'failed';
            rowReport.error = `unexpected fiber state ${String(fiber?.state)}`;
        }
    }
    report.tools = [...new Set(report.rows.flatMap(r => r.tools))];
    report.status = summarizeStatus(report.rows);
    if (report.status === 'needs-services') {
        const missing = [...new Set(report.rows.filter(r => r.status === 'pending').flatMap(r => r.missing))];
        if (missing.length > 0)
            report.error = `missing service(s): ${missing.join(', ')}`;
    }
    else if (report.status === 'failed') {
        report.error = report.rows.find(r => r.status === 'failed')?.error ?? 'plugin failed to load';
    }
    else if (report.status === 'unsupported') {
        report.error = report.rows[0]?.error ?? 'no active row in bundle patch';
    }
    return report;
}
let callSequence = 0;
/** Create a headless DSH host and load the requested bundle plugins into one shared registry. */
export async function createHost(options = {}) {
    const ctx = new Context();
    const { services, fibers: baseFibers } = await mountBase(ctx, options);
    const available = new Set(services);
    const pluginFibers = [];
    const owners = new Map();
    const reports = [];
    let closed = false;
    for (const spec of options.plugins ?? []) {
        let report;
        try {
            report = await loadPluginInto(ctx, spec, options, available, pluginFibers, owners);
        }
        catch (error) {
            report = { package: spec, status: 'failed', rows: [], tools: [], error: errorMessage(error) };
        }
        reports.push(report);
    }
    const host = {
        reports,
        services,
        tools() {
            if (closed)
                return [];
            return toolsOf(ctx).map((tool) => {
                const owner = owners.get(String(tool.name));
                return {
                    name: String(tool.name),
                    description: String(tool.description ?? ''),
                    ...(owner ? { plugin: owner.plugin, rowId: owner.rowId } : {}),
                    ...(tool.parameters !== undefined ? { parameters: tool.parameters } : {}),
                };
            });
        },
        async callTool(name, args = {}, timeoutMs = 120_000) {
            if (closed) {
                return { tool: name, isError: true, value: { ok: false, code: 'DSH_HOST_CLOSED', hint: 'host has been closed' }, content: [] };
            }
            if (!toolsOf(ctx).some(t => t.name === name)) {
                return {
                    tool: name,
                    isError: true,
                    value: { ok: false, code: 'DSH_HOST_UNKNOWN_TOOL', hint: `tool "${name}" is not registered in this host` },
                    content: [],
                };
            }
            const duration = Number.isFinite(timeoutMs) && timeoutMs > 0 ? Math.floor(timeoutMs) : 120_000;
            const id = `dsh-host-call-${++callSequence}`;
            try {
                const batch = await ctx.tools.execute({
                    calls: [{ type: 'tool-call', id, name, arguments: JSON.stringify(args ?? {}) }],
                    signal: AbortSignal.timeout(duration),
                });
                const result = batch?.results?.[0]?.result;
                if (!result) {
                    return {
                        tool: name,
                        isError: true,
                        value: { ok: false, code: 'DSH_HOST_NO_RESULT', hint: 'DSH tools pipeline returned no result' },
                        content: [],
                    };
                }
                return {
                    tool: name,
                    isError: Boolean(result.isError),
                    value: result.value,
                    content: result.content ?? [],
                };
            }
            catch (error) {
                return {
                    tool: name,
                    isError: true,
                    value: { ok: false, code: 'DSH_HOST_CALL_FAILED', hint: errorMessage(error), retryable: false },
                    content: [],
                };
            }
        },
        async close() {
            if (closed)
                return;
            closed = true;
            for (const fiber of [...pluginFibers, ...baseFibers].reverse()) {
                try {
                    await fiber?.dispose?.();
                }
                catch { /* best-effort teardown */ }
            }
        },
    };
    return host;
}
/** Probe each plugin in an isolated fresh host so one plugin cannot affect another's report. */
export async function probePlugins(plugins, options = {}) {
    const reports = [];
    for (const spec of plugins) {
        try {
            const host = await createHost({ ...options, plugins: [spec] });
            reports.push(host.reports[0] ?? { package: spec, status: 'failed', rows: [], tools: [], error: 'no report produced' });
            await host.close();
        }
        catch (error) {
            reports.push({ package: spec, status: 'failed', rows: [], tools: [], error: errorMessage(error) });
        }
    }
    return reports;
}
