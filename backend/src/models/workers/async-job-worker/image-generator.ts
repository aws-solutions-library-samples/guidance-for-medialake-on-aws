/**
 * Image generation processor for async jobs.
 *
 * Invokes the provider to generate an image, uploads the result
 * to the tenant's S3 partition, and returns the result metadata.
 *
 */

import type { PricedInstance } from '../../infra/serving-instance.js';
import { Logger } from '@aws-lambda-powertools/logger';
import { generateImage } from 'ai';
import { toAiSdkImageModel } from '../../infra/provider-adapters.js';
import { readInputImage, resolveAssetUrl, type InputImageRef } from '../../infra/asset-resolver.js';
import { higgsfieldInputImage } from './media-generator.js';
import { resolveModelReference } from '../../domain/catalog-resolver.js';
import {
    falQueueEnabled,
    generateFalMedia,
    fetchFalArtifact,
    MediaGenerationError,
    parseSize,
    toDataUri,
    type FalMediaInput,
} from '../../infra/fal-media-adapter.js';
import type { ProviderInvocationHandle } from '../../infra/invocation-repository.js';
import { runQueuedMedia, type QueuedStepContext } from './queued-media.js';
import {
    falQueuedAdapter,
    higgsfieldQueuedAdapter,
    metaImageQueuedAdapter,
} from './queued-media-adapters.js';
import type { MetaImageInput } from '../../infra/meta-image-adapter.js';
import {
    generateHiggsfieldMedia,
    imageDimensions,
    nearestAspectRatio,
} from '../../infra/higgsfield-media-adapter.js';
import { aspectRatiosFor } from '../catalog-sync/sync-higgsfield.js';
import { huggingFaceQueuedAdapter } from './huggingface-queued-adapter.js';
import { processRuntimeImageStep } from './runtime-image.js';
import type { MediaGenerationResult } from '../../infra/fal-media-adapter.js';
import {
    SafeFetchError,
    UNTRUSTED_IMAGE_CONTENT_TYPES,
    UNTRUSTED_IMAGE_MAX_BYTES,
    UNTRUSTED_MEDIA_TIMEOUT_MS,
    safeDownload,
} from '../../infra/safe-fetch.js';
import { getProvider } from '../../infra/catalog-repository.js';
import { resolveProviderCredentials } from '../../infra/integration-client.js';
import { storeMediaArtifact } from '../../infra/job-payload-store.js';
import { nativeImageEdit } from '../../infra/bedrock-native.js';
import { stabilityEditSpec } from '../../domain/bedrock-families.js';
import { megapixelsOfSize } from '../../domain/cost-units.js';
import type { HydratedJobPayload } from '../../infra/sqs-client.js';
import type { ProviderCredentials, ResolvedModel, UsageQuantities } from '../../domain/models.js';
import { runSynchronousTask } from './provider-task.js';
import { providerThrottle } from '../../infra/aws-errors.js';

const logger = new Logger({ serviceName: 'image-generator' });

export interface ImageGenerationResult {
    /** Set when a pool of instance types served a self-hosted job: the type to price at. */
    pricedInstance?: PricedInstance;
    result: Record<string, unknown>;
    mediaOutputs: Record<string, unknown>[];
    /**
     * Images generated — the quantity this model bills on.
     *
     * Replaces a hardcoded `cost: { totalCost: null }`. Pricing here was not just
     * absent, it was unobtainable: the synthetic `ResolvedModel` below carries
     * `metadata: {}`, so a cost computed in this module could only ever be null.
     * Reporting the QUANTITY and letting the worker (which can read the catalog's
     * rate) price it is what makes an image job appear in a cost report at all.
     */
    usage: UsageQuantities;
}

/** What the image processor sees: a stored result, or a provider request still running. */
export type ImageGenerationStep =
    | {
          outcome: 'pending';
          providerInvocations: ProviderInvocationHandle[];
          requeueDelaySeconds: number;
      }
    | {
          outcome: 'done';
          generated: ImageGenerationResult;
          providerInvocations?: ProviderInvocationHandle[];
      };

