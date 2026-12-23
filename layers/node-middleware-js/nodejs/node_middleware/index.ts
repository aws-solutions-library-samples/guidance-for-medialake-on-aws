/**
 * Node execution middleware for Media Lake pipeline nodes (JS/TS).
 *
 * `nodeHandler` is the JS peer of the Python middleware's `@node_handler`
 * decorator. One contract, two runtimes — the phases below are in the same
 * order, persist the same documents, emit the same events, fail the same way
 * and return the same response. `runtime_parity.test.mjs` pins the two
 * together so they cannot drift.
 *
 * Node 24 runtime, async-only (no callback handler forms).
 *
 * ## Phases
 *
 * 1. Extract the SFN `context` block (`{context:{...}}`, or flat for a direct
 *    invoke) and validate the required identity fields.
 * 2. Build the `NodeContext`: config, S3 helpers (execution-prefix enforced),
 *    assets, models, cost meter, logger, log coordinates, task token.
 * 3. Emit `NodeRunStarted` before any work happens, so a run killed outright
 *    (timeout, OOM) still leaves identity and log coordinates on the step row.
 * 4. Resolve the declared subject, then `{{subject.*}}`, `{{assets.*}}` and
 *    `{{nodes.*}}` config references (any miss fails the run), then inputs from S3 — own
 *    `input.json`, then fan-in from each inbound edge's `output.json`. The SFN
 *    payload never carries node data. A failure here takes the same
 *    path as a handler failure (error.json, failed NodeRunCompleted).
 * 5. Run the handler under a timeout guard; coerce its return into a `NodeOutput`.
 * 6. Persist `resolved-config.json` on BOTH paths, then either
 *    `output.json` + `metadata.json` + byte artifacts, or `error.json`.
 * 7. Emit metrics and
 *    `NodeRunCompleted` carrying every document, artifact and metered unit.
 * 8. On failure, THROW a class-named contract error (no-swallow) so the
 *    ASL's Retry/Catch can see it. On success, return the slim S3-URI
 *    response the ASL `ResultSelector` reads.
 *
 * ## Usage
 *
 * ```typescript
 * import { nodeHandler, NodeOutput } from 'node_middleware';
 *
 * export const handler = nodeHandler(async (ctx, inputs) => {
 *   const sourceUri = inputs.data.source_uri ?? ctx.config.source_uri;
 *   const bytes = await render(sourceUri);
 *   return new NodeOutput({
 *     data: { width: 1920, height: 1080 },
 *     artifacts: { 'proxy.webp': bytes },   // uploaded + typed by the middleware
 *   });
 * });
 * ```
 *
 * A plain object return is treated as `data`, so the common case stays terse.
 *
 * ## Deliberate feature boundary vs the Python middleware
 *
 * These Python middleware features have NO JS equivalent, and a JS node that
 * needs one must be written in Python instead. They are listed here rather
 * than silently absent, and pinned by `runtime_parity.test.mjs` so the list
 * cannot rot:
 *
 * - Async task-token job submission (`submit_async_job`). `ctx.task_token` is
 *   exposed, but registering the pending job is the node's own job.
 * - `ctx.time` / `ctx.events` / `ctx.http` convenience helpers.
 */

import { outputGeneration } from "./provenance.ts";
import { lineageOutputPolicy } from "./node_manifest.ts";
import * as callRecorder from "./call_recorder.ts";
import {
    classifyError,
    errorEvidence,
    NodeContractError,
    NodeTimeoutError,
    raiseContractError,
} from "./errors.ts";
import { guessContentType } from "./content_type.ts";
import { runAsHandler, runWithExecution, runWithLogger } from "./run_context.ts";
import {
    advanceReplayPointer,
    buildStepIdentity,
    defensiveRecheck,
    writeStepManifest,
} from "./replay.ts";
import type { ReplayHit, StepReplayIdentity } from "./replay.ts";
import * as redaction from "./redaction.ts";
import { redactSecretValues, resolveSecrets } from "./secrets.ts";
import { collectMeteredUnits } from "./metering.ts";
import { ModelsClient } from "./models.ts";
import { resolveNodeVariables } from "./node_variable_resolver.ts";
import { collectAssetRefs, preflightResolveAssets } from "./asset_preflight.ts";
import { resolveSubjectRefs } from "./subject_refs.ts";
import { applyRunSourcePin, resolveDeclaredSubject } from "./subject_resolution.ts";
import type { ResolvedSubject } from "./assets.ts";
import {
    buildNodeContext,
    extractContextBlock,
    identityFromContext,
    mintNodeRunId,
    normaliseOutput,
    NodeOutput,
    REQUIRED_CONTEXT_FIELDS,
    resolveCorrelationId,
    resolveNodeInputs,
} from "./node_context.ts";
import type { NodeContext, NodeInput, SfnContextBlock } from "./node_context.ts";
import {
    publishEvent,
    publishNodeRunCompleted,
    publishNodeRunStarted,
} from "./node_run_events.ts";
import type {
    ArtifactRecord,
    ConsumedRef,
    GeneratedRef,
    NodeErrorWire,
    NodeRunIdentity,
} from "./node_run_events.ts";

// ---------------------------------------------------------------------------
// Re-exports — the layer's public surface
// ---------------------------------------------------------------------------

export {
    NodeOutput,
    buildNodeContext,
    createLogger,
    emptyNodeInput,
    extractContextBlock,
    identityFromContext,
    mintNodeRunId,
    normaliseOutput,
    resolveCorrelationId,
    resolveDataBucket,
    resolveLogLocation,
    resolveNodeInputs,
    REQUIRED_CONTEXT_FIELDS,
} from "./node_context.ts";
export type {
    InputSource,
    NodeContext,
    NodeInput,
    NodeLogger,
    SfnContextBlock,
} from "./node_context.ts";

export { guessContentType, contentTypeOverrides, DEFAULT_CONTENT_TYPE } from "./content_type.ts";

export {
    CostMeter,
    MeteredUnit,
    lambdaComputeMeters,
    lambdaMemoryLimitMb,
    collectMeteredUnits,
    LAMBDA_SERVICE,
    LAMBDA_GB_SECOND,
    LAMBDA_REQUEST,
} from "./metering.ts";
export type { MeteredUnitWire, MeterSource } from "./metering.ts";

