/**
 * NodeRunStarted / NodeRunCompleted lineage events for the JS runtime.
 *
 * Shapes mirror `contracts/events/node-run-started.schema.json` and
 * `node-run-completed.schema.json` — one contract, two runtimes. The Python
 * equivalent is `medialake_node_core/events.py`.
 *
 * These events are the ONLY way per-step evidence reaches a step row. The
 * `pipeline-step-io-ingest` worker
 * (`backend/src/pipelines/workers/step_io_ingest/handler.py`) consumes them
 * and writes `document_uris`, `artifacts` and `metered_units` onto
 * `(execution, step_name, attempt)`. Consequences worth knowing before
 * changing anything here:
 *
 * - **No event → no evidence.** A node that persists documents to S3 but
 *   never publishes `NodeRunCompleted` shows an empty step inspector. The
 *   documents exist and are simply invisible, because the step row has no
 *   `node_instance_id` for the artifacts route to enumerate a prefix from.
 * - **`step_name` gates the join.** The worker writes the step row only when
 *   `step_name` is present; without it you get a node-run pointer and nothing
 *   else. It comes from `$$.State.Name` in the ASL context block.
 * - **`attempt` must be the REDRIVE EPOCH** (`$$.Execution.RedriveCount`), not
 *   the in-state retry counter. The SFN-log lifecycle writer keys rows by the
 *   same value; disagreeing puts status on one row and evidence on another,
 *   leaving both half-populated. The retry counter travels as `retry_count`.
 *
 * This module deliberately owns the event transport too, so there is a single
 * injection seam (`setEventTransport`) covering every event the middleware
 * emits — a second seam would let a test capture one event type while another
 * silently hit the network.
 */

import * as redaction from "./redaction.ts";
import { createHash } from "node:crypto";
import type { Contribution } from "./provenance.ts";

import type { MeteredUnitWire } from "./metering.ts";

/** Source for lineage events, per the schema `const`. */
export const LINEAGE_EVENT_SOURCE = "media-lake.pipelines";

// ---------------------------------------------------------------------------
// Wire types
// ---------------------------------------------------------------------------

export interface PipelineIdentity {
    pipelineId: string;
    manifestDigest: string;
    pipelineVersion?: string | number;
    draftId?: string;
}

/** One artifact this run recorded, per the NodeRunCompleted schema. */
export interface ArtifactRecord {
    name: string;
    s3_uri: string;
    role?: string;
    content_type?: string;
    size_bytes?: number;
}

/**
 * Prompt/model attribution for one Models Service call — the provenance half
 * that says WHICH prompt version and model produced what the node wrote. Mirrors
 * the Python middleware's `NodeContext.model_invocations`.
 */
/**
 * One Models Service call's attribution, as carried on `NodeRunCompleted`.
 *
 * A prompted call names its prompt; a prompt-less call (transcription,
 * embeddings, generation) is attributed by `model_id` alone. At least one of
 * the two is present on every recorded entry. `invocation_id` is the Models
 * Service's id for the call — the join to the exact compiled prompt sent.
 * Mirrors the Python middleware field-for-field.
 */
/**
 * One generation contribution (provenance contract `generationContribution`):
 * the Models service's snapshot of what was called plus the node's role for it.
 */
export type ModelInvocationRecord = Contribution;

export interface GeneratedRef {
    kind: "representation" | "component" | "meta_version" | "asset" | "entity";
    id: string;
    asset_id?: string;
    namespace?: string;
}

export interface NodeErrorWire {
    code: string;
    message: string;
    retryable: boolean;
    classified?: boolean;
    detail?: Record<string, unknown>;
}

export interface NodeRunLineageBase {
    tenant_id: string;
    node_run_id: string;
    node_instance_id: string;
    pipeline_run_id: string;
    node_id: string;
    node_version: string;
    pipeline: PipelineIdentity;
    started_at: string;
    correlation_id: string;
    /** SFN state name this run executes — the step-row key. */
    step_name?: string;
    /** Redrive epoch (0 on a first run) — the step-row ATTEMPT# discriminator. */
    attempt?: number;
    /** In-state SFN retry counter, 0 on the first try. */
    retry_count?: number;
    log_group?: string;
    log_stream?: string;
    lambda_request_id?: string;
}

