/**
 * Audio and video generation processors for async jobs.
 *
 * Separate from `image-generator.ts` because the billable quantity is different
 * in kind, not degree: fal's audio and video families price per SECOND of output,
 * so these report `audioSeconds` / `videoSeconds` where the image path reports
 * `images` and `megapixels`. Recording a clip as an image count would declare a
 * quantity the rate card cannot price, and the invocation would be costed at
 * exactly zero.
 *
 * Async for the reason `/generate/image` already is: fal holds the connection
 * until the endpoint finishes, and a five-second video outlives an API Gateway
 * integration timeout.
 *
 * Duration is measured from the RESPONSE where fal reports it, and only falls back
 * to the request. The two differ routinely — several video families round to their
 * nearest supported clip length — and billing the request would under-report a
 * clip the tenant was actually charged for.
 */

import { huggingFaceQueuedAdapter } from './huggingface-queued-adapter.js';
import { Logger } from '@aws-lambda-powertools/logger';
import {
    MediaGenerationError,
    falQueueEnabled,
    fetchFalArtifact,
    generateFalMedia,
    toDataUri,
    type MediaGenerationResult,
} from '../../infra/fal-media-adapter.js';
import type { ProviderInvocationHandle } from '../../infra/invocation-repository.js';
import { runQueuedMedia, type QueuedStepContext } from './queued-media.js';
import { runSynchronousTask } from './provider-task.js';
import { providerThrottle } from '../../infra/aws-errors.js';
import {
    bedrockVideoQueuedAdapter,
    falQueuedAdapter,
    higgsfieldQueuedAdapter,
} from './queued-media-adapters.js';
import {
    decodeDataUri,
    generateHiggsfieldMedia,
    uploadHiggsfieldInput,
} from '../../infra/higgsfield-media-adapter.js';
import { readInputImage, resolveAssetUrl } from '../../infra/asset-resolver.js';
import {
    SafeFetchError,
    UNTRUSTED_IMAGE_CONTENT_TYPES,
    UNTRUSTED_IMAGE_MAX_BYTES,
    UNTRUSTED_MEDIA_TIMEOUT_MS,
    safeDownload,
} from '../../infra/safe-fetch.js';
import {
    generateElevenLabsAudio,
    classifyElevenLabsAudioModel,
    ElevenLabsError,
} from '../../infra/elevenlabs-adapter.js';
import { getProvider } from '../../infra/catalog-repository.js';
import { resolveProviderCredentials } from '../../infra/integration-client.js';
import { storeMediaArtifact } from '../../infra/job-payload-store.js';
import type { HydratedJobPayload } from '../../infra/sqs-client.js';
import type { PricedInstance } from '../../infra/serving-instance.js';
import { processRuntimeVideoStep } from './runtime-video.js';
import type { ProviderCredentials, ResolvedModel, UsageQuantities } from '../../domain/models.js';
import type { GeneratedMediaKind } from '../../infra/fal-media-adapter.js';

const logger = new Logger({ serviceName: 'media-generator' });

export interface MediaGenerationJobResult {
    /** Set when a pool of instance types served a self-hosted job: the type to price at. */
    pricedInstance?: PricedInstance;
    result: Record<string, unknown>;
    mediaOutputs: Record<string, unknown>[];
    usage: UsageQuantities;
    /** Wall-clock for the provider call plus artifact storage. Recorded because a
     *  ledger row with 0 ms reads as an instant call rather than a missing
     *  measurement. */
    latencyMs: number;
}

interface MediaRequestPayload {
    prompt?: string;
    imageUrl?: string;
    image?: { kind?: string; assetId?: string; accepts?: readonly string[]; url?: string };
    durationSeconds?: number;
    options?: Record<string, unknown>;
}

/**
 * The ElevenLabs audio-generation request fields.
 *
 * Text-to-speech addresses a voice as well as a model. The voice is the
 * first-class, validated `input.voiceId` on `AudioGenerateRequestSchema`.
 */
interface ElevenLabsRequestPayload extends MediaRequestPayload {
    voiceId?: string;
}

/** Option keys that would name a voice outside the validated `input.voiceId`. */
const VOICE_OPTION_KEYS = ['voiceId', 'voice_id'] as const;

