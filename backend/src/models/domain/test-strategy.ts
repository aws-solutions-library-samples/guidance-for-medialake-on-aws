/**
 * Which smoke tests a model supports — the single source of truth.
 *
 * Pure TypeScript. Computed server-side and published on every catalog row as
 * `supportedTestTypes`, so the UI picks from what the service will actually
 * run instead of re-deriving the rules and drifting out of sync (the earlier
 * duplicated derivation is exactly why a Bedrock-hosted Pegasus was offered a
 * `chat` test it could never pass).
 *
 */

import { classifyBedrockModel, contextWindowVariantBase } from './bedrock-families.js';
import { MODEL_ACCESS_HINT, type ModelAccess } from './models.js';

/** A test the service knows how to run against a model. */
export type ModelTestType =
    | 'chat'
    | 'multimodal'
    | 'embed'
    | 'transcribe'
    | 'video-analyze'
    | 'image-generate'
    | 'image-edit'
    | 'rerank'
    /** Text-to-speech / sound effects — a short prompt, audio out (ElevenLabs). */
    | 'audio-generate';

/** Tests that cannot run without a referenced asset. */
export const TEST_TYPES_NEEDING_MEDIA: readonly ModelTestType[] = [
    'multimodal',
    'transcribe',
    'video-analyze',
    'image-edit',
];

/** Modality names that mean "audio" across providers (Bedrock says `speech`). */
const AUDIO_MODALITIES = ['audio', 'speech'];

/** Does this test type require media? */
export function needsMedia(testType: ModelTestType): boolean {
    return TEST_TYPES_NEEDING_MEDIA.includes(testType);
}

/**
 * The test types a model plausibly supports, most specific first.
 *
 * For Bedrock the family classifier decides: one `InvokeModel` endpoint fronts
 * many incompatible schemas, and the modality pair alone cannot tell a
 * text-to-image generator from an image-to-image upscaler, a chat model from a
 * reranker, or a synchronous model from a bidirectional-stream-only one.
 */
export function deriveTestTypes(model: {
    providerId: string;
    providerModelId?: string;
    inputModalities: string[];
    outputModalities: string[];
}): ModelTestType[] {
    const inp = model.inputModalities.map((m) => m.toLowerCase());
    const out = model.outputModalities.map((m) => m.toLowerCase());

    if (model.providerId === 'bedrock' && model.providerModelId) {
        const strategy = classifyBedrockModel({
            providerModelId: model.providerModelId,
            inputModalities: model.inputModalities,
            outputModalities: model.outputModalities,
        });
        switch (strategy) {
            case 'native-embed':
            case 'ai-sdk-embed':
                return ['embed'];
            case 'native-rerank':
                return ['rerank'];
            case 'native-image-edit':
            case 'sync-budget-exceeded':
                return ['image-edit'];
            case 'image-generate':
                return ['image-generate'];
            case 'native-pegasus':
                return ['video-analyze'];
            // Variant / bidirectional / async models are refused by the
            // preflight before a test type matters; offer the nominal type so
            // the picker still has a value to render.
            case 'bidirectional-only':
                return ['transcribe'];
            case 'async-video-only':
                return ['image-generate'];
            case 'not-invocable-variant':
            case 'ai-sdk-chat':
            default:
                break;
        }
    }

    // TwelveLabs serves two kinds of model: Pegasus analyses video, Marengo embeds.
    if (model.providerId === 'twelvelabs') {
        return out.includes('embedding') ? ['embed'] : ['video-analyze'];
    }

    // ElevenLabs text-to-audio (TTS, sound effects, music) is its own surface:
    // the generic modality rules below would fall through to `chat`, which an
    // audio model can never pass. Music is offered nominally and then refused by
    // testBlockReason (it cannot finish inside a synchronous request).
    if (
        model.providerId === 'elevenlabs' &&
        inp.includes('text') &&
        out.some((m) => AUDIO_MODALITIES.includes(m))
    ) {
        return ['audio-generate'];
    }

    if (out.includes('embedding')) return ['embed'];

    const types: ModelTestType[] = [];
    if (inp.some((m) => AUDIO_MODALITIES.includes(m)) && out.includes('text')) {
        types.push('transcribe');
    }
    if (out.includes('image')) types.push('image-generate');
    if (out.includes('text') && inp.some((m) => ['image', 'video', 'document'].includes(m))) {
        types.push('multimodal');
    }
    if (out.includes('text') && inp.includes('text')) types.push('chat');
    if (types.length === 0) types.push('chat');
    return types;
}

/**
 * Pick the default test type: the most specific supported type that is
 * actually runnable with what the caller sent.
 *
 * Without media, a multimodal-first model still defaults to plain chat rather
 * than failing MEDIA_REQUIRED on its own default.
 */
export function pickDefaultTestType(
    supported: ModelTestType[],
    hasMedia: boolean,
): ModelTestType {
    if (hasMedia) {
        return supported.find((t) => needsMedia(t)) ?? supported[0];
    }
    return supported.find((t) => !needsMedia(t)) ?? supported[0];
}

/** Why a model cannot be smoke-tested synchronously at all. */
export interface TestBlockReason {
    code: string;
    message: string;
    hint: string;
}

