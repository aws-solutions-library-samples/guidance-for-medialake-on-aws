/**
 * Batch speech-to-text as a queued job.
 *
 * This is the async transport for `mode: 'audio-transcribe'`, and it exists
 * because Amazon Transcribe is submit-then-read rather than request/response: a
 * job takes tens of seconds on even a short clip, past API Gateway's integration
 * ceiling, so it cannot be answered inline at all.
 *
 * It replaces the dedicated `POST /models/transcribe` + `GET
 * /models/transcribe/{jobId}` routes. Those made batch transcription the one
 * capability with its own entry point and its own job store, which meant a caller
 * had to know which provider its alias resolved to before it could choose a URL —
 * a fact the caller does not have. Now every transcription enters through
 * `/invoke` and `async` selects the transport, so a fal or Meta model (fast,
 * inline) and an Amazon Transcribe model (slow, queued) are reached the same way.
 *
 * `pending`-capable, like `embed-processor.ts` and `audio-processor.ts`, and for
 * the same reason: the provider runs the work outside any Lambda of ours, so the
 * worker submits on the first pickup, persists the handle, and re-drives its own
 * message until the job is terminal.
 *
 * ## Double-billing is prevented by the job NAME, not by our bookkeeping
 *
 * `StartTranscriptionJob` has no client token, so the job name is the only
 * idempotency control AWS offers. The name is derived deterministically
 * (`buildTranscriptionJobName` + `transcriptionIdempotencySeed`), and a duplicate
 * submit answers `ConflictException`, which `startTranscriptionJob` already
 * translates into "already running, go poll". That matters here more than it did
 * on the route: an SQS redelivery between submitting and persisting the handle
 * would otherwise start a second billable job for the same media.
 *
 * The seed is the job's own id when the caller supplied no execution/instance
 * pair, so the guard holds for a direct API caller too — `jobId` is stable across
 * redeliveries of the same message, which is exactly the property the seed needs.
 *
 * ## Lifecycle
 *
 * Driven by the shared provider-task runner (`../provider-task.ts`): the job name is
 * saved the moment Transcribe accepts the job, the first pickup waits up to a minute
 * in-process (most clips finish in 15–40 s, so they complete in one pickup), then
 * the job parks and re-drives every 20 s, at most 90 times. Throttling at start or
 * read parks instead of failing.
 */

import { Logger } from '@aws-lambda-powertools/logger';
import {
    TRANSCRIBE_MAX_POLL_ATTEMPTS,
    TRANSCRIBE_REQUEUE_DELAY_SECONDS,
} from '../../../domain/job-deadlines.js';
import type { UsageQuantities } from '../../../domain/models.js';
import type { ProviderInvocationHandle } from '../../../infra/invocation-repository.js';
import type { HydratedJobPayload } from '../../../infra/sqs-client.js';
import {
    runProviderTask,
    type ProviderTaskAdapter,
    type TaskStepContext,
} from '../provider-task.js';
import {
    getTranscriptionJobResult,
    startTranscriptionJob,
    transcriptionIdempotencySeed,
    type StartTranscriptionCaller,
} from '../../../infra/transcribe-jobs.js';
import { TranscriptionError } from '../../../infra/transcription-adapters.js';

const logger = new Logger({ serviceName: 'models-transcribe-processor' });

/** What one pickup concluded. */
export type TranscribeOutcome =
    | {
          outcome: 'pending';
          providerInvocations: ProviderInvocationHandle[];
          requeueDelaySeconds: number;
      }
    | {
          outcome: 'done';
          result: Record<string, unknown>;
          usage: UsageQuantities;
          providerInvocations: ProviderInvocationHandle[];
      };

/** The `/invoke` fields this mode reads, as stored on the job record. */
interface StoredTranscribeRequest {
    mode?: string;
    input?: {
        audioS3Uri?: string;
        audioUrl?: string;
        language?: string;
        translate?: boolean;
        diarize?: boolean;
        maxSpeakers?: number;
    };
    metadata?: StartTranscriptionCaller;
}

function storedRequest(payload: HydratedJobPayload): StoredTranscribeRequest {
    const wrapper = payload.requestPayload as { request?: unknown };
    const request = (wrapper?.request ?? payload.requestPayload) as StoredTranscribeRequest;
    return request ?? {};
}

