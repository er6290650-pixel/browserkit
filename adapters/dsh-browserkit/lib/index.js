import { resolveConfig } from './config.js';
import { createBrowserkitTools } from './tools.js';
export const name = 'dsh-browserkit';
export const inject = ['tools'];
export { Config, resolveConfig } from './config.js';
export function apply(ctx, config) {
    const resolved = resolveConfig(config);
    for (const tool of createBrowserkitTools(resolved)) {
        ctx.tools.register(tool);
    }
}
