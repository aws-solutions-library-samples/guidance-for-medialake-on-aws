/**
 * Normalize provider embedding output into the service's `EmbeddingResult[]`.
 *
 * Pure domain logic — no AWS SDK, no I/O.
 *
 * Every embedding provider returns a different shape, and clip models return a
 * fundamentally different *cardinality* (many vectors per input item, each
 * covering a time range) than whole-item models. This module is the single place
 * that difference is absorbed, so `POST /v1/models/embed` answers with one shape
 * regardless of which model served it and the vector-store write path never
 * learns provider names.
 *
 * The normalizer is deliberately **tolerant and explicit**: it accepts several
 * plausible key spellings for the same concept, and when it cannot find a vector
 * at all it throws with the shape it actually saw rather than emitting an empty
 * embedding. A silently-empty vector is the worst outcome available here — it
 * stores successfully, matches nothing, and looks like a relevance bug months
 * later.
 *
 * Preserves order and scopes results to the clip.
 */

import type {
    UsageUnit,
    EmbedItem,
    EmbeddingMetadata,
    EmbeddingResult,
    UsageQuantities,
} from './models.js';

/** Raised when provider output carries no recognizable embedding. */
export class EmbeddingShapeError extends Error {
    readonly code = 'EMBEDDING_SHAPE_UNRECOGNIZED';
    constructor(message: string, readonly observed: unknown) {
        super(message);
        this.name = 'EmbeddingShapeError';
    }
}

/** Keys a float array may live under in a provider's per-embedding object. */
const VECTOR_KEYS = ['embedding', 'vector', 'float', 'values', 'data'] as const;

/** Keys a list of embeddings may live under in a provider's top-level output. */
const COLLECTION_KEYS = ['data', 'embeddings', 'results', 'outputs'] as const;

/** Keys a clip start time may live under, paired with its unit multiplier to ms. */
const START_KEYS: ReadonlyArray<readonly [string, number]> = [
    ['startMs', 1],
    ['start_ms', 1],
    ['startSec', 1000],
    // All-lowercase because AWS's own documentation disagrees with itself: the
    // Marengo 2.7 model-parameters page spells the response field `startsec` /
    // `endsec`, the 3.0 page spells them `startSec` / `endSec`. One is a typo, and
    // JavaScript key access is case-sensitive — so if the wire format is the
    // lowercase spelling, `entry['endSec']` is `undefined`, `end` never parses,
    // scope silently stays `whole`, and every clip of a video collapses onto one
    // document id. Two extra entries remove the entire failure mode without
    // needing to know which page is wrong.
    ['startsec', 1000],
    ['start_sec', 1000],
    ['startOffsetSec', 1000],
    ['start_offset_sec', 1000],
    ['start', 1000],
];

/** Keys a clip end time may live under, paired with its unit multiplier to ms. */
const END_KEYS: ReadonlyArray<readonly [string, number]> = [
    ['endMs', 1],
    ['end_ms', 1],
    ['endSec', 1000],
    // See START_KEYS: AWS's 2.7 and 3.0 pages disagree on the casing.
    ['endsec', 1000],
    ['end_sec', 1000],
    ['endOffsetSec', 1000],
    ['end_offset_sec', 1000],
    ['end', 1000],
];

/** Provider spellings of the per-embedding scope, mapped to our vocabulary.
 *
 * Marengo 3.0 echoes `embeddingScope: "clip" | "asset"` on every embedding, which
 * makes granularity a FACT rather than something inferred from whether timing
 * happened to parse. That inference is the hazard being removed: a clip vector
 * whose timing failed to parse would be classified as a whole-asset embedding and
 * land in the one index nobody would think to look in.
 */
const SCOPE_BY_PROVIDER_VALUE: Readonly<Record<string, 'clip' | 'whole'>> = {
    clip: 'clip',
    asset: 'whole',
    whole: 'whole',
};

function isRecord(value: unknown): value is Record<string, unknown> {
    return typeof value === 'object' && value !== null && !Array.isArray(value);
}

function isNumberArray(value: unknown): value is number[] {
    return Array.isArray(value) && value.length > 0 && value.every((n) => typeof n === 'number');
}

/** Pull the float array out of a per-embedding object, or return null. */
function extractVector(entry: unknown): number[] | null {
    if (isNumberArray(entry)) return entry;
    if (!isRecord(entry)) return null;
    for (const key of VECTOR_KEYS) {
        const candidate = entry[key];
        if (isNumberArray(candidate)) return candidate;
    }
    return null;
}

