/**
 * Record every outbound call a node makes while its handler runs — the JS peer
 * of `medialake_node_core/call_recorder.py`.
 *
 * SAME document (`calls.json`, schema `medialake.calls/1`, document role
 * `calls`), SAME redaction rules and SAME limits as the Python recorder, so the
 * step inspector reads one shape whichever runtime ran the step.
 * `call_recorder.test.mjs` pins the rules; change both runtimes together.
 *
 * Capture points, all funnelled into {@link record}:
 *
 * - `signedFetch` (./http.ts) — the single HTTP egress: every Models Service
 *   call (ModelsClient passes `kind: "models"`), every Asset Service call, every
 *   other signed request;
 * - AWS SDK v3 — one wrapper on `@smithy/smithy-client`'s `Client.prototype.send`
 *   (see {@link installSdkHook}), so every SDK client, whenever it was made, is
 *   covered.
 *
 * Recording is active only between {@link start} and {@link stop}, which the
 * handler wraps around the user function — so the middleware's own reads and
 * writes are never recorded. One invocation runs per process, so a module-level
 * recording is exact.
 *
 * Safety, applied to every value before it is kept: headers are allowlisted;
 * presigned-URL signatures and tokens are stripped from every string;
 * credential-named keys are redacted; bytes and streams are summarised, never
 * read; long strings are truncated; at most {@link MAX_CALLS} calls and
 * {@link MAX_DOCUMENT_BYTES} are kept and the rest counted. Recording never
 * throws. `MEDIALAKE_RECORD_CALLS=off` disables it.
 */

export const SCHEMA = "medialake.calls/1";
export const MAX_CALLS = 200;
export const MAX_STRING_CHARS = 16 * 1024;
export const MAX_DOCUMENT_BYTES = 2 * 1024 * 1024;
export const MAX_DEPTH = 12;

const HEADER_ALLOWLIST = new Set([
    "content-type",
    "content-length",
    "x-amzn-requestid",
    "x-amz-request-id",
    "x-request-id",
    "x-correlation-id",
    "x-idempotency-key",
    "idempotency-key",
    "retry-after",
]);

