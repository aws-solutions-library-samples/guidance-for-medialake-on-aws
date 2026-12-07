/**
 * Canonical JSON serialization + the replay digest identity set.
 *
 * The TypeScript twin of
 * `layers/node-middleware-python/python/medialake_node_core/canonical_json.py`.
 * Both runtimes MUST produce byte-identical output — a divergence silently
 * breaks every replay key (conformance is a correctness
 * boundary, AR-P2-4). Shared cross-runtime vectors live at
 * `contracts/replay/canonical-json-vectors.json`.
 *
 * Rules:
 * 1. Object keys sorted lexicographically at every depth (UTF-16 code
 *    units — the JS default string sort; the Python side matches it).
 * 2. Arrays preserve order (callers sort order-insensitive fields).
 * 3. `null`/`undefined` object values are omitted; `null` inside arrays
 *    is preserved.
 * 4. Strings escaped exactly like `JSON.stringify` (raw UTF-8 output).
 * 5. Canonical number form = ECMAScript `Number::toString` (i.e. `String(n)`).
 * 6. Output is minified.
 *
 * All digests are written `sha256:<hex>`. CRC64NVME checksums are read
 * verbatim from the Asset Component, never recomputed.
 */

import { createHash } from "node:crypto";

// Ephemeral fields dropped before hashing (camelCase + snake_case).
export const EPHEMERAL_FIELDS: ReadonlySet<string> = new Set([
    "requestId",
    "request_id",
    "traceId",
    "trace_id",
    "debugRunId",
    "debug_run_id",
    "retryCount",
    "retry_count",
    "retry_attempt",
    "retryAttempt",
    "lambdaRequestId",
    "lambda_request_id",
    "xrayTraceId",
    "xray_trace_id",
    "correlationId",
    "correlation_id",
    "executionId",
    "execution_id",
    "executionPrefix",
    "execution_prefix",
    "pathPrefix",
    "path_prefix",
]);

// ---------------------------------------------------------------------------
// Canonical serializer
// ---------------------------------------------------------------------------

/**
 * Serialize `value` to canonical JSON (minified).
 *
 * Throws TypeError for non-JSON types and ValueError-equivalent (RangeError)
 * for NaN/Infinity — canonical input must already be plain JSON data.
 */
export function canonicalJson(value: unknown): string {
    if (value === null) return "null";
    const t = typeof value;
    if (t === "boolean") return value ? "true" : "false";
    if (t === "number") {
        if (!Number.isFinite(value as number)) {
            throw new RangeError("NaN/Infinity are not valid canonical JSON numbers");
        }
        // Object.is(-0, value) → "0": String(-0) is "0" already.
        return String(value);
    }
    if (t === "string") return JSON.stringify(value);
    if (Array.isArray(value)) {
        return (
            "[" +
            value
                .map((v) => (v === null || v === undefined ? "null" : canonicalJson(v)))
                .join(",") +
            "]"
        );
    }
    if (t === "object") {
        const proto = Object.getPrototypeOf(value);
        if (proto !== Object.prototype && proto !== null) {
            // Sets/Maps/Dates/class instances would silently serialize as {}
            // — a fork from the Python twin's TypeError. Reject them.
            throw new TypeError(
                `Type ${(value as object).constructor?.name ?? "object"} is not canonical-JSON serializable`,
            );
        }
        const obj = value as Record<string, unknown>;
        const parts: string[] = [];
        for (const key of Object.keys(obj).sort()) {
            const item = obj[key];
            if (item === null || item === undefined) continue; // rule 3
            parts.push(JSON.stringify(key) + ":" + canonicalJson(item));
        }
        return "{" + parts.join(",") + "}";
    }
    throw new TypeError(`Type ${t} is not canonical-JSON serializable`);
}

/** Recursively drop ephemeral fields from objects before hashing. */
export function dropEphemeral(value: unknown, extraFields?: Iterable<string>): unknown {
    const fields = extraFields
        ? new Set([...EPHEMERAL_FIELDS, ...extraFields])
        : EPHEMERAL_FIELDS;
    if (Array.isArray(value)) {
        return value.map((v) => dropEphemeral(v, extraFields));
    }
    if (value !== null && typeof value === "object") {
        const out: Record<string, unknown> = {};
        for (const [k, v] of Object.entries(value as Record<string, unknown>)) {
            if (!fields.has(k)) out[k] = dropEphemeral(v, extraFields);
        }
        return out;
    }
    return value;
}

