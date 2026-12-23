/**
 * DynamoDB adapter for the ModelInvocations table.
 *
 * High-write append-only table for invocation records and async jobs.
 * Invocation records use 7-day TTL; job records use 90-day TTL.
 *
 * `SweepIndex` is a SPARSE index holding only unfinished jobs that have a
 * deadline: `SWEEP_PK = NONTERMINAL#{shard}`, `SWEEP_SK = {deadlineAt}#{jobId}`.
 * The keys are written while a job is `queued`/`processing` and removed in the
 * same write that records a terminal status, so the stale-job sweeper can Query
 * "due before now" per shard instead of scanning every job ever written. See
 * {@link sweepKeys} and {@link queryDueJobs}.
 *
 */

import { DynamoDBClient } from '@aws-sdk/client-dynamodb';
import type { GenerationSnapshot } from '../domain/provenance.js';
import {
    DynamoDBDocumentClient,
    GetCommand,
    PutCommand,
    UpdateCommand,
    QueryCommand,
} from '@aws-sdk/lib-dynamodb';
import type { CallerContext, InvocationType } from '../domain/events.js';
import type {
    CostUnknownReason,
    JobStatus,
    UsageQuantities,
    UsageUnit,
} from '../domain/models.js';
import { storePayload } from './job-payload-store.js';
import type { Acceptance, HandleRouting, JobRouting } from '../domain/job-routing.js';

// ─── Client Setup ─────────────────────────────────────────────────────

const client = DynamoDBDocumentClient.from(new DynamoDBClient({}), {
    marshallOptions: { removeUndefinedValues: true },
});
const TABLE_NAME = process.env.MODELS_INVOCATIONS_TABLE_NAME ?? '';

// ─── TTL Constants ────────────────────────────────────────────────────

const SEVEN_DAYS_SECONDS = 7 * 24 * 60 * 60;
const NINETY_DAYS_SECONDS = 90 * 24 * 60 * 60;

// ─── Key Helpers ──────────────────────────────────────────────────────

const pk = (tenantId: string) => `TENANT#${tenantId}`;

/** SK prefix for invocation rows: `INV#{executedAt}#{invocationId}`. */
const INVOCATION_PREFIX = 'INV#';

/**
 * Page bounds for {@link listInvocationsPage}.
 *
 * Named here rather than inlined because the cursor validator and the limit
 * clamp both need them, and a page size that disagreed with the SK prefix used
 * to validate a cursor would be a subtle way to reintroduce an unbounded read.
 */
const DEFAULT_PAGE_LIMIT = 50;
const MAX_PAGE_LIMIT = 200;

// ─── Sweep Index ──────────────────────────────────────────────────────

/** Name of the sparse GSI over unfinished jobs (see infra/stacks/models_service_stack.py). */
export const SWEEP_INDEX_NAME = 'SweepIndex';
/** Partition and sort key attribute names of {@link SWEEP_INDEX_NAME}. */
export const SWEEP_PK_ATTR = 'SWEEP_PK';
export const SWEEP_SK_ATTR = 'SWEEP_SK';

/**
 * How many partitions the unfinished-job set is spread across.
 *
 * One partition would make every job's index write land on the same key; a few
 * shards spread that write load while keeping the sweep at a handful of Queries
 * per run. Changing it re-homes keys only as jobs are next written, which a full
 * redeploy (the supported upgrade path) makes moot.
 */
export const SWEEP_SHARD_COUNT = 4;

const SWEEP_PK_PREFIX = 'NONTERMINAL#';

/**
 * Stable shard for a job: FNV-1a (32-bit) of the job id, modulo the shard count.
 *
 * Stable so every write for one job targets the same index partition, and the
 * sweeper can enumerate all of them as `0..SWEEP_SHARD_COUNT-1`.
 */
export function sweepShard(jobId: string): number {
    let hash = 0x811c9dc5;
    for (let i = 0; i < jobId.length; i++) {
        hash ^= jobId.charCodeAt(i);
        hash = Math.imul(hash, 0x01000193) >>> 0;
    }
    return hash % SWEEP_SHARD_COUNT;
}

/**
 * The sweep-index keys for an unfinished job.
 *
 * Every job carries a deadline, so every unfinished job is indexed. An
 * unparseable deadline is a writer bug and throws rather than producing a job
 * the sweeper can never close.
 *
 * The deadline is re-serialised with `toISOString()` so every sort key has the
 * same fixed-width UTC form, which is what makes lexical order equal time order.
 */
export function sweepKeys(
    jobId: string,
    deadlineAt: string,
): { SWEEP_PK: string; SWEEP_SK: string } {
    const ms = Date.parse(deadlineAt);
    if (Number.isNaN(ms)) {
        throw new Error(`Job '${jobId}' has an unparseable deadlineAt: '${deadlineAt}'`);
    }
    return {
        SWEEP_PK: `${SWEEP_PK_PREFIX}${sweepShard(jobId)}`,
        SWEEP_SK: `${new Date(ms).toISOString()}#${jobId}`,
    };
}

// ─── Types ────────────────────────────────────────────────────────────

/** Invocation record written after each model call */
export interface InvocationRecord {
    tenantId: string;
    invocationId: string;
    logicalModelId: string;
    aliasId: string | null;
    routeIndex: number | null;
    provider: string;
    providerModelId: string;
    region: string;
    invocationType: InvocationType;
    mode: 'sync' | 'async';
    /**
     * Prompt attribution, when the invocation executed a Prompt Service prompt.
     * Persisted alongside the event so per-prompt cost can be reconstructed from
     * this table directly, without replaying the event stream.
     */
    promptId?: string;
    /** The semantic version compiled; `null` for a draft run (prompts v3). */
    promptVersion?: string | null;
    promptLabel?: string | null;
    promptRange?: string | null;
    /** Why the model ran: `pipeline`, `models_service`, `agent`, `chat`, `test`. */
    executionSource?: string;
    /** Adaptations the fit check made and settings it dropped. */
    adaptations?: { kind: string; message: string; field?: string }[];
    droppedSettings?: string[];
    /** `false` when the caller turned the provider's safety checker off. */
    safetyChecker?: boolean;
    /** `s3://bucket/key` of the offloaded snapshot and variables. */
    payloadRef?: string;
    payloadTruncated?: boolean;
    /** `sha256:` digest of the compiled content. */
    contentDigest?: string;
    /** Provenance snapshot of what was called — see domain/provenance.ts. */
    generation?: GenerationSnapshot;
    enforcementApplied?: string;
    /** Independent full passes over the media (Pegasus segment definitions). */
    passCount?: number;
    /**
     * Which service invoked, and on behalf of which of its entities.
     *
     * Persisted for the same reason prompt attribution is: so per-caller spend
     * can be reconstructed from this table directly, without replaying the event
     * stream. The Models domain records these and never interprets them.
     */
    sourceService?: string;
    callerContext?: CallerContext;
    /**
     * Measured billable quantities.
     *
     * Absent means NOT MEASURED, which is not the same as zero — zero is a
     * measurement. Nothing is forced to zero to satisfy a schema: a transcription
     * records `audioSeconds` and no token fields at all, rather than
     * `inputTokens: 0`, which read as "this consumed nothing" and let a
     * token-priced model multiply it out to exactly $0.
     */
    usage: UsageQuantities;
    cost: InvocationCost;
    latencyMs: number;
    retryCount: number;
    routesTried: string[];
    status: 'success' | 'error';
    errorCode: string | null;
    executedAt: string;
}

