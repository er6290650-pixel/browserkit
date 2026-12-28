import { Service, type Context, type Fiber } from '@deepseek-ai/cordis';
export interface SettingsDescriptor {
    ns: string;
    autoGenerate: boolean;
    schema: {
        uid?: string;
    };
    value: unknown;
    revision: number;
    base?: unknown;
    user?: unknown;
    applies: 'live';
    secrets?: {
        path: string[];
        set: boolean;
    }[];
}
/**
 * Minimal in-memory `ctx.settings` implementation for the headless host.
 *
 * The official @deepseek-ai/dsh-settings package depends on a profile
 * config-editor and Loader document. This sidecar does not own a profile, so
 * we expose the same read/write surface over session-local namespaces. Writes
 * are intentionally ephemeral; plugins that only require the service to be
 * present (e.g. dsh-free-search) can activate and take over web providers.
 */
export declare class HeadlessSettingsService extends Service {
    readonly writable = true;
    private readonly entries;
    private readonly presentations;
    constructor(ctx: Context);
    registerNamespace(ns: string, initial?: Record<string, unknown>): void;
    getNamespaceValue(ns: string): Record<string, unknown> | undefined;
    configure(presentation: {
        auto?: boolean;
    }, owner?: Fiber): () => void;
    describe(options?: {
        redactSecrets?: boolean;
    }): SettingsDescriptor[];
    update(ns: string, patch: object, expectedRevision?: number): Promise<void>;
    replace(ns: string, section: object, expectedRevision?: number): Promise<void>;
    mutate(ns: string, ops: readonly {
        op: string;
        path: readonly string[];
        value?: unknown;
    }[], expectedRevision?: number): Promise<void>;
    private write;
}
declare module '@deepseek-ai/cordis' {
    interface Context {
        settings: HeadlessSettingsService;
    }
}