/**
 * Take the voice from `input.voiceId` and return the options for the request body.
 *
 * A voice in `options` (`voiceId` / `voice_id`) is refused with a classified 422
 * rather than honoured: the voice becomes a URL path segment, and only
 * `input.voiceId` is validated as identifier-shaped.
 *
 * @throws {ElevenLabsError} 422 when `options` names a voice.
 */
export function splitElevenLabsVoice(request: ElevenLabsRequestPayload): {
    voiceId?: string;
    extra?: Record<string, unknown>;
} {
    const options = (request.options ?? {}) as Record<string, unknown>;
    const misplaced = VOICE_OPTION_KEYS.filter((key) => key in options);
    if (misplaced.length > 0) {
        throw new ElevenLabsError(
            `ElevenLabs voice must be sent as input.voiceId, not options.${misplaced.join(' / options.')}`,
            { statusCode: 422 },
        );
    }
    const voiceId =
        typeof request.voiceId === 'string' && request.voiceId.trim()
            ? request.voiceId.trim()
            : undefined;
    return {
        ...(voiceId ? { voiceId } : {}),
        ...(Object.keys(options).length > 0 ? { extra: options } : {}),
    };
}

/**
 * Resolve the provider key for a non-Bedrock provider.
 *
 * Shared with the image path's fix: the async worker never resolved credentials,
 * so every key-based provider failed with "requires an API key from Integration
 * Service" even though the provider record pointed at a valid integration.
 */
async function credentialsFor(
    payload: HydratedJobPayload,
): Promise<ProviderCredentials | undefined> {
    if (payload.provider === 'bedrock') return undefined;
    const provider = await getProvider(payload.tenantId, payload.provider);
    if (!provider?.credentialRef) {
        throw new Error(
            `Provider '${payload.provider}' has no credentialRef configured; ` +
                'an inference provider must reference an Integration Service record',
        );
    }
    const resolved = await resolveProviderCredentials(provider.credentialRef, payload.tenantId);
    return resolved.credentials;
}

/**
 * Turn the request's first-frame input into the public URL Higgsfield requires.
 *
 * Higgsfield reads input media only from a public HTTPS URL: it rejects `data:`
 * URIs and cannot reach a Media Lake asset (cookie-gated CloudFront media) —
 * both verified live on a test deployment, where every image-to-video request built from a
 * library asset failed. So:
 *
 * - `input.image` as an asset ref is resolved at dequeue (a presigned URL minted
 *   at enqueue could expire in the queue), read with this worker's own role, and
 *   uploaded through Higgsfield's files API;
 * - `input.image` as a URL, and a `data:` `imageUrl`, are read and uploaded the
 *   same way;
 * - a plain HTTPS `imageUrl` is passed through — the caller is asserting it is
 *   public, and re-hosting it would only add a copy.
 */
export async function higgsfieldInputImage(
    payload: HydratedJobPayload,
    request: MediaRequestPayload,
    credentials: ProviderCredentials | undefined,
): Promise<{ imageUrl?: string }> {
    const image = request.image;
    if (image) {
        let url: string;
        if (image.kind === 'asset' && image.assetId) {
            url = await resolveAssetUrl({
                assetId: image.assetId,
                mediaType: 'image',
                // A web format first: the source original may be TIFF/RAW, which
                // Higgsfield does not accept.
                accepts: image.accepts ?? ['proxy/viewing', 'still/thumbnail', 'source/original'],
                tenantId: payload.tenantId,
            });
        } else if (image.kind === 'url' && image.url) {
            // Caller-supplied, so untrusted: public addresses only, pinned, bounded.
            let downloaded;
            try {
                downloaded = await safeDownload(image.url, {
                    maxBytes: UNTRUSTED_IMAGE_MAX_BYTES,
                    allowedContentTypes: UNTRUSTED_IMAGE_CONTENT_TYPES,
                    timeoutMs: UNTRUSTED_MEDIA_TIMEOUT_MS,
                });
            } catch (error) {
                if (!(error instanceof SafeFetchError)) throw error;
                throw new MediaGenerationError(
                    error.code === 'HTTP_STATUS'
                        ? `Could not read the input image: HTTP ${error.upstreamStatus}`
                        : `Could not read the input image: ${error.message}`,
                    { statusCode: 422, retryable: error.retryable },
                );
            }
            return {
                imageUrl: await uploadHiggsfieldInput(
                    new Uint8Array(downloaded.bytes),
                    downloaded.contentType ?? 'application/octet-stream',
                    credentials,
                ),
            };
        } else {
            throw new MediaGenerationError(
                "input.image for a Higgsfield model must be kind 'asset' (with assetId) or 'url'",
                { statusCode: 422 },
            );
        }
        // A presigned URL this service minted for its own asset: first-party, plain fetch.
        const response = await fetch(url);
        if (!response.ok) {
            throw new MediaGenerationError(
                `Could not read the input image${image.assetId ? ` for asset ${image.assetId}` : ''}: HTTP ${response.status}`,
                { statusCode: 422, retryable: response.status >= 500 },
            );
        }
        const bytes = new Uint8Array(await response.arrayBuffer());
        const contentType = response.headers.get('content-type') ?? 'application/octet-stream';
        return { imageUrl: await uploadHiggsfieldInput(bytes, contentType, credentials) };
    }
    if (request.imageUrl) {
        const decoded = decodeDataUri(request.imageUrl);
        if (decoded) {
            return {
                imageUrl: await uploadHiggsfieldInput(decoded.bytes, decoded.contentType, credentials),
            };
        }
        return { imageUrl: request.imageUrl };
    }
    return {};
}