/**
 * Cost recorded on a completed async job.
 *
 * Same shape as the invocation record's cost: a job is priced once, from the
 * aggregate usage of the whole job, and `appliedRates` is the complete record of
 * what was applied to it.
 */
export type JobCost = InvocationCost;

/**
 * A persisted cost, with everything needed to defend or explain the number.
 *
 * `appliedRates` is the point-in-time rate snapshot, so a total stays verifiable
 * after the catalog's rate changes. `reason` and `unpricedUnits` are why an amount
 * is missing — the difference between "we do not know what this cost" and "this
 * cost nothing", which a bare null cannot express. `variant` is which rate table
 * applied, because the same quantity under batch rates is a different charge.
 */
export interface InvocationCost {
    totalCost: number | null;
    currency: string;
    appliedRates?: Partial<Record<UsageUnit, number>>;
    unpricedUnits?: UsageUnit[];
    reason?: CostUnknownReason;
    variant?: string;
    tier?: string;
    pricingSource?: string;
    pricingEffectiveDate?: string;
}

/** Async job record for image generation, batch inference and async embedding */export interface JobRecord {
    tenantId: string;
    jobId: string;
    userId: string;
    logicalModelId: string;
    aliasId: string | null;
    routeIndex: number | null;
    provider: string;
    providerModelId: string;
    /**
     * What kind of call this job performs.
     *
     * The full {@link InvocationType} rather than the three async-only literals
     * it used to allow. `/invoke` can now be queued — a model that is
     * synchronous but slow cannot be served inside API Gateway's 29-second
     * ceiling — so a job may be a `chat`, `image_process`, `audio_transcription`
     * or `video_analysis` as well. Narrowing this to the async-only set is what
     * made an invoke job inexpressible in the first place.
     */
    invocationType: InvocationType;
    status: JobStatus;
    requestPayload: Record<string, unknown>;
    result: Record<string, unknown> | null;
    mediaOutputs: Record<string, unknown>[] | null;
    timing: {
        queuedAt: string;
        startedAt: string | null;
        completedAt: string | null;
    };
    processingDeadline?: string | null;
    /**
     * Cost of the completed job, or null before it completes.
     *
     * Carries the same explanation the invocation record does: `reason` and
     * `unpricedUnits` are why an amount is missing, and `appliedRates` is
     * what an amount was computed from. A bare `{ totalCost: null }` — which is
     * what this held for every async job — cannot distinguish an unpriced model
     * from a job that was never priced at all.
     */
    cost: JobCost | null;
    /**
     * Measured billable quantities for the completed job, or null before it completes.
     *
     * Absent means NOT MEASURED, which is not zero — the same distinction the
     * invocation record's `usage` carries.
     *
     * Persisted rather than left to the `ModelInvoked` event because for an UNPRICED
     * model the quantities are the only observable record of what the job consumed.
     * An internal SageMaker model is unpriced by design (`PRICING_UNAVAILABLE`), so a
     * caller polling `statusUrl` for an audio separation saw a null cost and nothing
     * else — no way to tell a 20-second job from a 20-minute one. The event stream had
     * it, but that is not reachable from the job read API.
     */
    usage?: UsageQuantities | null;
    /**
     * When this job stops being worth waiting for.
     *
     * A worker that runs out of memory or time writes nothing, so without a
     * deadline the job sits in `processing` for its full 90-day TTL and any
     * pipeline waiting on it hangs until its own task timeout. Read by the job
     * read routes to report a stalled job as failed rather than as running.
     */
    deadlineAt: string;
    /**
     * The worker currently running this job, as an ISO expiry.
     *
     * A job can be re-driven by two SQS messages at once — its delayed backstop
     * poll and a provider-callback wake — and the queue's visibility timeout only
     * guards ONE message. The pickup write takes this lease conditionally; a second
     * worker finding it held drops its message, because the holder will either
     * finish the job or park and re-queue it. Cleared when the job parks or ends,
     * and expired by the clock if the holder dies (`WORKER_MAX_RUNTIME_MS`).
     */
    leaseUntil?: string | null;
    /**
     * Where the request lives when it was too large to store inline.
     *
     * DynamoDB caps an item at 400 KB. A long-context invoke or a 100-input batch
     * can exceed that, and the write would fail — for an invoke job, AFTER the
     * provider has been paid. See `infra/job-payload-store.ts`.
     */
    requestRef?: PayloadRef | null;
    /** Where the result lives when it was too large to store inline. */
    resultRef?: PayloadRef | null;
    /**
     * The caller's de-duplication key for this job.
     *
     * Persisted so a duplicate submission can be recognised as the same logical
     * request and answered with the original job, rather than starting a second
     * billed invocation of a model that may run for a quarter of an hour.
     */
    idempotencyKey?: string | null;
    /**
     * Provider-side handles for a long-running invocation, one per input item.
     *
     * Async embedding cannot complete inside one Lambda: Bedrock emits no
     * EventBridge event for `StartAsyncInvoke`, so the worker polls, and a video
     * embed routinely outlives a 5-minute budget. Persisting the invocation ARNs
     * on the job is what makes the work resumable — the next worker invocation
     * continues polling the *same* provider job instead of starting a second
     * one, which would double the bill and produce two sets of vectors.
     */
    providerInvocations?: ProviderInvocationHandle[];
    /** How many times the worker has picked this job up (re-drive counter). */
    pollAttempts?: number;
    /**
     * Generation of the newest re-drive message sent for this job.
     *
     * A parked job can have several delayed messages in flight (its backstop poll
     * and a provider-callback wake). Each re-drive sends `G+1` and then raises this
     * to at least `G+1`; a pickup whose message carries a LOWER generation has been
     * superseded and is dropped in the lease write itself. Written as 0 at
     * creation.
     */
    pollGeneration: number;
    /**
     * The Deployment a runtime-model job is pinned to.
     *
     * Written conditionally BEFORE the provider call by {@link pinJobRoute}; recovery
     * (`check`/`fetch`) uses it, and only a `not_accepted` outcome may replace it with a
     * new decision. Absent for every job that does not route through the runtime table.
     */
    routing?: JobRouting | null;
}

/** A payload held in S3 because it did not fit in a DynamoDB item. */
export interface PayloadRef {
    bucket: string;
    key: string;
    sizeBytes: number;
    contentType: string;
}