export {
    setEventTransport,
    publishEvent,
    publishNodeRunStarted,
    publishNodeRunCompleted,
    buildNodeRunStarted,
    buildNodeRunCompleted,
    buildPipelineIdentity,
    fallbackManifestDigest,
    LINEAGE_EVENT_SOURCE,
    v2BusArn,
    v2SystemMetadata,
} from "./node_run_events.ts";
export type {
    EventTransport,
    NodeRunIdentity,
    NodeRunStartedDetail,
    NodeRunCompletedDetail,
    ArtifactRecord,
    GeneratedRef,
    NodeErrorWire,
    PipelineIdentity,
} from "./node_run_events.ts";

export { ModelsClient, ModelInvocationError } from "./models.ts";
export {
    PrevReferenceError,
    UnresolvedReferenceError,
    resolveNodeVariables,
    withTriggerSpellingAliases,
} from "./node_variable_resolver.ts";
export type { ModelRef } from "./models.ts";

export { AssetAccessor } from "./assets.ts";
export {
    MANAGED_DERIVED,
    MANAGED_PIPELINE_DATA,
    StorageRoots,
    UnknownStorageBucketError,
    splitS3Uri,
} from "./locations.ts";
export type { RootLocation } from "./locations.ts";
export { HandlerAbandonedError } from "./run_context.ts";
export {
    DELETE,
    NO_CHANGE,
    StateAccessDenied,
    StateConflictExhausted,
    StateGroupRequired,
    StateKindMismatch,
    StateNotEnabled,
    StateRevisionConflict,
    StateStore,
    StateTooLarge,
    StateUnavailable,
    encodeGroup,
    overflowKey,
    setStateObjects,
    setStateTable,
    shardFor,
    stateKey,
} from "./state.ts";
export type { StateDocument, StateTable, StateObjects } from "./state.ts";
export {
    Auth,
    Credential,
    CredentialStore,
    clearCredentialCache,
    ENV_VAR as INTEGRATIONS_ENV_VAR,
} from "./credentials.ts";
export {
    DEFAULT_USER_AGENT,
    ExternalHttp,
    ExternalResponse,
    FetchRefusedError,
    TransientFetchError,
    isPublicAddress,
} from "./external_http.ts";
export {
    CredentialLeakError,
    MIN_SECRET_LENGTH,
    Redactor,
    SecretTooShortError,
} from "./redaction.ts";
export {
    SecretResolutionError,
    clearSecretCache,
    redactSecretValues,
    resolveSecrets,
    secretReference,
    setSecretFetcher,
} from "./secrets.ts";
export { AssetRefError, collectAssetRefs, preflightResolveAssets } from "./asset_preflight.ts";
export { SubjectRefError, collectSubjectRefs, resolveSubjectRefs } from "./subject_refs.ts";
export { SubjectResolutionError, resolveDeclaredSubject } from "./subject_resolution.ts";
export { MetadataWriteClient } from "./metadata_write.ts";
export type {
    MetadataWriteClientOptions,
    NamespaceWriteOptions,
    NamespaceWriteResult,
    SegmentWriteOptions,
    SegmentWriteResult,
} from "./metadata_write.ts";
export {
    attributionFromPayload,
    resolveGeneratedBy,
    toWireGeneratedBy,
} from "./generation_attribution.ts";
export type { GeneratedBy } from "./generation_attribution.ts";
export {
    contributionFromResult,
    normalizeContribution,
    resolveContributions,
} from "./provenance.ts";
export type { Contribution, ResourceSnapshot } from "./provenance.ts";
export type { ResolvedComponent, ResolvedSubject } from "./assets.ts";
export {
    MetadataValidationError,
    PurposeForbidden,
    SubjectAmbiguous,
    SubjectArchived,
    SubjectDenied,
    SubjectServiceError,
    SubjectUnavailable,
    SubjectUnresolved,
} from "./assets.ts";

// Service URL resolution — the ONE place a node turns a service + path into a
// URL. Node authors must not read per-service URL env vars directly.
export {
    ServicePaths,
    BASE_URL_ENV,
    getBaseUrl,
    baseUrlConfigured,
    serviceUrl,
} from "./service_urls.ts";
export type { ServicePath } from "./service_urls.ts";

// Contract error classes (contracts/errors). Every class sets
// error.name explicitly so Step Functions can match on it.
export {
    NodeThrottledError,
    NodeTransientError,
    NodePermanentError,
    NodeTimeoutError,
    NodeContractError,
    NodeCredentialError,
    NodeExecutionError,
    classifyError,
    errorEvidence,
    httpStatusClass,
    raiseContractError,
    raiseForStatus,
    CONTRACT_ERROR_NAMES,
    CONTRACT_ERROR_CLASSES,
    RETRYABLE_ERROR_CLASSES,
} from "./errors.ts";
export type { ClassifiedError } from "./errors.ts";

export {
    S3Helpers,
    PrefixViolationError,
    isMissingObject,
    parseS3Uri,
    setS3Transport,
    CORRELATION_METADATA_KEY,
} from "./s3.ts";
export type { S3Transport, PutObjectParams } from "./s3.ts";

// ---------------------------------------------------------------------------
// Constants
// ---------------------------------------------------------------------------


/** CB-1: regex for the bounded routing_key control scalar. */
const ROUTING_KEY_RE = /^[a-z0-9_-]{1,64}$/;

/**
 * The slim response the ASL `ResultSelector` reads.
 *
 * Only S3 URIs and control scalars — node data never flows through SFN state
 *, which is also what keeps a large payload from blowing the
 * state-size limit.
 */
export interface NodeHandlerResponse {
    payload_uri: string;
    status: string;
    correlation_id: string;
    /** Present only when the handler set a valid routing key. */
    routed_to?: string;
    /** Present only on a replay short-circuit. */
    reused?: boolean;
    reused_from_execution_id?: string;
}

/** The handler a node author writes. */
export type HandlerFn = (
    ctx: NodeContext,
    inputs: NodeInput,
) => Promise<unknown> | unknown;

// ---------------------------------------------------------------------------
// Routing key
// ---------------------------------------------------------------------------

/**
 * Format an arbitrary value for an error message without throwing.
 * `JSON.stringify` throws on BigInt and circular references; fall back to
 * `String()` so the intended NodeContractError is never replaced by a
 * TypeError.
 */
function safeFormatKey(key: unknown): string {
    try {
        return JSON.stringify(key) ?? String(key);
    } catch {
        return String(key);
    }
}

/**
 * Validate a routing key. Returns null when absent (meaning: omit
 * `routed_to`); throws a non-retryable contract error when present but
 * invalid — an invalid key is a programming error, so re-running the same
 * handler with the same key always fails.
 */