// ---------------------------------------------------------------------------
// Digest identity set
// ---------------------------------------------------------------------------

/** `sha256:<hex>` over the canonical JSON encoding of `value`. */
export function sha256Digest(value: unknown): string {
    const hash = createHash("sha256").update(canonicalJson(value), "utf8").digest("hex");
    return `sha256:${hash}`;
}

/** Digest of the fully-resolved step config, ephemeral fields dropped. */
export function resolvedStepConfigDigest(resolvedConfig: Record<string, unknown>): string {
    return sha256Digest(dropEphemeral(resolvedConfig));
}

export interface ContentChecksum {
    algorithm: string;
    value: string;
}

/**
 * Read a CRC64NVME checksum **verbatim** off an Asset Component.
 * Returns null when absent — the step run is then non-reusable.
 */
export function readChecksumVerbatim(
    component: Record<string, unknown>,
): ContentChecksum | null {
    const checksum = component.checksum as Record<string, unknown> | undefined;
    if (checksum && typeof checksum === "object" && checksum.value) {
        return {
            algorithm: String(checksum.algorithm ?? "CRC64NVME"),
            value: String(checksum.value),
        };
    }
    const flat = component.checksum_value ?? component.checksumValue;
    if (flat) return { algorithm: "CRC64NVME", value: String(flat) };
    return null;
}

/** Derive the `CRC64NVME:{value}` key — equals the Asset GSI1 `HASH#` form. */
export function checksumKey(checksum: ContentChecksum): string {
    return `${checksum.algorithm}:${checksum.value}`;
}

export interface NormalizedInput {
    role: string;
    [key: string]: unknown;
}

/** Normalize an essence/S3 artifact input (decision A). */
export function normalizeS3Input(args: {
    role: string;
    s3Uri: string;
    checksum: ContentChecksum;
    contentType?: string;
}): NormalizedInput {
    return {
        role: args.role,
        s3Uri: args.s3Uri,
        checksum: { algorithm: args.checksum.algorithm, value: args.checksum.value },
        contentType: args.contentType ?? "",
    };
}

/** Normalize an inline control-flow input (`text`/`json`/`any` handles). */
export function normalizeInlineInput(args: { role: string; value: unknown }): NormalizedInput {
    return { role: args.role, kind: "inline", valueDigest: sha256Digest(args.value) };
}

/** Digest over the declared input set, sorted by role (decision A). */
export function declaredInputSetDigest(normalizedInputs: NormalizedInput[]): string {
    const ordered = [...normalizedInputs].sort((a, b) =>
        String(a.role ?? "") < String(b.role ?? "")
            ? -1
            : String(a.role ?? "") > String(b.role ?? "")
              ? 1
              : 0,
    );
    return sha256Digest(ordered);
}

/** The authoritative step identity digest (includes the code digest). */
export function stepDigest(args: {
    stepName: string;
    nodeId: string;
    nodeVersion: string;
    runtime: string;
    handlerIdentity: string;
    codePackageDigest: string;
    replaySchemaVersion?: string;
    outputContractVersion?: string;
}): string {
    return sha256Digest({
        stepName: args.stepName,
        nodeId: args.nodeId,
        nodeVersion: args.nodeVersion,
        runtime: args.runtime,
        handlerIdentity: args.handlerIdentity,
        codePackageDigest: args.codePackageDigest,
        replaySchemaVersion: args.replaySchemaVersion ?? "1",
        outputContractVersion: args.outputContractVersion ?? "1",
    });
}

/** The composite, asset-centric step replay key (decision 1). */
export function stepReplayKey(args: {
    tenantId: string;
    environmentId: string;
    assetId: string;
    assetChecksum: string;
    pipelineDigest: string;
    stepName: string;
    stepDigest: string;
    resolvedStepConfigDigest: string;
    declaredInputSetDigest: string;
    allowReuse: boolean;
}): string {
    return sha256Digest({
        tenantId: args.tenantId,
        environmentId: args.environmentId,
        assetId: args.assetId,
        assetChecksum: args.assetChecksum,
        pipelineDigest: args.pipelineDigest,
        stepName: args.stepName,
        stepDigest: args.stepDigest,
        resolvedStepConfigDigest: args.resolvedStepConfigDigest,
        declaredInputSetDigest: args.declaredInputSetDigest,
        allowReuse: args.allowReuse,
    });
}
