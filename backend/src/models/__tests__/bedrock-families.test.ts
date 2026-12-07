/**
 * Unit tests for the Bedrock family classifier and test-strategy derivation.
 *
 * Every expectation here was probed against live Bedrock (us-east-1, 2026-08)
 * before being encoded: these are the shapes the endpoint actually demands, not
 * shapes inferred from documentation.
 */

import { describe, expect, it } from 'vitest';
import {
    classifyBedrockModel,
    contextWindowVariantBase,
    exceedsSyncBudget,
    nativeEmbedFamily,
    stabilityEditSpec,
} from '../domain/bedrock-families.js';
import {
    deriveTestTypes,
    needsMedia,
    pickDefaultTestType,
    testBlockReason,
} from '../domain/test-strategy.js';

describe('contextWindowVariantBase', () => {
    it.each([
        ['anthropic.claude-3-haiku-20240307-v1:0:200k', 'anthropic.claude-3-haiku-20240307-v1:0'],
        ['amazon.nova-premier-v1:0:1000k', 'amazon.nova-premier-v1:0'],
        ['amazon.nova-premier-v1:0:mm', 'amazon.nova-premier-v1:0'],
        ['cohere.embed-english-v3:0:512', 'cohere.embed-english-v3:0'],
        ['amazon.titan-embed-text-v2:0:8k', 'amazon.titan-embed-text-v2:0'],
    ])('splits the variant %s', (id, base) => {
        expect(contextWindowVariantBase(id)).toBe(base);
    });

    it.each([
        'anthropic.claude-3-haiku-20240307-v1:0',
        'amazon.nova-micro-v1:0',
        'cohere.embed-v4:0',
        'stability.stable-image-inpaint-v1:0',
    ])('leaves the base id %s alone', (id) => {
        expect(contextWindowVariantBase(id)).toBeNull();
    });
});

describe('classifyBedrockModel', () => {
    const chat = { inputModalities: ['TEXT'], outputModalities: ['TEXT'] };

    it('routes plain text→text models to the AI SDK chat path', () => {
        expect(
            classifyBedrockModel({ providerModelId: 'amazon.nova-micro-v1:0', ...chat }),
        ).toBe('ai-sdk-chat');
    });

    it('rejects provisioned-only variant ids before anything else', () => {
        expect(
            classifyBedrockModel({ providerModelId: 'amazon.nova-premier-v1:0:mm', ...chat }),
        ).toBe('not-invocable-variant');
    });

    it('classifies speech→speech as bidirectional-only (Nova Sonic)', () => {
        expect(
            classifyBedrockModel({
                providerModelId: 'amazon.nova-sonic-v1:0',
                inputModalities: ['speech'],
                outputModalities: ['speech', 'text'],
            }),
        ).toBe('bidirectional-only');
    });

    it('classifies video output as async-only (Nova Reel)', () => {
        expect(
            classifyBedrockModel({
                providerModelId: 'amazon.nova-reel-v1:1',
                inputModalities: ['text', 'image'],
                outputModalities: ['video'],
            }),
        ).toBe('async-video-only');
    });

    it('classifies Cohere rerank separately from chat', () => {
        // Rerank declares text→text like an LLM; only the id distinguishes it,
        // and generateText answers "this action doesn't support the model".
        expect(
            classifyBedrockModel({ providerModelId: 'cohere.rerank-v3-5:0', ...chat }),
        ).toBe('native-rerank');
    });

    it('classifies Bedrock-hosted Pegasus as native, not chat', () => {
        expect(
            classifyBedrockModel({
                providerModelId: 'twelvelabs.pegasus-1-2-v1:0',
                inputModalities: ['text', 'video'],
                outputModalities: ['text'],
            }),
        ).toBe('native-pegasus');
    });

    it.each([
        ['cohere.embed-english-v3', 'native-embed'],
        ['cohere.embed-v4:0', 'native-embed'],
        ['amazon.nova-2-multimodal-embeddings-v1:0', 'native-embed'],
        ['twelvelabs.marengo-embed-3-0-v1:0', 'native-embed'],
        ['amazon.titan-embed-text-v2:0', 'ai-sdk-embed'],
    ])('routes embedding model %s to %s', (id, expected) => {
        expect(
            classifyBedrockModel({
                providerModelId: id,
                inputModalities: ['TEXT'],
                outputModalities: ['EMBEDDING'],
            }),
        ).toBe(expected);
    });

    it('separates text-to-image generation from image-to-image editing', () => {
        const imageOut = { inputModalities: ['text', 'image'], outputModalities: ['image'] };
        expect(
            classifyBedrockModel({ providerModelId: 'amazon.nova-canvas-v1:0', ...imageOut }),
        ).toBe('image-generate');
        expect(
            classifyBedrockModel({ providerModelId: 'stability.stable-image-inpaint-v1:0', ...imageOut }),
        ).toBe('native-image-edit');
    });
});