/**
 * The first-frame input for a fal job.
 *
 * fal fetches `image_url` itself, so it cannot reach a Media Lake asset (managed
 * media URLs are cookie-gated CloudFront) — an `input.image` asset ref used to be
 * silently dropped and `imageUrl` could not name an asset at all. The worker reads
 * the asset and sends it as a `data:` URI, which fal accepts on every
 * `image_url` field and which keeps the asset off a public URL. A caller's
 * `imageUrl` (public URL or data URI) is passed through unchanged.
 */
export async function falInputImage(
    payload: HydratedJobPayload,
    request: MediaRequestPayload,
): Promise<{ imageUrl?: string }> {
    if (request.image) {
        try {
            const { bytes, contentType } = await readInputImage(request.image, payload.tenantId);
            return { imageUrl: toDataUri(bytes, contentType) };
        } catch (err) {
            throw new MediaGenerationError(err instanceof Error ? err.message : String(err), {
                statusCode: 422,
            });
        }
    }
    return request.imageUrl ? { imageUrl: request.imageUrl } : {};
}

function resolvedModelFor(payload: HydratedJobPayload, kind: GeneratedMediaKind): ResolvedModel {
    return {
        modelId: payload.logicalModelId,
        type: 'model',
        tenantId: payload.tenantId,
        providerId: payload.provider as ResolvedModel['providerId'],
        providerModelId: payload.providerModelId,
        region: payload.region,
        displayName: '',
        description: '',
        capabilities: [kind],
        inputModalities: ['text'],
        outputModalities: [kind],
        supportsStreaming: false,
        supportsAsyncJobs: true,
        status: 'active',
        tags: [],
        metadata: {},
        deprecation: null,
        createdBy: '',
        createdAt: '',
        updatedAt: '',
        version: 1,
    } as ResolvedModel;
}

/**
 * Run one audio or video generation job.
 *
 * fal and Higgsfield are wired (Higgsfield for image/video only — its curated
 * catalog declares no audio endpoint, so an audio job against it fails at the
 * provider). Bedrock has no audio- or video-generating model in the catalog, and
 * inventing a transport for a provider that cannot serve the request would fail at
 * the provider with a message about model ids rather than here with one about
 * capability.
 */
/**
 * File extension for a stored artifact, from the provider's own Content-Type.
 *
 * The modality alone is not enough: fal's audio families return `audio/wav`,
 * `audio/mpeg` and `audio/ogg` depending on the endpoint, and naming a WAVE file
 * `.mp3` makes the object's extension disagree with its Content-Type — which is
 * exactly what asset classification reads when the result is later ingested.
 * Falls back to the common container per modality when the provider says nothing.
 */
export function extensionFor(kind: GeneratedMediaKind, contentType: string | null): string {
    const subtype = (contentType ?? '').split('/')[1]?.split(';')[0]?.trim().toLowerCase() ?? '';
    const known: Record<string, string> = {
        mpeg: kind === 'audio' ? 'mp3' : 'mpg',
        mp3: 'mp3',
        wav: 'wav',
        'x-wav': 'wav',
        wave: 'wav',
        ogg: 'ogg',
        flac: 'flac',
        mp4: 'mp4',
        webm: 'webm',
        quicktime: 'mov',
        jpeg: 'jpg',
        png: 'png',
        webp: 'webp',
    };
    if (known[subtype]) return known[subtype];
    const fallback: Record<GeneratedMediaKind, string> = {
        audio: 'wav',
        video: 'mp4',
        image: 'png',
    };
    return fallback[kind];
}

