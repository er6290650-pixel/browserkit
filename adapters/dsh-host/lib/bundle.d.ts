export interface BundleRow {
    id: string;
    name: string;
    config?: Record<string, unknown>;
    disabled?: boolean;
}
export interface BundleManifest {
    packageName: string;
    version?: string;
    packageRoot: string;
    patchPath: string;
    rows: BundleRow[];
}
export declare class BundleError extends Error {
    readonly code: string;
    constructor(code: string, message: string);
}
/** Extract inserted rows from a DSH cordis.patch.yml document (array of patch operations). */
export declare function extractRows(document: unknown, defaultName: string): BundleRow[];
/** Resolve an installed DSH bundle package and parse its patch layer. */
export declare function readBundle(spec: string): Promise<BundleManifest>;