/**
 * One input this run consumed, by reference: `{kind: "asset", id, accepts}` for
 * an `{{assets.*}}` reference, `{kind: "representation", id, asset_id, purpose}`
 * for the resolved subject. The lineage projector turns these into CONSUMED and
 * PROCESSED edges. Python's `consumed`.
 */
export type ConsumedRef = Record<string, unknown>;

export interface NodeRunStartedDetail extends NodeRunLineageBase {
    /** Inputs this run consumed. Omitted when empty. */
    consumed?: ConsumedRef[];
}

export interface NodeRunCompletedDetail extends NodeRunLineageBase {
    status: "succeeded" | "failed" | "reused";
    completed_at: string;
    duration_ms: number;
    error?: NodeErrorWire;
    generated?: GeneratedRef[];
    consumed?: ConsumedRef[];
    /** Which bound credentials this run read — ids and versions, never values. */
    integrations_used?: Array<Record<string, string>>;
    /** Documents this run persisted, keyed by role -> s3:// URI. */
    document_uris?: Record<string, string>;
    artifacts?: ArtifactRecord[];
    metered_units?: MeteredUnitWire[];
    model_invocations?: ModelInvocationRecord[];
    /** Pipeline-state writes (`ctx.state`), at most 20; addresses and sizes, never values. */
    state_writes?: Array<Record<string, unknown>>;
    state_writes_truncated?: boolean;
    reused?: boolean;
    reused_from_execution_id?: string;
    reused_from_node_run_id?: string;
    reused_from_step_manifest_uri?: string;
    replay_decision?: string;
    side_effects_suppression_recommended?: boolean;
    reused_at?: string;
    step_effects_recorded_at?: string;
}

/**
 * The identity a lineage event needs, independent of how the caller obtained
 * it. Decoupled from `NodeContext` on purpose: the five nodejs pipeline nodes
 * re-implement the execution contract inline and have no `NodeContext`, but
 * they must emit byte-identical events. Sharing this record is what keeps the
 * two paths from drifting.
 */
export interface NodeRunIdentity {
    tenantId: string;
    nodeRunId: string;
    nodeInstanceId: string;
    pipelineRunId: string;
    nodeId: string;
    nodeVersion: string;
    pipelineId: string;
    correlationId: string;
    manifestDigest?: string;
    pipelineVersion?: string | number;
    draftId?: string;
    stepName?: string;
    /** Redrive epoch — NOT the in-state retry counter. */
    attempt?: number;
    retryCount?: number;
    logGroup?: string;
    logStream?: string;
    lambdaRequestId?: string;
}

// ---------------------------------------------------------------------------
// Pipeline identity
// ---------------------------------------------------------------------------

/**
 * Deterministic digest used when the execution context lacks one.
 *
 * The authoritative `manifest_digest` is computed at deploy-compile time over
 * the canonical pipeline graph and threaded into the SFN context. Until every
 * start path carries it, fall back to a deterministic digest of the pipeline
 * id so `OF_PIPELINE` joins (`pipelineId + manifestDigest`) stay stable per
 * pipeline. Mirrors `_fallback_manifest_digest` in the Python events module.
 */
export function fallbackManifestDigest(pipelineId: string): string {
    return "sha256:" + createHash("sha256").update(`pipeline:${pipelineId}`).digest("hex");
}

/**
 * Build a contract-valid `PipelineIdentity`.
 *
 * Enforces the invariant: exactly one of `pipelineVersion` / `draftId`.
 * When neither is known (start paths predating identity threading) the version
 * defaults to `"unknown"` so the event stays schema-valid and honestly
 * labelled — the schema's `oneOf` rejects an identity carrying neither, so
 * omitting both would make every emitted event invalid.
 */
export function buildPipelineIdentity(opts: {
    pipelineId: string;
    manifestDigest?: string;
    pipelineVersion?: string | number;
    draftId?: string;
}): PipelineIdentity {
    const hasVersion = opts.pipelineVersion !== undefined && opts.pipelineVersion !== null;
    const hasDraft = opts.draftId !== undefined && opts.draftId !== null && opts.draftId !== "";
    const identity: PipelineIdentity = {
        pipelineId: opts.pipelineId,
        manifestDigest: opts.manifestDigest || fallbackManifestDigest(opts.pipelineId),
    };
    // Published version wins; a draft id only applies when no version exists.
    if (hasVersion) identity.pipelineVersion = opts.pipelineVersion;
    else if (hasDraft) identity.draftId = opts.draftId;
    else identity.pipelineVersion = "unknown";
    return identity;
}

