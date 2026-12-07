/**
 * Provider adapters for {@link runQueuedMedia}: one small object per provider that
 * knows how to start, read and cancel a generation. Built per job (they close over
 * the resolved model, the tenant's credentials and the job's input).
 */

import {
    cancelFalMediaRequest,
    pollFalMediaRequest,
    submitFalMediaRequest,
    type FalMediaInput,
    type GeneratedMediaKind,
} from '../../infra/fal-media-adapter.js';
import {
    cancelHiggsfieldRequest,
    checkHiggsfieldRequest,
    submitHiggsfieldRequest,
    type HiggsfieldMediaInput,
} from '../../infra/higgsfield-media-adapter.js';
import {
    cancelMetaImage,
    checkMetaImage,
    submitMetaImage,
    type MetaImageInput,
} from '../../infra/meta-image-adapter.js';
import {
    getAsyncInvoke,
    readAsyncOutputMedia,
    startAsyncInvoke,
} from '../../infra/bedrock-async-invoke.js';
import { MediaGenerationError } from '../../infra/fal-media-adapter.js';
import { isThrottlingError } from '../../infra/aws-errors.js';
import type { ProviderCredentials, ResolvedModel } from '../../domain/models.js';
import type { QueuedMediaAdapter, QueuedMediaHandle } from './queued-media.js';

export const FAL_QUEUE_ITEM_ID = 'fal-queue';
export const HIGGSFIELD_QUEUE_ITEM_ID = 'higgsfield-queue';
export const META_IMAGE_ITEM_ID = 'meta-image-background';
export const BEDROCK_VIDEO_ITEM_ID = 'bedrock-async-invoke';

/**
 * fal's queue: submit with `fal_webhook` (fal signs its deliveries), poll
 * `status_url`, fetch `response_url`.
 *
 * `buildInput` runs on the submit pickup only — a source image is read from S3 and
 * base64-encoded, which later pickups (that only read status) must not repeat.
 */
export function falQueuedAdapter(
    resolvedModel: ResolvedModel,
    credentials: ProviderCredentials | undefined,
    kind: GeneratedMediaKind,
    buildInput: () => Promise<FalMediaInput>,
): QueuedMediaAdapter {
    return {
        itemId: FAL_QUEUE_ITEM_ID,
        webhook: 'fal',
        backoff: { startMs: 1_000, maxMs: 5_000, growth: 1.5 },
        async start({ webhookUrl }) {
            const handle = await submitFalMediaRequest(
                resolvedModel,
                credentials,
                await buildInput(),
                webhookUrl,
            );
            return { state: 'queued', handle };
        },
        async check(handle: QueuedMediaHandle) {
            const read = await pollFalMediaRequest(
                credentials,
                {
                    requestId: handle.requestId,
                    statusUrl: handle.statusUrl,
                    responseUrl: handle.responseUrl ?? '',
                },
                kind,
            );
            return read.state === 'done'
                ? { state: 'done', result: read.result }
                : { state: 'pending', status: read.queueStatus };
        },
        async cancel(handle) {
            await cancelFalMediaRequest(credentials, {
                requestId: handle.requestId,
                statusUrl: handle.statusUrl,
                responseUrl: handle.responseUrl ?? '',
                cancelUrl: handle.cancelUrl ?? null,
            });
        },
    };
}

/**
 * Higgsfield: always asynchronous (there is no synchronous endpoint, images
 * included). `hf_webhook` deliveries are unsigned, so the callback is URL-only.
 * The job id is the `Idempotency-Key`, and because Higgsfield's key also covers the
 * webhook URL, the step reuses the same callback on a retried submit.
 */