describe('stabilityEditSpec', () => {
    it('returns null for non-Stability and for generative Stability models', () => {
        expect(stabilityEditSpec('amazon.nova-canvas-v1:0')).toBeNull();
        expect(stabilityEditSpec('stability.sd3-5-large-v1:0')).toBeNull();
    });

    it('rejects a prompt on the ops that refuse one', () => {
        // Bedrock: "Invalid field 'prompt' in request. Available fields for
        // upscale-fast are: image, output_format"
        for (const id of [
            'stability.stable-fast-upscale-v1:0',
            'stability.stable-image-remove-background-v1:0',
            'stability.stable-image-erase-object-v1:0',
        ]) {
            expect(stabilityEditSpec(id)?.acceptsPrompt).toBe(false);
        }
    });

    it('requires a mask for erase and inpaint', () => {
        expect(stabilityEditSpec('stability.stable-image-erase-object-v1:0')?.requiresMask).toBe(true);
        expect(stabilityEditSpec('stability.stable-image-inpaint-v1:0')?.requiresMask).toBe(true);
    });

    it('names style-transfer input init_image, not image', () => {
        expect(stabilityEditSpec('stability.stable-style-transfer-v1:0')?.imageField).toBe('init_image');
    });

    it('supplies the operation-specific extras a minimal request needs', () => {
        expect(stabilityEditSpec('stability.stable-outpaint-v1:0')?.extra).toMatchObject({ left: 64 });
        expect(stabilityEditSpec('stability.stable-image-search-recolor-v1:0')?.extra).toHaveProperty(
            'select_prompt',
        );
        expect(stabilityEditSpec('stability.stable-image-search-replace-v1:0')?.extra).toHaveProperty(
            'search_prompt',
        );
    });

    it('accepts a prompt for the guided ops', () => {
        for (const id of [
            'stability.stable-image-inpaint-v1:0',
            'stability.stable-image-control-sketch-v1:0',
            'stability.stable-image-style-guide-v1:0',
            'stability.stable-conservative-upscale-v1:0',
        ]) {
            expect(stabilityEditSpec(id)?.acceptsPrompt).toBe(true);
        }
    });
});

describe('nativeEmbedFamily', () => {
    it.each([
        ['cohere.embed-multilingual-v3', 'cohere'],
        ['amazon.nova-2-multimodal-embeddings-v1:0', 'nova-multimodal'],
        ['twelvelabs.marengo-embed-2-7-v1:0', 'marengo'],
    ])('maps %s to %s', (id, family) => {
        expect(nativeEmbedFamily(id)).toBe(family);
    });

    it('returns null for Titan (the AI SDK handles it)', () => {
        expect(nativeEmbedFamily('amazon.titan-embed-text-v2:0')).toBeNull();
    });
});

describe('deriveTestTypes', () => {
    it('offers rerank for a reranker instead of chat', () => {
        expect(
            deriveTestTypes({
                providerId: 'bedrock',
                providerModelId: 'cohere.rerank-v3-5:0',
                inputModalities: ['TEXT'],
                outputModalities: ['TEXT'],
            }),
        ).toEqual(['rerank']);
    });

    it('offers image-edit for a Stability editing op', () => {
        expect(
            deriveTestTypes({
                providerId: 'bedrock',
                providerModelId: 'stability.stable-image-inpaint-v1:0',
                inputModalities: ['text', 'image'],
                outputModalities: ['image'],
            }),
        ).toEqual(['image-edit']);
    });

    it('offers video-analyze for Bedrock-hosted Pegasus', () => {
        expect(
            deriveTestTypes({
                providerId: 'bedrock',
                providerModelId: 'twelvelabs.pegasus-1-2-v1:0',
                inputModalities: ['text', 'video'],
                outputModalities: ['text'],
            }),
        ).toEqual(['video-analyze']);
    });

    it('still derives multimodal + chat for a vision chat model', () => {
        expect(
            deriveTestTypes({
                providerId: 'bedrock',
                providerModelId: 'amazon.nova-lite-v1:0',
                inputModalities: ['text', 'image', 'video'],
                outputModalities: ['text'],
            }),
        ).toEqual(['multimodal', 'chat']);
    });

    it('falls back to modality rules for non-Bedrock providers', () => {
        expect(
            deriveTestTypes({
                providerId: 'fal',
                providerModelId: 'fal-ai/wizper',
                inputModalities: ['audio'],
                outputModalities: ['text'],
            }),
        ).toEqual(['transcribe']);
    });
});

