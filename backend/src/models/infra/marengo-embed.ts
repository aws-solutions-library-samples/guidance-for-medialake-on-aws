/**
 * TwelveLabs Marengo Embed request builder for Bedrock asynchronous invocation.
 *
 * **This module is the single place the Marengo wire format is expressed.** It is
 * deliberately isolated from the routing, normalization and job-lifecycle code so
 * that a change to the provider's request shape is a one-file edit with a
 * one-file test, and so no other module learns provider-specific vocabulary.
 *
 * Marengo Embed 2.7 and 3.0 are reachable on Bedrock **only** through
 * `StartAsyncInvoke` — they implement no `InvokeModel` — and they are the only
 * models in the catalog that embed video and audio. Every non-text embedding in
 * Media Lake therefore goes through this builder.
 *
 * The response side is handled by `domain/embed-normalizer.ts`, which is written
 * tolerantly on purpose: it accepts several key spellings for the same concept
 * so an output-shape difference degrades into "still works" rather than
 * "silently stores empty vectors".
 *
 * Covers async embed and clip-scoped video/audio embeddings.
 */

import type { EmbedItem, EmbedModality } from '../domain/models.js';
import { embeddingCapabilities } from '../domain/bedrock-families.js';
import { mediaReferenceOf, textOf } from '../domain/embed-routing.js';

/** Marengo's own name for each input type. */
const INPUT_TYPE: Record<EmbedModality, string> = {
    text: 'text',
    image: 'image',
    video: 'video',
    audio: 'audio',
};

/**
 * Default embedding options per modality (Marengo 3.0 vocabulary).
 *
 * **EMPTY, and that emptiness is the fix.** This map used to narrow both media
 * modalities below the model's own defaults:
 *
 * - `video: ['visual', 'audio']` against a model default of
 *   `['visual', 'audio', 'transcription']` — so every video embed silently
 *   suppressed the transcript family;
 * - `audio: ['audio']` against a model default of `['audio', 'transcription']` —
 *   the same suppression one modality over.
 *
 * Neither showed up anywhere: not in the request, not in the response, not in a
 * log. The only symptom was that transcript search did not exist. Sending NO
 * `embeddingOption` lets the model apply its own default, which is what
 * `embeddingCapabilities(...).defaultFamilies` publishes so a caller can see what
 * omitting the field actually produces.
 *
 * Kept as an (empty) map rather than deleted so the shape of the decision stays
 * visible: a modality belongs here only if this service has a reason to want LESS
 * than the model gives, and the two entries that claimed one turned out not to.
 *
 * `embeddingOption` is only legal for video and audio input — image and text
 * requests return a single embedding and the model rejects the field.
 */
const DEFAULT_EMBEDDING_OPTIONS: Partial<Record<EmbedModality, string[]>> = {};

/** Modalities for which Marengo accepts `embeddingOption` / `segmentation` at all. */
const MEDIA_SEGMENTED_MODALITIES: ReadonlySet<EmbedModality> = new Set<EmbedModality>([
    'video',
    'audio',
]);

export class MarengoInputError extends Error {
    readonly code = 'MARENGO_INPUT_INVALID';
    constructor(message: string) {
        super(message);
        this.name = 'MarengoInputError';
    }
}

/** True when the provider model id names a Marengo embedding model. */
export function isMarengoModel(providerModelId: string): boolean {
    return providerModelId.toLowerCase().includes('marengo');
}

/**
 * Build the `modelInput` for one item.
 *
 * Marengo 3.0 uses a NESTED request structure: every modality-specific field
 * lives inside an object named after the `inputType` (`{"inputType": "video",
 * "video": {...}}`). The 2.7 flat shape (`mediaSource` at the top level) is
 * rejected by Bedrock's schema validator with a oneOf error naming every
 * branch — that exact error is how this builder's first live run failed.
 *
 * Media is referenced by S3 location, never inlined: Marengo reads the object
 * itself, which is what lets a multi-gigabyte video be embedded at all. An https
 * URL is rejected here rather than downloaded — silently pulling bytes through
 * this Lambda would reintroduce the size ceiling the reference exists to remove,
 * and would do it invisibly.
 *
 * There is NO output-dimension parameter: Marengo 3.0 always returns 512-dim
 * vectors (reduced from 2.7's 1024). A `dimension` option is ignored here
 * rather than sent, because the model rejects unknown fields.
 *
 * @param item - The embed item.
 * @param options - Optional overrides: `embeddingOptions` (which Marengo
 *   embedding families to produce — video/audio only), `embeddingScopes`
 *   (per-clip and/or whole-asset), `segmentation` (how clips are cut), and
 *   `fused` (request the cross-modal fused family).
 * @param bucketOwner - Expected owner account of the S3 bucket. Marengo accepts
 *   it as a confused-deputy guard; omitted when unknown.
 */