export {
    FAL_QUEUE_ITEM_ID,
    HIGGSFIELD_QUEUE_ITEM_ID,
} from './queued-media-adapters.js';
export {
    MAX_POLL_ATTEMPTS as FAL_MAX_POLL_ATTEMPTS,
    POLL_DELAY_SECONDS as FAL_POLL_DELAY_SECONDS,
    POLL_DELAY_WITH_CALLBACK_SECONDS as FAL_POLL_DELAY_WITH_CALLBACK_SECONDS,
} from './queued-media.js';

/** What the processors see: a finished generation, or a provider request still queued. */
export type MediaGenerationStep =
    | {
          outcome: 'pending';
          providerInvocations: ProviderInvocationHandle[];
          requeueDelaySeconds: number;
      }
    | {
          outcome: 'done';
          generated: MediaGenerationJobResult;
          providerInvocations?: ProviderInvocationHandle[];
      };

export interface MediaStepContext {
    providerInvocations: ProviderInvocationHandle[];
    pollAttempts: number;
    /** Queue transport allowed (the processors); false keeps the one-shot sync call. */
    allowQueue: boolean;
    /** Time left in this invocation (bounds the inline wait). */
    remainingMs?: number;
    /** Persist handles mid-step so a placed request survives a crash. */
    persistHandles?: (handles: ProviderInvocationHandle[]) => Promise<void>;
}

const SYNC_ONLY: MediaStepContext = { providerInvocations: [], pollAttempts: 0, allowQueue: false };

/** The queued-step context for a processor pickup. */
function queuedContext(step: MediaStepContext): QueuedStepContext {
    return {
        providerInvocations: step.providerInvocations,
        pollAttempts: step.pollAttempts,
        // Without a figure (a direct caller), assume a full worker invocation.
        remainingMs: step.remainingMs ?? 15 * 60 * 1000,
        ...(step.persistHandles ? { persistHandles: step.persistHandles } : {}),
    };
}

/** Run an audio or video job one step; `pending` while a fal queue request runs. */
export async function processMediaGenerationStep(
    payload: HydratedJobPayload,
    kind: GeneratedMediaKind,
    step: MediaStepContext,
): Promise<MediaGenerationStep> {
    return processMediaGeneration(payload, kind, step);
}

