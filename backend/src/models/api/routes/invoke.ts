/**
 * POST /models/invoke — model invocation over HTTP.
 *
 * This handler is now transport only: parse, validate, delegate, render. The
 * invocation pipeline itself lives in `application/execute-invocation.ts`
 * because the async job worker runs the very same pipeline, and a second copy
 * of it there would drift from this one on cost, attribution and enforcement.
 *
 * Error mapping is likewise delegated, to `application/error-outcome.ts`. The
 * statuses it returns are the ones this route used to produce inline:
 *   - removed → 410 MODEL_REMOVED
 *   - deprecated → warn + proceed
 *   - policy violation → 403 MODEL_NOT_ALLOWED
 *   - gate refusal → 422 (400 for a binding gate: the prompt is incomplete)
 *   - all routes failed → 503 ALL_ROUTES_FAILED
 *   - not found → 404 NOT_FOUND
 *   - prompt errors → 400
 *
 */

import { Logger } from '@aws-lambda-powertools/logger';
import { errorResponse, jsonResponse, newId } from '@medialake/utilities';
import type { CallerAttribution, CallerContext, InvocationType } from '../../domain/events.js';
import type { ExecutionSource, RequestContext as DomainRequestContext } from '../../domain/models.js';
import { toErrorOutcome } from '../../application/error-outcome.js';
import { enqueueJob } from '../../application/enqueue-job.js';
import {
    describeModelReference,
    executeInvocation,
} from '../../application/execute-invocation.js';
import {
    deriveIdempotencyKey,
    readIdempotencyKey,
} from '../../application/idempotency.js';
import { publishInvocationFailed } from '../../application/invocation-events.js';
import { CheckedInvokeRequestSchema } from '../models.js';
import type { RouteHandler } from '../router.js';
import type { RequestContext } from '@medialake/utilities';

const logger = new Logger({ serviceName: 'models-invoke' });

/** Entity-id keys a caller may attach. Anything else is dropped, not stored. */
const CALLER_CONTEXT_KEYS = [
    'agentId',
    'agentVersion',
    'sessionId',
    'turnId',
    'pipelineId',
    'nodeId',
    'executionId',
    'rootExecutionId',
    'nodeRunId',
    'runtimeArn',
] as const satisfies readonly (keyof CallerContext)[];

/**
 * Read the calling service and its entity ids off the request.
 *
 * `X-Source-Service` is already sent by every service caller (the node
 * middleware sends `pipeline-node`); the route simply never persisted it, which
 * is why pipeline and agent spend could not be attributed. `callerContext` comes
 * from the body because ids like `sessionId` are request-scoped data, not
 * transport metadata.
 *
 * Unknown keys are dropped rather than stored: an unrecognised key cannot be
 * projected by the conformed cost views, so keeping it would imply attribution
 * that no query can honour. Values are string-coerced and length-capped because
 * they flow into a DynamoDB item and an EventBridge detail.
 *
 * Stays in the route rather than the application layer: it reads HTTP headers,
 * which is exactly the kind of transport detail the application layer must not
 * know about. The worker gets the same attribution off the job record instead.
 */
export function readCallerAttribution(
    headers: Record<string, string | undefined> | undefined,
    body: Record<string, unknown>,
): CallerAttribution {
    const lower: Record<string, string> = {};
    for (const [key, value] of Object.entries(headers ?? {})) {
        if (typeof value === 'string') lower[key.toLowerCase()] = value;
    }
    const sourceService = lower['x-source-service']?.slice(0, 128) || undefined;

    const raw = body.callerContext;
    let callerContext: CallerContext | undefined;
    if (raw && typeof raw === 'object' && !Array.isArray(raw)) {
        const entries = Object.entries(raw as Record<string, unknown>).filter(
            ([key, value]) =>
                (CALLER_CONTEXT_KEYS as readonly string[]).includes(key) &&
                (typeof value === 'string' || typeof value === 'number') &&
                String(value).length > 0,
        );
        if (entries.length > 0) {
            callerContext = Object.fromEntries(
                entries.map(([key, value]) => [key, String(value).slice(0, 256)]),
            ) as CallerContext;
        }
    }

    return { sourceService, callerContext };
}

/**
 * Decide whether this request runs asynchronously.
 *
 * Accepted from the query string (`?async=true`) AND from the body, because the
 * sibling `/embed` route has always taken it in the body and one client shape
 * should work against both. Disagreement is rejected rather than resolved by
 * precedence: a caller that sends `?async=true` with `"async": false` has a bug,
 * and picking a winner would hide it behind whichever behaviour happened to be
 * chosen — one of which silently costs fifteen minutes of wall clock.
 */