export function buildMarengoModelInput(
    item: EmbedItem,
    options: {
        dimension?: number;
        embeddingOptions?: string[];
        embeddingScopes?: string[];
        segmentation?: { method: 'dynamic' | 'fixed'; minDurationSec?: number; durationSec?: number };
        fused?: boolean;
        bucketOwner?: string;
        /**
         * The provider model id, used only to look up its DECLARED capabilities.
         * A model with no declared capabilities skips the checks that need them.
         */
        providerModelId: string;
    },
): Record<string, unknown> {
    const { providerModelId } = options;
    const inputType = INPUT_TYPE[item.modality];

    if (item.modality === 'text') {
        const text = textOf(item);
        if (!text) {
            throw new MarengoInputError(`Item '${item.id}' has modality 'text' but no content.text`);
        }
        return { inputType, text: { inputText: text } };
    }

    const reference = mediaReferenceOf(item);
    if (!reference) {
        throw new MarengoInputError(
            `Item '${item.id}' has modality '${item.modality}' but no S3 media reference`,
        );
    }
    if (!reference.startsWith('s3://')) {
        throw new MarengoInputError(
            `Item '${item.id}' must reference media as an s3:// URI for asynchronous ` +
                `embedding; received '${reference.slice(0, 24)}…'. Resolve the asset to its ` +
                'S3 URI upstream rather than a presigned or CloudFront URL.',
        );
    }
    // `bucketOwner` is REQUIRED by Bedrock, not a refinement — omitting it fails
    // with `$.video.mediaSource.s3Location: required property 'bucketOwner' not
    // found` (verified live). It stays optional in this signature only because the
    // caller resolves it from the invoking account; refusing here, with the field
    // named, beats letting Bedrock report it against the whole request schema.
    const s3Location: Record<string, unknown> = { uri: reference };
    if (options.bucketOwner) {
        s3Location.bucketOwner = options.bucketOwner;
    } else {
        throw new MarengoInputError(
            `Item '${item.id}' has no bucketOwner. Bedrock requires ` +
                `mediaSource.s3Location.bucketOwner for an S3 media source; pass the ` +
                `account id that owns '${reference.slice(0, 48)}…'.`,
        );
    }

    const media: Record<string, unknown> = { mediaSource: { s3Location } };

    const segmented = MEDIA_SEGMENTED_MODALITIES.has(item.modality);

    // Refused HERE rather than sent and rejected by Bedrock. The provider's error
    // for an illegal field is a `oneOf` failure naming every branch of the request
    // schema, which says nothing about which field was wrong — that exact error is
    // how this builder's first live run failed.
    if (!segmented) {
        if (options.embeddingOptions?.length) {
            throw new MarengoInputError(
                `Item '${item.id}' has modality '${item.modality}', which returns a single ` +
                    'embedding; embeddingOptions is only valid for video and audio',
            );
        }
        if (options.segmentation) {
            throw new MarengoInputError(
                `Item '${item.id}' has modality '${item.modality}', which is not segmented; ` +
                    'segmentation is only valid for video and audio',
            );
        }
        if (options.fused) {
            throw new MarengoInputError(
                `Item '${item.id}' has modality '${item.modality}'; a fused embedding needs ` +
                    'at least two embedding options, so it is only valid for video and audio',
            );
        }
    }

    // No `embeddingOption` at all means the model applies its own default, which
    // for video is all three families. See DEFAULT_EMBEDDING_OPTIONS.
    const embeddingOptions = options.embeddingOptions ?? DEFAULT_EMBEDDING_OPTIONS[item.modality];
    if (segmented && embeddingOptions && embeddingOptions.length > 0) {
        // Validated against what the model DECLARES it accepts, not against a list
        // hardcoded here. That is the whole point of publishing the capability: a
        // future encoder with different family names needs a catalog entry, not an
        // edit to this builder and to every node manifest that offers a dropdown.
        const declared = embeddingCapabilities(providerModelId);
        if (declared) {
            const unsupported = embeddingOptions.filter((o) => !declared.families.includes(o));
            if (unsupported.length > 0) {
                throw new MarengoInputError(
                    `Item '${item.id}' requests embedding families ${JSON.stringify(unsupported)}, ` +
                        `which model '${providerModelId}' does not declare. Declared: ` +
                        `${JSON.stringify(declared.families)}`,
                );
            }
        }
        media.embeddingOption = embeddingOptions;
    }

    // Scope is echoed on every returned embedding, so requesting it explicitly is
    // what lets granularity be read as fact instead of inferred from whether
    // timing parsed.
    if (segmented && options.embeddingScopes?.length) {
        const declared = embeddingCapabilities(providerModelId);
        if (declared) {
            const unsupported = options.embeddingScopes.filter((s) => !declared.scopes.includes(s));
            if (unsupported.length > 0) {
                throw new MarengoInputError(
                    `Item '${item.id}' requests scopes ${JSON.stringify(unsupported)}, which model ` +
                        `'${providerModelId}' does not declare. Declared: ` +
                        `${JSON.stringify(declared.scopes)}`,
                );
            }
        }
        media.embeddingScope = options.embeddingScopes;
    }

    if (segmented && options.segmentation) {
        const { method, minDurationSec, durationSec } = options.segmentation;
        const declared = embeddingCapabilities(providerModelId);
        if (declared && !declared.segmentationMethods.includes(method)) {
            throw new MarengoInputError(
                `Item '${item.id}' requests segmentation method '${method}', which model ` +
                    `'${providerModelId}' does not declare. Declared: ` +
                    `${JSON.stringify(declared.segmentationMethods)}`,
            );
        }

        // Bedrock's `segmentation` is a oneOf whose BOTH branches require `method`
        // AND that method's own object, and the duration inside that object is
        // itself required. Verified against the live model — every one of these is
        // rejected:
        //
        //   {"method":"dynamic"}                      -> 'dynamic' not found
        //   {"dynamic":{"minDurationSec":4}}          -> 'method' not found
        //   {"method":"dynamic","dynamic":{}}         -> 'minDurationSec' not found
        //
        // and only these are accepted:
        //
        //   {"method":"dynamic","dynamic":{"minDurationSec":N}}
        //   {"method":"fixed","fixed":{"durationSec":N}}
        //
        // So the duration is not an optional refinement of the method — it is part
        // of it. Emitting the method alone (which is what a config carrying only
        // `segmentationMethod` produces) is always invalid, and Bedrock reports it
        // as a oneOf failure naming every branch, which points at nothing.
        // Refusing here names the one field that is missing.
        const duration = method === 'dynamic' ? minDurationSec : durationSec;
        const durationField = method === 'dynamic' ? 'minDurationSec' : 'durationSec';
        if (duration === undefined) {
            throw new MarengoInputError(
                `Item '${item.id}' requests segmentation method '${method}' without ` +
                    `'${durationField}'. Bedrock requires the duration inside the method ` +
                    `object, so a method on its own is never a valid request. Either supply ` +
                    `'${durationField}' or omit segmentation entirely to take the model's ` +
                    `own default.`,
            );
        }
        media.segmentation = { method, [method]: { [durationField]: duration } };
    }

    if (segmented && options.fused) {
        // The fused family is ADDITIVE: `separate_embedding` must stay in the list
        // or the per-family vectors this pipeline actually indexes disappear and
        // only the fused one comes back.
        media.embeddingType = ['separate_embedding', 'fused_embedding'];

        // Refused against the model's DECLARED capability rather than assumed. The
        // catalog is the one place that knows whether a given encoder can fuse at
        // all, and asking a model that cannot is a `ValidationException` naming
        // every branch of the request schema — which says nothing useful.
        const capabilities = embeddingCapabilities(providerModelId);
        if (capabilities && !capabilities.supportsFused) {
            throw new MarengoInputError(
                `Item '${item.id}' requests a fused embedding but model ` +
                    `'${providerModelId}' does not declare fusion support`,
            );
        }

        // Marengo needs at least two sources to fuse. Checked against the RESOLVED
        // option list — which for video may be the model default, and therefore
        // unknown here — so only an explicitly-narrowed list can be refused.
        const resolved = embeddingOptions ?? [];
        if (resolved.length === 1) {
            throw new MarengoInputError(
                `Item '${item.id}' requests a fused embedding but only one embedding option ` +
                    `('${resolved[0]}'); fusion needs at least two sources`,
            );
        }
    }

    return { inputType, [inputType]: media };
}

/**
 * Build one `modelInput` per item.
 *
 * Marengo embeds one media source per invocation, so a multi-item embed request
 * becomes several async invocations. That fan-out is the job worker's business;
 * this function only produces the inputs, in request order, so order preservation
 * is structural rather than something the worker has to remember.
 */
export function buildMarengoModelInputs(
    items: readonly EmbedItem[],
    options: {
        dimension?: number;
        embeddingOptions?: string[];
        bucketOwner?: string;
        providerModelId: string;
    },
): Record<string, unknown>[] {
    return items.map((item) => buildMarengoModelInput(item, options));
}