/** Read the first present key from a (key, multiplier) list, rounded to ms. */
function extractOffsetMs(
    entry: Record<string, unknown>,
    keys: ReadonlyArray<readonly [string, number]>,
): number | undefined {
    for (const [key, multiplier] of keys) {
        const value = entry[key];
        if (typeof value === 'number' && Number.isFinite(value)) {
            return Math.round(value * multiplier);
        }
    }
    return undefined;
}

/** Unwrap one element of a collection, keeping it intact if it cannot be unwrapped.
 *
 * Only exists to peel Marengo's `{"data": {...}}` wrapper off a list element. The
 * "keeping it intact" half is load-bearing: an element that yields no entries must
 * come back as ITSELF so the caller raises `EmbeddingShapeError` on it. Returning
 * an empty list instead would make an unparseable embedding vanish from the batch
 * with no error — the provider returned N vectors, we stored N-1, and nothing said
 * so. That is strictly worse than the shape error it replaces, and it is the
 * regression this function was extracted to prevent.
 */
function unwrapEntry(element: unknown): unknown[] {
    const unwrapped = collectEntries(element);
    return unwrapped.length > 0 ? unwrapped : [element];
}

/** Flatten a provider payload down to the list of per-embedding entries.
 *
 * Three ambiguities live here, and each one is a total-failure mode rather than a
 * degradation:
 *
 * **1. `{"data": [0.1, 0.2]}` is ONE vector; `{"data": [{...}, ...]}` is a
 * collection.** Both are an array under the same key. `isNumberArray` first
 * distinguishes them; getting it wrong makes every float look like an entry with
 * no vector in it.
 *
 * **2. Marengo 3.0 wraps each embedding in a `data` OBJECT** —
 * `{"data": {"embedding": [...], "embeddingOption": "visual", ...}}`. The docs say
 * only that "the output is a list of objects", so whether a multi-embedding output
 * arrives as `{"data": [...]}`, as a top-level array of `data`-wrapped objects, or
 * as JSONL is unspecified. All three are accepted below, because guessing one and
 * being wrong means nothing parses at all.
 *
 * **3. A `data` object that IS the embedding must not be recursed into.** `data`
 * appears in both `COLLECTION_KEYS` and `VECTOR_KEYS`, so a naive recursion on
 * `{"data": {"embedding": [...], "embeddingOption": "visual"}}` would descend to
 * the inner object, find `embedding`, and return it — losing `embeddingOption` and
 * `embeddingScope`, which live on the wrapper's child alongside it. The unwrap has
 * to yield the object that carries the sibling metadata, not just the floats.
 */
function collectEntries(payload: unknown): unknown[] {
    // A bare float array is one whole-item vector, not a list of entries.
    if (isNumberArray(payload)) return [payload];
    // An array of anything else is a collection (e.g. `[[0.1], [0.2]]`,
    // `[{embedding: [...]}, ...]`, or Marengo's `[{data: {...}}, {data: {...}}]`).
    // Each element is unwrapped in turn so a list of `data`-wrapped objects
    // flattens to the embeddings themselves rather than to the wrappers — and an
    // element that cannot be unwrapped is preserved so it still raises.
    if (Array.isArray(payload)) return payload.flatMap(unwrapEntry);
    if (!isRecord(payload)) return [];

    for (const key of COLLECTION_KEYS) {
        const candidate = payload[key];
        if (isNumberArray(candidate)) {
            // `{data: [0.1, 0.2]}` — the key holds the vector itself.
            return [payload];
        }
        if (Array.isArray(candidate)) {
            // `{data: [{...}, {...}]}` — same unwrap as the top-level array above.
            return candidate.flatMap(unwrapEntry);
        }
        if (isRecord(candidate)) {
            // `{data: {embedding: [...], embeddingOption: "visual"}}` — Marengo's
            // single-embedding envelope. Return the INNER object, not the result of
            // recursing into it: the inner object is the entry, and it carries the
            // option/scope metadata that a deeper unwrap would discard.
            if (extractVector(candidate) !== null) return [candidate];
            // A genuinely nested collection (`{data: {embeddings: [...]}}`).
            const nested = collectEntries(candidate);
            if (nested.length > 0) return nested;
        }
    }

    // A single whole-item embedding returned unwrapped (`{embedding: [...]}`).
    if (extractVector(payload) !== null) return [payload];
    return [];
}

