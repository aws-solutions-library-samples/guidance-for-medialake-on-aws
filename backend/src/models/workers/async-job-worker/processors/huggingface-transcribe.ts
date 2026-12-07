/**
 * Speech-to-text through the Hugging Face router, on the transcription processor.
 *
 * - `fal-ai` reads the audio itself from the request's https URL (a presigned object of
 *   this deployment), so no bytes pass through the worker. The job is queued with a
 *   durable handle, which a ten-minute clip needs.
 * - `deepinfra` and `hf-inference` take the audio inline. The worker reads it with the
 *   shared safe fetch, capped at `HF_INLINE_AUDIO_MAX_BYTES`, and the downstream answers
 *   synchronously.
 *
 * Results are normalized with the fal transcription normalizer: fal Whisper returns
 * `chunks`, and the others return `text` with optional `chunks` or `segments`. The job
 * result has the same envelope as the other transcription transports.
 */

import { Logger } from '@aws-lambda-powertools/logger';
import type { HydratedJobPayload } from '../../../infra/sqs-client.js';
import type { ProviderInvocationHandle } from '../../../infra/invocation-repository.js';
import {
    normalizeFalTranscription,
    parseWav,
    TranscriptionError,
    wavDurationSeconds,
} from '../../../infra/transcription-adapters.js';
import { poll, routerKind, submit, type RouterHandle, type RouterResponse } from '../../../infra/huggingface-transport.js';
import {
    huggingFaceCall,
    HuggingFaceMediaError,
    toHuggingFaceMediaError,
    type HuggingFaceCall,
} from '../../../application/huggingface-invocation.js';
import { safeDownload } from '../../../infra/safe-fetch.js';
import { runProviderTask, type ProviderTaskAdapter, type TaskStepContext } from '../provider-task.js';
import type { ResolvedModel, TranscriptionResult, UsageQuantities } from '../../../domain/models.js';

const logger = new Logger({ serviceName: 'models-huggingface-transcribe' });

/** Inline audio limit for downstreams that take the bytes (a 10-minute 16 kHz WAV is ~19 MB). */
export const HF_INLINE_AUDIO_MAX_BYTES = 40 * 1024 * 1024;
const AUDIO_TYPES = ['audio/', 'video/', 'application/octet-stream'];
const MAX_PICKUPS = 120;
const POLL_DELAY_SECONDS = 15;

interface StoredRequest {
    input?: { audioUrl?: string; language?: string; translate?: boolean; diarize?: boolean; maxSpeakers?: number };
}

function storedRequest(payload: HydratedJobPayload): StoredRequest {
    const wrapper = payload.requestPayload as { request?: unknown };
    return ((wrapper?.request ?? payload.requestPayload) as StoredRequest) ?? {};
}

function modelOf(payload: HydratedJobPayload): Pick<ResolvedModel, 'tenantId' | 'providerModelId' | 'huggingface'> {
    return { tenantId: payload.tenantId, providerModelId: payload.providerModelId };
}

export function handleFor(handle: RouterHandle, status: ProviderInvocationHandle['status']): ProviderInvocationHandle {
    return {
        itemIndex: 0,
        itemId: 'huggingface-router',
        invocationArn: handle.requestId,
        outputS3Uri: '',
        status,
        statusUrl: handle.statusUrl ?? handle.resultUrl,
        responseUrl: handle.resultUrl,
        trustedOrigin: `hf-router:${handle.kind}`,
    };
}

export function routerHandleOf(handle: ProviderInvocationHandle): RouterHandle {
    const kind = handle.trustedOrigin?.replace(/^hf-router:/, '');
    if (kind !== 'fal-queue' && kind !== 'replicate' && kind !== 'wavespeed') {
        throw new HuggingFaceMediaError('the stored Hugging Face handle is not readable', 'PROVIDER_INCOMPLETE_RESPONSE');
    }
    return {
        kind,
        requestId: handle.invocationArn,
        statusUrl: kind === 'fal-queue' ? (handle.statusUrl ?? null) : null,
        resultUrl: handle.responseUrl ?? handle.statusUrl ?? '',
    };
}