/** Providers whose image endpoints run on the shared queued lifecycle. */
const QUEUED_IMAGE_PROVIDERS = new Set(['fal', 'higgsfield', 'meta', 'huggingface']);

type ImageRequestPayload = {
    prompt: string;
    image?: InputImageRef;
    /** `false` when the submitter turned the provider's safety checker off. */
    safetyChecker?: boolean;
    options?: Record<string, unknown>;
    config?: { size?: string; quality?: string; style?: string; steps?: number };
};

async function imageCredentials(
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
    return (await resolveProviderCredentials(provider.credentialRef, payload.tenantId)).credentials;
}

/** fal's image body, built only on the submit pickup (it may read the source asset). */
async function falImageInput(
    payload: HydratedJobPayload,
    requestPayload: ImageRequestPayload,
): Promise<FalMediaInput> {
    let imageUrl: string | undefined;
    if (requestPayload.image) {
        try {
            const { bytes, contentType } = await readInputImage(
                requestPayload.image,
                payload.tenantId,
            );
            imageUrl = toDataUri(bytes, contentType);
        } catch (err) {
            throw new MediaGenerationError(err instanceof Error ? err.message : String(err), {
                statusCode: 422,
            });
        }
    }
    return {
        kind: 'image',
        prompt: requestPayload.prompt,
        ...(imageUrl ? { imageUrl } : {}),
        ...(requestPayload.config?.size ? { size: requestPayload.config.size } : {}),
        ...(typeof requestPayload.config?.steps === 'number'
            ? { steps: requestPayload.config.steps }
            : {}),
        // fal's image endpoints take the knob as `enable_safety_checker`; the default
        // (checks on) sends nothing, so an unchanged request is byte-identical.
        ...(requestPayload.options || requestPayload.safetyChecker === false
            ? {
                  extra: {
                      ...(requestPayload.options ?? {}),
                      ...(requestPayload.safetyChecker === false ? { enable_safety_checker: false } : {}),
                  },
              }
            : {}),
    };
}

/**
 * Muse Image's input from the generic image request.
 *
 * `options.tools` opts in to Muse Image's built-in web search, image search and code
 * execution (all off otherwise); `options.reasoningStrength` (`low` is a faster
 * single pass) and `options.outputFormat` pass through. A source image is read here
 * and uploaded to Meta's Files API by the adapter.
 */
async function metaImageInput(
    payload: HydratedJobPayload,
    requestPayload: ImageRequestPayload,
): Promise<MetaImageInput> {
    const options = (requestPayload.options ?? {}) as {
        tools?: { webSearch?: unknown; imageSearch?: unknown; shell?: unknown };
        reasoningStrength?: unknown;
        outputFormat?: unknown;
    };
    const images: { bytes: Uint8Array; contentType: string }[] = [];
    if (requestPayload.image) {
        try {
            const { bytes, contentType } = await readInputImage(
                requestPayload.image,
                payload.tenantId,
            );
            images.push({ bytes: new Uint8Array(bytes), contentType });
        } catch (err) {
            throw new MediaGenerationError(err instanceof Error ? err.message : String(err), {
                statusCode: 422,
            });
        }
    }
    return {
        prompt: requestPayload.prompt,
        ...(images.length ? { images } : {}),
        ...(requestPayload.config?.size ? { size: requestPayload.config.size } : {}),
        ...(options.reasoningStrength === 'low' || options.reasoningStrength === 'high'
            ? { reasoningStrength: options.reasoningStrength }
            : {}),
        ...(options.outputFormat === 'png' ||
        options.outputFormat === 'jpeg' ||
        options.outputFormat === 'webp'
            ? { outputFormat: options.outputFormat }
            : {}),
        tools: {
            webSearch: options.tools?.webSearch === true,
            imageSearch: options.tools?.imageSearch === true,
            shell: options.tools?.shell === true,
        },
        tenantId: payload.tenantId,
        userId: payload.userId,
    };
}

