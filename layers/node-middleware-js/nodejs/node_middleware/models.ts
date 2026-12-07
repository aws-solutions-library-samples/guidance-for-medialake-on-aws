/**
 * Models Service client (`ctx.models`).
 *
 * Parity with the Python middleware's ModelsClient. A node references a model
 * with a tagged reference; the client maps it to the service's unified `model`
 * field and POSTs to the Models Service over the shared API (SigV4), carrying
 * X-Tenant-Id + X-Correlation-Id. Signing and transport are delegated to the
 * shared `signedFetch` helper so this stays testable; the default path uses
 * global `fetch` and signs with the AWS SDK provided by the layer build.
 */

import { createHash } from "node:crypto";
import { signedFetch } from "./http.ts";

export type ModelRef =
    | string
    | { kind?: "alias"; aliasId: string }
    | { kind?: "providerModel"; providerId: string; providerModelId: string; region?: string };

/**
 * Entity ids a pipeline node attaches so its spend is attributable.
 *
 * Only these keys cross the boundary: the Models Service drops an unknown
 * callerContext key, because a key its cost views cannot project would imply
 * attribution no query can honour.
 */
export interface CallerContext {
    pipelineId?: string;
    nodeId?: string;
    executionId?: string;
    /** The node run that made the call — the step-level join key for the Pipelines
     * model-cost ledger (E-3), where `executionId` is only the run-level one. */
    nodeRunId?: string;
    /**
     * The Map iteration this invocation is, as a STRING.
     *
     * A string because `cleanCallerContext` drops falsy values and the numeric `0` — the
     * first iteration, and the one whose job every other iteration was being handed — would
     * be dropped by it.
     *
     * Presently always absent: the JS middleware has no chunk awareness (it does not read
     * `chunk_index`, nor a chunk's input/output documents), so a JS node cannot be a
     * map-items processor and cannot hit the collision this guards. It is declared and
     * honoured anyway so that whoever adds that awareness inherits the correct behaviour
     * instead of rediscovering the fault in production, as the Python side did.
     */
    chunkIndex?: string;
}

export class ModelInvocationError extends Error {
    code?: string;
    statusCode?: number;
    constructor(message: string, opts?: { code?: string; statusCode?: number }) {
        super(message);
        this.name = "ModelInvocationError";
        this.code = opts?.code;
        this.statusCode = opts?.statusCode;
    }
}

interface ModelsClientOptions {
    baseUrl: string;
    tenantId: string;
    correlationId: string;
    region?: string;
    timeoutMs?: number;
    /** Injectable transport for tests; defaults to global fetch. */
    fetchFn?: typeof fetch;
    /**
     * This node's own entity ids, attached to every request so the Models
     * Service records WHICH node invoked a model rather than merely that a
     * node did. `X-Source-Service: pipeline-node` alone is a flat label, so
     * per-node and per-pipeline spend were unattributable without it.
     */
    callerContext?: CallerContext;
    /**
     * This node's INSTANCE id in the pipeline graph (`n_detect_submit`). Keys the
     * idempotency header only and is never sent: `callerContext.nodeId` is the node
     * TYPE, and two instances of one node keyed on it presented the same key, so the
     * Models Service handed the second the first one's job.
     */
    instanceId?: string;
}

export class ModelsClient {
    private readonly baseUrl: string;
    private readonly tenantId: string;
    private readonly correlationId: string;
    private readonly region: string;
    private readonly timeoutMs: number;
    private readonly fetchFn?: typeof fetch;
    private readonly callerContext?: CallerContext;
    private readonly instanceId?: string;
    /**
     * Monotonic per client instance.
     *
     * A client lives for one node execution, so this restarts at 0 when the node is
     * retried — which is exactly what makes a retry's derived keys match the
     * original attempt's and so de-duplicate against it.
     */
    private callIndex = 0;