async function processMediaGeneration(
    payload: HydratedJobPayload,
    kind: GeneratedMediaKind,
    step: MediaStepContext,
): Promise<MediaGenerationStep> {
    const startedAt = Date.now();
    const request = payload.requestPayload as unknown as MediaRequestPayload;

    logger.info('Starting media generation', {
        jobId: payload.jobId,
        kind,
        modelId: payload.logicalModelId,
        provider: payload.provider,
    });

    // A self-hosted video model (diffusers-video-async on a SageMaker async endpoint): submit,
    // park, poll the pinned Deployment. Queue-only, like the other long-running providers.
    if (payload.provider === 'internal') {
        if (kind !== 'video') {
            throw new Error(`A self-hosted model generates video here, not ${kind}`);
        }
        const q = queuedContext(requireQueue(step, 'A self-hosted video model'));
        const out = await processRuntimeVideoStep(payload, q);
        if (out.outcome === 'pending') return out;
        return {
            outcome: 'done',
            generated: { ...out.generated, latencyMs: Date.now() - startedAt },
            providerInvocations: out.providerInvocations,
        };
    }

    // Bedrock's video families are not on the Converse or image surfaces at all:
    // they run through StartAsyncInvoke and write their clip to S3. Driven by the
    // same queued step as every other provider media job (start once with an
    // idempotency token, save the ARN, short inline wait, park, backstop poll).
    if (payload.provider === 'bedrock' && kind === 'video') {
        return storeQueuedResult(
            payload,
            kind,
            request,
            startedAt,
            await runQueuedMedia(
                bedrockVideoQueuedAdapter({
                    region: payload.region,
                    modelId: payload.providerModelId,
                    tenantId: payload.tenantId,
                    jobId: payload.jobId,
                    buildInput: () => bedrockVideoInput(request),
                    durationSeconds: bedrockVideoDuration(request),
                }),
                payload,
                kind,
                queuedContext(requireQueue(step, 'Bedrock video')),
            ),
        );
    }

    if (payload.provider === 'elevenlabs') {
        if (kind !== 'audio') {
            // ElevenLabs generates only audio (speech, sound effects, music); a
            // video request routed here is a resolution fault, named rather than
            // sent to an endpoint that would 404.
            throw new Error(
                `ElevenLabs generates audio, not ${kind}; resolve a Bedrock or fal model for ${kind}`,
            );
        }
        return synchronousStep(payload, step, 'elevenlabs', () =>
            generateElevenLabsAudioJob(payload, request, startedAt),
        );
    }

    if (payload.provider === 'huggingface') {
        // Video and text-to-speech through the HF router: always queued with a durable handle, never one held connection.
        const hfInput = async () => ({
            kind,
            ...(request.prompt ? { prompt: request.prompt } : {}),
            ...(await falInputImage(payload, request)),
            ...(typeof request.durationSeconds === 'number' ? { durationSeconds: request.durationSeconds } : {}),
            ...(request.options ? { extra: request.options } : {}),
        });
        const adapter = huggingFaceQueuedAdapter(resolvedModelFor(payload, kind), kind, hfInput);
        const stepOut = await storeQueuedResult(
            payload,
            kind,
            request,
            startedAt,
            await runQueuedMedia(adapter, payload, kind, queuedContext(step)),
        );
        return withSpeechCharacters(stepOut, kind, request);
    }

    if (payload.provider !== 'fal' && payload.provider !== 'higgsfield') {
        throw new Error(
            `${kind} generation is not supported for provider '${payload.provider}'` +
                (kind === 'audio'
                    ? '; no Bedrock audio-generation endpoint is wired, so use a fal or ' +
                      'ElevenLabs endpoint'
                    : ''),
        );
    }

    const credentials = await credentialsFor(payload);
    const resolvedModel = resolvedModelFor(payload, kind);

    // Both providers return a normalized MediaGenerationResult of hosted URLs, so
    // the artifact-storage loop below is shared. They differ only in transport:
    // Higgsfield submits and polls inside its adapter; fal runs through its queue
    // (submit once, park as `pending`, resume on a fal-signed callback or the
    // backstop poll) unless the queue transport is off, when it holds one
    // synchronous connection.
    const higgsfieldInput = async () => ({
        kind,
        ...(request.prompt ? { prompt: request.prompt } : {}),
        ...(await higgsfieldInputImage(payload, request, credentials)),
        extra: {
            // Higgsfield video endpoints name it `duration` (seconds).
            ...(typeof request.durationSeconds === 'number'
                ? { duration: request.durationSeconds }
                : {}),
            ...(request.options ?? {}),
        },
    });
    const buildFalInput = async () => ({
        kind,
        ...(request.prompt ? { prompt: request.prompt } : {}),
        ...(await falInputImage(payload, request)),
        ...(typeof request.durationSeconds === 'number'
            ? { durationSeconds: request.durationSeconds }
            : {}),
        ...(request.options ? { extra: request.options } : {}),
    });
    // Both providers go through the shared queued step when the job runner drives
    // this (submit once, short inline wait, park, wake on callback or backstop poll).
    // A direct, one-shot caller keeps the provider's synchronous convenience.
    const adapter = !step.allowQueue
        ? null
        : payload.provider === 'higgsfield'
          ? higgsfieldQueuedAdapter(resolvedModel, credentials, kind, higgsfieldInput)
          : falQueueEnabled(credentials)
            ? falQueuedAdapter(resolvedModel, credentials, kind, buildFalInput)
            : null;
    if (adapter) {
        return storeQueuedResult(
            payload,
            kind,
            request,
            startedAt,
            await runQueuedMedia(adapter, payload, kind, queuedContext(step)),
        );
    }
    // A one-shot caller, or fal behind a custom endpoint (synchronous contract only).
    return synchronousStep(payload, step, payload.provider, async () => {
        const result =
            payload.provider === 'higgsfield'
                ? await generateHiggsfieldMedia(resolvedModel, credentials, {
                      ...(await higgsfieldInput()),
                      // Idempotency-Key makes an ambiguous-timeout retry safe rather than
                      // a duplicate paid generation; the job id is the natural stable key.
                      idempotencyKey: payload.jobId,
                  })
                : await generateFalMedia(resolvedModel, credentials, await buildFalInput());
        return storeMediaResult(payload, kind, request, startedAt, result);
    });
}

