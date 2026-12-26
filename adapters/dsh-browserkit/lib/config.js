/**
 * Adapter configuration: validated once when the Cordis plugin is applied.
 * The token itself is never stored in config — only the path of the token file,
 * which is re-read before every daemon request.
 */
import Schema from '@deepseek-ai/schemastery';
const LOOPBACK_HOSTS = new Set(['127.0.0.1', 'localhost', '[::1]', '::1']);
export const Config = Schema.object({
    baseUrl: Schema.string().default('http://127.0.0.1:8765'),
    tokenFile: Schema.string().default('data/daemon.token'),
    profile: Schema.string().default('default'),
    timeoutMs: Schema.number().default(120000),
});
export function resolveConfig(input) {
    const baseUrlInput = String(input?.baseUrl ?? '').trim();
    let url;
    try {
        url = new URL(baseUrlInput);
    }
    catch {
        throw new Error('dsh-browserkit: baseUrl must be a valid http(s) loopback URL');
    }
    if (url.protocol !== 'http:' && url.protocol !== 'https:') {
        throw new Error('dsh-browserkit: baseUrl must use http or https');
    }
    if (!LOOPBACK_HOSTS.has(url.hostname)) {
        throw new Error('dsh-browserkit: baseUrl must target a loopback host (127.0.0.1, localhost or ::1)');
    }
    if (url.username || url.password) {
        throw new Error('dsh-browserkit: baseUrl must not embed credentials');
    }
    if (url.pathname !== '/' || url.search || url.hash) {
        throw new Error('dsh-browserkit: baseUrl must be an origin without path, query or fragment');
    }
    const tokenFile = String(input?.tokenFile ?? '').trim();
    if (!tokenFile)
        throw new Error('dsh-browserkit: tokenFile must not be empty');
    const profile = String(input?.profile ?? '').trim();
    if (!profile)
        throw new Error('dsh-browserkit: profile must not be empty');
    const timeoutMs = Number(input?.timeoutMs);
    if (!Number.isFinite(timeoutMs) || timeoutMs <= 0 || timeoutMs > 2_147_483_647) {
        throw new Error('dsh-browserkit: timeoutMs must be a positive finite number');
    }
    return { baseUrl: url.origin, tokenFile, profile, timeoutMs: Math.floor(timeoutMs) };
}