/** One provider-side asynchronous invocation belonging to a job. */
export interface ProviderInvocationHandle {
    /** Index into the job's request items — preserves response order. */
    itemIndex: number;
    itemId: string;
    invocationArn: string;
    outputS3Uri: string;
    status: 'InProgress' | 'Completed' | 'Failed';
    failureMessage?: string | null;
    /**
     * fal queue requests: where to poll and where the result is. `invocationArn`
     * carries the fal `request_id` and `outputS3Uri` is unused.
     */
    statusUrl?: string;
    responseUrl?: string;
    /** Provider cancel endpoint, called if the job is cancelled or swept. */
    cancelUrl?: string | null;
    /** Origin the provider's status/cancel URLs must match before a key is sent. */
    trustedOrigin?: string | null;
    /**
     * The single-use callback this request was submitted with. Saved BEFORE the
     * submit so a retried submit reuses it: Higgsfield's Idempotency-Key covers the
     * webhook URL, so a freshly minted one would turn the retry into a 422.
     */
    callbackUrl?: string | null;
    /**
     * The queue message that re-drives this job, minus the request body (re-read from
     * the record on pickup). Kept so a provider callback can WAKE the job early
     * without reconstructing a payload the record does not fully carry.
     */
    wake?: Record<string, unknown>;
    /**
     * The Deployment this request was submitted to (runtime models): the provider handle
     * names the pinned decision too, so a later pickup reads the same Deployment.
     */
    routing?: HandleRouting;
}

// ─── Invocation Record Operations ─────────────────────────────────────

/**
 * Write an invocation record with 7-day TTL.
 * SK format: INV#{timestamp}#{invocationId}
 */
export async function writeInvocationRecord(record: InvocationRecord): Promise<void> {
    const ttl = Math.floor(Date.now() / 1000) + SEVEN_DAYS_SECONDS;

    await client.send(
        new PutCommand({
            TableName: TABLE_NAME,
            Item: {
                PK: pk(record.tenantId),
                SK: `INV#${record.executedAt}#${record.invocationId}`,
                entityType: 'Invocation',
                ttl,
                ...record,
            },
        }),
    );
}

// ─── Job Operations ───────────────────────────────────────────────────

/**
 * Get a job by ID.
 * PK=TENANT#{tenantId}, SK=JOB#{jobId}
 */
export async function getJob(tenantId: string, jobId: string): Promise<JobRecord | null> {
    const result = await client.send(
        new GetCommand({
            TableName: TABLE_NAME,
            Key: { PK: pk(tenantId), SK: `JOB#${jobId}` },
        }),
    );
    return (result.Item as JobRecord) ?? null;
}

/**
 * A job with this id already exists.
 *
 * Raised only when {@link createJob} was asked to refuse an overwrite. The caller
 * turns this into "here is the job you already started" rather than an error: for
 * a de-duplicated submission that is the correct, successful answer.
 */
export class JobAlreadyExistsError extends Error {
    constructor(readonly jobId: string) {
        super(`Job '${jobId}' already exists`);
        this.name = 'JobAlreadyExistsError';
    }
}

/**
 * Create a new async job with 90-day TTL.
 * Writes the sparse sweep-index keys when the job is unfinished.
 *
 * Pass `failIfExists` when the job id is derived from an idempotency key. The
 * write then becomes a conditional put, which is what makes de-duplication
 * correct under concurrency: two simultaneous submissions of the same logical
 * request race on the same key and exactly one wins, so a retrying pipeline
 * cannot start a second billed invocation of a model that may run for fifteen
 * minutes. A read-then-write check could not promise that.
 */
export async function createJob(
    job: JobRecord,
    opts: { failIfExists?: boolean } = {},
): Promise<void> {
    const ttl = Math.floor(Date.now() / 1000) + NINETY_DAYS_SECONDS;
    const sweep =
        job.status === 'queued' || job.status === 'processing'
            ? sweepKeys(job.jobId, job.deadlineAt)
            : null;

    // Size guard at the boundary, so it applies to every job type and no caller
    // can forget it. See infra/job-payload-store.ts.
    const stored = await storePayload(
        job.tenantId,
        job.jobId,
        'request',
        job.requestPayload,
    );

    try {
        await client.send(
            new PutCommand({
                TableName: TABLE_NAME,
                Item: {
                    PK: pk(job.tenantId),
                    SK: `JOB#${job.jobId}`,
                    entityType: 'Job',
                    ttl,
                    ...job,
                    ...(sweep ?? {}),
                    ...(stored.kind === 'inline'
                        ? { requestPayload: stored.value }
                        : { requestPayload: {}, requestRef: stored.ref }),
                },
                ...(opts.failIfExists
                    ? { ConditionExpression: 'attribute_not_exists(PK)' }
                    : {}),
            }),
        );
    } catch (error) {
        if (
            opts.failIfExists &&
            (error as { name?: string }).name === 'ConditionalCheckFailedException'
        ) {
            throw new JobAlreadyExistsError(job.jobId);
        }
        throw error;
    }
}

// ─── Job Lifecycle Transitions ────────────────────────────────────────

/**
 * A lifecycle transition was refused.
 *
 * Carries `reason` so a caller can tell the two refusals apart, because they
 * demand opposite responses:
 *
 * * `already_terminal` — the job has finished. For the worker this is the
 *   expected outcome of an SQS redelivery and the correct response is to do
 *   NOTHING: the work is done, and re-running it would invoke the provider a
 *   second time and bill for it. Treating this as an error is how a duplicate
 *   delivery turns into a duplicate charge.
 * * `missing` — no such job. A real defect (wrong id, wrong tenant, expired TTL)
 *   that should surface rather than silently create a row.
 * * `leased` — another worker holds the job's lease right now.
 * * `superseded` — the message carried a poll generation older than the record's,
 *   so a newer re-drive message exists and this one must be dropped.
 */
export class JobTransitionError extends Error {
    constructor(
        readonly jobId: string,
        readonly reason: 'already_terminal' | 'missing' | 'leased' | 'superseded',
        /**
         * For `leased`: when the current holder's lease runs out (ISO-8601), read
         * from the record the refusal already fetched. Lets a caller defer a
         * current-generation message until then instead of dropping it.
         */
        readonly leaseUntil?: string,
    ) {
        super(
            reason === 'already_terminal'
                ? `Job '${jobId}' has already reached a terminal state`
                : reason === 'leased'
                  ? `Job '${jobId}' is being run by another worker`
                  : reason === 'superseded'
                    ? `Job '${jobId}' has a newer re-drive message; this one is superseded`
                    : `Job '${jobId}' does not exist`,
        );
        this.name = 'JobTransitionError';
    }
}

/** Statuses from which no further transition is legal. */
const TERMINAL_STATUSES: JobStatus[] = ['succeeded', 'failed'];

/**
 * Apply a guarded status transition.
 *
 * Three properties, each closing a specific defect that the previous
 * bag-of-fields updater had:
 *
 * 1. **`attribute_exists(PK)`** — an update against an unknown `jobId` used to
 *    succeed and write a partial item, so a typo produced a phantom job that
 *    then appeared in `GET /jobs`.
 * 2. **A terminal-state guard** — `succeeded → processing` used to be a legal
 *    write. SQS is at-least-once, and with a visibility timeout longer than the
 *    Lambda budget a redelivery after completion would re-run the whole
 *    invocation and bill for it again. This makes that write fail instead.
 * 3. **`timing` is MERGED, never replaced** — the old caller passed a whole
 *    `timing` map with `queuedAt: ''` and a comment claiming the real value was
 *    "preserved from original record". `SET #timing = :timing` overwrote it, so
 *    every job in the table lost its queue time and `GET /jobs/{jobId}` reported
 *    `queuedAt: ''`. Nested paths (`timing.startedAt`) touch one member.
 */
