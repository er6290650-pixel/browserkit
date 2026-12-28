#!/usr/bin/env node
/** dsh-host CLI: doctor / tools / call. Keeps stdout machine-readable JSON. */
import { readFile } from 'node:fs/promises';
import path from 'node:path';
import { createHost, probePlugins } from './host.js';
import { describeHostServices, DSH_RUNTIME_VERSION } from './services.js';
const writeStdout = process.stdout.write.bind(process.stdout);
// Third-party DSH plugins (and Cordis logger) may log to stdout; keep it clean for JSON output.
console.log = (...args) => { console.error(...args); };
console.info = (...args) => { console.error(...args); };
console.debug = (...args) => { console.error(...args); };
const HELP = `dsh-host 0.1.0 - headless host for DSH bundle plugins

Usage:
  dsh-host doctor [--config <file>] [--plugins a,b] [--no-fs] [--no-web] [--no-settings]
  dsh-host tools  [--config <file>] [--plugins a,b] [--no-fs] [--no-web] [--no-settings]
  dsh-host call <tool> [--args '<json>' | --args-file <file>] [--timeout <ms>] [--config <file>] [--plugins a,b]
  dsh-host help | version

Notes:
  --config defaults to ./dsh-host.config.json when present.
  Tools run through the real DSH ctx.tools.execute pipeline; plugin code is untrusted Node code.
  Plugin loading is explicit opt-in via --plugins or --config; nothing is auto-discovered.
`;
function parseArgs(argv) {
    const positional = [];
    const flags = {};
    for (let i = 0; i < argv.length; i += 1) {
        const arg = argv[i];
        if (arg.startsWith('--')) {
            const eq = arg.indexOf('=');
            if (eq > 2) {
                flags[arg.slice(2, eq)] = arg.slice(eq + 1);
            }
            else {
                const key = arg.slice(2);
                const next = argv[i + 1];
                if (next !== undefined && !next.startsWith('--')) {
                    flags[key] = next;
                    i += 1;
                }
                else {
                    flags[key] = true;
                }
            }
        }
        else {
            positional.push(arg);
        }
    }
    return { positional, flags };
}
function replacer(_key, value) {
    if (typeof value === 'bigint')
        return value.toString();
    if (value instanceof Error)
        return { name: value.name, message: value.message };
    return value;
}
function writeJson(value) {
    const text = JSON.stringify(value, replacer, 2) ?? 'null';
    writeStdout(`${text}\n`);
}
function asString(value) {
    return typeof value === 'string' ? value : undefined;
}
async function loadConfig(cwd, flags, explicit) {
    const configFlag = asString(flags.config) ?? process.env.DSH_HOST_CONFIG;
    const configPath = configFlag ? path.resolve(cwd, configFlag) : path.join(cwd, 'dsh-host.config.json');
    try {
        return JSON.parse(await readFile(configPath, 'utf8'));
    }
    catch (error) {
        if (!configFlag && !explicit)
            return {};
        throw new Error(`cannot read config ${configPath}: ${error instanceof Error ? error.message : String(error)}`);
    }
}
async function buildOptions(cwd, flags, explicit) {
    const config = await loadConfig(cwd, flags, explicit);
    const configPlugins = Array.isArray(config.plugins) ? config.plugins.filter((x) => typeof x === 'string') : [];
    const flagPlugins = asString(flags.plugins);
    const plugins = flagPlugins !== undefined
        ? flagPlugins.split(',').map(x => x.trim()).filter(Boolean)
        : configPlugins;
    const configServices = config.services && typeof config.services === 'object' ? config.services : {};
    const services = {
        fs: configServices.fs !== false && !flags['no-fs'],
        web: configServices.web !== false && !flags['no-web'],
        settings: configServices.settings !== false && !flags['no-settings'],
    };
    const configPluginConfig = config.pluginConfig && typeof config.pluginConfig === 'object'
        ? config.pluginConfig
        : {};
    const configDisabled = Array.isArray(config.disabledPlugins)
        ? config.disabledPlugins.filter((x) => typeof x === 'string')
        : [];
    const fsCwd = asString(flags['fs-cwd']) ?? (typeof config.fsCwd === 'string' ? config.fsCwd : undefined);
    return {
        plugins,
        pluginConfig: configPluginConfig,
        disabledPlugins: configDisabled,
        services,
        fsCwd: fsCwd ? path.resolve(cwd, fsCwd) : cwd,
        settleMs: typeof config.settleMs === 'number' ? config.settleMs : undefined,
    };
}
async function readCallArgs(cwd, flags) {
    const argsFile = asString(flags['args-file']);
    const raw = argsFile ? await readFile(path.resolve(cwd, argsFile), 'utf8') : asString(flags.args);
    if (raw === undefined)
        return {};
    let parsed;
    try {
        parsed = JSON.parse(raw);
    }
    catch (error) {
        throw new Error(`invalid args JSON: ${error instanceof Error ? error.message : String(error)}`);
    }
    if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) {
        throw new Error('call args must be a JSON object');
    }
    return parsed;
}
async function main() {
    const { positional, flags } = parseArgs(process.argv.slice(2));
    const command = positional[0] ?? 'help';
    if (flags.help || command === 'help' || command === '--help') {
        writeStdout(HELP);
        return 0;
    }
    if (command === 'version' || command === '--version') {
        writeJson({ name: 'dsh-host', version: '0.1.0', dshRuntime: DSH_RUNTIME_VERSION });
        return 0;
    }
    const cwd = process.cwd();
    const explicitConfig = flags.config !== undefined || process.env.DSH_HOST_CONFIG !== undefined;
    if (command === 'doctor') {
        const options = await buildOptions(cwd, flags, explicitConfig);
        const reports = await probePlugins(options.plugins ?? [], options);
        writeJson({
            dshRuntime: DSH_RUNTIME_VERSION,
            services: describeHostServices(options.services ?? {}),
            plugins: reports,
        });
        return 0;
    }
    if (command === 'tools') {
        const options = await buildOptions(cwd, flags, explicitConfig);
        const host = await createHost(options);
        try {
            writeJson({
                dshRuntime: DSH_RUNTIME_VERSION,
                services: host.services,
                plugins: host.reports,
                tools: host.tools(),
            });
        }
        finally {
            await host.close();
        }
        return 0;
    }
    if (command === 'call') {
        const tool = positional[1];
        if (!tool)
            throw new Error('call requires a tool name');
        const options = await buildOptions(cwd, flags, explicitConfig);
        const args = await readCallArgs(cwd, flags);
        const timeoutFlag = asString(flags.timeout);
        const timeoutMs = timeoutFlag !== undefined ? Number(timeoutFlag) : 120_000;
        if (!Number.isFinite(timeoutMs) || timeoutMs <= 0)
            throw new Error('--timeout must be a positive number of milliseconds');
        const host = await createHost(options);
        try {
            if (!host.tools().some(t => t.name === tool)) {
                writeJson({
                    tool,
                    isError: true,
                    value: { ok: false, code: 'DSH_HOST_UNKNOWN_TOOL', hint: `tool "${tool}" is not registered in this host` },
                    content: [],
                });
                return 2;
            }
            const result = await host.callTool(tool, args, timeoutMs);
            writeJson(result);
            return 0;
        }
        finally {
            await host.close();
        }
    }
    throw new Error(`unknown command "${command}" (try: dsh-host help)`);
}
main()
    .then((code) => { process.exitCode = code; })
    .catch((error) => {
    writeJson({ error: { code: 'DSH_HOST_CLI_ERROR', message: error instanceof Error ? error.message : String(error) } });
    process.exitCode = 1;
});