    constructor(opts: ModelsClientOptions) {
        this.baseUrl = (opts.baseUrl || "").replace(/\/+$/, "");
        this.tenantId = opts.tenantId;
        this.correlationId = opts.correlationId;
        this.region = opts.region ?? process.env.AWS_REGION ?? "us-east-1";
        this.timeoutMs = opts.timeoutMs ?? 60_000;
        this.fetchFn = opts.fetchFn;
        this.callerContext = ModelsClient.cleanCallerContext(opts.callerContext);
        this.instanceId = opts.instanceId || undefined;
    }

    async invoke(
        model: ModelRef,
        input: Record<string, unknown>,
        opts: { mode?: string; prompt?: unknown; stream?: boolean; metadata?: Record<string, unknown> } = {},
    ): Promise<Record<string, unknown>> {
        const body: Record<string, unknown> = {
            model: ModelsClient.modelField(model),
            mode: opts.mode ?? "chat",
            stream: opts.stream ?? false,
            input,
            metadata: opts.metadata ?? {},
        };
        if (opts.prompt !== undefined) body.prompt = opts.prompt;
        return this.post("/v1/models/invoke", body);
    }

    async embed(
        model: ModelRef,
        items: Array<Record<string, unknown>>,
        opts: { options?: Record<string, unknown>; metadata?: Record<string, unknown> } = {},
    ): Promise<Record<string, unknown>> {
        const body: Record<string, unknown> = {
            model: ModelsClient.modelField(model),
            async: false,
            input: { items },
            metadata: opts.metadata ?? {},
        };
        if (opts.options !== undefined) body.options = opts.options;
        return this.post("/v1/models/embed", body);
    }

    async generateImage(
        model: ModelRef,
        prompt: string,
        opts: { config?: Record<string, unknown>; metadata?: Record<string, unknown> } = {},
    ): Promise<Record<string, unknown>> {
        const imageInput: Record<string, unknown> = { prompt };
        if (opts.config) imageInput.config = opts.config;
        return this.post("/v1/models/generate/image", {
            model: ModelsClient.modelField(model),
            input: imageInput,
            metadata: opts.metadata ?? {},
        });
    }

    /**
     * Fetch an async job's status/result: GET /v1/models/jobs/{jobId}.
     * Used by nodes to poll an async job (e.g. image generation) to completion.
     */
    async getJob(jobId: string): Promise<Record<string, unknown>> {
        if (!jobId) throw new ModelInvocationError("jobId must be non-empty");
        return this.request("GET", `/v1/models/jobs/${jobId}`);
    }

    /** Drop empty ids so an absent value is omitted rather than sent blank. */
    private static cleanCallerContext(context?: CallerContext): CallerContext | undefined {
        if (!context) return undefined;
        const entries = Object.entries(context).filter(([, value]) => Boolean(value));
        return entries.length > 0 ? (Object.fromEntries(entries) as CallerContext) : undefined;
    }

    static modelField(model: ModelRef): unknown {
        if (typeof model === "string") {
            if (!model) throw new ModelInvocationError("model reference string must be non-empty");
            return model;
        }
        if (model && typeof model === "object") {
            if ("aliasId" in model && model.aliasId) return { aliasId: model.aliasId };
            if ("providerId" in model && "providerModelId" in model && model.providerId && model.providerModelId) {
                const field: Record<string, string> = {
                    providerId: model.providerId,
                    providerModelId: model.providerModelId,
                };
                if (model.region) field.region = model.region;
                return field;
            }
        }
        throw new ModelInvocationError(
            "model reference must be {kind:'alias',aliasId} or {kind:'providerModel',providerId,providerModelId,region?}",
        );
    }