export function higgsfieldQueuedAdapter(
    resolvedModel: ResolvedModel,
    credentials: ProviderCredentials | undefined,
    kind: GeneratedMediaKind,
    buildInput: () => Promise<HiggsfieldMediaInput>,
): QueuedMediaAdapter {
    return {
        itemId: HIGGSFIELD_QUEUE_ITEM_ID,
        webhook: 'higgsfield',
        // Higgsfield's polling guidance: start at 2 s, ×1.5, cap 10 s, with jitter.
        backoff: { startMs: 2_000, maxMs: 10_000, growth: 1.5 },
        async start({ webhookUrl, idempotencyKey }) {
            const submission = await submitHiggsfieldRequest(resolvedModel, credentials, {
                ...(await buildInput()),
                kind,
                idempotencyKey,
                ...(webhookUrl ? { webhookUrl } : {}),
            });
            return {
                state: 'queued',
                handle: {
                    requestId: submission.requestId,
                    statusUrl: submission.statusUrl,
                    cancelUrl: submission.cancelUrl,
                    trustedOrigin: submission.trustedOrigin,
                },
            };
        },
        async check(handle) {
            const read = await checkHiggsfieldRequest(
                {
                    requestId: handle.requestId,
                    statusUrl: handle.statusUrl,
                    cancelUrl: handle.cancelUrl ?? null,
                    trustedOrigin: handle.trustedOrigin ?? new URL(handle.statusUrl).origin,
                },
                credentials,
                kind,
            );
            return read;
        },
        async cancel(handle) {
            await cancelHiggsfieldRequest(
                {
                    requestId: handle.requestId,
                    statusUrl: handle.statusUrl,
                    cancelUrl: handle.cancelUrl ?? null,
                    trustedOrigin: handle.trustedOrigin ?? new URL(handle.statusUrl).origin,
                },
                credentials,
            );
        },
    };
}

/**
 * Meta Muse Image in Responses-API background mode. Meta has no webhooks, so the job
 * is woken only by the backstop poll; the 60 s inline window finishes most images in
 * the same invocation anyway.
 */
export function metaImageQueuedAdapter(
    resolvedModel: ResolvedModel,
    credentials: ProviderCredentials | undefined,
    buildInput: () => Promise<MetaImageInput>,
): QueuedMediaAdapter {
    let outputFormat: string | undefined;
    return {
        itemId: META_IMAGE_ITEM_ID,
        webhook: 'none',
        backoff: { startMs: 2_000, maxMs: 8_000, growth: 1.5 },
        async start() {
            const input = await buildInput();
            outputFormat = input.outputFormat;
            const handle = await submitMetaImage(resolvedModel, credentials, input);
            return { state: 'queued', handle };
        },
        async check(handle) {
            return checkMetaImage(
                credentials,
                {
                    requestId: handle.requestId,
                    statusUrl: handle.statusUrl,
                    cancelUrl: handle.cancelUrl ?? '',
                },
                outputFormat,
            );
        },
        async cancel(handle) {
            await cancelMetaImage(credentials, {
                requestId: handle.requestId,
                statusUrl: handle.statusUrl,
                cancelUrl: handle.cancelUrl ?? `${handle.statusUrl}/cancel`,
            });
        },
    };
}

/**
 * Bedrock video (nova-reel) through `StartAsyncInvoke`, which writes the clip to S3.
 *
 * Bedrock publishes no completion event and takes no webhook, so the job is woken by
 * the backstop poll. The start carries the job id as `clientRequestToken`, so a
 * redelivered start returns the same invocation rather than a second paid one; and
 * the invocation ARN is saved on the job the moment Bedrock accepts, as for every
 * queued provider. (This path used to poll inside one invocation for up to 11
 * minutes with nothing saved, so a worker lost mid-poll started a second video.)
 *
 * No cancel: bedrock-runtime has no operation to stop an async invocation.
 */
