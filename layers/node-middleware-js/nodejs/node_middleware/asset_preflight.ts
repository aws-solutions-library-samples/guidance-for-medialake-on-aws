/**
 * `{{assets.<id>.resolve(accepts=...)}}` references — peer of Python's
 * `medialake_node_core/asset_preflight.py`.
 *
 * For a REFERENCE asset named by a literal id at authoring time (a watermark, a
 * logo). For the asset the run was launched on, use `{{subject.*}}`.
 *
 *     {{assets.<assetId>.resolve(accepts=proxy/viewing).url}}
 *     {{assets.<assetId>.resolve(accepts=proxy/viewing|source/original, maxHeight=720).uri}}
 *     {{assets.<assetId>.resolve(accepts=still/thumbnail)}}          (bare -> object)
 *
 * Identical references resolve once; references sharing an `accepts` list share
 * one batch call. An unresolvable reference THROWS. Same grammar and messages as
 * Python; `runtime_parity.test.mjs` pins the regexes together.
 */

/** `{{assets.<assetId>.resolve(<args>)[.<accessor>]}}` */
export const ASSET_REF_RE =
    /\{\{\s*assets\.([A-Za-z0-9_\-]+)\.resolve\(([^)]*)\)(?:\.([A-Za-z]+))?\s*\}\}/;
/** `key=value` inside `resolve(...)`; the value admits `/` and `|` so a purpose list survives. */
export const PARAM_RE = /([A-Za-z0-9_]+)\s*=\s*([A-Za-z0-9_\-/|]+)/;

const ACCESSORS = new Set(["url", "uri", "purpose", "representationId", "componentId"]);

/** An `{{assets.*}}` reference is malformed, or names an unresolvable asset. */
export class AssetRefError extends Error {
    constructor(message: string) {
        super(message);
        this.name = "AssetRefError";
    }
}

/** Posts one batch resolve and returns the parsed JSON body. */
export type BatchResolve = (body: Record<string, unknown>) => Promise<unknown>;

type Constraints = Record<string, string | number>;

function parseArgs(rawArgs: string): { accepts: string[]; constraints: Constraints } {
    const params: Constraints = {};
    for (const match of rawArgs.matchAll(new RegExp(PARAM_RE.source, "g"))) {
        const [, key, value] = match;
        params[key] = /^-?\d+$/.test(value) ? Number(value) : value;
    }
    const rawAccepts = params.accepts;
    delete params.accepts;
    if (rawAccepts === undefined) {
        throw new AssetRefError(
            `missing 'accepts' in asset resolve() call: ${JSON.stringify(rawArgs)} — ` +
                "name the purposes you will take, most preferred first " +
                "(e.g. accepts=proxy/viewing|source/original)",
        );
    }
    const accepts = String(rawAccepts).split("|").filter(Boolean);
    if (accepts.length === 0) {
        throw new AssetRefError(`empty 'accepts' in asset resolve() call: ${JSON.stringify(rawArgs)}`);
    }
    return { accepts, constraints: params };
}

function refKey(assetId: string, accepts: string[], constraints: Constraints): string {
    const sorted = Object.keys(constraints)
        .sort()
        .map((k) => [k, constraints[k]]);
    return JSON.stringify([assetId, accepts, sorted]);
}

function accessorValue(item: Record<string, unknown>, accessor: string | undefined): unknown {
    const components = Array.isArray(item.components)
        ? (item.components as Array<Record<string, unknown>>)
        : [];
    const primaryId = item.primaryComponentId;
    const component =
        components.find((c) => c.component_id === primaryId) ?? components[0] ?? {};
    const location = (component.location as Record<string, unknown> | undefined) ?? {};
    const url = location.signed_url || location.uri;
    if (accessor === undefined) {
        return {
            assetId: item.assetId,
            representationId: item.representationId,
            purpose: item.purpose,
            componentId: component.component_id,
            uri: location.uri,
            url,
        };
    }
    switch (accessor) {
        case "url":
            return url;
        case "uri":
            return location.uri;
        case "purpose":
            return item.purpose;
        case "representationId":
            return item.representationId;
        case "componentId":
            return component.component_id;
        default:
            throw new AssetRefError(
                `unknown asset accessor '${accessor}'; expected one of ${[...ACCESSORS].sort().join(", ")}`,
            );
    }
}

function walkStrings(node: unknown, visit: (s: string) => void): void {
    if (typeof node === "string") visit(node);
    else if (Array.isArray(node)) node.forEach((item) => walkStrings(item, visit));
    else if (node !== null && typeof node === "object") {
        Object.values(node).forEach((v) => walkStrings(v, visit));
    }
}