/**
 * A synchronous provider call on the shared lifecycle (`runSynchronousTask`): done on
 * start, or — when the job runner drives it and the provider refused for rate — a
 * park and a later retry instead of a failed job. A one-shot caller (no job runner)
 * makes the call directly, as before.
 */
async function synchronousStep(
    payload: HydratedJobPayload,
    step: MediaStepContext,
    name: string,
    call: () => Promise<MediaGenerationJobResult>,
): Promise<MediaGenerationStep> {
    if (!step.allowQueue) return { outcome: 'done', generated: await call() };
    const outcome = await runSynchronousTask(payload, queuedContext(step), {
        name,
        call,
        throttled: providerThrottle,
        timeout: (pickups) =>
            new MediaGenerationError(
                `${name} refused the generation for rate ${pickups} times in a row; try again later`,
                { statusCode: 429 },
            ),
    });
    return outcome.state === 'pending'
        ? {
              outcome: 'pending',
              providerInvocations: [],
              requeueDelaySeconds: outcome.requeueDelaySeconds,
          }
        : { outcome: 'done', generated: outcome.output };
}


/** A queued step's outcome: pass `pending` through, store a finished result. */
async function storeQueuedResult(
    payload: HydratedJobPayload,
    kind: GeneratedMediaKind,
    request: MediaRequestPayload,
    startedAt: number,
    outcome: Awaited<ReturnType<typeof runQueuedMedia>>,
): Promise<MediaGenerationStep> {
    if (outcome.state === 'pending') {
        return {
            outcome: 'pending',
            providerInvocations: outcome.providerInvocations,
            requeueDelaySeconds: outcome.requeueDelaySeconds,
        };
    }
    return {
        outcome: 'done',
        generated: await storeMediaResult(payload, kind, request, startedAt, outcome.result),
        providerInvocations: outcome.providerInvocations,
    };
}

/**
 * Store every item of a normalized result as a media artifact. One loop for every
 * provider: hosted URLs (fal, Higgsfield) are fetched, inline bytes (Bedrock's clip,
 * read from its output prefix) arrive as a data URI and are decoded.
 */
async function storeMediaResult(
    payload: HydratedJobPayload,
    kind: GeneratedMediaKind,
    request: MediaRequestPayload,
    startedAt: number,
    result: MediaGenerationResult,
): Promise<MediaGenerationJobResult> {
    const mediaOutputs: Record<string, unknown>[] = [];
    let reportedSeconds = 0;

    for (const [index, item] of result.items.entries()) {
        // Provider-returned URL: fetched only from that provider's artifact hosts.
        const artifact = await fetchFalArtifact(item.url, {
            provider: payload.provider,
            extraHosts: result.extraArtifactHosts,
        });
        const contentType = artifact.contentType ?? item.contentType;
        // Derived from what the provider actually returned, not from the modality.
        // ACE-Step answers `audio/wav` while a hardcoded `.mp3` was being used, so
        // the stored object was a WAVE file named `.mp3` — asset classification
        // reads the extension and the Content-Type, and disagreeing with itself is
        // how a valid clip gets ingested as the wrong kind of media.
        const fileName = `${kind}-${index}.${extensionFor(kind, contentType)}`;
        // The artifact goes to S3 and the job record carries only a reference.
        // Inlining base64 is what made both an audio and a video job generate
        // successfully at fal and then fail to persist: a clip is far past
        // DynamoDB's item and update-expression limits, so the tenant paid for
        // output the platform dropped.
        const stored = await storeMediaArtifact(
            payload.tenantId,
            payload.jobId,
            fileName,
            artifact.bytes,
            contentType,
            {
                ...(payload.callerContext?.sessionId
                    ? { sessionId: payload.callerContext.sessionId }
                    : {}),
                ...(payload.callerContext?.turnId ? { turnId: payload.callerContext.turnId } : {}),
            },
        );
        if (!stored && item.url.startsWith('data:')) {
            // Inline bytes have nowhere else to live: without a bucket the output is lost.
            throw new Error(
                `Generated ${kind} could not be stored for job ${payload.jobId}: no output bucket configured`,
            );
        }
        mediaOutputs.push({
            index,
            ...(stored
                ? { s3Bucket: stored.bucket, s3Key: stored.key, s3Uri: `s3://${stored.bucket}/${stored.key}` }
                : {}),
            contentType,
            ...(item.durationSeconds !== null ? { durationSeconds: item.durationSeconds } : {}),
            sizeBytes: artifact.bytes.length,
            // Where the provider published it, for traceability (fal's URLs expire,
            // so it is provenance rather than a way to fetch). A data URI is the
            // media itself, never recorded.
            ...(item.url.startsWith('data:') ? {} : { providerUrl: item.url }),
        });
        if (item.durationSeconds !== null) reportedSeconds += item.durationSeconds;
    }

    const seconds =
        reportedSeconds > 0
            ? reportedSeconds
            : typeof request.durationSeconds === 'number'
              ? request.durationSeconds * mediaOutputs.length
              : null;

    logger.info('Media generation completed', {
        jobId: payload.jobId,
        kind,
        itemCount: mediaOutputs.length,
        seconds,
    });

    const unit = kind === 'audio' ? 'audioSeconds' : 'videoSeconds';
    return {
        result: {
            [`${kind}Count`]: mediaOutputs.length,
            ...(request.prompt ? { prompt: request.prompt } : {}),
            ...result.metadata,
        },
        mediaOutputs,
        usage: {
            outputs: mediaOutputs.length,
            ...(seconds !== null ? { [unit]: seconds } : {}),
        } as UsageQuantities,
        latencyMs: Date.now() - startedAt,
    };
}

