/** Public types shared by the dsh-host runtime, CLI and tests. */
export interface HostServicesOptions {
    /** Mount the official @deepseek-ai/dsh-fs-local backend as ctx.fs. Default true. */
    fs?: boolean;
    /** Mount the official @deepseek-ai/dsh-web runtime as ctx.web. Default true. */
    web?: boolean;
    /** Mount the headless in-memory ctx.settings service. Default true. */
    settings?: boolean;
}
export interface HostOptions {
    /** DSH bundle package names to load, in order. */
    plugins?: string[];
    /** Per-plugin/row config overrides: keys may be the package name, row.name or row.id. */
    pluginConfig?: Record<string, Record<string, unknown>>;
    /** Bundle package names to skip entirely. */
    disabledPlugins?: string[];
    services?: HostServicesOptions;
    /** Working directory for ctx.fs and relative plugin paths. Defaults to process.cwd(). */
    fsCwd?: string;
    /** Grace period after mounting one row, in ms. Default 100. */
    settleMs?: number;
}
export type RowStatus = 'active' | 'pending' | 'failed' | 'skipped' | 'disabled';
export interface RowReport {
    id: string;
    name: string;
    status: RowStatus;
    tools: string[];
    missing: string[];
    error?: string;
}
export type PluginStatus = 'compatible' | 'partial' | 'needs-services' | 'failed' | 'unsupported' | 'disabled';
export interface PluginReport {
    package: string;
    version?: string;
    status: PluginStatus;
    rows: RowReport[];
    tools: string[];
    error?: string;
}
export interface ToolInfo {
    name: string;
    description: string;
    plugin?: string;
    rowId?: string;
    parameters?: unknown;
}
export interface ToolCallResult {
    tool: string;
    isError: boolean;
    value: unknown;
    content: unknown;
}
export interface DshHost {
    readonly reports: PluginReport[];
    readonly services: string[];
    /** All tools currently registered in the shared DSH ToolsService. */
    tools(): ToolInfo[];
    /** Execute a tool through the real DSH ctx.tools.execute pipeline. */
    callTool(name: string, args?: Record<string, unknown>, timeoutMs?: number): Promise<ToolCallResult>;
    /** Unload all plugin and host service fibers. */
    close(): Promise<void>;
}