async function transitionJob(
    tenantId: string,
    jobId: string,
    status: JobStatus,
    opts: {
        /** Nested `timing` members to set, leaving the rest of the map alone. */
        timing?: Partial<JobRecord['timing']>;
        /** Top-level attributes to set. */
        set?: Partial<
            Pick<
                JobRecord,
                | 'result'
                | 'mediaOutputs'
                | 'cost'
                | 'usage'
                | 'processingDeadline'
                | 'providerInvocations'
                | 'pollAttempts'
                | 'resultRef'
                | 'deadlineAt'
            >
        >;
        /**
         * Statuses this transition may start from. Omit to allow any
         * non-terminal status.
         */
        from?: JobStatus[];
        /**
         * `{ acquireUntil }` takes the worker lease (the write is refused with
         * `leased` while another worker's unexpired lease is on the record);
         * `'release'` clears it. Omit to leave the lease untouched.
         */
        lease?: { acquireUntil: string } | 'release';
        /**
         * Refuse the write (`leased`) while an unexpired lease is on the record.
         * For a writer that must not close a job a live worker holds — the sweeper.
         * Implied when acquiring a lease.
         */
        requireLeaseExpired?: boolean;
        /**
         * The poll generation the triggering message carried. When set, the write is
         * refused (`superseded`) if the record's generation is higher — checked in the
         * same conditional write, so it costs no extra read.
         */
        payloadGeneration?: number;
    } = {},
): Promise<JobRecord | null> {
    const names: Record<string, string> = {
        '#status': 'status',
    };
    const values: Record<string, unknown> = {
        ':status': status,
    };
    const setParts: string[] = ['#status = :status'];

    // Nested timing members, so `queuedAt` survives.
    if (opts.timing) {
        names['#timing'] = 'timing';
        for (const [key, val] of Object.entries(opts.timing)) {
            if (val === undefined) continue;
            names[`#t_${key}`] = key;
            values[`:t_${key}`] = val;
            setParts.push(`#timing.#t_${key} = :t_${key}`);
        }
    }

    for (const [key, val] of Object.entries(opts.set ?? {})) {
        if (val === undefined) continue;
        names[`#${key}`] = key;
        values[`:${key}`] = val;
        setParts.push(`#${key} = :${key}`);
    }

    const removeParts: string[] = [];

    if (opts.lease === 'release') {
        names['#leaseUntil'] = 'leaseUntil';
        removeParts.push('#leaseUntil');
    } else if (opts.lease) {
        names['#leaseUntil'] = 'leaseUntil';
        values[':leaseUntil'] = opts.lease.acquireUntil;
        setParts.push('#leaseUntil = :leaseUntil');
    }
    // Sweep-index maintenance. A terminal status takes the job OUT of the sparse
    // index in the same write, so the index only ever holds unfinished jobs; a new
    // deadline moves its sort key so the sweeper sees the deadline it will act on.
    const terminal = TERMINAL_STATUSES.includes(status);
    if (terminal) {
        names['#sweepPk'] = SWEEP_PK_ATTR;
        names['#sweepSk'] = SWEEP_SK_ATTR;
        removeParts.push('#sweepPk', '#sweepSk');
    } else if (opts.set && 'deadlineAt' in opts.set && opts.set.deadlineAt !== undefined) {
        names['#sweepPk'] = SWEEP_PK_ATTR;
        names['#sweepSk'] = SWEEP_SK_ATTR;
        const keys = sweepKeys(jobId, opts.set.deadlineAt);
        values[':sweepPk'] = keys.SWEEP_PK;
        values[':sweepSk'] = keys.SWEEP_SK;
        setParts.push('#sweepPk = :sweepPk', '#sweepSk = :sweepSk');
    }

    const leaseChecked =
        (opts.lease !== undefined && opts.lease !== 'release') || opts.requireLeaseExpired === true;
    if (leaseChecked) {
        names['#leaseUntil'] = 'leaseUntil';
        values[':leaseNow'] = new Date().toISOString();
    }

    // The job must exist, and must not have finished.
    const conditions = ['attribute_exists(PK)'];
    if (leaseChecked) {
        // ISO-8601 UTC strings compare lexically in time order.
        conditions.push('(attribute_not_exists(#leaseUntil) OR #leaseUntil < :leaseNow)');
    }
    const terminalPlaceholders = TERMINAL_STATUSES.map((s, i) => {
        values[`:term${i}`] = s;
        return `:term${i}`;
    });
    conditions.push(`NOT #status IN (${terminalPlaceholders.join(', ')})`);

    const generationChecked = opts.payloadGeneration !== undefined;
    if (generationChecked) {
        names['#pollGeneration'] = 'pollGeneration';
        values[':payloadGen'] = opts.payloadGeneration;
        conditions.push('#pollGeneration <= :payloadGen');
    }

    if (opts.from) {
        const fromPlaceholders = opts.from.map((s, i) => {
            values[`:from${i}`] = s;
            return `:from${i}`;
        });
        conditions.push(`#status IN (${fromPlaceholders.join(', ')})`);
    }

    try {
        const result = await client.send(
            new UpdateCommand({
                TableName: TABLE_NAME,
                Key: { PK: pk(tenantId), SK: `JOB#${jobId}` },
                UpdateExpression:
                    `SET ${setParts.join(', ')}` +
                    (removeParts.length ? ` REMOVE ${removeParts.join(', ')}` : ''),
                ConditionExpression: conditions.join(' AND '),
                ExpressionAttributeNames: names,
                ExpressionAttributeValues: values,
                ReturnValues: 'ALL_NEW',
            }),
        );
        return (result.Attributes as JobRecord) ?? null;
    } catch (error) {
        if ((error as { name?: string }).name === 'ConditionalCheckFailedException') {
            // The condition covers both "gone" and "already finished" and
            // DynamoDB does not say which. Read the row to find out, because the
            // two demand opposite responses from the worker.
            const existing = await getJob(tenantId, jobId).catch(() => null);
            if (existing === null) throw new JobTransitionError(jobId, 'missing');
            if (TERMINAL_STATUSES.includes(existing.status)) {
                throw new JobTransitionError(jobId, 'already_terminal');
            }
            if (
                generationChecked &&
                existing.pollGeneration > (opts.payloadGeneration as number)
            ) {
                throw new JobTransitionError(jobId, 'superseded');
            }
            // Live and non-terminal, so only the lease could have refused it.
            if (leaseChecked) {
                throw new JobTransitionError(
                    jobId,
                    'leased',
                    existing.leaseUntil ?? undefined,
                );
            }
            throw new JobTransitionError(jobId, 'already_terminal');
        }
        throw error;
    }
}

/**
 * Mark a job as being worked on.
 *
 * `processing → processing` is deliberately legal: the async embedding path
 * re-drives its own message and records fresh provider handles on each pickup
 * without the job ever leaving `processing`.
 */