export function bedrockVideoQueuedAdapter(args: {
    region: string;
    modelId: string;
    tenantId: string;
    jobId: string;
    /** Built on the submit pickup only. */
    buildInput: () => Record<string, unknown>;
    durationSeconds: number;
}): QueuedMediaAdapter {
    return {
        itemId: BEDROCK_VIDEO_ITEM_ID,
        webhook: 'none',
        // A clip takes minutes; Bedrock's GetAsyncInvoke quota is low, so read slowly.
        backoff: { startMs: 5_000, maxMs: 15_000, growth: 1.5 },
        async start({ idempotencyKey }) {
            const started = await startBedrockVideo({
                region: args.region,
                modelId: args.modelId,
                modelInput: args.buildInput(),
                tenantId: args.tenantId,
                jobId: args.jobId,
                purpose: 'video',
                clientRequestToken: idempotencyKey,
            });
            return {
                state: 'queued',
                handle: {
                    requestId: started.invocationArn,
                    // Bedrock is addressed by ARN, not a URL; the output prefix rides
                    // where an HTTP provider keeps its result URL.
                    statusUrl: '',
                    responseUrl: started.outputS3Uri,
                },
            };
        },
        async check(handle) {
            let state;
            try {
                state = await getAsyncInvoke(args.region, handle.requestId);
            } catch (error) {
                throw new MediaGenerationError(
                    `Bedrock GetAsyncInvoke failed: ${error instanceof Error ? error.message : String(error)}`,
                    { retryable: true, throttled: isThrottlingError(error) },
                );
            }
            if (state.status === 'InProgress') return { state: 'pending', status: 'InProgress' };
            if (state.status === 'Failed') {
                throw new MediaGenerationError(
                    `Bedrock video generation failed: ${state.failureMessage ?? 'no reason reported'}`,
                    { statusCode: 502 },
                );
            }
            const output = await readAsyncOutputMedia(
                state.outputS3Uri ?? handle.responseUrl ?? '',
                ['.mp4'],
            );
            // Bedrock writes the clip with no Content-Type (S3 reports
            // octet-stream); the requested extension is the reliable signal.
            const reported = output.contentType;
            const contentType =
                reported && !/^(application|binary)\/octet-stream$/.test(reported)
                    ? reported
                    : 'video/mp4';
            return {
                state: 'done',
                result: {
                    kind: 'video',
                    items: [
                        {
                            // In memory only: the storage step decodes it into the
                            // media artifact layout and records no provider URL.
                            url: `data:${contentType};base64,${Buffer.from(output.bytes).toString('base64')}`,
                            contentType,
                            width: null,
                            height: null,
                            durationSeconds: args.durationSeconds,
                            sizeBytes: output.bytes.length,
                        },
                    ],
                    metadata: { invocationArn: handle.requestId },
                },
            };
        },
    };
}

/**
 * Start a Bedrock video invocation, retrying the transient refusal nova-reel gives.
 *
 * nova-reel intermittently rejects a request it accepts moments later with "Bedrock
 * is unable to process your request." (byte-identical payloads minutes apart, one
 * failing and one succeeding). A failed start creates no invocation and bills
 * nothing, and the idempotency token covers an ambiguous one, so up to three
 * attempts ~15 s apart are safe. Throttling is not retried here: it parks the job
 * as throttled and the next pickup tries again.
 */
async function startBedrockVideo(
    params: Parameters<typeof startAsyncInvoke>[0],
): Promise<{ invocationArn: string; outputS3Uri: string }> {
    const MAX_ATTEMPTS = 3;
    let lastError: unknown;
    for (let attempt = 1; attempt <= MAX_ATTEMPTS; attempt += 1) {
        try {
            return await startAsyncInvoke(params);
        } catch (error) {
            if (isThrottlingError(error)) {
                throw new MediaGenerationError(
                    `Bedrock is throttling video starts: ${error instanceof Error ? error.message : String(error)}`,
                    { statusCode: 429, throttled: true, retryable: true },
                );
            }
            lastError = error;
            if (attempt < MAX_ATTEMPTS) await bedrockStartSleep(5_000 * attempt);
        }
    }
    const name = lastError instanceof Error ? lastError.name : 'UnknownError';
    const message = lastError instanceof Error ? lastError.message : String(lastError);
    throw new MediaGenerationError(
        `Bedrock refused the video request ${MAX_ATTEMPTS} times (${name}): ${message}`,
        { statusCode: 502 },
    );
}

let bedrockStartSleep = (ms: number) => new Promise<void>((resolve) => setTimeout(resolve, ms));
/** Visible for testing. */
export function _setBedrockStartSleep(fn: ((ms: number) => Promise<void>) | undefined): void {
    bedrockStartSleep = fn ?? ((ms) => new Promise<void>((resolve) => setTimeout(resolve, ms)));
}