describe('needsMedia / pickDefaultTestType', () => {
    it('marks image-edit as needing media', () => {
        expect(needsMedia('image-edit')).toBe(true);
        expect(needsMedia('rerank')).toBe(false);
    });

    it('prefers a runnable default when no media is supplied', () => {
        expect(pickDefaultTestType(['multimodal', 'chat'], false)).toBe('chat');
        expect(pickDefaultTestType(['multimodal', 'chat'], true)).toBe('multimodal');
    });

    it('falls back to the only option even when it needs media', () => {
        expect(pickDefaultTestType(['image-edit'], false)).toBe('image-edit');
    });
});


describe('Marengo generations use different request shapes', () => {
    // Regression guard for a live failure: 3.x nests the text under a
    // per-modality object, 2.x takes it flat. One shape for both is a hard
    // schema error on whichever generation it was not written for.
    it('recognises both generations as the same native family', () => {
        expect(nativeEmbedFamily('twelvelabs.marengo-embed-2-7-v1:0')).toBe('marengo');
        expect(nativeEmbedFamily('twelvelabs.marengo-embed-3-0-v1:0')).toBe('marengo');
    });

    it('classifies both generations as native embed (never AI-SDK embed)', () => {
        for (const id of ['twelvelabs.marengo-embed-2-7-v1:0', 'twelvelabs.marengo-embed-3-0-v1:0']) {
            expect(
                classifyBedrockModel({
                    providerModelId: id,
                    inputModalities: ['text', 'image', 'speech', 'video'],
                    outputModalities: ['embedding'],
                }),
            ).toBe('native-embed');
        }
    });
});


describe('exceedsSyncBudget', () => {
    // Measured against live Bedrock (256x256 input): conservative upscale 38s,
    // style transfer 35s, creative upscale 58s. API Gateway caps at 29s.
    it.each([
        'stability.stable-conservative-upscale-v1:0',
        'stability.stable-creative-upscale-v1:0',
        'stability.stable-style-transfer-v1:0',
        'stability.stable-outpaint-v1:0',
    ])('flags the measured-slow op %s', (id) => {
        expect(exceedsSyncBudget(id)).toBe(true);
        expect(
            classifyBedrockModel({
                providerModelId: id,
                inputModalities: ['text', 'image'],
                outputModalities: ['image'],
            }),
        ).toBe('sync-budget-exceeded');
    });

    it('does NOT flag the fast ops in the same family', () => {
        // "upscale is slow" would be the wrong rule: upscale-fast returns in
        // about two seconds.
        for (const id of [
            'stability.stable-fast-upscale-v1:0',
            'stability.stable-image-inpaint-v1:0',
            'stability.stable-image-remove-background-v1:0',
        ]) {
            expect(exceedsSyncBudget(id)).toBe(false);
            expect(
                classifyBedrockModel({
                    providerModelId: id,
                    inputModalities: ['text', 'image'],
                    outputModalities: ['image'],
                }),
            ).toBe('native-image-edit');
        }
    });

    it('still offers image-edit as the nominal test type for a slow op', () => {
        expect(
            deriveTestTypes({
                providerId: 'bedrock',
                providerModelId: 'stability.stable-outpaint-v1:0',
                inputModalities: ['text', 'image'],
                outputModalities: ['image'],
            }),
        ).toEqual(['image-edit']);
    });
});


