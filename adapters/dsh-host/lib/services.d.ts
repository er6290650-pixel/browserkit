/** Official DSH runtime packages used in the headless host. */
import type { Context } from '@deepseek-ai/cordis';
export declare const DSH_RUNTIME_VERSION = "0.3.0-rc.5";
export declare const CORE_SERVICES: readonly ["tools", "systemPrompt", "sessionProjections", "logger"];
/** Human-readable list of service names provided by this headless host. */
export declare function describeHostServices(options: {
    fs?: boolean;
    web?: boolean;
    settings?: boolean;
}): string[];
export type HostContext = Context;
