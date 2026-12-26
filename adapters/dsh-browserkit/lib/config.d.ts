/**
 * Adapter configuration: validated once when the Cordis plugin is applied.
 * The token itself is never stored in config — only the path of the token file,
 * which is re-read before every daemon request.
 */
import Schema from '@deepseek-ai/schemastery';
export interface Config {
    /** browserkit daemon origin; loopback only so the token is never sent off-machine. */
    baseUrl: string;
    /** Path to browserkit's data/daemon.token (absolute path recommended). */
    tokenFile: string;
    /** Default browserkit profile used when a tool call omits `profile`. */
    profile: string;
    /** Per-request timeout in milliseconds. */
    timeoutMs: number;
}
export interface ResolvedConfig {
    baseUrl: string;
    tokenFile: string;
    profile: string;
    timeoutMs: number;
}
export declare const Config: Schema<Config>;
export declare function resolveConfig(input: Config): ResolvedConfig;