describe('testBlockReason', () => {
    const base = { providerId: 'bedrock', inputModalities: ['TEXT'], outputModalities: ['TEXT'] };

    it('returns null for an ordinary testable model', () => {
        expect(
            testBlockReason({ ...base, providerModelId: 'amazon.nova-micro-v1:0' }),
        ).toBeNull();
    });

    it('never blocks a non-Bedrock provider (its rules do not apply)', () => {
        expect(
            testBlockReason({
                providerId: 'fal',
                providerModelId: 'fal-ai/wizper',
                inputModalities: ['audio'],
                outputModalities: ['text'],
            }),
        ).toBeNull();
    });

    it('blocks a speech-to-speech model up front, before an asset is requested', () => {
        // The motivating bug: the dialog asked for an audio asset and only then
        // revealed that a request/response test can never drive a bidirectional
        // stream.
        const reason = testBlockReason({
            providerId: 'bedrock',
            providerModelId: 'amazon.nova-sonic-v1:0',
            inputModalities: ['speech'],
            outputModalities: ['speech', 'text'],
            inferenceTypesSupported: ['ON_DEMAND'],
        });
        expect(reason?.code).toBe('BIDIRECTIONAL_ONLY');
        expect(reason?.hint).toContain('bidirectional');
    });

    it('blocks async video generation', () => {
        expect(
            testBlockReason({
                providerId: 'bedrock',
                providerModelId: 'amazon.nova-reel-v1:1',
                inputModalities: ['text', 'image'],
                outputModalities: ['video'],
            })?.code,
        ).toBe('ASYNC_ONLY');
    });

    it('blocks a variant id whose declared inference types are empty', () => {
        const reason = testBlockReason({
            ...base,
            providerModelId: 'amazon.nova-premier-v1:0:mm',
            inferenceTypesSupported: [],
        });
        expect(reason?.code).toBe('NOT_ON_DEMAND');
        expect(reason?.hint).toContain('amazon.nova-premier-v1:0');
    });

    it('blocks a provisioned-only model whose id looks ordinary', () => {
        expect(
            testBlockReason({
                ...base,
                providerModelId: 'some.provisioned-model-v1:0',
                inferenceTypesSupported: ['PROVISIONED'],
            })?.code,
        ).toBe('NOT_ON_DEMAND');
    });

    it('blocks the measured-slow image ops with a cost-aware explanation', () => {
        const reason = testBlockReason({
            providerId: 'bedrock',
            providerModelId: 'stability.stable-outpaint-v1:0',
            inputModalities: ['text', 'image'],
            outputModalities: ['image'],
            inferenceTypesSupported: ['ON_DEMAND'],
        });
        expect(reason?.code).toBe('EXCEEDS_SYNC_BUDGET');
        // Refusing rather than aborting matters: an abandoned invocation still bills.
        expect(reason?.hint).toContain('billed');
    });

    it('does not block the fast ops in the same family', () => {
        expect(
            testBlockReason({
                providerId: 'bedrock',
                providerModelId: 'stability.stable-image-inpaint-v1:0',
                inputModalities: ['text', 'image'],
                outputModalities: ['image'],
                inferenceTypesSupported: ['ON_DEMAND'],
            }),
        ).toBeNull();
    });

    describe('provider access and AudioShake', () => {
        const stem = {
            providerId: 'audioshake',
            providerModelId: 'vocals',
            inputModalities: ['audio', 'video'],
            outputModalities: ['audio'],
            inferenceTypesSupported: ['ASYNC'],
        };

        it('blocks every AudioShake model as ASYNC_ONLY, naming the credit cost', () => {
            for (const providerModelId of ['vocals', 'transcription', 'diarization']) {
                expect(testBlockReason({ ...stem, providerModelId })).toEqual({
                    code: 'ASYNC_ONLY',
                    message: `'${providerModelId}' runs as an asynchronous AudioShake task, not a synchronous request`,
                    hint: 'Run it from a pipeline (async job). A direct test cannot wait for the task, and every AudioShake run is billed in credits.',
                });
            }
        });

        it('blocks a model the provider account is not entitled to, whatever the provider', () => {
            for (const model of [stem, { ...base, providerModelId: 'amazon.nova-micro-v1:0' }]) {
                const reason = testBlockReason({ ...model, access: 'request_access' });
                expect(reason?.code).toBe('MODEL_ACCESS_REQUIRED');
                expect(reason?.hint).toBe(
                    'Request access in the provider account, then run Sync models on the provider.',
                );
            }
            expect(testBlockReason({ ...base, providerModelId: 'amazon.nova-micro-v1:0', access: 'enabled' })).toBeNull();
        });

        it('reports a Media Lake gap first, then access, then the async-only rule', () => {
            const gated = { ...stem, access: 'request_access' as const };
            expect(testBlockReason({ ...gated, unsupportedReason: 'not wired' })?.code).toBe(
                'MODEL_NOT_INVOCABLE',
            );
            expect(testBlockReason(gated)?.code).toBe('MODEL_ACCESS_REQUIRED');
            expect(testBlockReason({ ...stem, access: 'enabled' })?.code).toBe('ASYNC_ONLY');
        });
    });
});

describe('embeddingCapabilities — TwelveLabs SaaS Marengo 3.5', () => {
    it('declares visual+audio with no transcription family and no fused vectors', async () => {
        const { embeddingCapabilities } = await import('../domain/bedrock-families.js');
        const spec = embeddingCapabilities('marengo3.5');
        expect(spec).toMatchObject({
            families: ['visual', 'audio'],
            defaultFamilies: ['visual', 'audio'],
            supportsFused: false,
            fixedDimension: 512,
        });
        // Bedrock Marengo 3.0 keeps its own spec, transcription included.
        expect(embeddingCapabilities('twelvelabs.marengo-embed-3-0-v1:0')?.families).toContain(
            'transcription',
        );
    });
});