/**
 * Normalize one item's provider output into one or more `EmbeddingResult`s.
 *
 * Returns several results when the provider segmented the media (a clip model);
 * exactly one when it embedded the item whole. Results keep the provider's own
 * ordering, which for clip models is chronological.
 *
 * @throws EmbeddingShapeError when nothing vector-shaped can be found.
 */
export function normalizeItemEmbeddings(item: EmbedItem, payload: unknown): EmbeddingResult[] {
    const entries = collectEntries(payload);
    if (entries.length === 0) {
        throw new EmbeddingShapeError(
            `Provider returned no recognizable embedding for item '${item.id}'`,
            payload,
        );
    }

    const results: EmbeddingResult[] = [];
    for (const entry of entries) {
        const vector = extractVector(entry);
        if (vector === null) {
            throw new EmbeddingShapeError(
                `Provider returned an embedding entry without a float array for item '${item.id}'`,
                entry,
            );
        }

        const metadata: EmbeddingMetadata = { dim: vector.length, scope: 'whole' };

        if (isRecord(entry)) {
            const startMs = extractOffsetMs(entry, START_KEYS);
            const endMs = extractOffsetMs(entry, END_KEYS);

            // Scope is READ when the provider states it, and only inferred when it
            // does not. Marengo 3.0 echoes `embeddingScope` on every embedding, and
            // trusting it is what stops a clip whose timing failed to parse from
            // being silently reclassified as a whole-asset embedding — which would
            // put it in the one index nobody would look in.
            const declaredScope = entry.embeddingScope ?? entry.embedding_scope;
            const mappedScope =
                typeof declaredScope === 'string'
                    ? SCOPE_BY_PROVIDER_VALUE[declaredScope.toLowerCase()]
                    : undefined;
            if (mappedScope) metadata.scope = mappedScope;

            // A clip is only a clip when it is actually bounded in time. An
            // entry with a start but no end keeps whatever scope was declared:
            // half a range cannot be stored as a searchable timecode and guessing
            // the end (say, from the next entry's start) would invent data. The
            // bounds are attached whenever both are present, independently of
            // scope, so a whole-asset embedding that happens to carry a range
            // keeps it.
            if (startMs !== undefined && endMs !== undefined) {
                if (!mappedScope) metadata.scope = 'clip';
                metadata.startMs = startMs;
                metadata.endMs = endMs;
            }

            // `visual` | `audio` | `transcription` | `fused` in Marengo 3.0.
            // Carried through verbatim rather than translated here: the mapping to a
            // canonical representation belongs to the consumer that writes the
            // vector (`taxonomy.REPRESENTATION_BY_MARENGO_OPTION`), so this stays a
            // faithful record of what the provider said.
            const option = entry.embeddingOption ?? entry.embedding_option;
            if (typeof option === 'string' && option.length > 0) {
                metadata.embeddingOption = option;
            }
        }

        results.push({ id: item.id, vector, metadata });
    }

    return results;
}

/**
 * Normalize a whole batch, preserving request order.
 *
 * `payloads[i]` must be the provider output for `items[i]`. The flattened result
 * is grouped by item in request order, which is what the API contract promises
 * (`response.embeddings` follows `request.input.items`) — with the one
 * documented relaxation that a clip model contributes several consecutive
 * entries for the same item instead of exactly one.
 */
export function normalizeBatch(
    items: readonly EmbedItem[],
    payloads: readonly unknown[],
): EmbeddingResult[] {
    if (items.length !== payloads.length) {
        throw new EmbeddingShapeError(
            `Provider returned ${payloads.length} payloads for ${items.length} items`,
            { itemCount: items.length, payloadCount: payloads.length },
        );
    }
    const out: EmbeddingResult[] = [];
    for (let i = 0; i < items.length; i += 1) {
        out.push(...normalizeItemEmbeddings(items[i]!, payloads[i]));
    }
    return out;
}

/**
 * Build results from a plain float-array list (the AI SDK `embedMany()` shape).
 *
 * `vectors[i]` belongs to `items[i]`. Kept separate from {@link normalizeBatch}
 * because the SDK already guarantees one vector per input in input order, so
 * there is nothing to discover — and a missing entry there is a real error
 * rather than an unfamiliar shape.
 */
