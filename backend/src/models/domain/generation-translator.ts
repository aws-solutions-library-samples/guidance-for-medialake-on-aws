/**
 * Compiled media parts → provider fields, by purpose.
 *
 * The generation routes place the two purposes every provider has a primary field
 * for (`source` → the image input, `first_frame` → a video's first frame) before the
 * job exists. The REST of a prompt's media — the last frame, subject elements, a
 * style reference and its strength, a voice from a reference library — has a field
 * only on some providers and under a different name on each, so it rides on the job
 * as `promptMedia` and is mapped here at dequeue, where the provider is known.
 *
 * Mapped fields go under the caller's `options` (every adapter merges `options`
 * last, so an explicit value wins). A purpose the provider has no field for is
 * dropped and NAMED, never forwarded under a neutral key.
 */

import type { GenerationKind } from './generation-settings.js';

/** A compiled media part with its reference resolved to a URL (or a library resource). */
export interface TranslatableMedia {
    purpose: string;
    name?: string;
    mediaClass: string;
    url?: string | null;
    strength?: number | null;
    /** A prepared provider resource id for a library part. */
    resourceId?: string | null;
}

export interface MappedGenerationMedia {
    /** Provider fields to place UNDER the caller's `options`. */
    options: Record<string, unknown>;
    /** Top-level input fields to fill where the caller left them unset. */
    input: Record<string, unknown>;
    /** `name (purpose)` of every part the provider has no field for. */
    droppedMedia: string[];
}

/** Purposes the route has already placed; never mapped again here. */
const PLACED_BY_ROUTE = new Set(['source', 'first_frame', 'context']);

export function isPlacedByRoute(purpose: string): boolean {
    return PLACED_BY_ROUTE.has(purpose);
}

type Mapper = (part: TranslatableMedia, out: MappedGenerationMedia) => boolean;

function label(part: TranslatableMedia): string {
    return `${part.name ?? part.mediaClass} (${part.purpose})`;
}

function pushTo(options: Record<string, unknown>, key: string, value: unknown): void {
    const existing = options[key];
    options[key] = Array.isArray(existing) ? [...existing, value] : [value];
}

/** fal (Kling 2.6 / O1): frames by URL, subjects as elements, voices by id. */
const fal: Mapper = (part, out) => {
    if (part.purpose === 'last_frame' && part.url) {
        out.options.end_image_url = part.url;
        return true;
    }
    if (part.purpose === 'subject' && part.mediaClass === 'image' && part.url) {
        pushTo(out.options, 'elements', { frontal_image_url: part.url });
        return true;
    }
    if (part.purpose === 'reference' && part.mediaClass === 'image' && part.url) {
        pushTo(out.options, 'image_urls', part.url);
        return true;
    }
    if (part.purpose === 'voice' && part.resourceId) {
        pushTo(out.options, 'voice_ids', part.resourceId);
        return true;
    }
    return false;
};

/** Higgsfield SOUL: a library subject or style by prepared id, a URL subject by reference URL. */
const higgsfield: Mapper = (part, out) => {
    if (part.purpose === 'subject') {
        if (part.resourceId) {
            out.options.custom_reference_id = part.resourceId;
            return true;
        }
        if (part.url) {
            out.options.image_reference_url = part.url;
            return true;
        }
    }
    if (part.purpose === 'style' && part.resourceId) {
        out.options.style_id = part.resourceId;
        if (typeof part.strength === 'number') out.options.style_strength = part.strength;
        return true;
    }
    return false;
};

/** Nova Canvas: a style reference's strength is `similarityStrength`; the image itself travels as the source. */
const bedrock: Mapper = (part, out) => {
    if (part.purpose === 'style' && typeof part.strength === 'number') {
        out.options.similarityStrength = part.strength;
        return true;
    }
    return false;
};

/** ElevenLabs: a library voice is the request's `voiceId`. */
const elevenlabs: Mapper = (part, out) => {
    if (part.purpose === 'voice' && part.resourceId) {
        if (out.input.voiceId === undefined) out.input.voiceId = part.resourceId;
        return true;
    }
    return false;
};

const MAPPERS: Record<string, Mapper> = { fal, higgsfield, bedrock, elevenlabs };

/** Map the un-placed media parts onto `provider`'s fields for a `kind` generation. */
export function mapGenerationMedia(
    provider: string,
    _kind: GenerationKind,
    media: readonly TranslatableMedia[],
): MappedGenerationMedia {
    const out: MappedGenerationMedia = { options: {}, input: {}, droppedMedia: [] };
    const mapper = MAPPERS[provider];
    for (const part of media) {
        if (isPlacedByRoute(part.purpose)) continue;
        if (!mapper || !mapper(part, out)) out.droppedMedia.push(label(part));
    }
    return out;
}

/**
 * Apply the mapped media to a generation job's stored request: caller values win,
 * the prompt's media fills the gaps.
 */
export function applyGenerationMedia(
    requestPayload: Record<string, unknown>,
    mapped: MappedGenerationMedia,
): Record<string, unknown> {
    const options = (requestPayload.options as Record<string, unknown> | undefined) ?? {};
    const next: Record<string, unknown> = { ...requestPayload };
    for (const [field, value] of Object.entries(mapped.input)) {
        if (next[field] === undefined) next[field] = value;
    }
    const mergedOptions = { ...mapped.options, ...options };
    if (Object.keys(mergedOptions).length) next.options = mergedOptions;
    return next;
}