/**
 * Run an image job one step through the queued lifecycle when its provider is a
 * queued one (fal, Higgsfield): submit once, wait inline for up to the image budget
 * (60 s by default) — so a fast image still completes in the same invocation — then
 * park and resume on a callback or the backstop poll. Every other provider (Bedrock,
 * AI SDK) is synchronous and runs exactly as before.
 */
export async function processImageGenerationStep(
    payload: HydratedJobPayload,
    step: QueuedStepContext,
): Promise<ImageGenerationStep> {
    if (payload.provider === 'internal') {
        // A self-hosted model (diffusers-async on a SageMaker async endpoint).
        return processRuntimeImageStep(payload, step);
    }
    if (!QUEUED_IMAGE_PROVIDERS.has(payload.provider)) {
        return synchronousImageStep(payload, step);
    }
    const requestPayload = payload.requestPayload as ImageRequestPayload;
    const resolvedModel: ResolvedModel = await resolveModelReference(
        {
            providerId: payload.provider as ResolvedModel['providerId'],
            providerModelId: payload.providerModelId,
        },
        { tenantId: payload.tenantId, userId: payload.userId, correlationId: payload.jobId },
    );
    // Hugging Face resolves its own token after the invoke-time checks.
    const credentials = payload.provider === 'huggingface' ? undefined : await imageCredentials(payload);
    const adapter =
        payload.provider === 'huggingface'
            ? huggingFaceQueuedAdapter(resolvedModel, 'image', () => falImageInput(payload, requestPayload))
            : payload.provider === 'meta'
            ? metaImageQueuedAdapter(resolvedModel, credentials, () =>
                  metaImageInput(payload, requestPayload),
              )
            : payload.provider === 'higgsfield'
              ? higgsfieldQueuedAdapter(resolvedModel, credentials, 'image', async () => {
                    const extra = higgsfieldImageExtra(
                        resolvedModel.providerModelId,
                        requestPayload,
                    );
                    return {
                        kind: 'image' as const,
                        prompt: requestPayload.prompt,
                        // The source image was dropped here while the video
                        // path uploaded it, so image-to-image ran as text-to-image.
                        ...(await higgsfieldInputImage(payload, requestPayload, credentials)),
                        ...(Object.keys(extra).length > 0 ? { extra } : {}),
                    };
                })
              : falQueueEnabled(credentials)
                ? falQueuedAdapter(resolvedModel, credentials, 'image', () =>
                      falImageInput(payload, requestPayload),
                  )
                : null;
    if (!adapter) {
        // fal behind a custom endpoint speaks only the synchronous contract.
        return synchronousImageStep(payload, step);
    }
    const outcome = await runQueuedMedia(adapter, payload, 'image', step);
    if (outcome.state === 'pending') {
        return {
            outcome: 'pending',
            providerInvocations: outcome.providerInvocations,
            requeueDelaySeconds: outcome.requeueDelaySeconds,
        };
    }
    logger.info('Queued image generation completed', {
        jobId: payload.jobId,
        provider: payload.provider,
        imageCount: outcome.result.items.length,
    });
    return {
        outcome: 'done',
        generated: await storeGeneratedImageResult(payload, requestPayload, outcome.result),
        providerInvocations: outcome.providerInvocations,
    };
}

/**
 * Process an image generation job.
 *
 * 1. Build AI SDK model from payload
 * 2. Invoke provider to generate image
 * 3. Return result with media output references
 *
 * S3 upload is handled by the provider adapter or post-processing.
 * In V1, we store the base64/URL result from the provider directly.
 */
/**
 * A synchronous image provider (Bedrock, the AI SDK providers, fal behind a custom
 * endpoint) on the shared lifecycle: done on start, or a park and a later retry when
 * the provider refused for rate, instead of a failed job.
 */
async function synchronousImageStep(
    payload: HydratedJobPayload,
    step: QueuedStepContext,
): Promise<ImageGenerationStep> {
    const outcome = await runSynchronousTask(payload, step, {
        name: payload.provider,
        call: () => processImageGeneration(payload),
        throttled: providerThrottle,
        timeout: (pickups) =>
            new MediaGenerationError(
                `${payload.provider} refused the image generation for rate ${pickups} times in a row; ` +
                    'try again later',
                { statusCode: 429 },
            ),
    });
    return outcome.state === 'pending'
        ? { outcome: 'pending', providerInvocations: [], requeueDelaySeconds: outcome.requeueDelaySeconds }
        : { outcome: 'done', generated: outcome.output };
}