export async function markProcessing(
    tenantId: string,
    jobId: string,
    opts: {
        startedAt?: string;
        processingDeadline?: string | null;
        providerInvocations?: ProviderInvocationHandle[];
        pollAttempts?: number;
        /**
         * A new sweeper deadline. Written by the re-drive path on every pickup so
         * a job that is demonstrably alive is not closed as "worker lost" by the
         * submission-time deadline (see `heartbeatDeadlineMs`).
         */
        deadlineAt?: string;
        /** Take (`{ acquireUntil }`) or clear (`'release'`) the worker lease. */
        lease?: { acquireUntil: string } | 'release';
        /**
         * The triggering message's poll generation. Refuses the write with
         * `superseded` when the record has moved past it. Omit for a message with
         * no generation (an initial enqueue), which is always accepted.
         */
        payloadGeneration?: number;
    } = {},
): Promise<JobRecord | null> {
    return transitionJob(tenantId, jobId, 'processing', {
        payloadGeneration: opts.payloadGeneration,
        timing: opts.startedAt ? { startedAt: opts.startedAt } : undefined,
        set: {
            processingDeadline: opts.processingDeadline,
            providerInvocations: opts.providerInvocations,
            pollAttempts: opts.pollAttempts,
            deadlineAt: opts.deadlineAt,
        },
        from: ['queued', 'processing'],
        lease: opts.lease,
    });
}

// ─── Job routing (runtime models) ──────────────────────────────

/** The routing a job is pinned to, read strongly consistent; null when it has none. */
export async function getJobRouting(tenantId: string, jobId: string): Promise<JobRouting | null> {
    const result = await client.send(
        new GetCommand({
            TableName: TABLE_NAME,
            Key: { PK: pk(tenantId), SK: `JOB#${jobId}` },
            ProjectionExpression: '#routing',
            ExpressionAttributeNames: { '#routing': 'routing' },
            ConsistentRead: true,
        }),
    );
    return ((result.Item as { routing?: JobRouting | null } | undefined)?.routing ?? null) as JobRouting | null;
}

/**
 * Pin a job to a routing decision, conditionally, BEFORE the provider call.
 *
 * * `expectedPrevious = null`: only when the job has no routing, or already holds this
 *   same decision (a redelivery recomputed the same deterministic id).
 * * otherwise: only while the stored decision is `expectedPrevious` and `not_accepted` —
 *   a reroute can never replace an `accepted`, `ambiguous` or `pending` pin.
 *
 * Never on a finished job. Returns the routing the job holds afterwards: when the
 * condition fails because another worker pinned first, that worker's routing.
 *
 * @throws {JobTransitionError} `missing` / `already_terminal`.
 */
export async function pinJobRoute(
    tenantId: string,
    jobId: string,
    routing: JobRouting,
    expectedPrevious: string | null,
): Promise<JobRouting> {
    const names: Record<string, string> = {
        '#routing': 'routing',
        '#rid': 'routingDecisionId',
        '#status': 'status',
    };
    const values: Record<string, unknown> = {
        ':routing': routing,
        ':rid': routing.routingDecisionId,
        ':term0': 'succeeded',
        ':term1': 'failed',
    };
    let routeCondition: string;
    if (expectedPrevious === null) {
        routeCondition = '(attribute_not_exists(#routing) OR #routing = :null OR #routing.#rid = :rid)';
        values[':null'] = null;
    } else {
        names['#acc'] = 'acceptance';
        values[':prev'] = expectedPrevious;
        values[':na'] = 'not_accepted';
        routeCondition = '(#routing.#rid = :prev AND #routing.#acc = :na)';
    }
    try {
        const result = await client.send(
            new UpdateCommand({
                TableName: TABLE_NAME,
                Key: { PK: pk(tenantId), SK: `JOB#${jobId}` },
                UpdateExpression: 'SET #routing = :routing',
                ConditionExpression: `attribute_exists(PK) AND NOT #status IN (:term0, :term1) AND ${routeCondition}`,
                ExpressionAttributeNames: names,
                ExpressionAttributeValues: values,
                ReturnValues: 'ALL_NEW',
            }),
        );
        return ((result.Attributes as { routing?: JobRouting } | undefined)?.routing ?? routing) as JobRouting;
    } catch (error) {
        if ((error as { name?: string }).name !== 'ConditionalCheckFailedException') throw error;
        const existing = await getJob(tenantId, jobId);
        if (existing === null) throw new JobTransitionError(jobId, 'missing');
        if (TERMINAL_STATUSES.includes(existing.status)) {
            throw new JobTransitionError(jobId, 'already_terminal');
        }
        if (existing.routing) return existing.routing;
        throw error;
    }
}

/**
 * Record the outcome of the job's `pending` decision. False (not an error) when the
 * stored decision is another one or is no longer pending — an outcome is written once.
 */
export async function recordRouteAcceptance(
    tenantId: string,
    jobId: string,
    routingDecisionId: string,
    acceptance: Acceptance,
): Promise<boolean> {
    try {
        await client.send(
            new UpdateCommand({
                TableName: TABLE_NAME,
                Key: { PK: pk(tenantId), SK: `JOB#${jobId}` },
                UpdateExpression: 'SET #routing.#acc = :acc',
                ConditionExpression: '#routing.#rid = :rid AND #routing.#acc = :pending',
                ExpressionAttributeNames: {
                    '#routing': 'routing',
                    '#rid': 'routingDecisionId',
                    '#acc': 'acceptance',
                },
                ExpressionAttributeValues: {
                    ':acc': acceptance,
                    ':rid': routingDecisionId,
                    ':pending': 'pending',
                },
            }),
        );
        return true;
    } catch (error) {
        if ((error as { name?: string }).name === 'ConditionalCheckFailedException') return false;
        throw error;
    }
}

/**
 * Append one transfer record to the job (bytes, source and target location,
 * estimated cost). Conditional on the job still being pinned to the routing decision the
 * transfer was made for, so a re-routed job never claims another route's copy.
 */
export async function recordJobTransfer(
    tenantId: string,
    jobId: string,
    routingDecisionId: string,
    transfer: Record<string, unknown>,
): Promise<boolean> {
    try {
        await client.send(
            new UpdateCommand({
                TableName: TABLE_NAME,
                Key: { PK: pk(tenantId), SK: `JOB#${jobId}` },
                UpdateExpression: 'SET #transfers = list_append(if_not_exists(#transfers, :empty), :one)',
                ConditionExpression: '#routing.#rid = :rid',
                ExpressionAttributeNames: {
                    '#transfers': 'transfers',
                    '#routing': 'routing',
                    '#rid': 'routingDecisionId',
                },
                ExpressionAttributeValues: { ':empty': [], ':one': [transfer], ':rid': routingDecisionId },
            }),
        );
        return true;
    } catch (error) {
        if ((error as { name?: string }).name === 'ConditionalCheckFailedException') return false;
        throw error;
    }
}