/**
 * Represent the AWS job as a provider handle.
 *
 * `invocationArn` carries the Transcribe job NAME. It is not an ARN, and the field
 * is reused rather than added to because the handle is the shape `run-job.ts`
 * persists and re-reads for every pending-capable processor; a transcription-only
 * field would make the record's meaning depend on which processor wrote it.
 */
function handleFor(
    jobName: string,
    status: ProviderInvocationHandle['status'],
): ProviderInvocationHandle {
    return {
        itemIndex: 0,
        itemId: jobName,
        invocationArn: jobName,
        outputS3Uri: '',
        status,
    };
}

/** In-process wait after submitting: most clips finish inside it. */
const TRANSCRIBE_INLINE_WAIT_MS = 60_000;

type CompletedJob = Awaited<ReturnType<typeof getTranscriptionJobResult>> & {};

/** Amazon Transcribe as a provider task. */
function transcribeTask(
    payload: HydratedJobPayload,
    request: StoredTranscribeRequest,
): ProviderTaskAdapter<CompletedJob, CompletedJob> {
    const nameOf = (handle: ProviderInvocationHandle) => handle.invocationArn;
    return {
        name: 'aws-transcribe',
        units: 1,
        webhook: 'none',
        policy: {
            inlineWaitMs: TRANSCRIBE_INLINE_WAIT_MS,
            resumeWaitMs: 0,
            backoff: { startMs: 5_000, maxMs: 15_000, growth: 1.5 },
            pollDelaySeconds: TRANSCRIBE_REQUEUE_DELAY_SECONDS,
            throttleDelaySeconds: TRANSCRIBE_REQUEUE_DELAY_SECONDS,
            maxPickups: TRANSCRIBE_MAX_POLL_ATTEMPTS,
            tailReserveMs: 45_000,
        },
        async start() {
            const jobName = await submit(payload, request);
            return { state: 'started', handle: handleFor(jobName, 'InProgress') };
        },
        async check(handle) {
            const jobName = nameOf(handle);
            const result = await getTranscriptionJobResult(jobName, { tenantId: payload.tenantId });
            if (!result) {
                // The job vanished from Transcribe. Not a "still running" state, so it
                // must not be polled to the deadline: say what happened while the name
                // is still in hand to say it with.
                throw new TranscriptionError(
                    `Transcription job '${jobName}' is no longer known to Amazon Transcribe`,
                    { statusCode: 422 },
                );
            }
            if (result.status === 'failed') {
                return { state: 'failed', reason: result.failureReason ?? 'no reason reported' };
            }
            if (result.status === 'processing') return { state: 'pending', status: 'processing' };
            return { state: 'done', result };
        },
        classify(error) {
            return error instanceof TranscriptionError && error.retryable
                ? { kind: 'throttled' }
                : { kind: 'fatal' };
        },
        combine: ([result]) => result!,
        failure: ([first]) =>
            new TranscriptionError(
                `Transcription job '${nameOf(first!.handle)}' failed: ${first!.reason}`,
                { statusCode: 422 },
            ),
        timeout: ({ handles }) =>
            // A bound, not a timeout guess. The job's deadline is derived from this
            // same number, so failing here keeps the two from disagreeing.
            new TranscriptionError(
                `Transcription job '${handles[0]?.invocationArn ?? '(not started)'}' did not complete within ` +
                    `${TRANSCRIBE_MAX_POLL_ATTEMPTS} polls (~${Math.round(
                        (TRANSCRIBE_MAX_POLL_ATTEMPTS * TRANSCRIBE_REQUEUE_DELAY_SECONDS) / 60,
                    )} minutes)`,
                { statusCode: 422 },
            ),
    };
}