export function resolveAsyncFlag(
    queryStringParameters: Record<string, string | undefined> | null | undefined,
    body: Record<string, unknown>,
): { async: boolean } | { error: string } {    const raw = queryStringParameters?.async;
    let fromQuery: boolean | undefined;
    if (raw !== undefined) {
        if (raw === 'true') fromQuery = true;
        else if (raw === 'false') fromQuery = false;
        else {
            return {
                error: `Query parameter 'async' must be 'true' or 'false', got '${raw}'`,
            };
        }
    }

    const bodyValue = body.async;
    let fromBody: boolean | undefined;
    if (bodyValue !== undefined) {
        if (typeof bodyValue !== 'boolean') {
            return { error: "Body field 'async' must be a boolean" };
        }
        fromBody = bodyValue;
    }

    if (fromQuery !== undefined && fromBody !== undefined && fromQuery !== fromBody) {
        return {
            error:
                "Conflicting 'async' values: query parameter says " +
                `'${fromQuery}' and body says '${fromBody}'. Send one.`,
        };
    }

    return { async: fromQuery ?? fromBody ?? false };
}

/**
 * The `InvocationType` an async submission of this mode must be recorded as.
 *
 * Only the audio-analysis, AudioShake-analysis and internal-inference modes map to
 * their own type; everything else stays `chat`, which is the shape of the entry
 * point rather than a claim about the transport (the worker re-reads the mode from
 * the stored request). These cannot: their processor is selected by this value. For
 * the audio-analysis pair and the AudioShake modes their DEADLINE is selected by it
 * too — see `deadlineMsFor` — while the internal-inference modes deliberately take
 * the default bound, because a single Lambda call does complete inside one worker
 * invocation.
 *
 * `audio-transcribe` is deliberately NOT mapped here, even though a queued
 * transcription does need its own processor and deadline. Which one it needs
 * depends on the resolved PROVIDER, not on the mode: Amazon Transcribe is
 * submit-then-poll and needs the batch processor, while fal, Meta and the internal
 * transports answer inside the worker through the ordinary invocation pipeline.
 * The route has not resolved the model yet, so the refinement happens in
 * `enqueueJob` — see `effectiveInvocationType`.
 */
export function invocationTypeForMode(mode: string): InvocationType {
    switch (mode) {
        case 'audio-separate':
            return 'audio_separation';
        case 'audio-structure':
            return 'audio_structure';
        case 'audio-align':
            return 'audio_alignment';
        case 'audio-segment':
            return 'audio_segmentation';
        case 'audio-embed':
            return 'audio_embedding';
        case 'text-segment':
            return 'text_segmentation';
        case 'audio-diarize':
            return 'audio_diarization';
        case 'audio-detect-music':
            return 'music_detection';
        case 'audio-identify-music':
            return 'music_identification';
        default:
            return 'chat';
    }
}

/**
 * The person behind an HTTP call, for the signed models→prompts compile.
 *
 * The authorizer emits a `userId` for a user principal and for a service acting
 * on a user's behalf, and an empty one for a service acting as itself (a pipeline
 * run), so an empty id means there is no person to forward.
 */
export function onBehalfOfFrom(
    ctx: Pick<RequestContext, 'userId' | 'permissions'>,
): DomainRequestContext['onBehalfOf'] {
    if (!ctx.userId) return undefined;
    return { userId: ctx.userId, permissions: ctx.permissions ?? [] };
}

/**
 * Why the model is being run, for the prompt execution record.
 *
 * The pipeline node middleware names itself in `X-Source-Service`; the agents
 * runtime does too, and says `metadata.source: 'interface-agent'` for a chat
 * turn. A call from a person with no service header is the Models service's own
 * surface (the playground, a direct API call). A draft compile is recorded as
 * `test` downstream regardless.
 */
export function executionSourceFrom(
    caller: CallerAttribution,
    metadata: { source?: string } | undefined,
): ExecutionSource {
    const service = caller.sourceService || '';
    if (service === 'pipeline-node' || service === 'pipelines') return 'pipeline';
    if (metadata?.source === 'interface-agent' || metadata?.source === 'chat') return 'chat';
    if (service.startsWith('agents') || service === 'interface-agent') return 'agent';
    return 'models_service';
}