/**
 * Why a synchronous test of this model is impossible, or null when it is testable.
 *
 * Computed from catalog data alone (no provider call), so it serves two callers:
 * the test route refuses the invocation, and the catalog query publishes it on
 * every row so the UI can explain the situation BEFORE asking the user to pick
 * an asset. Nova Sonic is the motivating case — it takes audio, so the dialog
 * demanded an audio asset before revealing that a request/response test can
 * never exercise a bidirectional stream.
 */
export function testBlockReason(model: {
    providerId: string;
    providerModelId: string;
    inputModalities: string[];
    outputModalities: string[];
    inferenceTypesSupported?: string[];
    /** Catalog-declared reason the integration cannot invoke this model. */
    unsupportedReason?: string;
    /** Provider entitlement; absent means enabled (see `ProviderModel.access`). */
    access?: ModelAccess;
}): TestBlockReason | null {
    // A model the integration registers but cannot invoke (ElevenLabs voice
    // changer / voice design / realtime) is refused here with the same code the
    // invoke and job paths use, instead of being sent to the provider to fail
    // with an opaque 400.
    if (model.unsupportedReason) {
        return {
            code: 'MODEL_NOT_INVOCABLE',
            message: `'${model.providerModelId}' is not supported yet: ${model.unsupportedReason}`,
            hint: 'It stays in the catalog so policy can govern it, but Media Lake cannot invoke it. Pick a supported model instead.',
        };
    }

    // Callable by Media Lake, but the provider has not entitled this account to it.
    // The same code the invoke and job paths refuse with, and a hint that points at
    // the provider's console — where this is fixed — rather than at another model.
    if (model.access === 'request_access') {
        return {
            code: 'MODEL_ACCESS_REQUIRED',
            message: `'${model.providerModelId}' is listed by ${model.providerId}, but this provider account has not been granted access to it`,
            hint: MODEL_ACCESS_HINT,
        };
    }

    // Every AudioShake model runs as an asynchronous task — submitted, then polled
    // or woken by a webhook — which no synchronous request can wait out, and each
    // target is billed in credits the moment it is processed. Refused rather than
    // started, so an admin's "does it work" click does not spend credits on a run
    // nobody can see finish.
    if (model.providerId === 'audioshake') {
        return {
            code: 'ASYNC_ONLY',
            message: `'${model.providerModelId}' runs as an asynchronous AudioShake task, not a synchronous request`,
            hint: 'Run it from a pipeline (async job). A direct test cannot wait for the task, and every AudioShake run is billed in credits.',
        };
    }

    if (model.providerId === 'elevenlabs' && /^music_/i.test(model.providerModelId)) {
        return {
            code: 'EXCEEDS_SYNC_BUDGET',
            message: `'${model.providerModelId}' composes music, which takes longer than the 29s synchronous request limit`,
            hint: 'Run it from a pipeline, where generation executes asynchronously. A direct test is refused rather than started, because an abandoned generation is still billed.',
        };
    }

    if (model.providerId !== 'bedrock') return null;

    const strategy = classifyBedrockModel({
        providerModelId: model.providerModelId,
        inputModalities: model.inputModalities,
        outputModalities: model.outputModalities,
    });

    switch (strategy) {
        case 'not-invocable-variant': {
            const base = contextWindowVariantBase(model.providerModelId);
            return {
                code: 'NOT_ON_DEMAND',
                message: `'${model.providerModelId}' is a provisioned-throughput variant id — it has no on-demand endpoint to test`,
                hint: base
                    ? `Test the base model '${base}' instead, or provision throughput for this variant.`
                    : 'Provision throughput for this variant to invoke it.',
            };
        }
        case 'bidirectional-only':
            return {
                code: 'BIDIRECTIONAL_ONLY',
                message: `'${model.providerModelId}' is a speech-to-speech model reached only through InvokeModelWithBidirectionalStream`,
                hint: 'Request/response testing cannot exercise a bidirectional stream. Use it through a realtime voice pipeline instead.',
            };
        case 'async-video-only':
            return {
                code: 'ASYNC_ONLY',
                message: `'${model.providerModelId}' generates video through StartAsyncInvoke, not a synchronous request`,
                hint: 'Run it from a pipeline (async job) — a direct test cannot wait for video generation to finish.',
            };
        case 'sync-budget-exceeded':
            return {
                code: 'EXCEEDS_SYNC_BUDGET',
                message: `'${model.providerModelId}' takes longer than the 29s synchronous request limit to return an image`,
                hint: 'Not a fault: this operation is simply slow (measured 35–58s). Run it from a pipeline, where it executes asynchronously. A direct test is refused rather than started, because an abandoned invocation is still billed.',
            };
        default:
            break;
    }

    // A model whose DECLARED inference types exclude both on-demand and
    // inference-profile is provisioned-only even when its id looks ordinary.
    const types = (model.inferenceTypesSupported ?? []).map((t) => t.toUpperCase());
    if (types.length > 0 && !types.includes('ON_DEMAND') && !types.includes('INFERENCE_PROFILE')) {
        return {
            code: 'NOT_ON_DEMAND',
            message: `'${model.providerModelId}' only supports ${types.join('/')} invocation — there is no on-demand endpoint to test`,
            hint: 'Provision throughput for this model to invoke it, or test a model that supports ON_DEMAND or INFERENCE_PROFILE.',
        };
    }

    return null;
}