// ---------------------------------------------------------------------------
// Event builders
// ---------------------------------------------------------------------------

function buildLineageBase(identity: NodeRunIdentity, startedAt: string): NodeRunLineageBase {
    const base: NodeRunLineageBase = {
        tenant_id: identity.tenantId,
        node_run_id: identity.nodeRunId,
        // The schema requires a non-empty node_instance_id; fall back to
        // node_id for events that predate instance ids in the SFN payload.
        node_instance_id: identity.nodeInstanceId || identity.nodeId,
        pipeline_run_id: identity.pipelineRunId,
        node_id: identity.nodeId,
        node_version: identity.nodeVersion,
        pipeline: buildPipelineIdentity({
            pipelineId: identity.pipelineId,
            manifestDigest: identity.manifestDigest,
            pipelineVersion: identity.pipelineVersion,
            draftId: identity.draftId,
        }),
        started_at: startedAt,
        correlation_id: identity.correlationId,
    };
    if (identity.stepName) base.step_name = identity.stepName;
    if (identity.logGroup) base.log_group = identity.logGroup;
    if (identity.logStream) base.log_stream = identity.logStream;
    if (identity.lambdaRequestId) base.lambda_request_id = identity.lambdaRequestId;
    if (typeof identity.attempt === "number" && identity.attempt >= 0) {
        base.attempt = identity.attempt;
    }
    if (typeof identity.retryCount === "number" && identity.retryCount >= 0) {
        base.retry_count = identity.retryCount;
    }
    return base;
}

export function buildNodeRunStarted(
    identity: NodeRunIdentity,
    opts: { startedAt: string; consumed?: ConsumedRef[] },
): NodeRunStartedDetail {
    const detail: NodeRunStartedDetail = buildLineageBase(identity, opts.startedAt);
    if (opts.consumed !== undefined && opts.consumed.length > 0) detail.consumed = opts.consumed;
    return detail;
}

export function buildNodeRunCompleted(
    identity: NodeRunIdentity,
    opts: {
        status: "succeeded" | "failed" | "reused";
        startedAt: string;
        completedAt?: string;
        durationMs: number;
        error?: NodeErrorWire | null;
        generated?: GeneratedRef[];
        consumed?: ConsumedRef[];
        integrationsUsed?: Array<Record<string, string>>;
        /** Present on a replay short-circuit (Python's reused completion). */
        reuse?: {
            fromExecutionId: string;
            fromNodeRunId: string;
            fromStepManifestUri: string;
        };
        documentUris?: Record<string, string>;
        artifacts?: ArtifactRecord[];
        meteredUnits?: MeteredUnitWire[];
        modelInvocations?: ModelInvocationRecord[];
        stateWrites?: Array<Record<string, unknown>>;
        stateWritesTruncated?: boolean;
    },
): NodeRunCompletedDetail {
    const detail: NodeRunCompletedDetail = {
        ...buildLineageBase(identity, opts.startedAt),
        status: opts.status,
        completed_at: opts.completedAt ?? new Date().toISOString(),
        duration_ms: Math.max(0, Math.round(opts.durationMs)),
    };
    if (opts.error) detail.error = opts.error;
    if (opts.consumed !== undefined && opts.consumed.length > 0) detail.consumed = opts.consumed;
    if (opts.integrationsUsed !== undefined && opts.integrationsUsed.length > 0) {
        detail.integrations_used = opts.integrationsUsed;
    }
    if (opts.reuse !== undefined) {
        const at = detail.completed_at;
        Object.assign(detail, {
            reused: true,
            replay_decision: "STEP_REUSED",
            side_effects_suppression_recommended: true,
            reused_from_execution_id: opts.reuse.fromExecutionId || undefined,
            reused_from_node_run_id: opts.reuse.fromNodeRunId || undefined,
            reused_from_step_manifest_uri: opts.reuse.fromStepManifestUri || undefined,
            reused_at: at,
            step_effects_recorded_at: at,
        });
        for (const key of Object.keys(detail) as Array<keyof typeof detail>) {
            if (detail[key] === undefined) delete detail[key];
        }
    }
    if (opts.generated !== undefined && opts.generated.length > 0) {
        detail.generated = opts.generated;
    }
    // Empty maps/arrays are omitted rather than sent: the ingest worker drops
    // them anyway, and an absent key lets the reader omit a tab instead of
    // rendering an empty one.
    if (opts.documentUris !== undefined && Object.keys(opts.documentUris).length > 0) {
        detail.document_uris = opts.documentUris;
    }
    if (opts.artifacts !== undefined && opts.artifacts.length > 0) {
        detail.artifacts = opts.artifacts;
    }
    if (opts.meteredUnits !== undefined && opts.meteredUnits.length > 0) {
        detail.metered_units = opts.meteredUnits;
    }
    if (opts.modelInvocations !== undefined && opts.modelInvocations.length > 0) {
        detail.model_invocations = opts.modelInvocations;
    }
    if (opts.stateWrites !== undefined && opts.stateWrites.length > 0) {
        detail.state_writes = opts.stateWrites;
    }
    if (opts.stateWritesTruncated) detail.state_writes_truncated = true;
    return detail;
}

