/**
 * dsh-browserkit — a Cordis plugin for DeepSeek Harness (DSH).
 *
 * Registers only three tools (bk_open, bk_snap, bk_close) against an already
 * running local browserkit daemon. Disposal of the plugin fiber unregisters all
 * three tools through DSH's effect-scoped tool registry.
 */
import type { Context } from '@deepseek-ai/cordis';
import { type Config as AdapterConfig } from './config.js';
export declare const name = "dsh-browserkit";
export declare const inject: string[];
export { Config, resolveConfig } from './config.js';
export type { Config as BrowserkitAdapterConfig } from './config.js';
export declare function apply(ctx: Context, config: AdapterConfig): void;