async function oneShot(
    payload: HydratedJobPayload,
    kind: GeneratedMediaKind,
): Promise<MediaGenerationJobResult> {
    const step = await processMediaGeneration(payload, kind, SYNC_ONLY);
    if (step.outcome !== 'done') {
        // Unreachable: the queue transport is off in SYNC_ONLY.
        throw new Error('media generation unexpectedly pending without the queue transport');
    }
    return step.generated;
}

/** One-shot (synchronous fal) generation — for callers outside the job runner. */
export function processAudioGeneration(
    payload: HydratedJobPayload,
): Promise<MediaGenerationJobResult> {
    return oneShot(payload, 'audio');
}

export function processVideoGeneration(
    payload: HydratedJobPayload,
): Promise<MediaGenerationJobResult> {
    return oneShot(payload, 'video');
}

/**
 * Run one ElevenLabs audio-generation job (text-to-speech, sound effects, music).
 *
 * ElevenLabs is not on the fal media path because its shape is different in two
 * ways that matter here: it returns raw audio BYTES directly rather than a hosted
 * URL to fetch afterwards, and its billable unit is CHARACTERS of input text for
 * text-to-speech and sound effects (music is per generation). So the usage this
 * records is `characters` where the fal path records `audioSeconds` — recording
 * seconds for a character-billed model would declare a quantity the rate card
 * cannot price and cost the invocation at exactly zero, the same trap the fal
 * processor's own docblock describes from the other direction.
 */