const SIGNING_PARAMS =
    /([?&](?:x-amz-signature|x-amz-credential|x-amz-security-token|signature|sig|x-goog-signature|x-goog-credential|token|access_token|api_key|apikey|key-pair-id|policy)=)[^&#\s"']*/gi;

const SECRET_KEYS =
    /^(authorization|x-amz-security-token|password|secret|secret_access_key|secretaccesskey|session_token|sessiontoken|api_key|apikey|access_token|client_secret|private_key|credentials)$/i;

export interface RecordedCall {
    at: string;
    kind: string;
    target: string;
    operation: string;
    status: number | string | null;
    duration_ms: number | null;
    request: unknown;
    response: unknown;
    error?: string;
}

export interface CallsDocument {
    schema: string;
    started_at: string;
    ended_at: string;
    count: number;
    omitted: number;
    calls: RecordedCall[];
}

interface Recording {
    calls: RecordedCall[];
    omitted: number;
    size: number;
    startedAt: string;
}

let active: Recording | null = null;

export function enabled(): boolean {
    const v = (process.env.MEDIALAKE_RECORD_CALLS ?? "on").trim().toLowerCase();
    return !["off", "0", "false", "no"].includes(v);
}

export async function start(): Promise<void> {
    if (!enabled()) return;
    await installSdkHook();
    active = { calls: [], omitted: 0, size: 0, startedAt: new Date().toISOString() };
}

export function stop(): CallsDocument | null {
    const rec = active;
    active = null;
    if (!rec) return null;
    return {
        schema: SCHEMA,
        started_at: rec.startedAt,
        ended_at: new Date().toISOString(),
        count: rec.calls.length + rec.omitted,
        omitted: rec.omitted,
        calls: rec.calls,
    };
}

export function isRecording(): boolean {
    return active !== null;
}

export function record(call: {
    kind: string;
    target: string;
    operation: string;
    request?: unknown;
    response?: unknown;
    status?: number | string | null;
    durationMs?: number | null;
    error?: string;
}): void {
    const rec = active;
    if (!rec) return;
    try {
        const entry: RecordedCall = {
            at: new Date().toISOString(),
            kind: call.kind,
            target: scrubString(call.target),
            operation: call.operation,
            status: call.status ?? null,
            duration_ms: call.durationMs != null ? Math.round(call.durationMs * 10) / 10 : null,
            request: sanitize(call.request),
            response: sanitize(call.response),
        };
        if (call.error) entry.error = scrubString(call.error).slice(0, MAX_STRING_CHARS);
        const size = JSON.stringify(entry).length;
        if (rec !== active) return;
        if (rec.calls.length >= MAX_CALLS || rec.size + size > MAX_DOCUMENT_BYTES) {
            rec.omitted += 1;
            return;
        }
        rec.calls.push(entry);
        rec.size += size;
    } catch {
        // Recording must never break a node.
    }
}

// ---------------------------------------------------------------------------
// Sanitising
// ---------------------------------------------------------------------------

/** The recordable subset of a header set (allowlist only). */
export function headers(raw: unknown): Record<string, string> {
    const out: Record<string, string> = {};
    if (!raw) return out;
    const entries: Iterable<[string, string]> =
        typeof (raw as Headers).forEach === "function" && typeof (raw as Headers).get === "function"
            ? (() => {
                  const list: [string, string][] = [];
                  (raw as Headers).forEach((v, k) => list.push([k, v]));
                  return list;
              })()
            : Array.isArray(raw)
              ? (raw as [string, string][])
              : Object.entries(raw as Record<string, string>);
    for (const [k, v] of entries) {
        if (HEADER_ALLOWLIST.has(String(k).toLowerCase())) out[k] = String(v);
    }
    return out;
}

export function scrubString(value: string): string {
    return value.replace(SIGNING_PARAMS, "$1REDACTED");
}

export function sanitize(value: unknown, depth = 0): unknown {
    if (value === null || value === undefined) return value ?? null;
    if (typeof value === "boolean" || typeof value === "number") return value;
    if (typeof value === "bigint") return value.toString();
    if (typeof value === "string") {
        const s = scrubString(value);
        return s.length > MAX_STRING_CHARS ? `${s.slice(0, MAX_STRING_CHARS)}… <truncated, ${s.length} chars>` : s;
    }
    if (value instanceof Uint8Array || value instanceof ArrayBuffer) {
        return `<${value.byteLength} bytes>`;
    }
    if (value instanceof Date) return value.toISOString();
    if (depth >= MAX_DEPTH) return "<nested too deep>";
    if (Array.isArray(value)) return value.map((v) => sanitize(v, depth + 1));
    if (typeof value === "object") {
        // Streams (Node Readable, web ReadableStream, Blob) are never read.
        const v = value as Record<string, unknown>;
        if (typeof v.pipe === "function" || typeof v.getReader === "function" || typeof v.arrayBuffer === "function") {
            return `<stream ${value.constructor?.name ?? "object"}>`;
        }
        const out: Record<string, unknown> = {};
        for (const [k, inner] of Object.entries(v)) {
            out[k] = SECRET_KEYS.test(k) ? "REDACTED" : sanitize(inner, depth + 1);
        }
        return out;
    }
    return scrubString(String(value)).slice(0, MAX_STRING_CHARS);
}

/** A request/response body as a value: parsed JSON when it is JSON. */
export function parseBody(body: unknown): unknown {
    if (body === undefined || body === null || body === "") return null;
    if (typeof body === "string") {
        try {
            return JSON.parse(body);
        } catch {
            return body;
        }
    }
    return body;
}

// ---------------------------------------------------------------------------
// AWS SDK v3 capture
// ---------------------------------------------------------------------------

let sdkHookInstalled = false;

/**
 * Wrap the AWS SDK v3 base `Client.prototype.send` once. Every SDK client
 * inherits it, so one wrapper covers them all; outside a recording it is a
 * straight pass-through.
 *
 * The base class is found through `S3Client`'s prototype chain rather than by
 * importing it by path: it lives in `@smithy/smithy-client` in older SDKs and
 * inside `@smithy/core` in newer ones, and a node bundles the middleware against
 * ITS OWN dependency tree — importing a path the node does not declare fails the
 * node's build. `@aws-sdk/client-s3` is already a declared requirement (ctx.s3
 * uses it), and it resolves to the same copy the node's own clients use, so the
 * base found here is the one they inherit. Unresolvable (unit tests) → no-op.
 */
export async function installSdkHook(
    loader?: () => Promise<{ S3Client?: unknown; Client?: unknown }>,
): Promise<void> {
    if (sdkHookInstalled) return;
    let proto: { send?: (...a: unknown[]) => Promise<unknown> } | undefined;
    try {
        const mod = (await (loader ? loader() : import("@aws-sdk/client-s3"))) as {
            S3Client?: { prototype: object };
            Client?: { prototype: object };
        };
        // A test may hand the base class directly; otherwise walk up from S3Client.
        if (mod.Client) proto = mod.Client.prototype as typeof proto;
        else if (mod.S3Client) {
            let p: object | null = Object.getPrototypeOf(mod.S3Client.prototype);
            while (p && !Object.prototype.hasOwnProperty.call(p, "send")) p = Object.getPrototypeOf(p);
            proto = (p ?? undefined) as typeof proto;
        }
    } catch {
        return;
    }
    if (!proto || typeof proto.send !== "function") return;
    const original = proto.send as ((this: unknown, ...a: unknown[]) => Promise<unknown>) & { _medialakeRecorded?: boolean };
    if (original._medialakeRecorded) {
        sdkHookInstalled = true;
        return;
    }
    const wrapped = async function (this: unknown, ...args: unknown[]): Promise<unknown> {
        if (!active) return original.apply(this, args);
        const command = args[0] as
            | { input?: unknown; schema?: unknown; constructor?: { name?: string } }
            | undefined;
        const operation = commandOperation(command);
        const config = (this as { config?: { serviceId?: string; region?: unknown } }).config ?? {};
        let region: unknown = config.region;
        if (typeof region === "function") {
            try {
                region = await (region as () => Promise<unknown>)();
            } catch {
                region = undefined;
            }
        }
        const service = (config.serviceId ?? (this as { constructor?: { name?: string } }).constructor?.name ?? "aws")
            .toString()
            .replace(/Client$/, "")
            .toLowerCase();
        const target = `${service}${region ? ` (${region})` : ""}`;
        const started = performance.now();
        try {
            const result = (await original.apply(this, args)) as Record<string, unknown> | undefined;
            record({
                kind: "aws",
                target,
                operation,
                request: command?.input,
                response: sdkResponse(result),
                status: (result?.$metadata as { httpStatusCode?: number } | undefined)?.httpStatusCode ?? null,
                durationMs: performance.now() - started,
            });
            return result;
        } catch (err) {
            const meta = (err as { $metadata?: { httpStatusCode?: number } }).$metadata;
            record({
                kind: "aws",
                target,
                operation,
                request: command?.input,
                status: meta?.httpStatusCode ?? null,
                durationMs: performance.now() - started,
                error: `${(err as Error)?.name ?? "Error"}: ${(err as Error)?.message ?? String(err)}`,
            });
            throw err;
        }
    } as typeof original;
    wrapped._medialakeRecorded = true;
    proto.send = wrapped;
    sdkHookInstalled = true;
}

/**
 * The operation a command performs. Current SDKs carry it in the command's
 * schema (`[kind, namespace, "HeadObject", …]`); a bundler may rename the class
 * (`HeadObjectCommand2`), so the class name is only the fallback.
 */
function commandOperation(command: { schema?: unknown; constructor?: { name?: string } } | undefined): string {
    const schema = command?.schema;
    if (Array.isArray(schema) && typeof schema[2] === "string" && schema[2]) return schema[2];
    return (command?.constructor?.name ?? "Command").replace(/\d+$/, "").replace(/Command$/, "") || "Command";
}

/** An SDK response without transport noise; the request id is kept. */
function sdkResponse(result: Record<string, unknown> | undefined): unknown {
    if (!result || typeof result !== "object") return result ?? null;
    const { $metadata, ...rest } = result as { $metadata?: { requestId?: string } };
    return $metadata?.requestId ? { ...rest, _request_id: $metadata.requestId } : rest;
}

/** Test seam: forget the installed hook so a test can install a fresh one. */
export function _resetForTests(): void {
    active = null;
    sdkHookInstalled = false;
}