function validateRoutingKey(key: unknown): string | null {
    if (key === null || key === undefined) return null;
    if (typeof key !== "string" || !ROUTING_KEY_RE.test(key)) {
        throw new NodeContractError(
            `routing_key ${safeFormatKey(key)} is invalid. Must match ^[a-z0-9_-]{1,64}$.`,
        );
    }
    return key;
}

// ---------------------------------------------------------------------------
// Metrics
// ---------------------------------------------------------------------------

/**
 * Emitted once per FAILED run, with `{NodeId, ErrorClass}` — Python's
 * `FAILURE_METRIC`. A separate metric rather than a third dimension on
 * `NodeExecutionCount`, whose `{NodeId, Status}` identity consumers already key on.
 */
export const FAILURE_METRIC = "NodeFailureCount";

/** EMF for the run's `PipelineState*` counters; dimension `NodeId`. */
function emitStateMetrics(ctx: NodeContext): void {
    try {
        const counters = ctx.state?.counters ?? {};
        const names = Object.keys(counters).sort();
        if (names.length === 0) return;
        const namespace = process.env.POWERTOOLS_METRICS_NAMESPACE ?? "MediaLake/Nodes";
        process.stdout.write(
            JSON.stringify({
                _aws: {
                    Timestamp: Date.now(),
                    CloudWatchMetrics: [
                        {
                            Namespace: namespace,
                            Dimensions: [["NodeId"]],
                            Metrics: names.map((n) => ({
                                Name: n,
                                Unit: n === "PipelineStateBytesWritten" ? "Bytes" : "Count",
                            })),
                        },
                    ],
                },
                NodeId: ctx.node_id,
                pipeline_id: ctx.pipeline_id,
                ...Object.fromEntries(names.map((n) => [n, counters[n]])),
            }) + "\n",
        );
    } catch {
        /* best-effort */
    }
}

function emitMetrics(
    nodeId: string,
    status: string,
    durationMs: number,
    errorClass: string | null = null,
): void {
    try {
        const namespace = process.env.POWERTOOLS_METRICS_NAMESPACE ?? "MediaLake/Nodes";
        // EMF (Embedded Metric Format) on stdout — CloudWatch picks it up.
        process.stdout.write(
            JSON.stringify({
                _aws: {
                    Timestamp: Date.now(),
                    CloudWatchMetrics: [
                        {
                            Namespace: namespace,
                            Dimensions: [["NodeId", "Status"]],
                            Metrics: [
                                { Name: "NodeExecutionDuration", Unit: "Milliseconds" },
                                { Name: "NodeExecutionCount", Unit: "Count" },
                            ],
                        },
                    ],
                },
                NodeId: nodeId,
                Status: status,
                NodeExecutionDuration: durationMs,
                NodeExecutionCount: 1,
            }) + "\n",
        );
        if (errorClass) {
            process.stdout.write(
                JSON.stringify({
                    _aws: {
                        Timestamp: Date.now(),
                        CloudWatchMetrics: [
                            {
                                Namespace: namespace,
                                Dimensions: [["NodeId", "ErrorClass"]],
                                Metrics: [{ Name: FAILURE_METRIC, Unit: "Count" }],
                            },
                        ],
                    },
                    NodeId: nodeId,
                    ErrorClass: errorClass,
                    [FAILURE_METRIC]: 1,
                }) + "\n",
            );
        }
    } catch {
        // Best-effort — never break the response
    }
}

// ---------------------------------------------------------------------------
// Lineage refs
// ---------------------------------------------------------------------------

/**
 * Complete a step the defensive re-check found already done — Python's
 * `_complete_reused`. No handler runs. `output.json` and a reference-form step
 * manifest point at the ORIGINAL artifacts (no byte copies); metrics and a
 * same-shaped `NodeRunCompleted` with `reused: true` are emitted; the response
 * is `status: "reused"`.
 */
async function completeReused(
    ctx: NodeContext,
    identity: NodeRunIdentity,
    replayIdentity: StepReplayIdentity,
    hit: ReplayHit,
    run: { start: number; startedAt: string; correlationId: string; consumed: ConsumedRef[] },
): Promise<NodeHandlerResponse> {
    const durationMs = performance.now() - run.start;
    const outputUri = ctx.s3.nodeOutputUri(ctx.instance_id);
    const envelope: Record<string, unknown> = {
        data: { ...hit.data },
        source_instance_id: ctx.instance_id,
        source_handle: "",
        artifacts: { ...hit.artifacts },
        reused: true,
        reused_from_execution_id: hit.executionId,
        reused_from_step_manifest_uri: hit.stepManifestUri,
    };
    if (hit.generation.length > 0) envelope.generation = [...hit.generation];
    if (hit.generationTruncated) envelope.generation_truncated = true;
    await ctx.s3.putJson(outputUri, envelope);
    ctx.document_uris.output = outputUri;
    try {
        ctx.document_uris.step_manifest = await writeStepManifest({
            ctx,
            identity: replayIdentity,
            artifacts: { ...hit.artifacts },
            data: { ...hit.data },
            completedAt: new Date().toISOString(),
            reused: true,
            reusedFromManifestUri: hit.stepManifestUri,
            reusedFromExecutionId: hit.executionId,
            generation: hit.generation,
            generationTruncated: hit.generationTruncated,
        });
    } catch (err) {
        ctx.logger.warn("Reused step-manifest write skipped", { error: String(err) });
    }
    emitMetrics(ctx.node_id, "reused", durationMs);
    try {
        await publishNodeRunCompleted(identity, {
            // Same as Python's reused completion: status succeeded, reused true.
            status: "succeeded",
            startedAt: run.startedAt,
            durationMs,
            consumed: run.consumed,
            documentUris: ctx.document_uris,
            artifacts: ctx.artifact_records,
            // Metered for what THIS run consumed (the brief re-check), not the
            // original's work.
            meteredUnits: collectMeteredUnits(ctx.cost, durationMs),
            reuse: {
                fromExecutionId: hit.executionId,
                fromNodeRunId: hit.nodeRunId,
                fromStepManifestUri: hit.stepManifestUri,
            },
        });
    } catch {
        /* best-effort */
    }
    ctx.logger.info("Step reused via defensive re-check — handler not invoked", {
        reused_from_execution_id: hit.executionId,
        step_manifest_uri: hit.stepManifestUri,
    });
    return {
        payload_uri: outputUri,
        status: "reused",
        correlation_id: run.correlationId,
        reused: true,
        reused_from_execution_id: hit.executionId,
    };
}