async function generateElevenLabsAudioJob(
    payload: HydratedJobPayload,
    request: ElevenLabsRequestPayload,
    startedAt: number,
): Promise<MediaGenerationJobResult> {
    if (!request.prompt) {
        // A classified 422, not a bare Error: an unrecognised error is treated as
        // transient and redelivered, and no retry can supply a missing prompt.
        throw new ElevenLabsError('ElevenLabs audio generation requires input.prompt', {
            statusCode: 422,
        });
    }

    const kind = classifyElevenLabsAudioModel(payload.providerModelId);
    if (kind === null) {
        throw new ElevenLabsError(
            `ElevenLabs model '${payload.providerModelId}' is not an audio-generation model ` +
                '(expected an eleven_* text-to-speech, eleven_text_to_sound_* or music_* id; voice ' +
                'changer *_sts_* and voice design *_ttv_* models are not supported for generation)',
            { statusCode: 422 },
        );
    }

    const credentials = await credentialsFor(payload);
    const resolvedModel = resolvedModelFor(payload, 'audio');
    const { voiceId, extra } = splitElevenLabsVoice(request);

    const result = await generateElevenLabsAudio(resolvedModel, credentials, {
        prompt: request.prompt,
        ...(voiceId ? { voiceId } : {}),
        ...(typeof request.durationSeconds === 'number'
            ? { durationSeconds: request.durationSeconds }
            : {}),
        ...(extra ? { extra } : {}),
    });

    // ElevenLabs streams the bytes back inline — there is no artifact URL to fetch,
    // unlike fal. Store the bytes directly and name the file from the returned
    // Content-Type so the object's extension agrees with it, which asset
    // classification reads on ingest.
    const fileName = `audio-0.${extensionFor('audio', result.contentType)}`;
    const stored = await storeMediaArtifact(
        payload.tenantId,
        payload.jobId,
        fileName,
        result.bytes,
        result.contentType,
        {
            ...(payload.callerContext?.sessionId
                ? { sessionId: payload.callerContext.sessionId }
                : {}),
            ...(payload.callerContext?.turnId ? { turnId: payload.callerContext.turnId } : {}),
        },
    );
    if (!stored) {
        throw new Error(
            `Generated audio could not be stored for job ${payload.jobId}: no output bucket configured`,
        );
    }

    logger.info('ElevenLabs audio generation completed', {
        jobId: payload.jobId,
        kind,
        sizeBytes: result.bytes.length,
        characters: result.characters,
    });

    return {
        result: {
            audioCount: 1,
            kind,
            ...(request.prompt ? { prompt: request.prompt } : {}),
        },
        mediaOutputs: [
            {
                index: 0,
                s3Bucket: stored.bucket,
                s3Key: stored.key,
                s3Uri: `s3://${stored.bucket}/${stored.key}`,
                contentType: result.contentType,
                ...(result.durationSeconds !== null
                    ? { durationSeconds: result.durationSeconds }
                    : {}),
                sizeBytes: result.bytes.length,
            },
        ],
        usage: {
            outputs: 1,
            // Characters is the billed unit for TTS and sound effects; music is not
            // character-priced, so the adapter reports null and it is omitted rather
            // than recorded as zero.
            ...(result.characters !== null ? { characters: result.characters } : {}),
        },
        latencyMs: Date.now() - startedAt,
    };
}

/**
 * Text-to-speech downstreams bill by input characters, and the router returns no
 * count, so the prompt's length is recorded. Video keeps its seconds; audio keeps its
 * seconds too, when the downstream reported a duration.
 */
export function withSpeechCharacters(
    step: MediaGenerationStep,
    kind: GeneratedMediaKind,
    request: Pick<MediaRequestPayload, 'prompt'>,
): MediaGenerationStep {
    if (step.outcome !== 'done' || kind !== 'audio' || !request.prompt) return step;
    return {
        ...step,
        generated: {
            ...step.generated,
            usage: { ...step.generated.usage, characters: [...request.prompt].length },
        },
    };
}

/** nova-reel's single-shot duration (seconds); anything else is a multi-shot request. */
function bedrockVideoDuration(request: MediaRequestPayload): number {
    return request.durationSeconds ?? 6;
}

/**
 * The nova-reel request body.
 *
 * The body is the model's own, not a shared shape: nova-reel takes `taskType` with
 * a params block per task, and there is no second Bedrock video family to
 * generalise against yet. `IMAGE_VIDEO` is not offered even though nova-reel
 * supports it: it needs the source frame inline at an exact resolution, and a
 * mismatched frame produces a provider error minutes later.
 */
function bedrockVideoInput(request: MediaRequestPayload): Record<string, unknown> {
    if (!request.prompt) {
        throw new MediaGenerationError('Bedrock video generation requires input.prompt', {
            statusCode: 422,
        });
    }
    // Rejected here rather than sent, because the provider's own error names
    // neither field.
    const requested = bedrockVideoDuration(request);
    if (requested !== 6) {
        throw new MediaGenerationError(
            `Bedrock video generation currently supports durationSeconds 6, not ${requested}`,
            { statusCode: 422 },
        );
    }
    return {
        taskType: 'TEXT_VIDEO',
        textToVideoParams: { text: request.prompt },
        videoGenerationConfig: {
            durationSeconds: requested,
            fps: 24,
            dimension: '1280x720',
            ...(request.options ?? {}),
        },
    };
}

/** A provider that is only ever queued, reached by a one-shot (non-job) caller. */
function requireQueue(step: MediaStepContext, what: string): MediaStepContext {
    if (!step.allowQueue) {
        throw new Error(`${what} runs only as a queued job; submit it through the job runner`);
    }
    return step;
}
