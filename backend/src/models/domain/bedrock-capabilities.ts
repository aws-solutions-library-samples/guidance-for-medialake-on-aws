/**
 * Declared per-model capabilities for the Bedrock catalog.
 *
 * The fit check (`prompt-fit.ts`) reads `metadata.capabilities` and `metadata.family`
 * to decide what a prompt needs that the model does not give, what to adapt and what
 * to drop. Bedrock's listing says only which modalities a model takes, so the rest is
 * declared here from the families' documented behaviour and stamped onto every row at
 * sync. A model no family matches gets `undefined` and the fit check falls back on its
 * modality-based defaults, exactly as before.
 *
 * The table is keyed by a prefix of the bare model id, after any inference-profile
 * Region prefix (`us.`, `eu.`, `global.`) is removed.
 */

import type { ModelCapabilities } from './models.js';

export interface BedrockFamilyCapabilities {
    family: string;
    capabilities: ModelCapabilities;
}

const CHAT_SETTINGS = ['temperature', 'maxTokens', 'topP', 'stopSequences'];

const TABLE: ReadonlyArray<[prefix: string, decl: BedrockFamilyCapabilities]> = [
    [
        'anthropic.claude',
        {
            family: 'claude',
            capabilities: {
                structuredOutput: true,
                promptCaching: { supported: true, minPrefixTokens: 1024 },
                toolUse: true,
                reasoningEffort: true,
                settings: [...CHAT_SETTINGS, 'reasoningEffort'],
                // Anthropic's documented ceiling is 100 images a request; the shipped
                // shot-window prompt sends up to 40 and has run on real programmes.
                mediaInputs: [
                    { purpose: 'context', type: 'image', min: 0, max: 100 },
                    { purpose: 'source', type: 'image', min: 0, max: 100 },
                    { purpose: 'context', type: 'file', min: 0, max: 5 },
                ],
                limits: { maxTokens: 64000 },
            },
        },
    ],
    [
        'amazon.nova-pro',
        {
            family: 'nova',
            capabilities: {
                structuredOutput: true,
                promptCaching: { supported: true, minPrefixTokens: 1024 },
                toolUse: true,
                reasoningEffort: false,
                settings: CHAT_SETTINGS,
                mediaInputs: [
                    { purpose: 'context', type: 'image', min: 0, max: 20 },
                    { purpose: 'source', type: 'image', min: 0, max: 20 },
                    { purpose: 'source', type: 'video', min: 0, max: 1 },
                ],
            },
        },
    ],
    [
        'amazon.nova-lite',
        {
            family: 'nova',
            capabilities: {
                structuredOutput: true,
                promptCaching: { supported: true, minPrefixTokens: 1024 },
                toolUse: true,
                reasoningEffort: false,
                settings: CHAT_SETTINGS,
                mediaInputs: [
                    { purpose: 'context', type: 'image', min: 0, max: 20 },
                    { purpose: 'source', type: 'image', min: 0, max: 20 },
                    { purpose: 'source', type: 'video', min: 0, max: 1 },
                ],
            },
        },
    ],
    [
        'amazon.nova-micro',
        {
            family: 'nova',
            capabilities: {
                structuredOutput: true,
                promptCaching: { supported: false },
                toolUse: true,
                reasoningEffort: false,
                settings: CHAT_SETTINGS,
                mediaInputs: [],
            },
        },
    ],
    [
        'amazon.nova-canvas',
        {
            family: 'nova-canvas',
            capabilities: {
                structuredOutput: false,
                settings: ['negativePrompt', 'aspectRatio', 'resolution', 'count', 'seed', 'guidance'],
                mediaInputs: [
                    { purpose: 'source', type: 'image', min: 0, max: 1 },
                    { purpose: 'reference', type: 'image', min: 0, max: 5 },
                    { purpose: 'mask', type: 'image', min: 0, max: 1 },
                    { purpose: 'style', type: 'image', min: 0, max: 1 },
                ],
                limits: { maxOutputCount: 5 },
            },
        },
    ],
    [
        'amazon.nova-reel',
        {
            family: 'nova-reel',
            capabilities: {
                structuredOutput: false,
                settings: ['aspectRatio', 'resolution', 'duration', 'seed'],
                mediaInputs: [{ purpose: 'first_frame', type: 'image', min: 0, max: 1 }],
                limits: { maxDurationSeconds: 120 },
            },
        },
    ],
    [
        'amazon.nova-sonic',
        {
            family: 'nova-sonic',
            capabilities: {
                structuredOutput: false,
                settings: ['temperature', 'maxTokens'],
                mediaInputs: [{ purpose: 'source', type: 'audio', min: 1, max: 1 }],
            },
        },
    ],
    [
        'twelvelabs.pegasus',
        {
            family: 'pegasus',
            capabilities: {
                // Pegasus takes the answer schema as segment definitions, not JSON schema.
                structuredOutput: false,
                settings: ['temperature', 'maxTokens'],
                mediaInputs: [
                    { purpose: 'source', type: 'video', min: 1, max: 1 },
                    { purpose: 'reference', type: 'image', min: 0, max: 4 },
                ],
            },
        },
    ],
    [
        'meta.llama',
        {
            family: 'llama',
            capabilities: {
                structuredOutput: false,
                promptCaching: { supported: false },
                toolUse: true,
                reasoningEffort: false,
                settings: CHAT_SETTINGS,
                mediaInputs: [{ purpose: 'context', type: 'image', min: 0, max: 1 }],
            },
        },
    ],
    [
        'mistral.',
        {
            family: 'mistral',
            capabilities: {
                structuredOutput: false,
                promptCaching: { supported: false },
                toolUse: true,
                reasoningEffort: false,
                settings: CHAT_SETTINGS,
                mediaInputs: [{ purpose: 'context', type: 'image', min: 0, max: 8 }],
            },
        },
    ],
    [
        'stability.',
        {
            family: 'stability',
            capabilities: {
                structuredOutput: false,
                settings: ['negativePrompt', 'aspectRatio', 'seed', 'guidance'],
                mediaInputs: [
                    { purpose: 'source', type: 'image', min: 0, max: 1 },
                    { purpose: 'mask', type: 'image', min: 0, max: 1 },
                ],
            },
        },
    ],
];

const PROFILE_PREFIX = /^(us|eu|apac|us-gov|global|jp|au|ca)\./;

/** The bare model id without an inference-profile Region prefix. */
export function bareBedrockModelId(providerModelId: string): string {
    return providerModelId.replace(PROFILE_PREFIX, '');
}

/** The declared family and capabilities for a Bedrock model id, or `undefined`. */
export function bedrockCapabilities(providerModelId: string): BedrockFamilyCapabilities | undefined {
    const bare = bareBedrockModelId(providerModelId);
    const hit = TABLE.find(([prefix]) => bare.startsWith(prefix));
    return hit?.[1];
}