export async function processImageGeneration(
    payload: HydratedJobPayload,
): Promise<ImageGenerationResult> {
    logger.info('Starting image generation', {
        jobId: payload.jobId,
        modelId: payload.logicalModelId,
        provider: payload.provider,
    });

    const requestPayload = payload.requestPayload as {
        prompt: string;
        image?: { kind?: string; assetId?: string; accepts?: string[]; url?: string };
        options?: Record<string, unknown>;
        config?: { size?: string; quality?: string; style?: string; steps?: number };
    };

    // Resolve the REAL catalog entry rather than fabricating a minimal one.
    //
    // The fabricated model omitted `inferenceTypesSupported`, and that field is
    // what `toBedrockInvocationId` keys on to decide whether a model must be
    // invoked through a geo inference profile. Every Stability image endpoint is
    // INFERENCE_PROFILE-only, so the bare id was sent and Bedrock answered
    // "Invocation of model ID ... with on-demand throughput isn't supported" —
    // the catalog knew the answer and the fabrication threw it away. The invoke
    // path has always resolved properly; this makes the image path do the same,
    // which also means capabilities, modalities and region come from one source.
    const resolvedModel: ResolvedModel = await resolveModelReference(
        {
            providerId: payload.provider as ResolvedModel['providerId'],
            providerModelId: payload.providerModelId,
        },
        {
            tenantId: payload.tenantId,
            userId: payload.userId,
            // The job id is the correlation handle on this transport — there is no
            // request correlationId on a dequeued payload.
            correlationId: payload.jobId,
        },
    );

    try {
        // Non-Bedrock providers authenticate with a key held by the Integration
        // Service. This resolution was missing entirely: `toAiSdkModel` was called
        // with no credentials, so every fal or Fireworks image job failed with
        // "<provider> requires an API key from Integration Service" while the
        // synchronous `/invoke` path (which does resolve them) worked. Bedrock uses
        // the execution role and needs none.
        let credentials: ProviderCredentials | undefined;
        if (payload.provider !== 'bedrock') {
            const provider = await getProvider(payload.tenantId, payload.provider);
            if (!provider?.credentialRef) {
                throw new Error(
                    `Provider '${payload.provider}' has no credentialRef configured; ` +
                        'an inference provider must reference an Integration Service record',
                );
            }
            const resolved = await resolveProviderCredentials(
                provider.credentialRef,
                payload.tenantId,
            );
            credentials = resolved.credentials;
        }

        // fal's media endpoints are not OpenAI-compatible and are not in the AI
        // SDK's image surface at all, so they go through the dedicated adapter.
        // See infra/fal-media-adapter.ts for why the generic path cannot serve them.
        if (payload.provider === 'fal') {
            return await generateFalImageJob(payload, resolvedModel, credentials, requestPayload);
        }

        // Higgsfield is likewise not on the AI SDK image surface: it is an async
        // submit-and-poll generation API. Its adapter returns the SAME normalized
        // result shape as fal, so the storage/usage tail is shared.
        if (payload.provider === 'higgsfield') {
            return await generateHiggsfieldImageJob(
                payload,
                resolvedModel,
                credentials,
                requestPayload,
            );
        }

        // A real image model, not a language model behind a cast. See
        // toAiSdkImageModel for why the cast this replaces hid a runtime failure.
        const aiModel = toAiSdkImageModel(resolvedModel);

        // An image-TO-image endpoint (every Stability model in the catalog) needs
        // its source. Resolved here, at dequeue, for the same reason the invoke
        // path resolves here: a presigned URL minted at enqueue could expire in
        // the queue. Bedrock's image API takes bytes, not a URL, so the resolved
        // object is fetched and base64-encoded into providerOptions — the
        // per-endpoint field names differ, so `options` is merged last and wins.
        let sourceImageBase64: string | undefined;
        if (requestPayload.image?.kind === 'asset' && requestPayload.image.assetId) {
            const url = await resolveAssetUrl({
                assetId: requestPayload.image.assetId,
                mediaType: 'image',
                accepts: requestPayload.image.accepts,
                tenantId: payload.tenantId,
            });
            const response = await fetch(url);
            if (!response.ok) {
                throw new Error(
                    `Failed to fetch source image for asset ${requestPayload.image.assetId}: ` +
                        `${response.status}`,
                );
            }
            sourceImageBase64 = Buffer.from(await response.arrayBuffer()).toString('base64');
        } else if (requestPayload.image?.url) {
            // Caller-supplied, so untrusted: public addresses only, pinned, bounded.
            try {
                const downloaded = await safeDownload(requestPayload.image.url, {
                    maxBytes: UNTRUSTED_IMAGE_MAX_BYTES,
                    allowedContentTypes: UNTRUSTED_IMAGE_CONTENT_TYPES,
                    timeoutMs: UNTRUSTED_MEDIA_TIMEOUT_MS,
                });
                sourceImageBase64 = downloaded.bytes.toString('base64');
            } catch (error) {
                if (!(error instanceof SafeFetchError)) throw error;
                throw new Error(
                    error.code === 'HTTP_STATUS'
                        ? `Failed to fetch source image: ${error.upstreamStatus}`
                        : `Failed to fetch source image: ${error.message}`,
                );
            }
        }

        // Stability's image-to-image endpoints are not Titan-shaped, and the AI
        // SDK's Bedrock image surface can only speak Titan/Nova. Sending its body
        // to one of them fails with `Invalid field 'taskType'` — the endpoint
        // accepts only its own fields. The native adapter already encodes the
        // per-operation shape for all thirteen (probed against live Bedrock), so
        // edit operations go there and text-to-image stays on the SDK.
        const editSpec = stabilityEditSpec(resolvedModel.providerModelId);
        let generated: { base64: string }[];

        if (editSpec) {
            if (!sourceImageBase64) {
                throw new Error(
                    `'${resolvedModel.providerModelId}' transforms an existing image; ` +
                        'supply input.image as an asset reference or URL',
                );
            }
            const edit = await nativeImageEdit(
                resolvedModel,
                Buffer.from(sourceImageBase64, 'base64'),
                requestPayload.prompt,
            );
            if (!edit.imageBase64) {
                throw new Error(
                    `'${resolvedModel.providerModelId}' returned no image` +
                        (edit.finishReason ? ` (finish reason: ${edit.finishReason})` : ''),
                );
            }
            generated = [{ base64: edit.imageBase64 }];
        } else {
            const result = await generateImage({
                model: aiModel,
                prompt: requestPayload.prompt,
                size: requestPayload.config?.size as `${number}x${number}` | undefined,
                n: 1,
                // Bedrock's image endpoints name their source field differently per
                // family (`image`, `init_image`, ...). The resolved bytes go under the
                // common key and `options` is merged last so a caller can name the
                // exact field its endpoint wants without a code change here.
                ...(sourceImageBase64 || requestPayload.options
                    ? {
                          providerOptions: {
                              bedrock: {
                                  ...(sourceImageBase64 ? { image: sourceImageBase64 } : {}),
                                  ...(requestPayload.options ?? {}),
                              },
                          },
                      }
                    : {}),
            });
            generated = (result.images ?? []) as { base64: string }[];
        }

        // Offloaded to S3, never inlined. A generated PNG runs from hundreds of KB
        // to several MB, so writing the bytes into the job record puts them in the
        // DynamoDB UpdateExpression and the write fails with `Expression size has
        // exceeded the maximum allowed size`. That failure happens AFTER the
        // provider has generated and billed, and it leaves the job unable to reach
        // a terminal state, so it reads as "stuck in processing" until the deadline
        // sweeper fails it. Observed live on nova-canvas before this change; the fal
        // branch below already did it this way.
        const mediaOutputs: Record<string, unknown>[] = [];
        for (const [index, image] of generated.entries()) {
            const bytes = Buffer.from(image.base64, 'base64');
            const stored = await storeMediaArtifact(
                payload.tenantId,
                payload.jobId,
                `image-${index}.png`,
                bytes,
                'image/png',
                {
                    ...(payload.callerContext?.sessionId
                        ? { sessionId: payload.callerContext.sessionId }
                        : {}),
                    ...(payload.callerContext?.turnId
                        ? { turnId: payload.callerContext.turnId }
                        : {}),
                },
            );
            if (!stored) {
                // Losing the artifact is a failure, not a partial success: the
                // tenant is already billed and the bytes exist nowhere else. Fail
                // loudly rather than returning a result that describes an image the
                // platform dropped.
                throw new Error(
                    `Generated image ${index} could not be stored for job ${payload.jobId}: no output bucket configured`,
                );
            }
            mediaOutputs.push({
                index,
                s3Bucket: stored.bucket,
                s3Key: stored.key,
                s3Uri: `s3://${stored.bucket}/${stored.key}`,
                contentType: 'image/png',
                sizeBytes: bytes.length,
            });
        }

        logger.info('Image generation completed', {
            jobId: payload.jobId,
            imageCount: mediaOutputs.length,
        });

        // Per image, and per megapixel where the endpoint prices by area (the fal
        // FLUX family does), and per diffusion step where it prices by step
        // (Fireworks SDXL). The request's own size and step count are the billable
        // quantities and are knowable here; the response carries only bytes.
        const megapixels = megapixelsOfSize(requestPayload.config?.size);
        const steps = requestPayload.config?.steps;
        return {
            result: {
                imageCount: mediaOutputs.length,
                prompt: requestPayload.prompt,
            },
            mediaOutputs,
            usage: {
                images: mediaOutputs.length,
                ...(megapixels !== null ? { megapixels: megapixels * mediaOutputs.length } : {}),
                ...(typeof steps === 'number' && Number.isFinite(steps) && steps > 0
                    ? { inferenceSteps: steps * mediaOutputs.length }
                    : {}),
            },
        };
    } catch (error) {
        logger.error('Image generation failed', {
            jobId: payload.jobId,
            error: error instanceof Error ? error.message : String(error),
        });
        throw error;
    }
}