/**
 * `consumed` plus the resolved subject's representation — the input a
 * subject-declaring node actually read. Python's `_with_subject_ref`.
 */
function withSubjectRef(consumed: ConsumedRef[], subject: ResolvedSubject | null): ConsumedRef[] {
    if (subject === null || !subject.representationId) return consumed;
    const ref: ConsumedRef = { kind: "representation", id: subject.representationId };
    // Empty fields are omitted, as Python's `_with_subject_ref` omits falsy ones.
    if (subject.assetId) ref.asset_id = subject.assetId;
    if (subject.purpose) ref.purpose = subject.purpose;
    return [...consumed, ref];
}

/** Extract `generated` lineage refs from a successful output payload. */
function extractGeneratedRefs(payload: Record<string, unknown>): GeneratedRef[] {
    const refs: GeneratedRef[] = [];
    try {
        for (const value of Object.values(payload ?? {})) {
            if (value && typeof value === "object" && !Array.isArray(value)) {
                const obj = value as Record<string, unknown>;
                if (typeof obj.representationId === "string") {
                    const ref: GeneratedRef = {
                        kind: "representation",
                        id: obj.representationId,
                    };
                    if (typeof obj.assetId === "string") ref.asset_id = obj.assetId;
                    refs.push(ref);
                }
            }
        }
    } catch {
        // Best-effort — lineage refs must never break the run
    }
    return refs;
}

// ---------------------------------------------------------------------------
// Persistence
// ---------------------------------------------------------------------------

function canPersist(ctx: NodeContext): boolean {
    // No data bucket wired (local/unit-test invocation) — skip quietly.
    return Boolean(ctx.s3.bucket) && Boolean(ctx.instance_id);
}

/**
 * Upload byte artifacts and record every artifact on the context.
 *
 * Byte blobs are typed at write time from the artifact NAME — writing
 * everything as `application/octet-stream` made every generated
 * image/audio/video artifact unclassifiable downstream. A string value is a
 * by-reference artifact whose bytes were written elsewhere (a canonical
 * Representation location), so its type and size are resolved by the reader
 * with a HeadObject rather than guessed here.
 */
async function persistArtifacts(
    ctx: NodeContext,
    output: NodeOutput,
): Promise<Record<string, string>> {
    const recorded: Record<string, string> = {};
    for (const [name, value] of Object.entries(output.artifacts ?? {})) {
        if (typeof value === "string") {
            recorded[name] = value;
            ctx.artifact_records.push({ name, role: "artifact", s3_uri: value });
            continue;
        }
        if (value instanceof Uint8Array) {
            const uri = ctx.s3.nodeArtifactUri(ctx.instance_id, name);
            const contentType = guessContentType(name);
            await ctx.s3.putBytes(uri, value, contentType);
            recorded[name] = uri;
            ctx.artifact_records.push({
                name,
                role: "artifact",
                s3_uri: uri,
                content_type: contentType,
                size_bytes: value.byteLength,
            });
            continue;
        }
        throw new NodeContractError(
            `artifact ${JSON.stringify(name)} must be bytes (Uint8Array/Buffer) or an ` +
                `s3:// URI string, got ${typeof value}`,
        );
    }
    // Merge artifacts the publish helper staged (publishManagedBytes). Without
    // this, published essence never reached the step row's `artifacts` and was
    // only discoverable via the step-evidence route's opt-in `discover=true`
    // prefix sweep. Optional chaining: test fakes may not carry the array.
    const alreadyRecorded = new Set(ctx.artifact_records.map((a) => a.s3_uri));
    for (const record of ctx.s3.publishedArtifacts ?? []) {
        if (!alreadyRecorded.has(record.s3_uri as string)) {
            ctx.artifact_records.push({ ...record } as unknown as (typeof ctx.artifact_records)[number]);
        }
    }
    return recorded;
}

/**
 * Persist `output.json` + `metadata.json`.
 *
 * `output.json` MUST be the node-IO envelope
 * `{data, source_instance_id, source_handle, artifacts}` — a downstream node
 * reads our payload via `inputs.data`, so writing the payload at the top level
 * silently drops all node-to-node data.
 */
async function persistOutput(
    ctx: NodeContext,
    output: NodeOutput,
    durationMs: number,
    routedTo: string | null,
    inputs?: NodeInput,
): Promise<string> {
    const recordedArtifacts = await persistArtifacts(ctx, output);

    const outputUri = ctx.s3.nodeOutputUri(ctx.instance_id);
    const envelope: Record<string, unknown> = {
        data: { ...output.data },
        source_instance_id: ctx.instance_id,
        source_handle: routedTo ?? "",
        artifacts: recordedArtifacts,
    };
    // Generation contributions travel with the payload (parity with Python): this
    // node's own calls and/or its inputs' one hop further, as its manifest's
    // lineage.outputPolicy says (see provenance.ts).
    const [generation, truncated] = outputGeneration({
        modelInvocations: ctx.model_invocations,
        inputs,
        stepName: ctx.step_name || undefined,
        nodeRunId: ctx.node_run_id || undefined,
        policy: lineageOutputPolicy(),
    });
    if (generation.length > 0) envelope.generation = generation;
    if (truncated) envelope.generation_truncated = true;
    await ctx.s3.putJson(outputUri, envelope);
    ctx.document_uris.output = outputUri;

    const metadataUri = ctx.s3.nodeMetadataUri(ctx.instance_id);
    await ctx.s3.putJson(metadataUri, {
        instance_id: ctx.instance_id,
        node_id: ctx.node_id,
        version: ctx.version,
        correlation_id: ctx.correlation_id,
        node_run_id: ctx.node_run_id,
        duration_ms: Math.round(durationMs * 100) / 100,
        artifact_count: Object.keys(recordedArtifacts).length,
        artifacts: recordedArtifacts,
        status: output.status,
    });
    ctx.document_uris.metadata = metadataUri;

    return outputUri;
}

/**
 * Persist `calls.json` — the outbound calls the handler made (call_recorder.ts).
 * Nothing is written when recording was off or no call was made, so a step only
 * grows a Calls tab when there is something to show. Best-effort.
 */
async function persistCalls(ctx: NodeContext, doc: callRecorder.CallsDocument | null): Promise<void> {
    if (!doc || (doc.calls.length === 0 && doc.omitted === 0) || !canPersist(ctx)) return;
    try {
        const uri = ctx.s3.nodeCallsUri(ctx.instance_id);
        // Scrubbed, not refused: a credential the handler read can surface in a
        // recorded call (an echoed body), and the S3 guard would refuse the write.
        await ctx.s3.putJson(uri, redaction.redact(doc as unknown as Record<string, unknown>));
        ctx.document_uris.calls = uri;
    } catch (err) {
        ctx.logger.debug("Failed to persist calls.json", { error: String(err) });
    }
}