export const invoke: RouteHandler = async (event, ctx, _params) => {
    const startTime = Date.now();
    const invocationId = newId();

    // Validate request body
    const body = event.body ? JSON.parse(event.body) : {};

    // `async` is not part of the invocation schema — it selects the transport, not
    // the invocation — so it is read off the raw body before validation and
    // stripped, or `.strict()` schemas would reject it as an unknown key.
    const flag = resolveAsyncFlag(event.queryStringParameters, body);
    if ('error' in flag) {
        return errorResponse(422, 'VALIDATION_ERROR', flag.error);
    }
    delete body.async;

    const parsed = CheckedInvokeRequestSchema.safeParse(body);

    if (!parsed.success) {
        const details = parsed.error.issues.map((i) => ({
            field: i.path.join('.'),
            message: i.message,
        }));
        return errorResponse(422, 'VALIDATION_ERROR', 'Invalid request body', undefined, details);
    }

    const request = parsed.data;
    // Who is calling, and on behalf of which of their entities. Read once and
    // threaded to every recording path, for the same reason prompt attribution
    // is: attaching it per-path is how it gets forgotten on one of them.
    const caller = readCallerAttribution(event.headers, body);
    const storedContext = {
        onBehalfOf: onBehalfOfFrom(ctx),
        executionSource: executionSourceFrom(caller, request.metadata),
    };
    const domainCtx: DomainRequestContext = {
        tenantId: ctx.tenantId,
        userId: ctx.userId,
        correlationId: ctx.correlationId,
        ...storedContext,
    };

    try {
        // ── Asynchronous path ─────────────────────────────────────────
        //
        // For a model that is synchronous but slower than API Gateway's
        // 29-second ceiling. The caller gets a job id immediately and collects
        // the answer from `statusUrl` once `ModelJobCompleted` fires.
        if (flag.async) {
            if (request.stream) {
                // There is no connection to stream into after the 202.
                return errorResponse(
                    422,
                    'VALIDATION_ERROR',
                    "'stream' cannot be combined with async execution; the response is " +
                        'collected from statusUrl instead.',
                );
            }

            const key =
                readIdempotencyKey(event.headers) ??
                deriveIdempotencyKey({
                    tenantId: ctx.tenantId,
                    invocationType: 'invoke',
                    body,
                });

            const result = await enqueueJob({
                ctx: domainCtx,
                userId: ctx.userId,
                // For most modes the concrete type is decided by the worker from
                // the request's own mode, exactly as the sync path does; `chat` is
                // the shape of the entry point, not a claim about the transport.
                //
                // The audio-analysis modes are the exception, and they have to be:
                // they are served by their own processors, and their DEADLINE comes
                // from their own re-drive bound rather than the worker's Lambda
                // ceiling. Left as `chat`, a healthy 20-minute separation job would
                // be declared dead at 15 by the sweeper and its pipeline failed
                // while the endpoint was still running — and still billing.
                invocationType: invocationTypeForMode(request.mode),
                model: request.model,
                // `context` is what the worker cannot re-derive once the HTTP
                // request is gone: the person to forward on the compile and why
                // the model runs.
                requestPayload: { request, caller, context: storedContext },
                prompt: (request.prompt as never) ?? null,
                idempotencyKey: key,
                // Deliberately not seconds: these are the invocations that
                // overran a 29-second limit, and a low estimate teaches a client
                // to poll uselessly fast.
                estimatedCompletionSeconds: 60,
            });

            return jsonResponse(
                {
                    jobId: result.jobId,
                    status: result.status,
                    // Present only when this matched an existing job that has already
                    // failed, in the job-document shape (`result.error`) callers read.
                    ...(result.error ? { result: { error: result.error } } : {}),
                    statusUrl: result.statusUrl,
                    estimatedCompletionSeconds: result.estimatedCompletionSeconds,
                    // What the reference actually resolved to. An alias can be
                    // re-pointed between submission and collection, so a submitter
                    // recording what it invoked must be told rather than echoing back
                    // the alias it asked for — the inline path reports this too.
                    provider: result.provider,
                },
                202,
            );
        }

        // ── Synchronous path ──────────────────────────────────────────
        const outcome = await executeInvocation({
            request,
            ctx: domainCtx,
            caller,
            invocationId,
            mode: 'sync',
            startTime,
        });

        return jsonResponse(outcome.response);
    } catch (error) {
        const latencyMs = Date.now() - startTime;
        const outcome = toErrorOutcome(error);
        const { refLabel, reqAliasId } = describeModelReference(request.model);

        // Announced: an exhausted alias, an unrecognised failure, and any failure that
        // came back FROM the provider. A 404, a policy refusal or a gate refusal is a
        // rejected request rather than a failed invocation — publishing one would tell
        // the cost and pipeline consumers that an invocation was attempted when none
        // was. A provider refusal was attempted: it was recognised (so classified with
        // its own code) and, before this, therefore neither announced nor logged, so a
        // model that refused every call left no trace in the Models Service at all.
        const announce =
            outcome.routesTried !== undefined || !outcome.recognised || outcome.providerFailure === true;

        if (!outcome.recognised) {
            logger.error('Invocation failed', { error: outcome.message, latencyMs });
        } else if (outcome.providerFailure) {
            logger.warn('Provider call failed', {
                code: outcome.code,
                error: outcome.message,
                model: refLabel,
                latencyMs,
            });
        }

        if (announce) {
            // Non-blocking, as before: a publish failure must not change the
            // answer the caller already earned.
            void publishInvocationFailed({
                tenantId: ctx.tenantId,
                invocationId,
                logicalModelId: refLabel,
                aliasId: reqAliasId,
                outcome,
            });
        }

        // An unrecognised failure answers a fixed string so no internal detail
        // leaks; everything recognised carries its own message.
        if (!outcome.recognised) {
            return errorResponse(500, 'INTERNAL_ERROR', 'Model invocation failed');
        }

        return errorResponse(
            outcome.httpStatus,
            outcome.code,
            outcome.message,
            undefined,
            outcome.details as never,
        );
    }
};