/** Build the downstream-specific submit for one transcription (exported for tests). */
export async function transcriptionSubmitArgs(
    call: HuggingFaceCall,
    request: StoredRequest,
    download: typeof safeDownload = safeDownload,
): Promise<{ args: Record<string, unknown>; body?: Record<string, unknown>; audioSeconds?: number }> {
    const audioUrl = request.input?.audioUrl;
    if (!audioUrl || !audioUrl.startsWith('https://')) {
        throw new TranscriptionError('Hugging Face transcription needs input.audioUrl (an https URL)', { statusCode: 422 });
    }
    if (routerKind(call.spec) === 'fal-queue') {
        // The same body the direct fal adapter sends (`transcribeWithFal`).
        const body: Record<string, unknown> = {
            audio_url: audioUrl,
            task: request.input?.translate ? 'translate' : 'transcribe',
            chunk_level: 'segment',
        };
        if (request.input?.language) body.language = request.input.language;
        if (request.input?.diarize) {
            body.diarize = true;
            if (typeof request.input.maxSpeakers === 'number' && request.input.maxSpeakers > 0) {
                body.num_speakers = request.input.maxSpeakers;
            }
        }
        return { args: {}, body };
    }
    if (request.input?.diarize) {
        // Only fal Whisper reports speakers (`diarization_segments`); the
        // others would return an undiarized transcript for a diarize request.
        throw new TranscriptionError(
            `Hugging Face downstream '${call.spec.downstream}' does not diarize; use fal-ai or turn diarize off`,
            { statusCode: 422 },
        );
    }
    let downloaded: Awaited<ReturnType<typeof safeDownload>>;
    try {
        downloaded = await download(audioUrl, { maxBytes: HF_INLINE_AUDIO_MAX_BYTES, timeoutMs: 120_000 });
    } catch (error) {
        // The caller's URL, not the downstream, failed: say so as an input error rather
        // than letting it surface as an internal one. The message carries no query string.
        const host = (() => {
            try {
                return new URL(audioUrl).hostname;
            } catch {
                return 'the audio host';
            }
        })();
        const reason = error instanceof Error ? error.message.replace(/\?\S*/g, '') : 'download failed';
        throw new TranscriptionError(`input.audioUrl could not be read from ${host}: ${reason}`, {
            statusCode: 422,
        });
    }
    const contentType = (downloaded.contentType ?? 'audio/wav').split(';')[0].trim();
    if (!AUDIO_TYPES.some((t) => contentType.startsWith(t))) {
        throw new TranscriptionError(`input.audioUrl answered ${contentType}, not audio`, { statusCode: 422 });
    }
    const bytes = new Uint8Array(downloaded.bytes);
    // The library wants a Blob for DeepInfra (multipart) and raw bytes for hf-inference.
    const deepinfra = call.spec.downstream === 'deepinfra';
    const data = deepinfra ? new Blob([bytes], { type: contentType }) : bytes;
    const parameters: Record<string, unknown> = {
        ...(request.input?.language ? { language: request.input.language } : {}),
        // DeepInfra is OpenAI-compatible: verbose_json adds `segments` and `duration`,
        // without which the transcript has no timings and the job records no seconds.
        ...(deepinfra ? { response_format: 'verbose_json' } : {}),
    };
    // The billed unit when the downstream reports none: read from the WAV header.
    const layout = parseWav(bytes);
    const audioSeconds = layout ? wavDurationSeconds(layout) : undefined;
    return {
        args: { data, ...(Object.keys(parameters).length ? { parameters } : {}) },
        ...(audioSeconds !== undefined && Number.isFinite(audioSeconds) ? { audioSeconds } : {}),
    };
}

function toTranscription(response: RouterResponse, fallbackSeconds?: number): TranscriptionResult {
    if (response.kind !== 'json') {
        throw new HuggingFaceMediaError('Hugging Face returned audio bytes, not a transcript', 'PROVIDER_INCOMPLETE_RESPONSE');
    }
    const body = (response.body ?? {}) as Record<string, unknown>;
    // DeepInfra's OpenAI-compatible answer names its timings `segments`.
    if (!Array.isArray(body.chunks) && Array.isArray(body.segments)) {
        body.chunks = (body.segments as Array<Record<string, unknown>>).map((s) => ({
            text: s.text,
            timestamp: [s.start, s.end],
        }));
    }
    const result = normalizeFalTranscription(body);
    const reported = typeof body.duration === 'number' && body.duration > 0 ? body.duration : undefined;
    const seconds = result.durationSeconds ?? reported ?? fallbackSeconds;
    return seconds !== undefined ? { ...result, durationSeconds: seconds } : result;
}

