/**
 * The Hugging Face queued media adapter: image, video and text-to-speech through the
 * router.
 *
 * `start` runs the invoke-time checks, submits once and returns either the result or a
 * durable handle under the router, which the step persists before it returns. `check`
 * re-runs the checks (an allowlist change refuses the next poll, too) and reads the status
 * once. There is no webhook: the router publishes none. Outputs are returned as URLs (or a
 * data URI for bytes); the generators download them with no credentials, admitted only by
 * `PROVIDER_ARTIFACT_HOSTS['huggingface:<downstream>']`.
 */

import {
    buildFalMediaBody,
    normalizeFalMedia,
    type FalMediaInput,
    type GeneratedMediaKind,
    type MediaGenerationResult,
} from '../../infra/fal-media-adapter.js';
import {
    outputUrls,
    poll,
    routerKind,
    submit,
    type RouterHandle,
    type RouterResponse,
} from '../../infra/huggingface-transport.js';
import {
    huggingFaceCall,
    HuggingFaceMediaError,
    toHuggingFaceMediaError,
    type HuggingFaceCall,
} from '../../application/huggingface-invocation.js';
import type { ResolvedModel } from '../../domain/models.js';
import type { QueuedMediaAdapter, QueuedMediaHandle } from './queued-media.js';

export const HUGGINGFACE_QUEUE_ITEM_ID = 'huggingface-router';

/** `QueuedMediaHandle` has no kind field; the router kind rides on `trustedOrigin`. */
const KIND_PREFIX = 'hf-router:';

export function toQueuedHandle(handle: RouterHandle): QueuedMediaHandle {
    return {
        requestId: handle.requestId,
        statusUrl: handle.statusUrl ?? handle.resultUrl,
        responseUrl: handle.resultUrl,
        trustedOrigin: `${KIND_PREFIX}${handle.kind}`,
    };
}

export function fromQueuedHandle(handle: QueuedMediaHandle): RouterHandle {
    const kind = handle.trustedOrigin?.startsWith(KIND_PREFIX)
        ? handle.trustedOrigin.slice(KIND_PREFIX.length)
        : '';
    if (kind !== 'fal-queue' && kind !== 'replicate' && kind !== 'wavespeed') {
        throw new HuggingFaceMediaError('the stored Hugging Face handle is not readable', 'PROVIDER_INCOMPLETE_RESPONSE');
    }
    return {
        kind,
        requestId: handle.requestId,
        statusUrl: kind === 'fal-queue' ? handle.statusUrl : null,
        resultUrl: handle.responseUrl ?? handle.statusUrl,
    };
}

/** Arguments for the library's helpers, for downstreams whose body it builds. */
function libraryArgs(input: FalMediaInput): Record<string, unknown> {
    const { prompt, imageUrl, kind: _kind, extra } = input as FalMediaInput & { extra?: Record<string, unknown> };
    return {
        inputs: prompt ?? '',
        ...(imageUrl ? { image: imageUrl, image_url: imageUrl } : {}),
        ...(extra ?? {}),
    };
}

/** Turn a finished router answer into the generators' result shape. */
export function toMediaResult(
    call: HuggingFaceCall,
    kind: GeneratedMediaKind,
    response: RouterResponse,
): MediaGenerationResult {
    const extraArtifactHosts = call.artifactHosts;
    if (response.kind === 'bytes') {
        const contentType = response.contentType || null;
        const url = `data:${contentType ?? 'application/octet-stream'};base64,${Buffer.from(response.bytes).toString('base64')}`;
        return {
            kind,
            items: [{ url, contentType, width: null, height: null, durationSeconds: null, sizeBytes: response.bytes.byteLength }],
            metadata: { downstream: call.spec.downstream },
            extraArtifactHosts,
        };
    }
    const rk = routerKind(call.spec);
    if (rk === 'fal-queue') {
        const normalized = normalizeFalMedia(kind, (response.body ?? {}) as Record<string, unknown>);
        if (normalized.items.length > 0) return { ...normalized, extraArtifactHosts };
    }
    const urls = outputUrls(rk, response.body);
    if (urls.length === 0) {
        // Accepted, finished, and no output: never resubmitted.
        throw new HuggingFaceMediaError(
            `Hugging Face (${call.spec.downstream}) finished without an output`,
            'PROVIDER_INCOMPLETE_RESPONSE',
        );
    }
    return {
        kind,
        items: urls.map((url) => ({ url, contentType: null, width: null, height: null, durationSeconds: null, sizeBytes: null })),
        metadata: { downstream: call.spec.downstream },
        extraArtifactHosts,
    };
}

export function huggingFaceQueuedAdapter(
    resolvedModel: ResolvedModel,
    kind: GeneratedMediaKind,
    buildInput: () => Promise<FalMediaInput>,
    deps: { call?: typeof huggingFaceCall; fetchImpl?: typeof fetch } = {},
): QueuedMediaAdapter {
    const getCall = () => (deps.call ?? huggingFaceCall)(resolvedModel);
    return {
        itemId: HUGGINGFACE_QUEUE_ITEM_ID,
        webhook: 'none',
        backoff: { startMs: 2_000, maxMs: 10_000, growth: 1.5 },
        async start() {
            const call = await getCall();
            const input = await buildInput();
            try {
                const fal = call.spec.downstream === 'fal-ai';
                const out = await submit(
                    call.spec,
                    fal ? {} : libraryArgs(input),
                    call.creds,
                    deps.fetchImpl,
                    fal ? buildFalMediaBody(input) : undefined,
                );
                return out.state === 'queued'
                    ? { state: 'queued', handle: toQueuedHandle(out.handle) }
                    : { state: 'done', result: toMediaResult(call, kind, out.response) };
            } catch (error) {
                throw toHuggingFaceMediaError(error);
            }
        },
        async check(handle) {
            const call = await getCall();
            try {
                const read = await poll(fromQueuedHandle(handle), call.creds, deps.fetchImpl);
                return read.state === 'pending'
                    ? { state: 'pending', status: read.status }
                    : { state: 'done', result: toMediaResult(call, kind, read.response) };
            } catch (error) {
                throw toHuggingFaceMediaError(error);
            }
        },
    };
}