/**
 * Generate an image on fal, in the same result shape as the AI SDK path.
 *
 * fal publishes hosted URLs rather than inline bytes, so the artifact is fetched
 * and re-encoded: `mediaOutputs[].base64` is what the existing job consumers
 * read, and handing them a URL instead would be a silent contract change — and
 * would leave derived tenant media behind a public link.
 *
 * Billable quantities come from the RESPONSE where fal reports them (fal returns
 * the real output dimensions, which for several families differ from the
 * requested size) and fall back to the request otherwise. Measuring the response
 * matters because the FLUX family prices per megapixel of what it actually
 * produced.
 */
async function generateFalImageJob(
    payload: HydratedJobPayload,
    resolvedModel: ResolvedModel,
    credentials: ProviderCredentials | undefined,
    requestPayload: {
        prompt: string;
        image?: InputImageRef;
        options?: Record<string, unknown>;
        config?: { size?: string; quality?: string; style?: string; steps?: number };
    },
): Promise<ImageGenerationResult> {
    // Image-to-image on fal: `input.image` and `options` used to be dropped, so an
    // edit endpoint ran with no source and endpoint-specific fields never arrived.
    // The source is read here (fal cannot fetch a cookie-gated asset URL) and sent as
    // a data URI, which fal accepts on every `image_url` field.
    let imageUrl: string | undefined;
    if (requestPayload.image) {
        try {
            const { bytes, contentType } = await readInputImage(
                requestPayload.image,
                payload.tenantId,
            );
            imageUrl = toDataUri(bytes, contentType);
        } catch (err) {
            throw new MediaGenerationError(err instanceof Error ? err.message : String(err), {
                statusCode: 422,
            });
        }
    }
    const result = await generateFalMedia(resolvedModel, credentials, {
        kind: 'image',
        prompt: requestPayload.prompt,
        ...(imageUrl ? { imageUrl } : {}),
        ...(requestPayload.config?.size ? { size: requestPayload.config.size } : {}),
        ...(typeof requestPayload.config?.steps === 'number'
            ? { steps: requestPayload.config.steps }
            : {}),
        ...(requestPayload.options ? { extra: requestPayload.options } : {}),
    });

    logger.info('fal image generation completed', {
        jobId: payload.jobId,
        imageCount: result.items.length,
    });

    return storeGeneratedImageResult(payload, requestPayload, result);
}

