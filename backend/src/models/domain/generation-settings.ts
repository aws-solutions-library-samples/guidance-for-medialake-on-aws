/**
 * Neutral generation settings → provider fields (prompts v3).
 *
 * A prompt declares its settings in neutral names (`negativePrompt`, `aspectRatio`,
 * `count`, `seed`, …). A generation worker knows the provider only at dequeue, so the
 * mapping lives here as one table per provider, applied by the processor before the
 * adapter builds its body. Two rules:
 *
 * - A caller's own value always wins: the mapped fields go UNDER `input.options`
 *   (which every adapter merges last), and a neutral field that already has an
 *   explicit input (`durationSeconds`, `config.size`) is left alone.
 * - A setting the provider has no field for is dropped and NAMED in
 *   `droppedSettings`, recorded on the invocation; nothing is forwarded under a
 *   neutral name for the provider to reject minutes later.
 *
 * Provider-only fields with no neutral form stay in `options`.
 */

import type { PromptSettings } from './prompt-ir.js';

export type GenerationKind = 'image' | 'video' | 'audio';

/** A neutral setting's destination: an `options` key, or a top-level input field. */
type Target = { option: string } | { input: string } | { size: true };

type Table = Partial<Record<keyof PromptSettings, Target | ((kind: GenerationKind) => Target | null)>>;

/** Settings that only mean something to a text model; every generation provider drops them. */
const TEXT_ONLY: (keyof PromptSettings)[] = ['temperature', 'maxTokens', 'reasoningEffort'];

/** `duration` is already a neutral input field on the audio and video schemas. */
const DURATION: Target = { input: 'durationSeconds' };

const FAL: Table = {
    negativePrompt: { option: 'negative_prompt' },
    aspectRatio: { option: 'aspect_ratio' },
    resolution: { option: 'resolution' },
    duration: DURATION,
    count: (kind) => (kind === 'image' ? { option: 'num_images' } : null),
    seed: { option: 'seed' },
    guidance: { option: 'guidance_scale' },
    generateAudio: (kind) => (kind === 'video' ? { option: 'generate_audio' } : null),
    enhancePrompt: { option: 'enhance_prompt' },
    outputFormat: { option: 'output_format' },
};

const HIGGSFIELD: Table = {
    aspectRatio: { option: 'aspect_ratio' },
    resolution: { option: 'resolution' },
    duration: DURATION,
    count: (kind) => (kind === 'image' ? { option: 'batch_size' } : null),
    seed: { option: 'seed' },
    enhancePrompt: { option: 'enhance_prompt' },
};

const ELEVENLABS: Table = {
    duration: DURATION,
    seed: { option: 'seed' },
    language: { option: 'language_code' },
    outputFormat: { option: 'output_format' },
    voiceSettings: { option: 'voice_settings' },
};

/** Nova Canvas / Nova Reel. */
const BEDROCK: Table = {
    negativePrompt: { option: 'negativeText' },
    aspectRatio: (kind) => (kind === 'image' ? { size: true } : null),
    duration: DURATION,
    count: (kind) => (kind === 'image' ? { option: 'numberOfImages' } : null),
    seed: { option: 'seed' },
    guidance: (kind) => (kind === 'image' ? { option: 'cfgScale' } : null),
};

const META: Table = {
    outputFormat: { option: 'outputFormat' },
};

const TABLES: Record<string, Table> = {
    fal: FAL,
    higgsfield: HIGGSFIELD,
    elevenlabs: ELEVENLABS,
    bedrock: BEDROCK,
    meta: META,
};

/**
 * Nova Canvas sizes for the common aspect ratios: multiples of 16, within the
 * model's pixel budget. An unknown ratio is dropped rather than guessed.
 */
const NOVA_CANVAS_SIZES: Record<string, string> = {
    '1:1': '1024x1024',
    '16:9': '1280x720',
    '9:16': '720x1280',
    '4:3': '1024x768',
    '3:4': '768x1024',
    '3:2': '1200x800',
    '2:3': '800x1200',
};

export interface MappedGenerationSettings {
    /** Provider fields to place UNDER the caller's `options`. */
    options: Record<string, unknown>;
    /** Top-level input fields to fill where the caller left them unset. */
    input: Record<string, unknown>;
    /** `config.size` for an image provider that takes pixels rather than a ratio. */
    size?: string;
    /** Neutral settings the provider has no field for. */
    droppedSettings: string[];
}

/** Map a prompt's neutral settings onto `provider`'s fields for a `kind` generation. */
export function mapGenerationSettings(
    provider: string,
    kind: GenerationKind,
    settings: PromptSettings | null | undefined,
): MappedGenerationSettings {
    const mapped: MappedGenerationSettings = { options: {}, input: {}, droppedSettings: [] };
    if (!settings) return mapped;
    const table = TABLES[provider] ?? {};

    for (const [name, raw] of Object.entries(settings) as [keyof PromptSettings, unknown][]) {
        if (raw === undefined || raw === null) continue;
        if (TEXT_ONLY.includes(name)) {
            mapped.droppedSettings.push(name);
            continue;
        }
        const entry = table[name];
        const target = typeof entry === 'function' ? entry(kind) : entry;
        if (!target) {
            mapped.droppedSettings.push(name);
            continue;
        }
        if ('size' in target) {
            const size = NOVA_CANVAS_SIZES[String(raw)];
            if (size) mapped.size = size;
            else mapped.droppedSettings.push(name);
        } else if ('input' in target) {
            mapped.input[target.input] = raw;
        } else {
            mapped.options[target.option] = raw;
        }
    }
    return mapped;
}

/**
 * Apply the mapped settings to a generation job's stored request: caller values win,
 * prompt settings fill the gaps. Returns the request to run and what was dropped.
 */
export function applyGenerationSettings(
    requestPayload: Record<string, unknown>,
    provider: string,
    kind: GenerationKind,
): { requestPayload: Record<string, unknown>; droppedSettings: string[] } {
    const settings = requestPayload.promptSettings as PromptSettings | undefined;
    if (!settings) return { requestPayload, droppedSettings: [] };

    const mapped = mapGenerationSettings(provider, kind, settings);
    const options = (requestPayload.options as Record<string, unknown> | undefined) ?? {};
    const config = (requestPayload.config as Record<string, unknown> | undefined) ?? {};

    const input: Record<string, unknown> = { ...requestPayload };
    for (const [field, value] of Object.entries(mapped.input)) {
        if (input[field] === undefined) input[field] = value;
    }
    const mergedOptions = { ...mapped.options, ...options };
    if (Object.keys(mergedOptions).length) input.options = mergedOptions;
    if (mapped.size && config.size === undefined) input.config = { ...config, size: mapped.size };

    return { requestPayload: input, droppedSettings: mapped.droppedSettings };
}