    /**
     * Derive a de-duplication key for the next call this client makes.
     *
     * `sha256(executionId:nodeRef:chunkIndex:callIndex)`, and each part is load-bearing:
     *
     * - `executionId` and `nodeRef` make the key stable when Step Functions retries
     *   the node, so the retry rejoins the job already in flight rather than
     *   starting a second billed one.
     * - `nodeRef` is the node INSTANCE id, falling back to the node type
     *   (`callerContext.nodeId`) only when no instance id is known. Keyed on the type,
     *   two instances of one node in one pipeline presented the same key and the second
     *   was handed the first one's job — observed on the Python side, where an
     *   identification submit received the detection job and its wait hung on it.
     * - `chunkIndex` distinguishes MAP ITERATIONS. Without it every iteration of a
     *   fanned-out node presents the same key — same execution, same node, and `callIndex`
     *   restarting at 0 in each iteration's own fresh Lambda — so the Models Service
     *   deduplicates them and hands every iteration the FIRST one's job. Measured on the
     *   Python side: an 11-window transcription fan-out produced 11 byte-identical chunk
     *   outputs, each carrying one window's cues, and reported success.
     * - `callIndex` keeps two DIFFERENT calls from the same node apart. Hashing the
     *   request body instead would look equivalent and is not: a node that
     *   deliberately invokes the same model twice with identical input would have
     *   its second call answered with the first one's job.
     *
     * Returns undefined when there is no execution identity to key on; the service
     * then derives its own as a backstop, so the protection degrades rather than
     * disappearing.
     */
    private nextIdempotencyKey(): string | undefined {
        const executionId = this.callerContext?.executionId;
        const nodeRef = this.instanceId || this.callerContext?.nodeId;
        if (!executionId || !nodeRef) return undefined;

        // Restarts at 0 for a new client, and a client lives for one node
        // execution — which is what makes a retry's keys match the original's.
        const index = this.callIndex++;
        const chunkIndex = this.callerContext?.chunkIndex ?? "";
        return createHash("sha256")
            .update(`${executionId}:${nodeRef}:${chunkIndex}:${index}`)
            .digest("hex");
    }

    private async post(path: string, body: Record<string, unknown>): Promise<Record<string, unknown>> {
        return this.request("POST", path, body);
    }

    private async request(
        method: string,
        path: string,
        body?: Record<string, unknown>,
    ): Promise<Record<string, unknown>> {
        if (!this.baseUrl) {
            throw new ModelInvocationError(
                "MODELS_SERVICE_URL is not configured; the node cannot reach the Models Service",
            );
        }
        const url = `${this.baseUrl}${path}`;
        // Attached here rather than in each verb, so a new verb cannot ship
        // unattributed by omission.
        const withCaller =
            body !== undefined && this.callerContext && body.callerContext === undefined
                ? { ...body, callerContext: this.callerContext }
                : body;
        const payload = withCaller !== undefined ? JSON.stringify(withCaller) : "";
        const baseHeaders: Record<string, string> = {
            "Content-Type": "application/json",
            "X-Tenant-Id": this.tenantId,
            "X-Correlation-Id": this.correlationId,
        };

        // Derived ONCE per logical call, before any retry. A retry of the same call
        // must present the same key so the Models Service recognises it and returns
        // the job already in flight, instead of starting and billing a second
        // invocation of a model that can run for fifteen minutes.
        const idempotencyKey = this.nextIdempotencyKey();
        if (idempotencyKey) baseHeaders["Idempotency-Key"] = idempotencyKey;

        const init: RequestInit = { method, headers: baseHeaders };
        if (withCaller !== undefined) init.body = payload;

        // Signing and transport delegated to shared signedFetch helper (./http.ts).
        const resp = await signedFetch(url, init, {
            fetchFn: this.fetchFn,
            region: this.region,
            service: "execute-api",
            recordKind: "models",
        });

        let parsed: Record<string, unknown> = {};
        try {
            parsed = (await resp.json()) as Record<string, unknown>;
        } catch {
            parsed = {};
        }
        if (!resp.ok) {
            const err = (parsed.error as { code?: string; message?: string } | undefined) ?? {};
            throw new ModelInvocationError(err.message ?? `Models Service returned status ${resp.status}`, {
                code: err.code,
                statusCode: resp.status,
            });
        }
        return (parsed.data as Record<string, unknown> | undefined) ?? parsed;
    }
}