export function fromDenseVectors(
    items: readonly EmbedItem[],
    vectors: readonly (readonly number[])[],
): EmbeddingResult[] {
    return items.map((item, index) => {
        const vector = vectors[index];
        if (!vector || vector.length === 0) {
            throw new EmbeddingShapeError(
                `Provider returned no vector at position ${index} for item '${item.id}'`,
                { index, received: vector ?? null },
            );
        }
        return {
            id: item.id,
            vector: [...vector],
            metadata: { dim: vector.length, scope: 'whole' as const },
        };
    });
}

/**
 * The distinct dimensionality across a result set, or null when it is mixed.
 *
 * Used to stamp the job record so the vector-store write path can validate
 * against an index's configured dimension before it issues a single write. A
 * mixed set is not an error here — it is reported as null and rejected further
 * down, where the index's expectation is actually known.
 */
export function resolveDimension(results: readonly EmbeddingResult[]): number | null {
    const dims = new Set(results.map((r) => r.vector.length));
    return dims.size === 1 ? [...dims][0]! : null;
}

/**
 * Derive the billable quantities of an embedding job from its items and results.
 *
 * WHY THE RESULTS AND NOT JUST THE REQUEST
 * ----------------------------------------
 * Embedding is not one billing unit. Text embeds per input token, images per
 * image, and TwelveLabs Marengo prices video and audio per minute of media — so
 * the number of ITEMS, which is all the request carries, prices none of them.
 * Async media embedding was recorded as `usage: { units: n, estimatedCostUsd: 0 }`
 * for exactly this reason: there was no quantity available that meant anything, so
 * the cost was written as zero. A one-hour video and a four-second clip were the
 * same single unit at the same $0.
 *
 * A clip model reports the range each vector covers (`startMs`/`endMs`), so the
 * media actually processed is measurable after the fact: the furthest `endMs` per
 * item is how much of it the provider embedded. That is the quantity Marengo
 * bills, read from the provider's own output rather than from an assumption about
 * the asset.
 *
 * Returns three things, because "how much" and "how much do we know" are separate
 * questions:
 *   - `usage`      — what was measured;
 *   - `expected`   — every unit this job bills on, so a unit that should have been
 *                    measured and was not makes the cost explicitly unknown rather
 *                    than quietly absent;
 *   - `incomplete` — units whose quantity is a FLOOR because only some items
 *                    reported ranges. The number is still recorded; it must just
 *                    not be priced as though it were the total.
 */
export function embedUsage(
    items: readonly EmbedItem[],
    results: readonly EmbeddingResult[],
    options: { reportedTokens?: number } = {},
): { usage: UsageQuantities; expected: UsageUnit[]; incomplete: UsageUnit[] } {
    const usage: UsageQuantities = {};
    const expected: UsageUnit[] = [];
    const incomplete: UsageUnit[] = [];

    const images = items.filter((i) => i.modality === 'image').length;
    if (images > 0) {
        usage.images = images;
        expected.push('images');
    }

    if (items.some((i) => i.modality === 'text')) {
        expected.push('inputTokens');
        // Only when the provider actually reported a count. Substituting the item
        // count would price 12 documents as 12 tokens.
        if (options.reportedTokens !== undefined) usage.inputTokens = options.reportedTokens;
    }

    for (const [modality, unit] of [
        ['video', 'videoSeconds'],
        ['audio', 'audioSeconds'],
    ] as const) {
        const modalityItems = items.filter((i) => i.modality === modality);
        if (modalityItems.length === 0) continue;
        expected.push(unit);

        let seconds = 0;
        let measuredItems = 0;
        for (const item of modalityItems) {
            // The furthest end offset across this item's clips. Max rather than a
            // sum of clip lengths: providers emit overlapping windows, and adding
            // them would bill the same second several times.
            const endMs = results
                .filter((r) => r.id === item.id && typeof r.metadata.endMs === 'number')
                .reduce((max, r) => Math.max(max, r.metadata.endMs as number), 0);
            if (endMs > 0) {
                seconds += endMs / 1000;
                measuredItems += 1;
            }
        }
        if (seconds > 0) usage[unit] = seconds;
        if (measuredItems < modalityItems.length) incomplete.push(unit);
    }

    return { usage, expected, incomplete };
}