/** Mark a job finished successfully. */
export async function markSucceeded(
    tenantId: string,
    jobId: string,
    opts: {
        result?: Record<string, unknown> | null;
        resultRef?: PayloadRef | null;
        mediaOutputs?: Record<string, unknown>[] | null;
        cost?: { totalCost: number | null; currency: string } | null;
        usage?: UsageQuantities | null;
        completedAt?: string;
        providerInvocations?: ProviderInvocationHandle[];
    } = {},
): Promise<JobRecord | null> {
    // Size guard at the boundary. A contract-enforced structured output or a
    // Pegasus segment array can exceed the DynamoDB item limit, and this write
    // happens AFTER the provider has been paid — so failing here loses an answer
    // that has already been bought. An explicit `resultRef` from the caller wins.
    let result = opts.result ?? null;
    let resultRef = opts.resultRef ?? null;

    // Numeric guard, at the same boundary and for the same reason. Providers
    // return identifiers as bare JSON numbers: fal's video endpoints report a
    // `seed` such as 7874757761100873000, past Number.MAX_SAFE_INTEGER, and the
    // DynamoDB document client refuses to write it rather than lose precision
    // silently. Observed live — an animatediff clip generated, was billed, had its
    // artifact stored in S3, and then the job failed with "succeeded but its
    // result could not be persisted", so the tenant paid for a video the platform
    // discarded.
    result = coerceUnsafeNumbers(result) as Record<string, unknown> | null;
    const mediaOutputs = coerceUnsafeNumbers(opts.mediaOutputs ?? null) as
        | Record<string, unknown>[]
        | null;

    if (result !== null && resultRef === null) {
        const stored = await storePayload(tenantId, jobId, 'result', result);
        if (stored.kind === 'ref') {
            result = null;
            resultRef = stored.ref;
        }
    }

    return transitionJob(tenantId, jobId, 'succeeded', {
        lease: 'release',
        timing: { completedAt: opts.completedAt ?? new Date().toISOString() },
        set: {
            result,
            resultRef,
            mediaOutputs: mediaOutputs,
            cost: opts.cost,
            usage: opts.usage,
            providerInvocations: opts.providerInvocations,
        },
    });
}

/**
 * Replace numbers DynamoDB will not accept with their string form.
 *
 * The document client rejects a number outside the safe-integer range rather than
 * write a value it cannot round-trip. The offenders are provider identifiers — a
 * `seed`, a request id — where the digits matter and the arithmetic does not, so a
 * string keeps everything a caller can use. Precision is already gone by this
 * point anyway: `JSON.parse` produced the nearest double when the provider's
 * response was read.
 *
 * Applies to the whole structure rather than to known field names, because the
 * next provider will pick a different one.
 */
function coerceUnsafeNumbers(value: unknown): unknown {
    if (typeof value === 'number') {
        return Number.isSafeInteger(value) || !Number.isInteger(value)
            ? value
            : // toFixed(0) rather than String(): String(7.8747577611008730e18)
              // yields exponential notation, which reads as corrupt in a record.
              value.toFixed(0);
    }
    if (Array.isArray(value)) return value.map(coerceUnsafeNumbers);
    if (value !== null && typeof value === 'object') {
        return Object.fromEntries(
            Object.entries(value as Record<string, unknown>).map(([k, v]) => [
                k,
                coerceUnsafeNumbers(v),
            ]),
        );
    }
    return value;
}

/**
 * Mark a job failed, with the reason.
 *
 * The error is stored under `result.error` — the shape the job read routes
 * already return — so a caller polling `statusUrl` sees the code and message
 * without a second lookup.
 */
export async function markFailed(
    tenantId: string,
    jobId: string,
    error: { code: string; message: string },
    opts: {
        completedAt?: string;
        /**
         * Refuse with `JobTransitionError('leased')` while a worker's unexpired lease
         * is on the record. The sweeper sets it: a held lease proves a worker is
         * alive, and failing its job discards a result the provider already billed.
         */
        onlyIfLeaseExpired?: boolean;
    } = {},
): Promise<JobRecord | null> {
    return transitionJob(tenantId, jobId, 'failed', {
        lease: 'release',
        requireLeaseExpired: opts.onlyIfLeaseExpired,
        timing: { completedAt: opts.completedAt ?? new Date().toISOString() },
        set: { result: { error } },
    });
}

/**
 * Raised when the invocation-record lookup could not reach the end of its window.
 * The caller must not read this as "no record": that is the double-charge path.
 */
export class InvocationLookupIncompleteError extends Error {
    constructor(readonly invocationId: string, readonly pagesRead: number) {
        super(
            `Invocation record lookup for '${invocationId}' stopped after ${pagesRead} pages ` +
                'without reaching the end of its time window',
        );
        this.name = 'InvocationLookupIncompleteError';
    }
}

/** Slack on both window edges for clock skew between the API, worker and DynamoDB. */
const INVOCATION_LOOKUP_SKEW_MS = 5 * 60 * 1000;
/** Most pages one lookup reads; a window this busy fails the lookup instead of spending the budget. */
const INVOCATION_LOOKUP_MAX_PAGES = 50;

/**
 * Has an invocation record already been written for this id?
 *
 * The signal that a queued job's model call already ran and was billed:
 * `executeInvocation` writes the invocation record before the job's terminal state,
 * and for a queued invocation the invocation id IS the job id. Read by the worker so
 * a redelivery cannot invoke and pay for the same work twice.
 *
 * Queried rather than fetched by key because the sort key embeds `executedAt`, which
 * the caller does not know: `INV#{executedAt}#{invocationId}`.
 *
 * The query is bounded by time and paged to the end of that window. It previously
 * used `Limit: 1` with a `FilterExpression`; DynamoDB applies `Limit` before the
 * filter, so it examined only the tenant's oldest invocation row and answered
 * "no record" for almost every job. `since` is the earliest moment the record could
 * have been written (the job's `queuedAt`); without it the window is the record TTL.
 *
 * `successOnly` counts only a call that answered: an `error` record is a call the
 * provider refused or failed (usage `{}`), and running it again bills nothing twice.
 *
 * @throws {InvocationLookupIncompleteError} when the window holds more than
 *   {@link INVOCATION_LOOKUP_MAX_PAGES} pages.
 */
export async function invocationRecordExists(
    tenantId: string,
    invocationId: string,
    opts: { since?: string | null; maxPages?: number; successOnly?: boolean } = {},
): Promise<boolean> {
    const now = Date.now();
    const sinceMs = opts.since ? Date.parse(opts.since) : Number.NaN;
    const fromMs = Number.isNaN(sinceMs)
        ? now - SEVEN_DAYS_SECONDS * 1000
        : sinceMs - INVOCATION_LOOKUP_SKEW_MS;
    const from = `${INVOCATION_PREFIX}${new Date(fromMs).toISOString()}`;
    // `\uffff` sorts after `#`, so every record stamped at or before the upper bound
    // is inside the range whatever invocation id follows the timestamp.
    const to = `${INVOCATION_PREFIX}${new Date(now + INVOCATION_LOOKUP_SKEW_MS).toISOString()}\uffff`;
    const maxPages = opts.maxPages ?? INVOCATION_LOOKUP_MAX_PAGES;

    let exclusiveStartKey: Record<string, unknown> | undefined;
    let pages = 0;
    do {
        const result = await client.send(
            new QueryCommand({
                TableName: TABLE_NAME,
                KeyConditionExpression: 'PK = :pk AND SK BETWEEN :from AND :to',
                FilterExpression: opts.successOnly
                    ? 'invocationId = :id AND #status = :success'
                    : 'invocationId = :id',
                ...(opts.successOnly ? { ExpressionAttributeNames: { '#status': 'status' } } : {}),
                ExpressionAttributeValues: {
                    ':pk': pk(tenantId),
                    ':from': from,
                    ':to': to,
                    ':id': invocationId,
                    ...(opts.successOnly ? { ':success': 'success' } : {}),
                },
                // Existence only; the payload is not needed.
                ProjectionExpression: 'invocationId',
                ExclusiveStartKey: exclusiveStartKey,
            }),
        );
        pages += 1;
        if ((result.Items?.length ?? 0) > 0) return true;
        exclusiveStartKey = result.LastEvaluatedKey as Record<string, unknown> | undefined;
    } while (exclusiveStartKey && pages < maxPages);

    if (exclusiveStartKey) throw new InvocationLookupIncompleteError(invocationId, pages);
    return false;
}

