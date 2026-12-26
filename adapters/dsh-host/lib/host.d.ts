import type { DshHost, HostOptions, PluginReport } from './types.js';
/** Create a headless DSH host and load the requested bundle plugins into one shared registry. */
export declare function createHost(options?: HostOptions): Promise<DshHost>;
/** Probe each plugin in an isolated fresh host so one plugin cannot affect another's report. */
export declare function probePlugins(plugins: string[], options?: HostOptions): Promise<PluginReport[]>;