/**
 * Generate an image on a Higgsfield endpoint.
 *
 * Mirrors {@link generateFalImageJob}: Higgsfield is not on the AI SDK image
 * surface either, and its adapter returns the same normalized
 * {@link MediaGenerationResult}, so the two share the storage/usage tail in
 * {@link storeGeneratedImageResult}. Only the prompt is sent: Higgsfield endpoints
 * reject unknown keys, and their size field name differs per endpoint, so a caller
 * that needs a specific resolution supplies it through the adapter's `extra` — this
 * generation route does not guess one.
 */
async function generateHiggsfieldImageJob(
    payload: HydratedJobPayload,
    resolvedModel: ResolvedModel,
    credentials: ProviderCredentials | undefined,
    requestPayload: {
        prompt: string;
        options?: Record<string, unknown>;
        config?: { size?: string; quality?: string; style?: string; steps?: number };
    },
): Promise<ImageGenerationResult> {
    const extra = higgsfieldImageExtra(resolvedModel.providerModelId, requestPayload);
    const result = await generateHiggsfieldMedia(resolvedModel, credentials, {
        kind: 'image',
        prompt: requestPayload.prompt,
        ...(Object.keys(extra).length > 0 ? { extra } : {}),
        // Idempotency-Key makes an ambiguous-timeout retry safe rather than a
        // duplicate paid generation; the job id is the natural stable key.
        idempotencyKey: payload.jobId,
    });

    logger.info('Higgsfield image generation completed', {
        jobId: payload.jobId,
        imageCount: result.items.length,
    });

    return storeGeneratedImageResult(payload, requestPayload, result);
}

