/**
 * The node's own `node-manifest.json`, as shipped beside its code (the build copies
 * it into the package root). Read once per cold start for the declarations that
 * change runtime behaviour — today `lineage.outputPolicy`. Absent manifest →
 * defaults; the catalog is never consulted at run time. Parity with
 * `medialake_node_core.node_manifest`. `NODE_LINEAGE_OUTPUT_POLICY` overrides.
 */

import { existsSync, readFileSync } from "node:fs";
import { join } from "node:path";
import { OUTPUT_POLICIES } from "./provenance.ts";

export const MANIFEST_FILENAME = "node-manifest.json";
export const POLICY_ENV = "NODE_LINEAGE_OUTPUT_POLICY";

let cached: Record<string, unknown> | undefined;

function candidatePaths(): string[] {
    const roots = [process.env.NODE_MANIFEST_PATH ?? "", process.env.LAMBDA_TASK_ROOT ?? "", process.cwd()];
    return roots
        .filter((r) => r)
        .map((r) => (r.endsWith(MANIFEST_FILENAME) ? r : join(r, MANIFEST_FILENAME)));
}

/** The shipped manifest, or `{}` when none travels with this package. */
export function loadNodeManifest(): Record<string, unknown> {
    if (cached) return cached;
    for (const path of candidatePaths()) {
        try {
            if (existsSync(path)) {
                const data = JSON.parse(readFileSync(path, "utf-8"));
                const loaded: Record<string, unknown> =
                    typeof data === "object" && data !== null ? data : {};
                cached = loaded;
                return loaded;
            }
        } catch {
            continue;
        }
    }
    const empty: Record<string, unknown> = {};
    cached = empty;
    return empty;
}

/** Test hook: forget the cached manifest. */
export function resetNodeManifestCache(): void {
    cached = undefined;
}

/** `lineage.outputPolicy` for this node: env override, manifest, else `auto`. */
export function lineageOutputPolicy(): string {
    const override = (process.env[POLICY_ENV] ?? "").trim();
    if (OUTPUT_POLICIES.has(override)) return override;
    const lineage = loadNodeManifest().lineage;
    const policy =
        typeof lineage === "object" && lineage !== null
            ? (lineage as Record<string, unknown>).outputPolicy
            : undefined;
    return typeof policy === "string" && OUTPUT_POLICIES.has(policy) ? policy : "auto";
}