/** Attributes the sweeper reads from the index (its INCLUDE projection plus keys). */
export const SWEEP_PROJECTED_ATTRIBUTES = [
    'tenantId',
    'jobId',
    'status',
    'deadlineAt',
    'leaseUntil',
    'invocationType',
    'logicalModelId',
    'provider',
    'providerModelId',
    'aliasId',
    'routeIndex',
] as const;

/** The subset of a job record the sweep index projects. */
export type SweepCandidate = Pick<
    JobRecord,
    | 'tenantId'
    | 'jobId'
    | 'status'
    | 'deadlineAt'
    | 'leaseUntil'
    | 'invocationType'
    | 'logicalModelId'
    | 'provider'
    | 'providerModelId'
    | 'aliasId'
    | 'routeIndex'
>;

export interface DueJobsResult {
    /** Due, unleased candidates, oldest deadline first, at most `limit`. */
    jobs: SweepCandidate[];
    /**
     * Due rows read but filtered out because a worker's lease is still live.
     * Reported so the sweep can log "past deadline but still running".
     */
    leasedSkipped: number;
}

/**
 * Find unfinished jobs whose deadline is before `nowIso`, across all tenants.
 *
 * Queries each shard of the sparse {@link SWEEP_INDEX_NAME} with
 * `SWEEP_SK < nowIso`, oldest deadline first. Because the bound is in the KEY
 * condition, not-yet-due rows are never read, so a large population of healthy
 * jobs cannot starve a stale one out of the per-run budget — the failure mode of
 * the bounded GSI Scan this replaces, which returned rows in hash order and filtered
 * the due ones afterwards.
 *
 * The bound is the bare timestamp. Sort keys are `{fixed-width ISO}#{jobId}`, so a
 * key compares below `nowIso` exactly when its deadline is strictly earlier: a
 * deadline EQUAL to now sorts above (the `#` suffix makes it longer) and is left for
 * the next run, the same for every job id, which matches `deadline < now` in
 * `isPastDeadline`.
 *
 * A live lease is filtered server-side so leased rows do not consume the returned
 * budget. Each shard first gets an equal share of `limit` and is paged until that
 * share is filled, the shard is exhausted, or `maxPagesPerShard` pages were read —
 * so one busy shard cannot crowd out another. Budget the quiet shards leave unused
 * is then handed to shards that still have due rows, in further rounds under the
 * same page bound. The caller closes what it finds (removing
 * those rows from the index), so the next run starts on the next-oldest.
 */
export async function queryDueJobs(
    nowIso: string,
    opts: { limit?: number; maxPagesPerShard?: number } = {},
): Promise<DueJobsResult> {
    const limit = Math.max(1, opts.limit ?? 200);
    const perShard = Math.ceil(limit / SWEEP_SHARD_COUNT);
    const maxPages = opts.maxPagesPerShard ?? 20;

    interface ShardState {
        shard: number;
        found: SweepCandidate[];
        leasedSkipped: number;
        cursor: Record<string, unknown> | undefined;
        pages: number;
        done: boolean;
    }
    const shards: ShardState[] = Array.from({ length: SWEEP_SHARD_COUNT }, (_, shard) => ({
        shard,
        found: [],
        leasedSkipped: 0,
        cursor: undefined,
        pages: 0,
        done: false,
    }));

    /** Page one shard from its cursor until it holds `target` rows, ends, or hits the page bound. */
    const fill = async (state: ShardState, target: number): Promise<void> => {
        while (!state.done && state.found.length < target && state.pages < maxPages) {
            const result = await client.send(
                new QueryCommand({
                    TableName: TABLE_NAME,
                    IndexName: SWEEP_INDEX_NAME,
                    KeyConditionExpression: '#spk = :spk AND #ssk < :now',
                    FilterExpression: 'attribute_not_exists(#lease) OR #lease < :now',
                    ExpressionAttributeNames: {
                        '#spk': SWEEP_PK_ATTR,
                        '#ssk': SWEEP_SK_ATTR,
                        '#lease': 'leaseUntil',
                    },
                    ExpressionAttributeValues: {
                        ':spk': `${SWEEP_PK_PREFIX}${state.shard}`,
                        ':now': nowIso,
                    },
                    ScanIndexForward: true,
                    Limit: target - state.found.length,
                    ExclusiveStartKey: state.cursor,
                }),
            );
            state.pages += 1;
            const items = (result.Items as SweepCandidate[] | undefined) ?? [];
            state.found.push(...items);
            state.leasedSkipped += (result.ScannedCount ?? items.length) - items.length;
            state.cursor = result.LastEvaluatedKey as Record<string, unknown> | undefined;
            if (!state.cursor) state.done = true;
        }
    };

    // Round one: every shard gets an equal share, so each is read at least once.
    await Promise.all(shards.map((state) => fill(state, perShard)));

    // Later rounds: budget a quiet shard left unused goes to shards that still
    // have due rows, so a backlog concentrated in one shard is not capped at a
    // quarter of `limit` per run. Terminates: every round either fills `limit` or
    // reads at least one more page from a shard bounded by `maxPages`.
    for (;;) {
        const total = shards.reduce((n, st) => n + st.found.length, 0);
        const open = shards.filter((st) => !st.done && st.pages < maxPages);
        if (total >= limit || open.length === 0) break;
        const share = Math.ceil((limit - total) / open.length);
        const pagesBefore = shards.reduce((n, st) => n + st.pages, 0);
        await Promise.all(open.map((st) => fill(st, st.found.length + share)));
        if (shards.reduce((n, st) => n + st.pages, 0) === pagesBefore) break;
    }

    const jobs = shards
        .flatMap((st) => st.found)
        .sort((a, b) => a.deadlineAt.localeCompare(b.deadlineAt))
        .slice(0, limit);
    return { jobs, leasedSkipped: shards.reduce((n, st) => n + st.leasedSkipped, 0) };
}

/**
 * Raise a job's poll generation to at least `next`, if it is still unfinished.
 *
 * `SET pollGeneration = :next` conditioned on `pollGeneration < :next`, so the
 * effect is `max(current, next)`: a concurrent re-drive that already went higher is
 * never lowered. Refused (returns false) for a terminal or missing job — nothing
 * is waiting on a finished job's messages — and when the current value is already
 * at or past `next`. Other faults propagate.
 */