/**
 * Translate the generic image request into a Higgsfield endpoint's own fields.
 *
 * Higgsfield image endpoints take no pixel size: each takes `aspect_ratio` from
 * its own enum (declared per endpoint in `sync-higgsfield.ts`). `config.size` is
 * therefore mapped to the nearest declared ratio — previously it was dropped and
 * the endpoint default applied (a 1024×1024 request came back 1536×1152 on a test deployment).
 * `config.steps/quality/style` have no Higgsfield equivalent on any curated
 * endpoint and are logged rather than sent, since unknown keys are a 422. Caller
 * `options` are merged last and win, the same escape hatch the fal path offers.
 */
export function higgsfieldImageExtra(
    endpoint: string,
    requestPayload: {
        options?: Record<string, unknown>;
        config?: { size?: string; quality?: string; style?: string; steps?: number };
    },
): Record<string, unknown> {
    const extra: Record<string, unknown> = {};
    const size = requestPayload.config?.size ? parseSize(requestPayload.config.size) : null;
    if (size) {
        const ratio = nearestAspectRatio(size.width, size.height, aspectRatiosFor(endpoint));
        if (ratio) extra.aspect_ratio = ratio;
    }
    const ignored = (['steps', 'quality', 'style'] as const).filter(
        (k) => requestPayload.config?.[k] !== undefined,
    );
    if (ignored.length > 0) {
        logger.info('Higgsfield endpoint has no equivalent for requested image config; not sent', {
            endpoint,
            ignored,
        });
    }
    return { ...extra, ...(requestPayload.options ?? {}) };
}