/**
 * Persist `resolved-config.json` — the config the handler actually ran with.
 *
 * The answer to "what value did this parameter ACTUALLY get at runtime", which
 * is otherwise unanswerable. Written on BOTH paths, because it is most
 * valuable precisely when the step failed. Best-effort.
 *
 * `{{secrets.*}}` values are written in reference form (`secret://NAME`), never
 * as plaintext. Do NOT add key-name-based guessing: a false redaction would
 * defeat the purpose of the document.
 */
async function persistResolvedConfig(ctx: NodeContext): Promise<void> {
    if (!canPersist(ctx)) return;
    try {
        const uri = ctx.s3.nodeResolvedConfigUri(ctx.instance_id);
        // Secrets in REFERENCE form (`secret://NAME`); anything else registered
        // (a credential the handler read) scrubbed.
        await ctx.s3.putJson(uri, redaction.redact(redactSecretValues({ ...ctx.config }, ctx.secret_redactions)));
        ctx.document_uris.config = uri;
    } catch (err) {
        ctx.logger.debug("Failed to persist resolved-config.json", { error: String(err) });
    }
}

/**
 * Persist `error.json`.
 *
 * Shape `{class, message, context, classified}`.
 */
async function persistError(
    ctx: NodeContext,
    error: NodeErrorWire,
    durationMs: number,
): Promise<void> {
    if (!canPersist(ctx)) return;
    const contextBlock = {
        instance_id: ctx.instance_id,
        node_id: ctx.node_id,
        version: ctx.version,
        correlation_id: ctx.correlation_id,
        node_run_id: ctx.node_run_id,
        pipeline_id: ctx.pipeline_id,
        execution_id: ctx.execution_id,
        tenant_id: ctx.tenant_id,
        retry_attempt: ctx.retry_attempt,
        duration_ms: Math.round(durationMs * 100) / 100,
        ...(error.detail ?? {}),
    };
    const uri = ctx.s3.nodeErrorUri(ctx.instance_id);
    // Composed from exception text: scrubbed rather than refused by the S3 guard.
    await ctx.s3.putJson(uri, redaction.redact({
        // The class the run RAISED (what Step Functions matched), as Python writes
        // it — the catch-all is NodeExecutionError here, though the event's wire
        // code for it is NodeTransientError.
        class: typeof error.detail?.class === "string" ? error.detail.class : error.code,
        message: error.message,
        context: contextBlock,
        classified: error.classified ?? true,
    }));
    ctx.document_uris.error = uri;
}

// ---------------------------------------------------------------------------
// Error wire block
// ---------------------------------------------------------------------------

/**
 * Build the `error` block for `NodeRunCompleted(status=failed)`.
 *
 * The wire contract pins `error.code` to the six canonical classes. The
 * retryable catch-all (`NodeExecutionError`) is transient-capped, so
 * it goes on the wire as `NodeTransientError` with `detail.class` preserving the
 * honest label. An unclassified failure that is NOT retried (a `TypeError`) goes
 * on the wire under the class it was thrown as (`NodePermanentError`).
 * `detail.classified` says which was a guess. Python's `_build_event_error`.
 */
function buildEventError(
    errorClass: string,
    classified: boolean,
    retryable: boolean,
    message: string,
    detail: Record<string, unknown> = {},
): NodeErrorWire {
    const code = errorClass === "NodeExecutionError" ? "NodeTransientError" : errorClass;
    const wireDetail: Record<string, unknown> = { classified, ...detail };
    if (errorClass === "NodeExecutionError") wireDetail.class = "NodeExecutionError";
    return { code, message, retryable, classified, detail: wireDetail };
}

// ---------------------------------------------------------------------------
// Timeout guard (peer of the Python middleware's SIGALRM guard)
// ---------------------------------------------------------------------------

const TIMEOUT_SAFETY_MARGIN_MS = 30_000;
const TIMEOUT_SAFETY_MARGIN_MIN_MS = 5_000;

/**
 * Margin between the guard firing and Lambda's hard kill: 25% of the remaining
 * budget, clamped to [5s, 30s] — Python's `_safety_margin_ms`, so both runtimes
 * leave the same room to write `error.json` and the failed `NodeRunCompleted`.
 */
export function timeoutSafetyMarginMs(remainingMs: number): number {
    return Math.min(
        TIMEOUT_SAFETY_MARGIN_MS,
        Math.max(TIMEOUT_SAFETY_MARGIN_MIN_MS, Math.floor(remainingMs / 4)),
    );
}

interface TimeoutGuard {
    /** Rejects with `NodeTimeoutError` when the guard fires; never resolves. */
    expired: Promise<never>;
    fired: boolean;
    cancel(): void;
}

/**
 * The subject whose content anchors this step's replay identity — peer of Python's
 * `_replay_anchor_subject`. A node that declares `consumes` already resolved it; a
 * node that declares nothing is anchored on its single subject asset's original.
 */
async function replayAnchorSubject(ctx: NodeContext): Promise<{ assetId: string; contentHash: string | null } | null> {
    if (ctx.subject) return ctx.subject as unknown as { assetId: string; contentHash: string | null };
    const ids = [...(ctx.subject_asset_ids ?? [])];
    if (ids.length !== 1 || !ctx.assets.configured) return null;
    return await ctx.assets.resolveSubject(ids[0], { accepts: ["source/original"], components: "primary" });
}

/**
 * Race the handler against the Lambda deadline.
 *
 * Without this a JS node that ran to its timeout was killed outright
 * (`Sandbox.Timedout`) with no `error.json`, no failed `NodeRunCompleted` and no
 * metered units. The guard cannot stop the handler's in-flight work (JS has no
 * preemption); it stops the WRAPPER waiting for it, so the failure is recorded
 * before the kill. No-op when the context has no `getRemainingTimeInMillis`.
 */
