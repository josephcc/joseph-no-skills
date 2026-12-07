// Types for parts.mjs, so the page (src/) can import the same split/assemble the daemon uses.
export declare const VOLATILE: string[];
export declare function splitBundle(bundle: Record<string, unknown>): Record<string, unknown>;
export declare function assembleBundle(parts: Record<string, unknown>): Record<string, unknown> | null;
export declare function hashInput(value: unknown): unknown;
export declare function diffManifest(before: Record<string, string> | null | undefined, after: Record<string, string> | null | undefined): string[];