export async function bumpPollGeneration(
    tenantId: string,
    jobId: string,
    next: number,
): Promise<boolean> {
    // Built from TERMINAL_STATUSES so a new terminal status cannot be bumped.
    const terminalValues: Record<string, string> = {};
    TERMINAL_STATUSES.forEach((status, i) => {
        terminalValues[`:term${i}`] = status;
    });
    try {
        await client.send(
            new UpdateCommand({
                TableName: TABLE_NAME,
                Key: { PK: pk(tenantId), SK: `JOB#${jobId}` },
                UpdateExpression: 'SET #pg = :next',
                ConditionExpression:
                    `attribute_exists(PK) AND NOT #status IN (${Object.keys(terminalValues).join(', ')}) AND ` +
                    '#pg < :next',
                ExpressionAttributeNames: { '#pg': 'pollGeneration', '#status': 'status' },
                ExpressionAttributeValues: { ':next': next, ...terminalValues },
            }),
        );
        return true;
    } catch (error) {
        if ((error as { name?: string }).name === 'ConditionalCheckFailedException') return false;
        throw error;
    }
}

// ─── List / Query Operations ──────────────────────────────────────────

export interface ListJobsOptions {
    limit?: number;
    cursor?: string;
}

export interface PaginatedResult<T> {
    items: T[];
    cursor: string | null;
}

/**
 * List jobs for a tenant. Query PK + SK begins_with JOB#.
 */
export async function listJobs(
    tenantId: string,
    options?: ListJobsOptions,
): Promise<PaginatedResult<JobRecord>> {
    const limit = options?.limit ?? 20;
    const exclusiveStartKey = options?.cursor
        ? (JSON.parse(Buffer.from(options.cursor, 'base64url').toString()) as Record<string, unknown>)
        : undefined;

    const result = await client.send(
        new QueryCommand({
            TableName: TABLE_NAME,
            KeyConditionExpression: 'PK = :pk AND begins_with(SK, :prefix)',
            ExpressionAttributeValues: {
                ':pk': pk(tenantId),
                ':prefix': 'JOB#',
            },
            Limit: limit,
            ScanIndexForward: false,
            ExclusiveStartKey: exclusiveStartKey,
        }),
    );

    const nextCursor = result.LastEvaluatedKey
        ? Buffer.from(JSON.stringify(result.LastEvaluatedKey)).toString('base64url')
        : null;

    return {
        items: (result.Items as JobRecord[]) ?? [],
        cursor: nextCursor,
    };
}

/**
 * A pagination cursor that did not survive validation.
 *
 * A distinct type so the route can answer 400 instead of 500: the cursor arrives
 * from the query string, so a malformed one is a client mistake, and letting
 * `JSON.parse` throw turned every truncated or hand-edited cursor into a server
 * error.
 */
export class InvalidCursorError extends Error {
    constructor(reason: string) {
        super(`invalid cursor: ${reason}`);
        this.name = 'InvalidCursorError';
    }
}

/**
 * Decode a pagination cursor into an `ExclusiveStartKey` this tenant may use.
 *
 * The cursor is opaque to the caller but it is NOT trusted: it round-trips
 * through the client, so it is attacker-controlled input that is fed straight to
 * DynamoDB as a start key. Three things are therefore checked, and the result is
 * rebuilt from scratch rather than passed through:
 *
 * * it must decode to a JSON object — otherwise `JSON.parse` raised a
 *   `SyntaxError` inside the query and the caller saw a 500;
 * * its `PK` must be THIS tenant's partition, so a cursor cannot be re-pointed at
 *   another tenant's records (DynamoDB would reject the mismatch against the key
 *   condition, but as a `ValidationException` — a 500 — and relying on the
 *   service to catch a tenancy violation is not a boundary);
 * * its `SK` must be an invocation key, so the page cannot be started inside a
 *   different entity's key range in the same partition.
 *
 * Only `PK` and `SK` are returned. A crafted cursor carrying extra attributes
 * would otherwise pass them through into the request unchecked.
 */
function decodeCursor(tenantId: string, cursor: string): Record<string, unknown> {
    let decoded: unknown;
    try {
        decoded = JSON.parse(Buffer.from(cursor, 'base64url').toString());
    } catch {
        throw new InvalidCursorError('not base64url-encoded JSON');
    }
    if (decoded === null || typeof decoded !== 'object' || Array.isArray(decoded)) {
        throw new InvalidCursorError('must decode to a JSON object');
    }
    const key = decoded as Record<string, unknown>;
    if (typeof key.PK !== 'string' || key.PK !== pk(tenantId)) {
        throw new InvalidCursorError('does not belong to this tenant');
    }
    if (typeof key.SK !== 'string' || !key.SK.startsWith(INVOCATION_PREFIX)) {
        throw new InvalidCursorError('is not an invocation key');
    }
    return { PK: key.PK, SK: key.SK };
}

/**
 * One page of invocation records, newest first, with a cursor.
 *
 * Separate from {@link listRecentInvocations}, which the usage aggregates call
 * with a large limit and no paging: changing that signature would make every
 * aggregate carry pagination it does not want. The SK is
 * `INV#{executedAt}#{invocationId}`, so `ScanIndexForward: false` makes the page
 * genuinely the most recent rather than an arbitrary slice that happens to sort.
 */
export async function listInvocationsPage(
    tenantId: string,
    options?: { limit?: number; cursor?: string },
): Promise<PaginatedResult<InvocationRecord>> {
    // Bounded here as well as at the route. The route REJECTS an out-of-range
    // limit so an API caller gets a signal rather than a short page it would
    // misread as the end of the data; this clamp is the backstop for non-HTTP
    // callers, whose mistake should still not be an unbounded partition read.
    const requested = options?.limit ?? DEFAULT_PAGE_LIMIT;
    const limit = Math.min(Math.max(Math.trunc(requested) || DEFAULT_PAGE_LIMIT, 1), MAX_PAGE_LIMIT);
    const exclusiveStartKey = options?.cursor ? decodeCursor(tenantId, options.cursor) : undefined;

    const result = await client.send(
        new QueryCommand({
            TableName: TABLE_NAME,
            KeyConditionExpression: 'PK = :pk AND begins_with(SK, :prefix)',
            ExpressionAttributeValues: {
                ':pk': pk(tenantId),
                ':prefix': INVOCATION_PREFIX,
            },
            Limit: limit,
            ScanIndexForward: false,
            ExclusiveStartKey: exclusiveStartKey,
        }),
    );

    const nextCursor = result.LastEvaluatedKey
        ? Buffer.from(JSON.stringify(result.LastEvaluatedKey)).toString('base64url')
        : null;

    return { items: (result.Items as InvocationRecord[]) ?? [], cursor: nextCursor };
}

/**
 * List recent invocations for a tenant (time-sorted, newest first).
 * Query PK + SK begins_with INV#, ScanIndexForward=false.
 */
export async function listRecentInvocations(
    tenantId: string,
    limit = 20,
): Promise<InvocationRecord[]> {
    const result = await client.send(
        new QueryCommand({
            TableName: TABLE_NAME,
            KeyConditionExpression: 'PK = :pk AND begins_with(SK, :prefix)',
            ExpressionAttributeValues: {
                ':pk': pk(tenantId),
                ':prefix': 'INV#',
            },
            Limit: limit,
            ScanIndexForward: false,
        }),
    );
    return (result.Items as InvocationRecord[]) ?? [];
}