function startTimeoutGuard(lambdaContext: unknown, onFire?: (err: Error) => void): TimeoutGuard {
    const get = (lambdaContext as { getRemainingTimeInMillis?: () => unknown } | undefined)
        ?.getRemainingTimeInMillis;
    let remaining: number | undefined;
    if (typeof get === "function") {
        try {
            const value = Number(get.call(lambdaContext));
            if (Number.isFinite(value) && value > 0) remaining = value;
        } catch {
            remaining = undefined;
        }
    }
    const guard: TimeoutGuard = {
        expired: new Promise<never>(() => {}),
        fired: false,
        cancel: () => {},
    };
    if (remaining === undefined) return guard;
    const margin = timeoutSafetyMarginMs(remaining);
    const delay = Math.max(1_000, remaining - margin);
    let timer: ReturnType<typeof setTimeout> | undefined;
    guard.expired = new Promise<never>((_, reject) => {
        timer = setTimeout(() => {
            guard.fired = true;
            const err = new NodeTimeoutError(
                `Node approaching Lambda timeout (< ${Math.floor(margin / 1000)}s remaining)`,
            );
            onFire?.(err);
            reject(err);
        }, delay);
    });
    // Never an unhandled rejection when the handler wins the race.
    guard.expired.catch(() => {});
    guard.cancel = () => {
        if (timer !== undefined) clearTimeout(timer);
    };
    return guard;
}

/**
 * One ERROR line per failed run, carrying the classification as fields — the
 * line every failure query keys on (`event = "node_run_failed"`). Peer of the
 * Python `_log_node_failure`. Before this the JS wrapper logged nothing at all
 * when a run failed.
 */
function logNodeFailure(
    ctx: NodeContext,
    error: NodeErrorWire,
    errorClass: string,
    original: unknown,
): void {
    try {
        const detail = (error.detail ?? {}) as Record<string, unknown>;
        const extra: Record<string, unknown> = {
            event: "node_run_failed",
            error_class: errorClass,
            classified: error.classified ?? true,
            retryable: error.retryable,
            original_error: detail.original_error,
        };
        for (const key of ["aws_error_code", "http_status", "timeout_guard"]) {
            if (key in detail) extra[key] = detail[key];
        }
        if (ctx.document_uris.error) extra.error_uri = ctx.document_uris.error;
        if (original instanceof Error && original.stack) {
            extra.stack = original.stack.split("\n").slice(0, 30).join("\n");
        }
        ctx.logger.error(`Node run failed: ${errorClass}: ${error.message}`, extra);
    } catch {
        // A log line must never fail a run.
    }
}

// ---------------------------------------------------------------------------
// nodeHandler
// ---------------------------------------------------------------------------

/**
 * Wrap a node handler function to enforce the Node Execution Contract.
 *
 * See the module docstring for the phase-by-phase behaviour and the deliberate
 * feature boundary versus the Python middleware.
 */
export function nodeHandler(
    fn: HandlerFn,
): (event: Record<string, unknown>, lambdaContext?: unknown) => Promise<NodeHandlerResponse> {
    return async (
        event: Record<string, unknown>,
        lambdaContext?: unknown,
    ): Promise<NodeHandlerResponse> => {
        const start = performance.now();
        const startedAt = new Date().toISOString();
        const nodeRunId = mintNodeRunId();

        // ---- Extract and validate the context block ----
        const block: SfnContextBlock = extractContextBlock(event);
        const missing = REQUIRED_CONTEXT_FIELDS.filter((field) => !block[field]);
        if (missing.length > 0) {
            // No usable context: error.json cannot be written (there is no
            // execution prefix to write under), but the failure is still
            // classified and thrown class-named.
            raiseContractError(
                "NodeContractError",
                `Missing required context fields: ${missing.join(", ")}`,
            );
        }
        const correlationId = resolveCorrelationId(block);

        // ---- Build the NodeContext ----
        const ctx = buildNodeContext(block, {
            nodeRunId,
            correlationId,
            // `.waitForTaskToken` states inject taskToken at the TOP level of
            // the event, outside the context block.
            taskToken: String((event as { taskToken?: unknown })?.taskToken ?? ""),
            lambdaContext,
        });
        ctx.models = new ModelsClient({
            baseUrl: process.env.MODELS_SERVICE_URL ?? "",
            tenantId: ctx.tenant_id,
            correlationId,
            // So the Models Service records WHICH node invoked a model, not just
            // that some node did. Without these, `X-Source-Service: pipeline-node`
            // is a flat label and per-node spend is unattributable.
            callerContext: {
                pipelineId: ctx.pipeline_id,
                nodeId: ctx.node_id,
                executionId: ctx.execution_id,
                nodeRunId: ctx.node_run_id,
            },
            // Keys the idempotency header per node INSTANCE; never sent.
            instanceId: ctx.instance_id,
        });
        // One redactor per invocation: every secret the run reads is registered
        // with it and every sink scrubs against it (redaction.ts). Everything from
        // here runs with the run's logger current, so module-scope helpers carry
        // node_run_id.
        redaction.activate();
        // Set when the timeout guard ended the invocation: the handler may still
        // be running, and must stay scrubbed (redaction.abandon).
        let abandonedWork = false;
        try {
            const replayBlock = (event as { replay?: unknown })?.replay;
            return await runWithLogger(ctx.logger, () =>
                // Every signed call this invocation makes names its run (http.ts).
                runWithExecution(ctx.execution_id, () =>
                    runBuilt(fn, ctx, block, lambdaContext, {
                        start,
                        startedAt,
                        nodeRunId,
                        correlationId,
                        replayBlock:
                            replayBlock !== null && typeof replayBlock === "object"
                                ? (replayBlock as Record<string, unknown>)
                                : null,
                    }),
                ),
            );
        } catch (err) {
            abandonedWork = err instanceof Error && err.name === "NodeTimeoutError";
            // The thrown error becomes Lambda's errorMessage and the Step Functions
            // Cause: same name (ErrorEquals matches it), clean text.
            throw redaction.scrubbedError(err);
        } finally {
            if (abandonedWork) redaction.abandon();
            else redaction.deactivate();
        }
    };
}