// ---------------------------------------------------------------------------
// Transport
// ---------------------------------------------------------------------------

/**
 * Injectable event transport. The default (undefined) path lazily loads
 * @aws-sdk/client-eventbridge (present in the Lambda runtime); tests inject
 * a capture function via setEventTransport().
 */
export type EventTransport = (entry: {
    source: string;
    detailType: string;
    detail: Record<string, unknown>;
    eventBusName: string;
}) => Promise<void>;

let eventTransport: EventTransport | undefined;

/**
 * Override the EventBridge transport (tests / conformance suites).
 * Pass undefined to restore the default SDK-backed transport.
 */
export function setEventTransport(transport: EventTransport | undefined): void {
    eventTransport = transport;
}

/**
 * The EventsV2 bus ARN in `EVENT_BUS_ARN` (injected by LambdaFactory / the node
 * provisioner where the Region offers EventsV2), or "" for the classic transport.
 */
export function v2BusArn(env: Record<string, string | undefined> = process.env): string {
    const arn = env.EVENT_BUS_ARN ?? "";
    return arn.includes(":event-busv2/") ? arn : "";
}

/** sha256 hex via Web Crypto (no node:crypto import, so the bundle stays portable). */
async function sha256Hex(text: string): Promise<string> {
    const digest = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(text));
    return Array.from(new Uint8Array(digest), (b) => b.toString(16).padStart(2, "0")).join("");
}

/**
 * EventsV2 system metadata for a NodeRun event, matching the Python middleware
 * (`medialake_node_core.events._v2_entry`): grouped by the pipeline run within the
 * tenant, so one run's NodeRun lifecycle reaches a FIFO subscriber in order;
 * deduplicated on sha256(`source|detailType|node_run_id`), so a retried publish is
 * suppressed while NodeRunStarted and NodeRunCompleted of one run never collide.
 */
export async function v2SystemMetadata(
    source: string,
    detailType: string,
    detail: Record<string, unknown>,
): Promise<{ EventGroupId: string; DeduplicationId: string }> {
    const tenant = String(detail.tenant_id ?? "_");
    const run = detail.pipeline_run_id ?? detail.execution_id;
    const unit = String(detail.node_run_id ?? detail.event_id ?? JSON.stringify(detail));
    let group = run ? `${tenant}:pipeline_run:${String(run)}` : `${tenant}:event:${unit}`;
    if (group.length > 128) {
        group = `${tenant.slice(0, 40)}:pipeline_run:h:${(await sha256Hex(group)).slice(0, 40)}`;
    }
    return {
        EventGroupId: group,
        DeduplicationId: await sha256Hex(`${source}|${detailType}|${unit}`),
    };
}

/**
 * Publish a single event onto the configured bus. Best-effort — never throws,
 * never breaks the Lambda response. No-op when neither EVENT_BUS_NAME nor a V2
 * EVENT_BUS_ARN is set. With a V2 ARN the event goes to EventsV2 with group and
 * dedup keys (v2SystemMetadata); `DEDUPLICATED` counts as accepted.
 */