export type HuggingFaceTranscribeOutcome =
    | { outcome: 'pending'; providerInvocations: ProviderInvocationHandle[]; requeueDelaySeconds: number }
    | {
          outcome: 'done';
          result: Record<string, unknown>;
          usage: UsageQuantities;
          providerInvocations: ProviderInvocationHandle[];
      };

export function huggingFaceTranscribeTask(
    payload: HydratedJobPayload,
    deps: { call?: typeof huggingFaceCall; fetchImpl?: typeof fetch; download?: typeof safeDownload } = {},
): ProviderTaskAdapter<TranscriptionResult, TranscriptionResult> {
    const request = storedRequest(payload);
    const getCall = () => (deps.call ?? huggingFaceCall)(modelOf(payload));
    return {
        name: 'huggingface-router',
        units: 1,
        webhook: 'none',
        policy: {
            inlineWaitMs: 45_000,
            resumeWaitMs: 0,
            backoff: { startMs: 3_000, maxMs: 10_000, growth: 1.5 },
            pollDelaySeconds: POLL_DELAY_SECONDS,
            throttleDelaySeconds: 30,
            maxPickups: MAX_PICKUPS,
            tailReserveMs: 45_000,
        },
        async start() {
            const call = await getCall();
            const { args, body, audioSeconds } = await transcriptionSubmitArgs(call, request, deps.download);
            try {
                const out = await submit(call.spec, args, call.creds, deps.fetchImpl, body);
                if (out.state === 'done') return { state: 'done', result: toTranscription(out.response, audioSeconds) };
                return { state: 'started', handle: handleFor(out.handle, 'InProgress') };
            } catch (error) {
                throw toHuggingFaceMediaError(error);
            }
        },
        async check(handle) {
            const call = await getCall();
            try {
                const read = await poll(routerHandleOf(handle), call.creds, deps.fetchImpl);
                return read.state === 'pending'
                    ? { state: 'pending', status: read.status }
                    : { state: 'done', result: toTranscription(read.response) };
            } catch (error) {
                throw toHuggingFaceMediaError(error);
            }
        },
        classify(error) {
            if (error instanceof HuggingFaceMediaError && error.throttled) return { kind: 'throttled' };
            if (error instanceof HuggingFaceMediaError && error.retryable) return { kind: 'transient' };
            return { kind: 'fatal' };
        },
        combine: ([result]) => result!,
        failure: ([first]) =>
            new HuggingFaceMediaError(`Hugging Face transcription failed: ${first!.reason}`, 'GENERATION_FAILED'),
        timeout: ({ pickups }) =>
            new HuggingFaceMediaError(
                `Hugging Face transcription did not complete within ${pickups} polls`,
                'PROVIDER_INCOMPLETE_RESPONSE',
            ),
    };
}

/** Run one pickup of a Hugging Face transcription job. */
export async function processHuggingFaceTranscription(
    payload: HydratedJobPayload,
    providerInvocations: ProviderInvocationHandle[],
    pollAttempts: number,
    step: Pick<TaskStepContext, 'remainingMs' | 'persistHandles'> = { remainingMs: 15 * 60_000 },
): Promise<HuggingFaceTranscribeOutcome> {
    const outcome = await runProviderTask(huggingFaceTranscribeTask(payload), payload, {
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
    const result = outcome.output;
    const usage: UsageQuantities = {
        ...(typeof result.durationSeconds === 'number' ? { audioSeconds: result.durationSeconds } : {}),
    };
    logger.info('Hugging Face transcription completed', {
        jobId: payload.jobId,
        segmentCount: result.segments.length,
    });
    return {
        outcome: 'done',
        result: {
            output: { text: result.text, language: result.language, segments: result.segments },
            usage,
            provider: { id: payload.provider, modelId: payload.providerModelId, region: payload.region },
            diagnostics: { invocationId: payload.jobId, segmentCount: result.segments.length },
        },
        usage,
        providerInvocations: outcome.providerInvocations,
    };
}