/** Everything after context construction, for a built context (inside `runWithLogger`). */
async function runBuilt(
    fn: HandlerFn,
    ctx: NodeContext,
    block: SfnContextBlock,
    lambdaContext: unknown,
    run: {
        start: number;
        startedAt: string;
        nodeRunId: string;
        correlationId: string;
        replayBlock: Record<string, unknown> | null;
    },
): Promise<NodeHandlerResponse> {
    const { start, startedAt, nodeRunId, correlationId } = run;
    const identity = identityFromContext(block, {
        nodeRunId,
        logGroup: ctx.log_group || undefined,
        logStream: ctx.log_stream || undefined,
        lambdaRequestId: ctx.lambda_request_id || undefined,
    });

    // ---- NodeRunStarted (best-effort) ----
    // BEFORE config resolution, matching Python: a run that fails resolving
    // its references still leaves identity and log coordinates on the step row.
    // Consumed refs are taken from the pre-substitution config.
    let inputs: NodeInput = { data: {}, source_instance_id: "trigger", source_handle: "", artifacts: {}, inputs: {} };
    // From the pre-substitution config, so the event carries the declared asset
    // inputs even if resolution later fails.
    let consumed: ConsumedRef[] = [];
    try {
        consumed = collectAssetRefs(ctx.config);
    } catch {
        consumed = [];
    }
    try {
        await publishNodeRunStarted(identity, { startedAt, consumed });
    } catch {
        // Best-effort — lineage must never break the run.
    }

    let output: NodeOutput | null = null;
    let routedTo: string | null = null;
    let errorClass: string | null = null;
    let errorClassified = true;
    let errorRetryable = false;
    let errorDetail: Record<string, unknown> = {};
    let failureMessage = "";
    let originalError: unknown = null;
    let recording = false;

    const fail = (err: unknown, message?: string, defaultClass?: string): void => {
        let classification = classifyError(err);
        let evidenceFrom: unknown = err;
        // A resolution failure is permanent unless it, or its cause, is a
        // dependency blip (Python's `_resolution_failure`): the same references
        // resolve the same way on every attempt, but a throttle or a 5xx
        // underneath says nothing about the config.
        if (defaultClass !== undefined) {
            const cause = (err as { cause?: unknown } | null)?.cause;
            const fromCause = cause === undefined ? null : classifyError(cause);
            if (fromCause !== null && fromCause.retryable && fromCause.classified) {
                classification = fromCause;
                evidenceFrom = cause;
            } else if (!(classification.retryable && classification.classified)) {
                classification = { errorClass: defaultClass, classified: true, retryable: false };
                if (cause !== undefined) evidenceFrom = cause;
            }
        }
        errorClass = classification.errorClass;
        errorClassified = classification.classified;
        errorRetryable = classification.retryable;
        errorDetail = errorEvidence(evidenceFrom);
        failureMessage = message ?? (err instanceof Error ? err.message : String(err));
        originalError = err;
    };

    // ---- Resolve the subject, then every config reference ----
    // One pass, in dependency order, and every failure is fatal — same as
    // the Python peer's subject and config resolution. The subject resolves first because config may reference
    // {{subject.*}}. {{nodes.*}} runs even with no aliases, because the same
    // resolver is what REFUSES `{{prev.*}}`.
    // {{secrets.*}} first: a secret can appear anywhere a reference can. A
    // throttle under the lookup stays retryable; anything else is a credential
    // failure.
    try {
        ctx.config = await resolveSecrets(ctx.config, { recordRedactions: ctx.secret_redactions });
        const red = redaction.current();
        for (const [value, reference] of Object.entries(ctx.secret_redactions)) {
            red?.register(value, { label: reference });
        }
    } catch (err) {
        fail(err, err instanceof Error ? err.message : String(err), "NodeCredentialError");
    }
    let subject: ResolvedSubject | null = null;
    if (errorClass === null) {
        try {
            applyRunSourcePin(ctx, block);
            subject = await resolveDeclaredSubject(ctx, block);
            ctx.subject = subject;
        } catch (err) {
            fail(err, err instanceof Error ? err.message : String(err), "NodePermanentError");
        }
    }
    if (errorClass === null) {
        try {
            let config = await resolveSubjectRefs(ctx.config, subject);
            config = await preflightResolveAssets(
                config,
                ctx.assets.configured ? (body) => ctx.assets.batchResolve(body) : null,
            );
            ctx.config = await resolveNodeVariables(config, {
                aliases: (block.aliases ?? {}) as Record<string, string>,
                triggerInstances: Array.isArray(block.trigger_instances)
                    ? (block.trigger_instances as unknown[]).filter((v): v is string => typeof v === "string")
                    : [],
                s3: ctx.s3,
                logger: ctx.logger,
            });
        } catch (err) {
            fail(
                err,
                `Could not resolve node config references: ${err instanceof Error ? err.message : String(err)}`,
                "NodePermanentError",
            );
        }
    }
    if (errorClass === null) {
        try {
            inputs = await resolveNodeInputs(ctx, block);
        } catch (err) {
            fail(err, `Could not read node inputs: ${err instanceof Error ? err.message : String(err)}`);
        }
    }

    // ---- Defensive replay re-check (the Python peer's replay re-check) ----
    // After input assembly, so the identity is computed against the same
    // inputs.data the handler would see. Only when the ASL threaded a `replay`
    // block (allow_reuse nodes). FAILS OPEN: any error means "execute".
    let replayIdentity: StepReplayIdentity | null = null;
    if (errorClass === null && run.replayBlock) {
        try {
            replayIdentity = buildStepIdentity({
                ctx,
                replayBlock: run.replayBlock,
                inputsData: inputs.data,
                extraInputs: Object.fromEntries(Object.entries(inputs.inputs ?? {}).map(([k, v]) => [k, v.data])),
                subject: await replayAnchorSubject(ctx),
            });
            if (replayIdentity === null) {
                ctx.logger.info("Step is not reusable on this run (no content anchor); executing", {
                    subject_asset_ids: [...(ctx.subject_asset_ids ?? [])],
                });
            }
        } catch (err) {
            // FAILS OPEN — but say why (peer of Python's warning).
            ctx.logger.warn("Step replay check failed; executing instead", {
                error: err instanceof Error ? `${err.name}: ${err.message}` : String(err),
            });
            replayIdentity = null;
        }
        if (replayIdentity !== null) {
            const hit = await defensiveRecheck(replayIdentity, (uri) => ctx.s3.getJson(uri));
            if (hit !== null) {
                try {
                    return await completeReused(ctx, identity, replayIdentity, hit, {
                        start,
                        startedAt,
                        correlationId,
                        consumed,
                    });
                } catch (err) {
                    // Replay FAILS OPEN: a reuse that could not be recorded (its
                    // output.json write failed) executes instead. Throwing here
                    // sent a raw error name to Step Functions, which no Catch matches.
                    ctx.logger.warn("Step reuse could not be completed; executing instead", {
                        error: err instanceof Error ? `${err.name}: ${err.message}` : String(err),
                    });
                }
            }
        }
    }

    // ---- Run the handler under the timeout guard ----
    if (errorClass === null) {
        // Aborted when the guard fires: the handler sees it as ctx.signal, and its
        // writes through ctx.s3 are refused from then on (runAsHandler).
        const abort = new AbortController();
        ctx.signal = abort.signal;
        const guard = startTimeoutGuard(lambdaContext, (err) => abort.abort(err));
        try {
            // Record every outbound call the handler makes (models, HTTP, AWS
            // SDK) — only the handler's: input resolution above and every
            // persist below happen outside the window. Written as calls.json on
            // success AND failure.
            await callRecorder.start();
            recording = true;
            const result = await Promise.race([
                Promise.resolve(runAsHandler(abort.signal, () => fn(ctx, inputs))),
                guard.expired,
            ]);
            output = normaliseOutput(result);
            // Validate the routing key BEFORE persisting output so an invalid
            // key surfaces as a clean non-retryable contract error rather than
            // being silently dropped or crashing downstream.
            routedTo = validateRoutingKey(output.routingKey);
        } catch (err) {
            fail(err);
            if (err instanceof NodeTimeoutError && guard.fired) errorDetail.timeout_guard = true;
        } finally {
            guard.cancel();
        }
    }

    let durationMs = performance.now() - start;
    let status = "failed";
    if (recording) await persistCalls(ctx, callRecorder.stop());

    // ---- Persist ----
    // resolved-config.json on BOTH paths — most valuable when it failed.
    await persistResolvedConfig(ctx);

    // A handler-declared failure (`status: "failed"` without throwing) fails
    // the run exactly as a NodePermanentError would — checked BEFORE the
    // output is written, so a failed step leaves no output.json for a
    // downstream node to read. Python's `_phase_validate_output`.
    if (errorClass === null && output !== null && output.status === "failed") {
        errorClass = "NodePermanentError";
        errorClassified = true;
        errorRetryable = false;
        errorDetail = { original_error: "HandlerDeclaredFailure", declared: true };
        failureMessage = output.error || "Handler returned status=failed";
    }

    let outputUri = "";
    if (errorClass === null && output !== null) {
        status = output.status || "completed";
        if (canPersist(ctx)) {
            try {
                outputUri = await persistOutput(ctx, output, durationMs, routedTo, inputs);
            } catch (err) {
                // A failed output write means the downstream node has
                // nothing to read — a real failure, not a diagnosis gap.
                fail(err);
                status = "failed";
            }
        }
    }

    // Everything below writes the message and evidence somewhere durable
    // (error.json, the event, the thrown error): scrub once, here.
    failureMessage = redaction.scrub(failureMessage);
    errorDetail = redaction.redact(errorDetail);

    // ---- Replay bookkeeping on SUCCESS only ----
    // Reference-form step manifest + forward-only pointer advance. Failed steps
    // never write pointers. Best-effort: never fails a successful run.
    if (replayIdentity !== null && errorClass === null && output !== null && canPersist(ctx)) {
        try {
            const artifactRefs: Record<string, string> = {};
            for (const [name, uri] of Object.entries(output.artifacts ?? {})) {
                if (typeof uri === "string") artifactRefs[name] = uri;
            }
            const [generation, generationTruncated] = outputGeneration({
                modelInvocations: ctx.model_invocations,
                inputs,
                stepName: ctx.step_name || undefined,
                nodeRunId: ctx.node_run_id || undefined,
                policy: lineageOutputPolicy(),
            });
            const manifestUri = await writeStepManifest({
                ctx,
                identity: replayIdentity,
                artifacts: artifactRefs,
                data: { ...output.data },
                completedAt: new Date().toISOString(),
                generation,
                generationTruncated,
            });
            ctx.document_uris.step_manifest = manifestUri;
            await advanceReplayPointer({
                identity: replayIdentity,
                ctx,
                manifestUri,
                completedAt: new Date().toISOString(),
                pipelineDigest: typeof block.manifest_digest === "string" ? block.manifest_digest : "",
            });
        } catch (err) {
            ctx.logger.warn("Replay bookkeeping skipped", { error: String(err) });
        }
    }

    let eventError: NodeErrorWire | null = null;
    if (errorClass !== null) {
        status = "failed";
        durationMs = performance.now() - start;
        eventError = buildEventError(
            errorClass,
            errorClassified,
            errorRetryable,
            failureMessage || "Node execution failed",
            errorDetail,
        );
        try {
            await persistError(ctx, eventError, durationMs);
        } catch (err) {
            ctx.logger.debug("Failed to persist error.json", { error: String(err) });
        }
        // Failure-path step record: the same document shape a successful step
        // writes, status FAILED. Never advances the pointer.
        if (replayIdentity !== null && canPersist(ctx)) {
            try {
                ctx.document_uris.step_manifest = await writeStepManifest({
                    ctx,
                    identity: replayIdentity,
                    artifacts: {},
                    data: {},
                    completedAt: new Date().toISOString(),
                    status: "FAILED",
                    errorUri: ctx.document_uris.error ?? "",
                });
            } catch (err) {
                ctx.logger.warn("Failed step manifest skipped", { error: String(err) });
            }
        }
        logNodeFailure(ctx, eventError, errorClass, originalError);
    }

    // ---- Metrics + events (best-effort) ----
    try {
        emitMetrics(ctx.node_id, status, durationMs, errorClass);
    } catch {
        /* best-effort */
    }
    emitStateMetrics(ctx);
    try {
        await publishNodeRunCompleted(identity, {
            // Contract status vocabulary: succeeded | failed | reused.
            status: errorClass === null ? "succeeded" : "failed",
            startedAt,
            durationMs,
            error: eventError,
            generated:
                errorClass === null && output !== null
                    ? extractGeneratedRefs(output.data)
                    : undefined,
            consumed: withSubjectRef(consumed, subject),
            integrationsUsed: ctx.credentials.used,
            documentUris: ctx.document_uris,
            artifacts: ctx.artifact_records,
            meteredUnits: collectMeteredUnits(ctx.cost, durationMs),
            modelInvocations: ctx.model_invocations,
            stateWrites: ctx.state.writes as unknown as Array<Record<string, unknown>>,
            stateWritesTruncated: ctx.state.writesTruncated,
        });
    } catch {
        /* best-effort */
    }

    // ---- Throw on failure (no-swallow) or return ----
    if (errorClass !== null) {
        raiseContractError(
            errorClass,
            failureMessage || "Node execution failed",
            originalError,
        );
    }

    const response: NodeHandlerResponse = {
        payload_uri: outputUri,
        status,
        correlation_id: correlationId,
    };
    if (routedTo !== null) response.routed_to = routedTo;
    return response;
}

export type { ArtifactRecord as NodeArtifactRecord };