export async function publishEvent(
    detailType: string,
    detail: Record<string, unknown>,
    source: string,
): Promise<void> {
    const busName = process.env.EVENT_BUS_NAME ?? "";
    const busArn = v2BusArn();
    if (!busName && !busArn) return;
    // An event leaves the process: scrub every registered secret out of it.
    detail = redaction.redact(detail);

    try {
        if (eventTransport !== undefined) {
            await eventTransport({
                source,
                detailType,
                detail,
                eventBusName: busArn || busName,
            });
            return;
        }
        if (busArn) {
            const { EventBridgeV2Client, PutEventsCommand: PutEventsV2Command } = await import(
                "@aws-sdk/client-eventbridgev2"
            );
            const response = await new EventBridgeV2Client({}).send(
                new PutEventsV2Command({
                    EventBusArn: busArn,
                    Entries: [
                        {
                            Source: source,
                            DetailType: detailType,
                            Detail: JSON.stringify(detail),
                            SystemMetadata: await v2SystemMetadata(source, detailType, detail),
                        },
                    ],
                }),
            );
            // V2 reports per entry; an ErrorCode is a rejection, DEDUPLICATED a success.
            const results = response.Entries ?? [];
            reportRejectedEntries(detailType, {
                FailedEntryCount: results.filter((r) => r.ErrorCode).length,
                Entries: results,
            });
            return;
        }
        // Dynamic import — AWS SDK v3 is available in the Lambda runtime
        const { EventBridgeClient, PutEventsCommand } = await import(
            "@aws-sdk/client-eventbridge"
        );
        const client = new EventBridgeClient({});
        const response = await client.send(
            new PutEventsCommand({
                Entries: [
                    {
                        Source: source,
                        DetailType: detailType,
                        Detail: JSON.stringify(detail),
                        EventBusName: busName,
                    },
                ],
            }),
        );
        // PutEvents returns HTTP 200 with FailedEntryCount > 0 when it
        // rejects an entry. NodeRunCompleted is the only carrier of a step's
        // metered units, so a silently dropped entry loses billing data. Match
        // the Java/Rust middlewares: inspect the verdict and say so loudly.
        reportRejectedEntries(detailType, response);
    } catch (err) {
        // Best-effort — never break the response, but never hide the loss either.
        console.error(
            `[node_middleware] ${detailType} publish failed: ${
                err instanceof Error ? err.message : String(err)
            }`,
        );
    }
}

/** The PutEvents response fields we inspect (the SDK types stay lazy-loaded). */
export type PutEventsVerdict = {
    FailedEntryCount?: number;
    Entries?: Array<{ ErrorCode?: string; ErrorMessage?: string }>;
};

/**
 * Log every rejected entry of a PutEvents response at error level and return
 * how many were rejected. Exported so the verdict handling is testable without
 * the SDK. A missing/undefined verdict counts as accepted.
 */
export function reportRejectedEntries(
    detailType: string,
    response: PutEventsVerdict | undefined,
): number {
    const failed = response?.FailedEntryCount ?? 0;
    if (failed <= 0) return 0;
    for (const entry of response?.Entries ?? []) {
        if (entry?.ErrorCode === undefined) continue;
        console.error(
            `[node_middleware] ${detailType} rejected by EventBridge: ${entry.ErrorCode}: ${
                entry.ErrorMessage ?? ""
            }`,
        );
    }
    return failed;
}

/** Publish `NodeRunStarted`. Best-effort. */
export async function publishNodeRunStarted(
    identity: NodeRunIdentity,
    opts: { startedAt: string; consumed?: ConsumedRef[] },
): Promise<void> {
    await publishEvent(
        "NodeRunStarted",
        buildNodeRunStarted(identity, opts) as unknown as Record<string, unknown>,
        LINEAGE_EVENT_SOURCE,
    );
}

/** Publish `NodeRunCompleted` — the event that carries step evidence. Best-effort. */
export async function publishNodeRunCompleted(
    identity: NodeRunIdentity,
    opts: Parameters<typeof buildNodeRunCompleted>[1],
): Promise<void> {
    await publishEvent(
        "NodeRunCompleted",
        buildNodeRunCompleted(identity, opts) as unknown as Record<string, unknown>,
        LINEAGE_EVENT_SOURCE,
    );
}