/** Run one pickup of a batch transcription job. */
export async function processTranscription(
    payload: HydratedJobPayload,
    providerInvocations: ProviderInvocationHandle[],
    pollAttempts: number,
    step: Pick<TaskStepContext, 'remainingMs' | 'persistHandles'> = { remainingMs: 15 * 60_000 },
): Promise<TranscribeOutcome> {
    const request = storedRequest(payload);
    const outcome = await runProviderTask(transcribeTask(payload, request), payload, {
        providerInvocations,
        pollAttempts,
        ...step,
    });
    if (outcome.state === 'pending') {
        return {
            outcome: 'pending',
            providerInvocations: outcome.providerInvocations,
            requeueDelaySeconds: outcome.requeueDelaySeconds,
        };
    }
    return finish(payload, outcome.output, outcome.providerInvocations);
}

function finish(
    payload: HydratedJobPayload,
    result: CompletedJob,
    handles: ProviderInvocationHandle[],
): TranscribeOutcome {
    const jobName = handles[0]?.invocationArn ?? result.jobId;
    const output = result.output;
    if (!output) {
        throw new TranscriptionError(
            `Transcription job '${jobName}' completed without a transcript`,
            { statusCode: 422 },
        );
    }

    // Billed per second of audio and consuming no tokens, so the duration is the
    // whole of the usage. No token fields: `inputTokens: 0` reads as a measurement
    // of nothing and lets a token-priced row multiply out to exactly $0, where an
    // absent count means the amount is unknown. `priceJob` declares `audioSeconds`
    // expected, which turns a missing duration into an explicit unknown instead.
    const usage: UsageQuantities = {
        ...(result.audioSeconds !== undefined ? { audioSeconds: result.audioSeconds } : {}),
    };

    logger.info('Transcription job completed', {
        jobId: payload.jobId,
        transcribeJobName: jobName,
        segmentCount: output.segments.length,
        audioSeconds: result.audioSeconds,
    });

    return {
        outcome: 'done',
        // The same envelope the inline path returns from `executeInvocation`, so a
        // node reads `result.output.{text,language,segments}` identically whether the
        // transcription ran inline or was queued.
        result: {
            output: {
                text: output.text,
                language: output.language,
                segments: output.segments,
            },
            usage,
            provider: {
                id: payload.provider,
                modelId: payload.providerModelId,
                region: payload.region,
            },
            diagnostics: {
                invocationId: payload.jobId,
                transcribeJobName: jobName,
                segmentCount: output.segments.length,
                audioDurationSeconds: output.durationSeconds,
            },
        },
        usage,
        providerInvocations: [handleFor(jobName, 'Completed')],
    };
}

/** Validate the request and submit the AWS job; returns the job NAME. */
async function submit(
    payload: HydratedJobPayload,
    request: StoredTranscribeRequest,
): Promise<string> {
    const audioS3Uri = request.input?.audioS3Uri;
    if (!audioS3Uri) {
        throw new TranscriptionError(
            'Batch transcription requires input.audioS3Uri (an s3:// URI). Amazon ' +
                'Transcribe reads the object itself, so a presigned https URL cannot be used.',
            { statusCode: 422 },
        );
    }
    const language = request.input?.language;
    if (!language) {
        // Required rather than defaulted: with no language Transcribe may
        // auto-identify, which emits `Language Identification State Change` instead
        // of the completion event, and the transcript succeeds while nothing
        // observes it.
        throw new TranscriptionError(
            'Batch transcription requires input.language (e.g. en-US). Automatic ' +
                'identification changes the event Transcribe emits and would leave the job unobserved.',
            { statusCode: 422 },
        );
    }

    const caller = request.metadata;
    const started = await startTranscriptionJob(
        {
            audioS3Uri,
            language,
            ...(request.input?.translate ? { translate: request.input.translate } : {}),
            ...(request.input?.diarize
                ? { diarize: true, maxSpeakers: request.input.maxSpeakers }
                : {}),
        },
        {
            tenantId: payload.tenantId,
            // Falls back to the job's own id so the ConflictException guard still
            // holds for a caller that sent no execution/instance pair: `jobId` is
            // stable across redeliveries, which is all the seed has to be.
            caller: caller ?? { instanceId: payload.jobId, executionId: payload.jobId },
        },
    );

    logger.info('Transcription job submitted', {
        jobId: payload.jobId,
        transcribeJobName: started.jobId,
        region: started.region,
        seeded: transcriptionIdempotencySeed(caller, audioS3Uri) !== null,
    });
    return started.jobId;
}
