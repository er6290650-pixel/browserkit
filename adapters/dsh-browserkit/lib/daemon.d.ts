import type { JsonValue } from '@deepseek-ai/dsh-util-values';
import type { ResolvedConfig } from './config.js';
export declare const CODES: {
    readonly unreachable: "ADAPTER_DAEMON_UNREACHABLE";
    readonly tokenUnavailable: "ADAPTER_TOKEN_UNAVAILABLE";
    readonly badResponse: "ADAPTER_BAD_RESPONSE";
    readonly httpError: "ADAPTER_HTTP_ERROR";
};
export declare function postDaemon(config: ResolvedConfig, path: '/open' | '/action' | '/close', payload: Record<string, unknown>, signal: AbortSignal): Promise<JsonValue>;