/**
 * The unique `{{assets.*}}` references in `config`, as `{kind, id, accepts}` —
 * the `consumed` lineage shape. Malformed refs are skipped: lineage collection
 * must never be what fails a run.
 */
export function collectAssetRefs(config: Record<string, unknown>): Array<Record<string, unknown>> {
    const refs: Array<Record<string, unknown>> = [];
    const seen = new Set<string>();
    walkStrings(config, (s) => {
        for (const match of s.matchAll(new RegExp(ASSET_REF_RE.source, "g"))) {
            let parsed;
            try {
                parsed = parseArgs(match[2]);
            } catch {
                continue;
            }
            const key = refKey(match[1], parsed.accepts, parsed.constraints);
            if (!seen.has(key)) {
                seen.add(key);
                refs.push({ kind: "asset", id: match[1], accepts: parsed.accepts });
            }
        }
    });
    return refs;
}

/**
 * Resolve every `{{assets.*}}` reference in `config`; a new object is returned.
 *
 * @throws AssetRefError a malformed reference, or an asset that did not resolve.
 */
export async function preflightResolveAssets(
    config: Record<string, unknown>,
    batchResolve: BatchResolve | null,
): Promise<Record<string, unknown>> {
    const targets: Array<{ assetId: string; accepts: string[]; constraints: Constraints }> = [];
    const seen = new Set<string>();
    walkStrings(config, (s) => {
        for (const match of s.matchAll(new RegExp(ASSET_REF_RE.source, "g"))) {
            const parsed = parseArgs(match[2]);
            const key = refKey(match[1], parsed.accepts, parsed.constraints);
            if (!seen.has(key)) {
                seen.add(key);
                targets.push({ assetId: match[1], ...parsed });
            }
        }
    });
    if (targets.length === 0) return structuredClone(config);
    if (batchResolve === null) {
        throw new AssetRefError(
            "config references {{assets.*}} but no Asset Service is configured (ASSET_SERVICE_URL)",
        );
    }

    // Grouped by accepts: the batch request declares one accepts list for all items.
    const groups = new Map<string, { accepts: string[]; items: typeof targets }>();
    for (const target of targets) {
        const key = JSON.stringify(target.accepts);
        if (!groups.has(key)) groups.set(key, { accepts: target.accepts, items: [] });
        groups.get(key)!.items.push(target);
    }

    const resolved = new Map<string, Record<string, unknown>>();
    for (const { accepts, items } of groups.values()) {
        const payload = (await batchResolve({
            accepts,
            sign: true,
            requests: items.map((t) => ({ assetId: t.assetId, constraints: t.constraints })),
        })) as { data?: { results?: unknown[] } } | null;
        const results = payload?.data?.results ?? [];
        if (results.length !== items.length) {
            throw new AssetRefError(
                `batch resolve returned ${results.length} results for ${items.length} requests; ` +
                    "refusing to match them up by guesswork",
            );
        }
        // Positional: results[i] corresponds to requests[i].
        items.forEach((target, i) => {
            const item = (results[i] ?? {}) as Record<string, unknown>;
            if (item.decision !== "resolved") {
                const error = (item.error as Record<string, unknown> | undefined) ?? {};
                throw new AssetRefError(
                    `asset '${target.assetId}' could not be resolved for accepts=${JSON.stringify(accepts)}: ` +
                        `${error.code ?? item.decision ?? "unknown"} (${error.reason ?? "no reason given"})`,
                );
            }
            resolved.set(refKey(target.assetId, accepts, target.constraints), item);
        });
    }

    const valueFor = (match: RegExpMatchArray): unknown => {
        const { accepts, constraints } = parseArgs(match[2]);
        return accessorValue(resolved.get(refKey(match[1], accepts, constraints))!, match[3]);
    };
    const substitute = (value: string): unknown => {
        const wholeMatch = new RegExp(`^${ASSET_REF_RE.source}$`).exec(value.trim());
        if (wholeMatch) return valueFor(wholeMatch);
        return value.replace(new RegExp(ASSET_REF_RE.source, "g"), (...args) =>
            String(valueFor(args.slice(0, 4) as unknown as RegExpMatchArray)),
        );
    };
    const walk = (node: unknown): unknown => {
        if (typeof node === "string") return node.includes("{{") ? substitute(node) : node;
        if (Array.isArray(node)) return node.map(walk);
        if (node !== null && typeof node === "object") {
            return Object.fromEntries(Object.entries(node).map(([k, v]) => [k, walk(v)]));
        }
        return node;
    };
    return walk(config) as Record<string, unknown>;
}