/**
 * Store a normalized media result's images to S3 and compute billable quantities.
 *
 * Shared by the fal and Higgsfield image jobs: both return hosted-URL results in
 * the same {@link MediaGenerationResult} shape, so persistence, sizing and usage
 * accounting are identical once the bytes are in hand. Extracted so a change to
 * how images are stored (or how megapixels are counted) cannot drift between the
 * two providers.
 *
 * Billable quantities come from the RESPONSE where the provider reports the real
 * output dimensions (several families round to a supported size) and fall back to
 * the requested size otherwise, because per-megapixel families price on what was
 * actually produced.
 */
async function storeGeneratedImageResult(
    payload: HydratedJobPayload,
    requestPayload: {
        prompt: string;
        config?: { size?: string; quality?: string; style?: string; steps?: number };
    },
    result: MediaGenerationResult,
): Promise<ImageGenerationResult> {
    const mediaOutputs: Record<string, unknown>[] = [];
    let megapixelsFromResponse = 0;
    for (const [index, item] of result.items.entries()) {
        // Provider-returned URL: fetched only from that provider's artifact hosts.
        const artifact = await fetchFalArtifact(item.url, {
            provider: payload.provider,
            extraHosts: result.extraArtifactHosts,
        });
        // Offloaded to S3 rather than inlined as base64: a generated image can
        // exceed DynamoDB's item limit on its own, and the audio/video paths proved
        // that an inline artifact makes a successful generation unpersistable.
        // From the provider's Content-Type: Muse Image returns WebP by default, and a
        // WebP stored as `.png` disagrees with itself when the asset is ingested.
        const type = (artifact.contentType ?? item.contentType ?? 'image/png').toLowerCase();
        const extension =
            type.includes('jpeg') || type.includes('jpg')
                ? 'jpg'
                : type.includes('webp')
                  ? 'webp'
                  : 'png';
        const stored = await storeMediaArtifact(
            payload.tenantId,
            payload.jobId,
            `image-${index}.${extension}`,
            artifact.bytes,
            artifact.contentType ?? item.contentType,
            {
                ...(payload.callerContext?.sessionId
                    ? { sessionId: payload.callerContext.sessionId }
                    : {}),
                ...(payload.callerContext?.turnId ? { turnId: payload.callerContext.turnId } : {}),
            },
        );
        // The provider's reported size, else the size read from the bytes we just
        // stored. Higgsfield reports none, and falling back to the REQUESTED size
        // billed 1.05 MP for a 1.77 MP image on a test deployment — the endpoint does not
        // honour pixel sizes, so the request is not evidence of what was produced.
        const measured =
            item.width !== null && item.height !== null
                ? { width: item.width, height: item.height }
                : imageDimensions(artifact.bytes);
        mediaOutputs.push({
            index,
            ...(stored
                ? {
                      s3Bucket: stored.bucket,
                      s3Key: stored.key,
                      s3Uri: `s3://${stored.bucket}/${stored.key}`,
                  }
                : {}),
            contentType: artifact.contentType ?? item.contentType,
            ...(measured ? { width: measured.width, height: measured.height } : {}),
            sizeBytes: artifact.bytes.length,
            // A data URI is the image itself, not a location — never recorded (it
            // would put the whole image in the job record).
            ...(item.url.startsWith('data:') ? {} : { providerUrl: item.url }),
        });
        if (measured) {
            megapixelsFromResponse += (measured.width * measured.height) / 1_000_000;
        }
    }

    const requestedMegapixels = megapixelsOfSize(requestPayload.config?.size);
    const megapixels =
        megapixelsFromResponse > 0
            ? megapixelsFromResponse
            : requestedMegapixels !== null
              ? requestedMegapixels * mediaOutputs.length
              : null;
    const steps = requestPayload.config?.steps;

    return {
        result: {
            imageCount: mediaOutputs.length,
            prompt: requestPayload.prompt,
            ...result.metadata,
        },
        mediaOutputs,
        usage: {
            images: mediaOutputs.length,
            ...(megapixels !== null ? { megapixels } : {}),
            ...(typeof steps === 'number' && Number.isFinite(steps) && steps > 0
                ? { inferenceSteps: steps * mediaOutputs.length }
                : {}),
        },
    };
}
